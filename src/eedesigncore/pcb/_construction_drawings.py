"""Select construction geometry without electrical rule areas or annotations."""

import json

from eedesigncore.common.models import PtsArc
from eedesigncore.common.pcb_family.shapes import (
    PcbArc,
    PcbCircle,
    PcbCurve,
    PcbDrawItem,
    PcbLine,
    PcbPoly,
    PcbRect,
)
from eedesigncore.mod.models import Footprint
from eedesigncore.pcb.models import Board

_SHAPES = (PcbArc, PcbCircle, PcbCurve, PcbLine, PcbPoly, PcbRect)


def _on_layer(item: object, layer: str) -> bool:
    return isinstance(item, _SHAPES) and layer in (
        getattr(item, "layers", None) or [getattr(item, "layer", None)]
    )


def _placed(item: PcbDrawItem, footprint: Footprint) -> PcbDrawItem:
    """Return a detached copy of a footprint shape in board coordinates.

    A footprint child is stored footprint-local, with a back-side mirror already
    applied in the file. The footprint position and rotation place it on the board,
    the same map the renderer uses. A rectangle becomes a polygon, because a turned
    rectangle is not axis-aligned.
    """
    from eedesigncore.render.traversal import footprint_point_map

    to_board = footprint_point_map(footprint)
    copy = item.model_copy(deep=True)
    if isinstance(copy, PcbRect):
        (x1, y1), (x2, y2) = copy.start, copy.end
        corners: list[tuple[float, float] | PtsArc] = [
            to_board(point) for point in ((x1, y1), (x2, y1), (x2, y2), (x1, y2))
        ]
        return PcbPoly(
            pts=corners,
            layer=copy.layer,
            layers=copy.layers,
            stroke=copy.stroke,
            fill=copy.fill,
            id=copy.id,
        )
    for key in ("start", "mid", "end", "center"):
        if hasattr(copy, key) and getattr(copy, key) is not None:
            setattr(copy, key, to_board(getattr(copy, key)))
    if isinstance(copy, PcbPoly | PcbCurve):
        copy.pts = [
            PtsArc(start=to_board(pt.start), mid=to_board(pt.mid), end=to_board(pt.end))
            if isinstance(pt, PtsArc)
            else to_board(pt)
            for pt in copy.pts
        ]
    return copy


def construction_drawings(board: Board, *, layer: str) -> tuple[PcbDrawItem, ...]:
    """Return detached board-coordinate boundary shapes, excluding annotations and zones.

    Preserve arcs, identifiers, order, and all layer memberships. A footprint-owned
    shape on the layer is placed in board coordinates and follows the board shapes.
    KiCad also takes footprint Edge.Cuts shapes into the board outline. Missing
    geometry raises ValueError. Contour validation is separate.
    """
    if not layer or not isinstance(layer, str):
        raise ValueError("A construction drawing layer name is required.")
    selected: list[PcbDrawItem] = []
    for item in (*board.drawings, *board.trailing_drawings):
        if _on_layer(item, layer):
            selected.append(item.model_copy(deep=True))
    for footprint in board.footprints:
        for item in footprint.drawings:
            if _on_layer(item, layer):
                selected.append(_placed(item, footprint))
    if not selected:
        raise ValueError(f"No construction geometry exists on {layer}.")
    return tuple(selected)


def construction_layer(board: Board, layer: str) -> Board:
    selected = list(construction_drawings(board, layer=layer))
    for item in selected:
        item.layer = "Edge.Cuts"
        if hasattr(item, "layers"):
            item.layers = None
    return Board(drawings=selected)


def construction_reference(board: Board, layer: str) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for item in construction_drawings(board, layer=layer):
        geometry = item.model_dump(
            mode="json",
            include={"start", "mid", "end", "center", "pts", "corner_radius"},
        )
        result.append(dict(shape=type(item).__name__, geometry=geometry))
    return sorted(result, key=lambda value: json.dumps(value, sort_keys=True, allow_nan=False))
