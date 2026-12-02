"""Source evidence for standard through-feature images on omitted copper."""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from typing import Literal, cast

from eedesigncore.common.layers import expand_layer_names
from eedesigncore.common.pcb_family.enums import PadShape
from eedesigncore.mod.pad_geometry import pad_layer_geometry, pad_shape_position
from eedesigncore.pcb.models import Board, Via
from eedesigncore.pcb.physical_stackup import resolve_physical_stackup
from eedesigncore.render.pads import pad_flash
from eedesigncore.render.traversal import footprint_point_map
from eedesigncore.render.vias import via_diameter_mm, via_flash


@dataclass(frozen=True)
class CopperProjectionGeometry:
    native_layer: str
    shape: Literal["circle", "rect", "oval"]
    center_mm: tuple[float, float]
    size_mm: tuple[float, float]
    angle_degrees: float
    mirrored: bool = False


@dataclass(frozen=True)
class OmittedCopperProjection:
    native_layer: str
    kind: Literal["through_pad", "through_via"]
    source_path: str
    source_uuid: str | None
    pad_number: str | None
    net_name: str | None
    center_mm: tuple[float, float]
    diameter_mm: float | None
    drill_center_mm: tuple[float, float]
    drill_diameter_mm: float
    drill_span: tuple[str, str]
    retained_copper_layers: tuple[str, ...]
    shape: Literal["circle", "rect", "oval"] = "circle"
    size_mm: tuple[float, float] = (0.0, 0.0)
    angle_degrees: float = 0.0
    drill_shape: Literal["circle", "oval"] = "circle"
    drill_size_mm: tuple[float, float] = (0.0, 0.0)
    drill_angle_degrees: float = 0.0
    retained_geometry: tuple[CopperProjectionGeometry, ...] = ()
    mirrored: bool = False
    drill_mirrored: bool = False
    footprint_side: str | None = None


@dataclass(frozen=True)
class OmittedCopperProjectionReceipt:
    normalized_board_sha256: str
    projections: tuple[OmittedCopperProjection, ...]


