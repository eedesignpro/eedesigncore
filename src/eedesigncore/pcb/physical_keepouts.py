"""Create detached keepouts for the recognized omitted copper slot."""

from __future__ import annotations

from uuid import uuid4

import pyclipper  # type: ignore[import-untyped]

from eedesigncore.common.pcb_family.board_items import Zone, ZoneKeepout, ZoneOutlinePolygon
from eedesigncore.common.transform import to_mm
from eedesigncore.pcb._physical_coverage import _contours
from eedesigncore.pcb.models import Board
from eedesigncore.pcb.physical_stackup import _content_problems, _placeholder_indices


def create_omitted_copper_keepouts(board: Board) -> tuple[Zone, ...]:
    """Return one detached native keepout per material island, retaining its cutouts.

    Supply a staged board with the exact zero-row convention already configured.
    Add the returned zones before final physical validation. The source is unchanged.
    """
    from eedesigncore.copper_layers import _names, _validate_native_copper_layer_references

    names = _names(board)
    if not board.setup or not board.setup.stackup:
        raise ValueError(
            "Supply the staged native stackup before creating omitted-layer keepouts."
        )
    if not _placeholder_indices(board.setup.stackup, names):
        raise ValueError("Configure the exact omitted copper and above-dielectric zero pattern.")
    problems = _validate_native_copper_layer_references(board)
    if problems:
        raise ValueError(" ".join(problems))
    layer = names[-2]
    conflicts = _content_problems(board, layer)
    if conflicts:
        raise ValueError(" ".join(f"{issue.path}: {issue.message}" for issue in conflicts))
    engine = pyclipper.Pyclipper()
    engine.AddPaths(_contours(board), pyclipper.PT_SUBJECT, True)
    tree = engine.Execute2(pyclipper.CT_UNION, pyclipper.PFT_EVENODD)
    pending = list(tree.Childs)
    result = []
    while pending:
        item = pending.pop()
        pending.extend(item.Childs)
        if item.IsHole:
            continue
        rings = [item.Contour, *(child.Contour for child in item.Childs if child.IsHole)]
        result.append(
            Zone(
                layer=layer,
                id=str(uuid4()),
                name=f"Omitted copper {layer}",
                keepout=ZoneKeepout(
                    tracks=False, copper_pour=False, pads=True, vias=True, footprints=True
                ),
                polygons=[
                    ZoneOutlinePolygon(pts=[(to_mm(x), to_mm(y)) for x, y in ring])
                    for ring in rings
                ],
            )
        )
    if not result:
        raise ValueError("The board outline does not contain material for omitted-layer keepouts.")
    return tuple(result)
