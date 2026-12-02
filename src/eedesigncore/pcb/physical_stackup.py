"""Interpret physical copper without changing native layer identities."""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel

from eedesigncore.common.layers import CANONICAL_LAYER_NAME_SET, LAYER_WILDCARDS
from eedesigncore.common.pcb_family.board_items import Zone
from eedesigncore.pcb.machining import CopperDepthInterval
from eedesigncore.pcb.models import Board, BoardStackup, Setup


@dataclass(frozen=True)
class PhysicalStackupDiagnostic:
    kind: Literal["unsupported", "ambiguous", "contradictory", "ignored"]
    path: str
    message: str
    code: str = "invalid_construction"


@dataclass(frozen=True)
class PhysicalMaterialInterval:
    layer: str
    layer_type: str
    stackup_index: int
    sublayer_index: int
    bottom_mm: float
    top_mm: float


@dataclass(frozen=True)
class PhysicalCopperLayerMapping:
    """One-based copper sequence positions, distinct from KiCad layer IDs."""

    native_layer: str
    native_position: int
    physical_position: int | None


@dataclass(frozen=True)
class PhysicalStackup:
    native_copper_layers: tuple[str, ...]
    physical_copper_layers: tuple[str, ...]
    omitted_copper_layers: tuple[str, ...]
    omitted_stackup_rows: tuple[str, ...]
    material_intervals: tuple[PhysicalMaterialInterval, ...]
    copper_intervals: tuple[CopperDepthInterval, ...]
    structural_thickness_mm: float
    diagnostics: tuple[PhysicalStackupDiagnostic, ...]
    warnings: tuple[PhysicalStackupDiagnostic, ...] = ()
    """Content that KiCad does not plot and that cannot change the copper-layer map."""

    @property
    def status(self) -> Literal["valid", "missing_stackup", "invalid"]:
        if not self.diagnostics:
            return "valid"
        if all(issue.code == "missing_stackup" for issue in self.diagnostics):
            return "missing_stackup"
        return "invalid"

    @property
    def valid(self) -> bool:
        return not self.diagnostics

    @property
    def copper_layer_map(self) -> tuple[PhysicalCopperLayerMapping, ...]:
        return tuple(
            PhysicalCopperLayerMapping(
                name,
                index + 1,
                self.physical_copper_layers.index(name) + 1
                if name in self.physical_copper_layers
                else None,
            )
            for index, name in enumerate(self.native_copper_layers)
        )

    def copper_layers_for(self, layers: Sequence[str]) -> tuple[str, ...]:
        """Expand pad layer membership against this verified physical construction."""
        if not self.valid:
            raise ValueError("Resolve physical stackup diagnostics before selecting copper.")
        selected: set[str] = set()
        for name in layers:
            if name == "Inner":
                selected.update(self.physical_copper_layers[1:-1])
            elif name in LAYER_WILDCARDS:
                selected.update(LAYER_WILDCARDS[name])
            elif name in self.native_copper_layers:
                selected.add(name)
            elif name not in CANONICAL_LAYER_NAME_SET or name.endswith(".Cu"):
                raise ValueError(f"Unknown or disabled layer: {name}.")
        return tuple(name for name in self.physical_copper_layers if name in selected)


def _placeholder_indices(stackup: BoardStackup, names: tuple[str, ...]) -> frozenset[int]:
    if len(names) < 4 or len(names) % 2:
        return frozenset()
    structural = [
        (index, row)
        for index, row in enumerate(stackup.layers)
        if row.layer_type.lower() in {"copper", "core", "prepreg"}
    ]
    if len(structural) != 2 * len(names) - 1:
        return frozenset()
    if tuple(row.name for _, row in structural if row.layer_type.lower() == "copper") != names:
        return frozenset()
    position = 2 * (len(names) - 2)
    omitted = frozenset((structural[position - 1][0], structural[position][0]))
    for position, (index, row) in enumerate(structural):
        if (row.layer_type.lower() == "copper") != (position % 2 == 0):
            return frozenset()
        if not row.sublayers:
            return frozenset()
        for sub in row.sublayers:
            thickness = sub.thickness
            if thickness is None or not math.isfinite(thickness):
                return frozenset()
            if thickness != 0 if index in omitted else thickness <= 0:
                return frozenset()
    return omitted


def _content_problems(board: Board, omitted: str) -> list[PhysicalStackupDiagnostic]:
    result: list[PhysicalStackupDiagnostic] = []

    def visit(value: object, path: str) -> None:
        if isinstance(value, BaseModel):
            for key in type(value).model_fields:
                if isinstance(value, Board) and key == "layers":
                    continue
                if isinstance(value, Setup):
                    continue
                item = getattr(value, key)
                location = f"{path}.{key}" if path else key
                reference = key in {"layer", "layer_name", "start_layer", "end_layer"}
                reference = reference or key == "name" and type(value).__name__ == "StackupLayer"
                layer_set = key in {"layers", "private_layers", "zone_layer_connections"}
                is_keepout = isinstance(value, Zone) and value.keepout is not None
                if not is_keepout and (
                    reference
                    and item == omitted
                    or layer_set
                    and isinstance(item, list | tuple)
                    and omitted in item
                ):
                    result.append(
                        PhysicalStackupDiagnostic(
                            "contradictory",
                            location,
                            f"Explicit copper or an endpoint references omitted layer {omitted}.",
                        )
                    )
                visit(item, location)
        elif isinstance(value, list | tuple):
            for index, item in enumerate(value):
                visit(item, f"{path}[{index}]")
        elif isinstance(value, dict):
            for key, item in value.items():
                visit(item, f"{path}[{key}]")

    # A generated object's member tracks are normal tracks in the file, and the walk
    # above already checks the object's own layer.
    visit(board, "")
    return result


