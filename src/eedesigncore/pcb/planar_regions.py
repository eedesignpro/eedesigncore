"""Resolve planar material regions in native board coordinates."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, TypeVar

import pyclipper  # type: ignore[import-untyped]

from eedesigncore.common.models import PtsElement
from eedesigncore.common.pcb_family.poly_outline import POLY_MAX_ERROR_IU, polygon_outline_iu
from eedesigncore.common.transform import point_to_mm, to_mm
from eedesigncore.pcb._construction_drawings import construction_layer
from eedesigncore.pcb._physical_coverage import Polygon, _contours, _point
from eedesigncore.pcb.models import Board
from eedesigncore.pcb.rigid_flex import RigidFlexRegion, read_rigid_flex_supplement

Geometry = TypeVar("Geometry")


class PlanarRegionOperations(Protocol[Geometry]):
    def polygon(self, region: RigidFlexRegion) -> Geometry: ...
    def union(self, shapes: Sequence[Geometry]) -> Geometry: ...
    def intersection(self, left: Geometry, right: Geometry) -> Geometry: ...
    def difference(self, left: Geometry, right: Geometry) -> Geometry: ...
    def has_area(self, shape: Geometry) -> bool: ...


def evaluate_planar_region_roles(
    outline: Geometry,
    regions: Sequence[RigidFlexRegion],
    operations: PlanarRegionOperations[Geometry],
) -> tuple[Geometry, Geometry]:
    """Return rigid and flex using one role policy with consumer geometry operations.

    Original region rings, arcs, identifiers, and board coordinates reach polygon
    unchanged. The operations own coordinate conversion and geometric validation.
    """
    if any(region.role not in ("flex", "rigid", "transition") for region in regions):
        raise ValueError("Unknown construction area role.")
    flex_regions = [region for region in regions if region.role == "flex"]
    if not flex_regions:
        return outline, operations.difference(outline, outline)
    flex = operations.intersection(
        outline, operations.union([operations.polygon(region) for region in flex_regions])
    )
    rigid_regions = [region for region in regions if region.role == "rigid"]
    if rigid_regions:
        explicit_rigid = operations.intersection(
            outline, operations.union([operations.polygon(region) for region in rigid_regions])
        )
        if operations.has_area(operations.intersection(explicit_rigid, flex)):
            raise ValueError("Explicit rigid and flex regions overlap.")
    return operations.difference(outline, flex), flex


@dataclass(frozen=True)
class PlanarRegionPolygon:
    outer_ring: tuple[tuple[float, float], ...]
    hole_rings: tuple[tuple[tuple[float, float], ...], ...] = ()


@dataclass(frozen=True)
class PlanarRegions:
    outline: tuple[PlanarRegionPolygon, ...]
    rigid: tuple[PlanarRegionPolygon, ...]
    flex: tuple[PlanarRegionPolygon, ...]
    source_regions: tuple[RigidFlexRegion, ...] = ()
    curve_tolerance_mm: float = to_mm(POLY_MAX_ERROR_IU)


def _operation(subject: list[Polygon], clip: list[Polygon], operation: int) -> list[Polygon]:
    if not subject:
        return []
    engine = pyclipper.Pyclipper()
    engine.AddPaths(subject, pyclipper.PT_SUBJECT, True)
    if clip:
        engine.AddPaths(clip, pyclipper.PT_CLIP, True)
    elif operation == pyclipper.CT_INTERSECTION:
        return []
    return engine.Execute(operation, pyclipper.PFT_NONZERO, pyclipper.PFT_NONZERO)  # type: ignore[no-any-return]


def _double_area(ring: Polygon) -> int:
    return sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:] + ring[:1], strict=True))


def _ring(points: tuple[PtsElement, ...]) -> Polygon:
    ring = polygon_outline_iu(list(points), _point)
    if ring is None or len(ring) < 3 or _double_area(ring) == 0:
        raise ValueError("A regional ring must enclose positive area.")
    simple = pyclipper.SimplifyPolygon(ring, pyclipper.PFT_EVENODD)
    if len(simple) != 1 or abs(_double_area(simple[0])) != abs(_double_area(ring)):
        raise ValueError("A regional ring must not intersect itself.")
    if not pyclipper.Orientation(ring):
        ring.reverse()
    return ring


def _polygon(
    outer: tuple[PtsElement, ...], holes: tuple[tuple[PtsElement, ...], ...]
) -> list[Polygon]:
    exterior = [_ring(outer)]
    cutouts: list[Polygon] = []
    for hole in holes:
        ring = _ring(hole)
        if _operation([ring], exterior, pyclipper.CT_DIFFERENCE):
            raise ValueError("Regional holes must be inside their outer ring.")
        if _operation([ring], cutouts, pyclipper.CT_INTERSECTION):
            raise ValueError("Regional holes must not overlap.")
        cutouts.append(ring)
    return _operation(exterior, cutouts, pyclipper.CT_DIFFERENCE)


def _polygons(paths: list[Polygon]) -> tuple[PlanarRegionPolygon, ...]:
    if not paths:
        return ()
    engine = pyclipper.Pyclipper()
    engine.AddPaths(paths, pyclipper.PT_SUBJECT, True)
    tree = engine.Execute2(pyclipper.CT_UNION, pyclipper.PFT_NONZERO)
    pending = list(tree.Childs)
    result = []
    while pending:
        node = pending.pop()
        pending.extend(node.Childs)
        if not node.IsHole:
            result.append(
                PlanarRegionPolygon(
                    tuple(point_to_mm(tuple(point)) for point in node.Contour),
                    tuple(
                        tuple(point_to_mm(tuple(point)) for point in hole.Contour)
                        for hole in node.Childs
                        if hole.IsHole
                    ),
                )
            )
    return tuple(result)


class _PolygonOperations:
    def polygon(self, region: RigidFlexRegion) -> list[Polygon]:
        return _polygon(region.outer_ring, region.hole_rings)

    def union(self, shapes: Sequence[list[Polygon]]) -> list[Polygon]:
        return _operation([ring for shape in shapes for ring in shape], [], pyclipper.CT_UNION)

    def intersection(self, left: list[Polygon], right: list[Polygon]) -> list[Polygon]:
        return _operation(left, right, pyclipper.CT_INTERSECTION)

    def difference(self, left: list[Polygon], right: list[Polygon]) -> list[Polygon]:
        return _operation(left, right, pyclipper.CT_DIFFERENCE)

    def has_area(self, shape: list[Polygon]) -> bool:
        return any(pyclipper.Area(ring) != 0 for ring in shape)


def resolve_planar_regions(
    board: Board, document: Mapping[str, object] | None = None, *, rigid_layer: str | None = None
) -> PlanarRegions:
    """Partition Edge.Cuts material using reconciled native region roles.

    Without a supplement all outline material is rigid. Panel carrier material
    inside Edge.Cuts is part of the rigid remainder, not inferred from drawings.
    Curves use the existing shared polygon conversion; source arcs remain unchanged.
    This operation does not subtract drills or create carrier material outside Edge.Cuts.
    """
    try:
        supplement = None
        if document is not None:
            if rigid_layer is not None:
                raise ValueError("Supply a supplement or a rigid drawing layer, not both.")
            supplement = read_rigid_flex_supplement(board, document)
            if not supplement.valid:
                raise ValueError(
                    " ".join(f"{issue.code}: {issue.message}" for issue in supplement.diagnostics)
                )
            rigid_layer = supplement.rigid_layer
        engine = pyclipper.Pyclipper()
        outline_board = construction_layer(board, "Edge.Cuts") if rigid_layer else board
        engine.AddPaths(_contours(outline_board), pyclipper.PT_SUBJECT, True)
        outline = engine.Execute(pyclipper.CT_UNION, pyclipper.PFT_EVENODD)
        if not outline:
            raise ValueError("The board outline must enclose material.")
        if rigid_layer is not None:
            if rigid_layer == "Edge.Cuts":
                raise ValueError("Select a rigid drawing layer separate from Edge.Cuts.")
            legacy = construction_layer(board, rigid_layer)
            engine = pyclipper.Pyclipper()
            engine.AddPaths(_contours(legacy), pyclipper.PT_SUBJECT, True)
            marked = engine.Execute(pyclipper.CT_UNION, pyclipper.PFT_EVENODD)
            rigid = _operation(outline, marked, pyclipper.CT_INTERSECTION)
            return PlanarRegions(
                _polygons(outline),
                _polygons(rigid),
                _polygons(_operation(outline, rigid, pyclipper.CT_DIFFERENCE)),
            )
        if supplement is None:
            polygons = _polygons(outline)
            return PlanarRegions(polygons, polygons, ())
        rigid, flex = evaluate_planar_region_roles(
            outline, supplement.regions, _PolygonOperations()
        )
        return PlanarRegions(
            _polygons(outline), _polygons(rigid), _polygons(flex), supplement.regions
        )
    except pyclipper.ClipperException as error:
        raise ValueError("Regional geometry cannot form valid planar material.") from error
