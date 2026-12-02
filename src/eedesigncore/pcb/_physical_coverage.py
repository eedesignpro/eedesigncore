"""Verify native keepout coverage with existing polygon operations."""

from __future__ import annotations

import math
from collections import Counter

import pyclipper  # type: ignore[import-untyped]

from eedesigncore.common.pcb_family.poly_outline import arc_to_polyline_iu, polygon_outline_iu
from eedesigncore.common.pcb_family.shapes import PcbArc, PcbCircle, PcbLine, PcbPoly, PcbRect
from eedesigncore.common.transform import point_to_iu
from eedesigncore.pcb._construction_drawings import construction_layer
from eedesigncore.pcb.models import Board
from eedesigncore.pcb.physical_stackup import PhysicalStackupDiagnostic

Point = tuple[int, int]
Polygon = list[Point]


def _point(point: tuple[float, float]) -> Point:
    if not all(math.isfinite(value) and abs(value) <= 1000000 for value in point):
        raise ValueError("Outline coordinates must be finite and within the supported range.")
    return point_to_iu(point)


# Run ends closer than 0.001 mm are one point. A footprint
# shape placed on the board lands a few nanometres from the board shape it meets
# (15 nm measured on a rigid-flex test board), far below PCB tolerance.
_JOIN_IU = 1000


def _join_endpoints(runs: list[Polygon]) -> None:
    anchors: list[Point] = []
    for run in runs:
        for index in (0, -1):
            point = run[index]
            near = next(
                (
                    anchor
                    for anchor in anchors
                    if abs(anchor[0] - point[0]) <= _JOIN_IU
                    and abs(anchor[1] - point[1]) <= _JOIN_IU
                ),
                None,
            )
            if near is None:
                anchors.append(point)
            else:
                run[index] = near


def _contours(board: Board) -> list[Polygon]:
    closed: list[Polygon] = []
    runs: list[Polygon] = []
    for footprint in board.footprints:
        if any(
            "Edge.Cuts" in (getattr(item, "layers", None) or [getattr(item, "layer", "")])
            for item in footprint.drawings
        ):
            raise ValueError("Footprint-owned board outlines require a resolved board contour.")
    for item in (*board.drawings, *board.trailing_drawings):
        if "Edge.Cuts" not in (getattr(item, "layers", None) or [getattr(item, "layer", "")]):
            continue
        if isinstance(item, PcbLine):
            runs.append([_point(item.start), _point(item.end)])
        elif isinstance(item, PcbArc):
            runs.append(arc_to_polyline_iu(_point(item.start), _point(item.mid), _point(item.end)))
        elif isinstance(item, PcbCircle):
            center, start = _point(item.center), _point(item.end)
            if center == start:
                raise ValueError("A board outline circle requires a positive radius.")
            opposite = (2 * center[0] - start[0], 2 * center[1] - start[1])
            closed.append(arc_to_polyline_iu(start, opposite, start)[:-1])
        elif isinstance(item, PcbRect) and not item.corner_radius:
            x1, y1 = _point(item.start)
            x2, y2 = _point(item.end)
            closed.append([(x1, y1), (x2, y1), (x2, y2), (x1, y2)])
        elif isinstance(item, PcbPoly):
            polygon = polygon_outline_iu(list(item.pts), _point)
            if polygon is None:
                raise ValueError("Board outline contains unsupported polygon elements.")
            closed.append(polygon)
        else:
            raise ValueError(f"Unsupported board outline shape: {type(item).__name__}.")
    _join_endpoints(runs)
    endpoints = Counter(point for run in runs for point in (run[0], run[-1]))
    if any(count != 2 for count in endpoints.values()):
        raise ValueError("Board outline has open or branching endpoints.")
    while runs:
        chain = runs.pop()
        while chain[-1] != chain[0]:
            for index, run in enumerate(runs):
                if run[0] == chain[-1] or run[-1] == chain[-1]:
                    chain.extend((run if run[0] == chain[-1] else list(reversed(run)))[1:])
                    runs.pop(index)
                    break
            else:
                raise ValueError("Board outline cannot form closed contours.")
        closed.append(chain[:-1])
    if not closed or any(len(path) < 3 or pyclipper.Area(path) == 0 for path in closed):
        raise ValueError("Supply nondegenerate closed board contours for keepout coverage.")
    return closed


def check_placeholder_coverage(board: Board, layer: str) -> list[PhysicalStackupDiagnostic]:
    try:
        contours = _contours(construction_layer(board, "Edge.Cuts"))
        keepouts: list[Polygon] = []
        for zone in board.zones:
            rules = zone.keepout
            if rules is None or rules.tracks or rules.copper_pour:
                continue
            if layer not in (zone.layers or ([zone.layer] if zone.layer is not None else [])):
                continue
            polygons = []
            for outline in zone.polygons:
                polygon = polygon_outline_iu(list(outline.pts), _point)
                if polygon is None or len(polygon) < 3 or pyclipper.Area(polygon) == 0:
                    raise ValueError("Keepout contains an unsupported or degenerate outline.")
                polygons.append(polygon)
            if polygons:
                engine = pyclipper.Pyclipper()
                engine.AddPaths(polygons, pyclipper.PT_SUBJECT, True)
                keepouts.extend(engine.Execute(pyclipper.CT_UNION, pyclipper.PFT_EVENODD))
        if not keepouts:
            return [
                PhysicalStackupDiagnostic(
                    "contradictory",
                    "zones",
                    f"Keepouts on {layer} must forbid tracks and copper pours over all material.",
                )
            ]
        engine = pyclipper.Pyclipper()
        engine.AddPaths(contours, pyclipper.PT_SUBJECT, True)
        engine.AddPaths(keepouts, pyclipper.PT_CLIP, True)
        remaining = engine.Execute(
            pyclipper.CT_DIFFERENCE, pyclipper.PFT_EVENODD, pyclipper.PFT_NONZERO
        )
        if remaining:
            return [
                PhysicalStackupDiagnostic(
                    "contradictory",
                    "zones",
                    f"Keepouts on {layer} do not cover all board material.",
                )
            ]
    except (ValueError, OverflowError, pyclipper.ClipperException) as error:
        return [PhysicalStackupDiagnostic("unsupported", "drawings", str(error))]
    return []