def standard_omitted_copper_projections(board: Board) -> OmittedCopperProjectionReceipt:
    """Return native-board circle, rectangle, and oval geometry without export transforms.

    The hash covers Board.to_string encoded as UTF-8, not original file bytes.
    Callers must bind their source-file hash, plot origin, units, and export precision.
    Unsupported or connectivity-dependent geometry raises ValueError.
    """
    construction = resolve_physical_stackup(board)
    if not construction.valid:
        raise ValueError("Resolve physical stackup diagnostics before proving projections.")
    result: list[OmittedCopperProjection] = []
    for layer in construction.omitted_copper_layers:
        for index, via in enumerate(board.tracks):
            if not isinstance(via, Via):
                continue
            names = construction.native_copper_layers
            first, last = (names.index(name) for name in via.layers)
            if not first <= names.index(layer) <= last:
                continue
            if via.via_type != "through":
                raise ValueError("Projection receipts currently require through vias.")
            flashed = via_flash(via, layer)
            if not flashed.certain:
                raise ValueError("Via annulus removal requires native connectivity evidence.")
            if not flashed.flashed:
                continue
            retained = tuple(
                name
                for name in construction.physical_copper_layers
                if via_flash(via, name).flashed
            )
            result.append(
                OmittedCopperProjection(
                    layer,
                    "through_via",
                    f"tracks[{index}]",
                    via.uuid,
                    None,
                    via.net,
                    via.at,
                    via_diameter_mm(via, layer),
                    via.at,
                    via.drill,
                    via.layers,
                    retained,
                    size_mm=(via_diameter_mm(via, layer), via_diameter_mm(via, layer)),
                    drill_size_mm=(via.drill, via.drill),
                    retained_geometry=tuple(
                        CopperProjectionGeometry(
                            name,
                            "circle",
                            via.at,
                            (via_diameter_mm(via, name), via_diameter_mm(via, name)),
                            0.0,
                        )
                        for name in retained
                    ),
                )
            )
        for index, footprint in enumerate(board.footprints):
            for pad_index, pad in enumerate(footprint.pads):
                if layer not in expand_layer_names(pad.layers):
                    continue
                if footprint.at is None:
                    raise ValueError("Projection receipts require explicit footprint placement.")
                flashed = pad_flash(pad, layer, external_copper=frozenset(("F.Cu", "B.Cu")))
                if not flashed.certain:
                    raise ValueError("Pad annulus removal requires native connectivity evidence.")
                if not flashed.flashed:
                    geometry = pad_layer_geometry(pad, layer)
                    if pad.drill is None:
                        raise ValueError("Nonplated holes require drill dimensions.")
                    dimensions = (
                        *geometry.size,
                        pad.drill.width,
                        pad.drill.height or pad.drill.width,
                    )
                    if not all(math.isfinite(value) and value > 0 for value in dimensions):
                        raise ValueError("Nonplated hole dimensions must be finite and positive.")
                    continue
                if pad.pad_type != "thru_hole" or pad.drill is None:
                    raise ValueError("Projection receipts require plated through holes.")
                geometry = pad_layer_geometry(pad, layer)
                if geometry.shape not in {"circle", "rect", "oval"}:
                    raise ValueError(
                        "Projection receipts require circle, rectangle, or oval copper."
                    )
                if geometry.shape == "circle" and geometry.size[0] != geometry.size[1]:
                    raise ValueError("Circular copper requires equal dimensions.")
                to_board = footprint_point_map(footprint)
                mirrored = footprint.layer == "B.Cu" and pad.angle != 0
                retained_geometry = []
                for name in construction.copper_layers_for(pad.layers):
                    resolved = pad_layer_geometry(pad, name)
                    if resolved.shape not in {"circle", "rect", "oval"}:
                        raise ValueError("Retained copper has unsupported projection geometry.")
                    retained_geometry.append(
                        CopperProjectionGeometry(
                            name,
                            cast(
                                Literal["circle", "rect", "oval"], PadShape(resolved.shape).value
                            ),
                            pad_shape_position(pad, resolved, to_board),
                            resolved.size,
                            pad.angle,
                            mirrored,
                        )
                    )
                result.append(
                    OmittedCopperProjection(
                        layer,
                        "through_pad",
                        f"footprints[{index}].pads[{pad_index}]",
                        pad.id,
                        pad.number,
                        pad.net_name,
                        pad_shape_position(pad, geometry, to_board),
                        geometry.size[0] if geometry.shape == "circle" else None,
                        to_board(pad.position),
                        pad.drill.width,
                        ("F.Cu", "B.Cu"),
                        construction.copper_layers_for(pad.layers),
                        shape=cast(
                            Literal["circle", "rect", "oval"], PadShape(geometry.shape).value
                        ),
                        size_mm=geometry.size,
                        angle_degrees=pad.angle,
                        drill_shape="oval" if pad.drill.oval else "circle",
                        drill_size_mm=(pad.drill.width, pad.drill.height or pad.drill.width),
                        drill_angle_degrees=pad.angle,
                        retained_geometry=tuple(retained_geometry),
                        mirrored=mirrored,
                        drill_mirrored=mirrored,
                        footprint_side=footprint.layer,
                    )
                )
    for row in result:
        values = (
            *row.center_mm,
            *row.drill_center_mm,
            *row.size_mm,
            *row.drill_size_mm,
            row.angle_degrees,
            row.drill_angle_degrees,
        )
        if not all(math.isfinite(value) for value in values):
            raise ValueError("Projection dimensions must be finite.")
        if min(*row.size_mm, *row.drill_size_mm) <= 0:
            raise ValueError("Projection copper and hole dimensions must be positive.")
        for retained_shape in row.retained_geometry:
            if not all(
                math.isfinite(value)
                for value in (
                    *retained_shape.center_mm,
                    *retained_shape.size_mm,
                    retained_shape.angle_degrees,
                )
            ):
                raise ValueError("Retained projection geometry must be finite.")
            if min(retained_shape.size_mm) <= 0:
                raise ValueError("Retained projection dimensions must be positive.")
    digest = hashlib.sha256(board.to_string().encode("utf-8")).hexdigest()
    return OmittedCopperProjectionReceipt(digest, tuple(result))


def circular_omitted_copper_projections(board: Board) -> OmittedCopperProjectionReceipt:
    """Retain the bounded circle-only receipt contract for existing callers."""
    receipt = standard_omitted_copper_projections(board)
    if any(row.shape != "circle" or row.drill_shape != "circle" for row in receipt.projections):
        raise ValueError("Circular projection receipts require circular copper and holes.")
    return receipt