# Findings that KiCad's plot and drill output does not depend on, so they cannot change
# the copper-layer map that names and selects the Gerber and drill files. Agent
# judgment, 2026-11-10 and 2026-11-11: report them as warnings, not as an invalid
# construction.
# - A board or footprint drawing on a copper layer the board does not enable. KiCad
#   does not plot it.
# - A micro via that spans more than two adjacent copper layers. KiCad drills it from
#   its first to its last layer like any via of that span.
# - A dielectric with zero thickness while every copper layer has a thickness. KiCad
#   does not use the thickness to plot or drill.
# - A footprint's own layer list, ``(stackup (layer F.Cu) ...)`` inside the footprint.
#   It names the layers the footprint uses; it is not a board stackup. KiCad makes the
#   board, its plots and its drill files from the board's own stackup.
_IGNORED = (
    (
        re.compile(
            r"^(?:footprints\[\d+\]\.)?(?:trailing_)?drawings\[\d+\]\.layer: "
            r"disabled copper layer "
        ),
        "drawing_on_disabled_copper",
    ),
    (re.compile(r"^tracks\[\d+\]: micro via spans "), "micro_via_span"),
    (re.compile(r"^stackup\.layers\[\d+\]: dielectric thickness is zero"), "zero_dielectric"),
    (re.compile(r"^footprints\[\d+\]\.stackup: "), "footprint_stackup"),
)


def _ignored_code(message: str) -> str | None:
    return next((code for pattern, code in _IGNORED if pattern.match(message)), None)


def resolve_physical_stackup(board: Board) -> PhysicalStackup:
    """Resolve structural copper and dielectric with bottom at zero and front at positive Z.

    Mask, paste, and silk are excluded. No finished surface envelope is inferred.
    Any diagnostic makes the result unsuitable for manufacturing or solid construction.
    """
    from eedesigncore.copper_layers import _names, _validate_native_copper_layer_references
    from eedesigncore.pcb._physical_coverage import check_placeholder_coverage

    names = _names(board)
    diagnostics: list[PhysicalStackupDiagnostic] = []
    ignored: list[PhysicalStackupDiagnostic] = []
    for message in _validate_native_copper_layer_references(board):
        code = _ignored_code(message)
        if code == "footprint_stackup":
            message = (
                message.split(":", 1)[0] + ": the footprint's own layer list is not a board "
                "stackup; the board's stackup is used."
            )
        if code is not None:
            ignored.append(PhysicalStackupDiagnostic("ignored", "board", message, code))
        else:
            diagnostics.append(PhysicalStackupDiagnostic("contradictory", "board", message))
    warnings = tuple(ignored)
    stackup = board.setup.stackup if board.setup else None
    if stackup is None:
        diagnostics.append(
            PhysicalStackupDiagnostic(
                "ambiguous", "setup.stackup", "Supply a complete saved stackup.", "missing_stackup"
            )
        )
        return PhysicalStackup(names, (), (), (), (), (), 0.0, tuple(diagnostics), warnings)
    omitted_indices = _placeholder_indices(stackup, names)
    omitted = (names[-2],) if omitted_indices else ()
    if omitted:
        diagnostics.extend(_content_problems(board, omitted[0]))
        diagnostics.extend(check_placeholder_coverage(board, omitted[0]))
    structural = [
        (index, row)
        for index, row in enumerate(stackup.layers)
        if row.layer_type.lower() in {"copper", "core", "prepreg"}
    ]
    if any(
        sub.thickness is None or not math.isfinite(sub.thickness) or sub.thickness < 0
        for _, row in structural
        for sub in row.sublayers
    ):
        return PhysicalStackup(names, (), omitted, (), (), (), 0.0, tuple(diagnostics), warnings)
    if any(issue.path == "board" for issue in diagnostics):
        return PhysicalStackup(names, (), omitted, (), (), (), 0.0, tuple(diagnostics), warnings)
    total = math.fsum(sub.thickness or 0 for _, row in structural for sub in row.sublayers)
    materials: list[PhysicalMaterialInterval] = []
    copper: list[CopperDepthInterval] = []
    z = total
    for index, row in structural:
        row_top = z
        for subindex, sub in enumerate(row.sublayers):
            thickness = sub.thickness or 0
            bottom = round(z - thickness, 12)
            if thickness > 0:
                materials.append(
                    PhysicalMaterialInterval(
                        row.name, row.layer_type, index, subindex, bottom, round(z, 12)
                    )
                )
            z = bottom
        if row.layer_type.lower() == "copper" and index not in omitted_indices:
            copper.append(CopperDepthInterval(row.name, z, round(row_top, 12)))
    return PhysicalStackup(
        names,
        tuple(row.layer for row in copper),
        omitted,
        tuple(row.name for index, row in enumerate(stackup.layers) if index in omitted_indices),
        tuple(materials),
        tuple(copper),
        total,
        tuple(diagnostics),
        warnings,
    )
