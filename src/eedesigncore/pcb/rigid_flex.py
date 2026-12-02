"""Read reconciled rigid-flex evidence without changing native board data."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from typing import Literal, cast

from eedesigncore.common.models import PtsArc, PtsElement
from eedesigncore.pcb._construction_drawings import construction_reference
from eedesigncore.pcb.models import Board
from eedesigncore.pcb.physical_stackup import (
    PhysicalStackupDiagnostic,
    resolve_physical_stackup,
)


@dataclass(frozen=True)
class RigidFlexRegion:
    zone_uuid: str
    name: str
    role: Literal["flex", "transition", "rigid"]
    outer_ring: tuple[PtsElement, ...]
    hole_rings: tuple[tuple[PtsElement, ...], ...]


@dataclass(frozen=True)
class RigidFlexSupplement:
    regions: tuple[RigidFlexRegion, ...] = ()
    shared_copper: tuple[str, ...] = ()
    front_coverlay_mm: float = 0.0
    front_adhesive_mm: float = 0.0
    back_coverlay_mm: float = 0.0
    back_adhesive_mm: float = 0.0
    native_fingerprint: str = ""
    supplemental_fingerprint: str = ""
    diagnostics: tuple[PhysicalStackupDiagnostic, ...] = ()
    rigid_layer: str | None = None

    @property
    def valid(self) -> bool:
        return not self.diagnostics

    @property
    def status(self) -> Literal["valid", "invalid"]:
        return "valid" if self.valid else "invalid"


def rigid_flex_fingerprint(value: object) -> str:
    """Use the original rigid-flex/1 canonical JSON digest."""
    try:
        content = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (ValueError, TypeError, OverflowError, RecursionError) as error:
        raise ValueError("Rigid-flex evidence must contain finite JSON values.") from error
    return hashlib.sha256(content.encode()).hexdigest()


def rigid_flex_native_reference(
    board: Board,
    region_roles: Sequence[Mapping[str, object]] = (),
    *,
    rigid_layer: str | None = None,
) -> dict[str, object]:
    """Keep the original native evidence serialization and native layer order."""
    if board.setup is None or board.setup.stackup is None or board.general is None:
        raise ValueError("A native stackup is required.")
    geometry: dict[str, object] = {}
    if rigid_layer is not None:
        if region_roles or rigid_layer == "Edge.Cuts":
            raise ValueError("Select a separate rigid drawing layer without rule-area roles.")
        geometry = dict(
            source="drawing_layer",
            rigid_layer=rigid_layer,
            outline=construction_reference(board, "Edge.Cuts"),
            rigid=construction_reference(board, rigid_layer),
        )
    for role in region_roles:
        identifier = role.get("id")
        if not isinstance(identifier, str) or identifier in geometry:
            raise ValueError("Each construction area must have a unique native UUID.")
        matches = [zone for zone in board.zones if zone.id == identifier]
        if len(matches) != 1:
            raise ValueError("Select an existing native rule area.")
        zone = matches[0]
        if zone.keepout is None or not zone.name:
            raise ValueError("Select an existing named native rule area.")
        if sum(other.name == zone.name for other in board.zones) != 1:
            raise ValueError("Construction rule area names must be unique.")
        fallback_layers: list[str | None] = [zone.layer]
        layers: object = zone.layers or fallback_layers
        geometry[identifier] = dict(
            name=zone.name,
            layers=layers,
            polygons=[polygon.model_dump(mode="json") for polygon in zone.polygons],
        )
    return dict(
        stackup=board.setup.stackup.model_dump(mode="json"),
        thickness=board.general.thickness,
        copper=[
            layer.model_dump(mode="json")
            for layer in board.layers
            if layer.canonical_name.endswith(".Cu")
        ],
        regions=geometry,
    )


def _mapping(value: object) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or not all(isinstance(key, str) for key in value):
        raise ValueError("Expected an object with text keys.")
    return cast(Mapping[str, object], value)


def _thickness(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, float | int):
        raise ValueError("Coverlay and adhesive thicknesses must be numbers.")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise ValueError("Coverlay and adhesive thicknesses must be finite and nonnegative.")
    return number


def _ring(points: Sequence[PtsElement]) -> tuple[PtsElement, ...]:
    vertices: list[tuple[float, float]] = []
    for point in points:
        vertices.extend(
            (point.start, point.mid, point.end) if isinstance(point, PtsArc) else (point,)
        )
    if len(set(vertices)) < 3 or not all(math.isfinite(v) for xy in vertices for v in xy):
        raise ValueError(
            "A region ring requires finite points and at least three distinct vertices."
        )
    return tuple(deepcopy(points))


def read_rigid_flex_supplement(
    board: Board, document: Mapping[str, object]
) -> RigidFlexSupplement:
    """Reject stale evidence and return detached native region rings."""

    def invalid(code: str, path: str, message: str) -> RigidFlexSupplement:
        return RigidFlexSupplement(
            diagnostics=(PhysicalStackupDiagnostic("contradictory", path, message, code),)
        )

    if document.get("format") not in ("rigid-flex/1", "rigid-flex/2"):
        return invalid("unsupported_sidecar", "format", "Unsupported rigid-flex sidecar version.")
    try:
        supplemental = _mapping(document["supplemental"])
        supplemental_hash = rigid_flex_fingerprint(supplemental)
        if supplemental_hash != document.get("supplemental_fingerprint"):
            return invalid(
                "supplemental_changed",
                "supplemental",
                "Supplemental construction changed since reconciliation.",
            )
        accepted = _mapping(document["accepted_native"])
        native_hash = rigid_flex_fingerprint(accepted)
        if native_hash != document.get("native_fingerprint"):
            return invalid(
                "invalid_evidence", "accepted_native", "The accepted native evidence was modified."
            )
        drawing_mode = document["format"] == "rigid-flex/2"
        rigid_layer: str | None = None
        if drawing_mode:
            raw_layer = supplemental.get("rigid_layer")
            if not isinstance(raw_layer, str) or not raw_layer:
                raise ValueError("Drawing-layer evidence requires a rigid_layer name.")
            rigid_layer = raw_layer
            raw_roles = supplemental.get("region_roles", [])
            if raw_roles != []:
                raise ValueError("Drawing-layer evidence cannot include rule-area roles.")
        else:
            if "rigid_layer" in supplemental:
                raise ValueError("Drawing-layer evidence requires rigid-flex/2.")
            raw_roles = supplemental["region_roles"]
        if not isinstance(raw_roles, list):
            raise ValueError("Region roles must be a list.")
        roles = [_mapping(role) for role in raw_roles]
        current = rigid_flex_native_reference(board, roles, rigid_layer=rigid_layer)
        for key in current:
            if current[key] != accepted.get(key):
                return invalid(
                    "native_changed", key, f"Native {key} changed since reconciliation."
                )
        physical = resolve_physical_stackup(board)
        if not physical.valid:
            return RigidFlexSupplement(diagnostics=physical.diagnostics)
        copper = supplemental["shared_copper"]
        if (
            not isinstance(copper, list)
            or not copper
            or not all(isinstance(name, str) for name in copper)
        ):
            raise ValueError("Shared copper must be a nonempty list of layer names.")
        shared = tuple(cast(list[str], copper))
        names = physical.physical_copper_layers
        if any(name not in names for name in shared):
            raise ValueError("Shared copper must use physical copper layers.")
        start = names.index(shared[0])
        if (
            start == 0
            or start + len(shared) >= len(names)
            or names[start : start + len(shared)] != shared
        ):
            raise ValueError(
                "Shared copper must be consecutive and have rigid copper on both sides."
            )
        regions = []
        for role in roles:
            kind = role.get("role")
            if kind not in ("flex", "transition", "rigid"):
                raise ValueError("Unknown construction area role.")
            zone = next(zone for zone in board.zones if zone.id == role["id"])
            if not zone.polygons:
                raise ValueError("A construction area requires an outer ring.")
            rings = tuple(_ring(polygon.pts) for polygon in zone.polygons)
            regions.append(
                RigidFlexRegion(
                    cast(str, zone.id),
                    cast(str, zone.name),
                    cast(Literal["flex", "transition", "rigid"], kind),
                    rings[0],
                    rings[1:],
                )
            )
        return RigidFlexSupplement(
            regions=tuple(regions),
            shared_copper=shared,
            front_coverlay_mm=_thickness(supplemental["coverlay_mm"]),
            front_adhesive_mm=_thickness(supplemental["adhesive_mm"]),
            back_coverlay_mm=_thickness(supplemental["bottom_coverlay_mm"]),
            back_adhesive_mm=_thickness(supplemental["bottom_adhesive_mm"]),
            native_fingerprint=native_hash,
            supplemental_fingerprint=supplemental_hash,
            rigid_layer=rigid_layer,
        )
    except (KeyError, ValueError, TypeError, OverflowError) as error:
        return invalid("invalid_region_reference", "supplemental", str(error))
