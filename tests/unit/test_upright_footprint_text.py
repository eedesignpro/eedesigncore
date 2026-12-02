"""Footprint text keeps upright when drawn, as KiCad's ``PCB_TEXT::GetDrawRotation``.

On a test board, J1, J3, R1 and R3 are F.SilkS fields stored at 180 degrees with no
``(unlocked yes)``. KiCad draws them upright; eedesigncore drew them upside down.
"""

import pytest

from eedesigncore.common.models import Property
from eedesigncore.common.pcb_family.shapes import PcbText
from eedesigncore.common.pcb_family.transform import upright_draw_angle
from eedesigncore.render.board_text import pcb_text_shapes
from eedesigncore.render.traversal import identity_map


@pytest.mark.parametrize(
    ("stored", "drawn"),
    [(0, 0), (90, 90), (180, 0), (270, 90), (-90, 90), (135, -45), (45, 45)],
)
def test_footprint_field_draw_angle_is_folded_upright(stored: float, drawn: float) -> None:
    field = Property(name="Reference", value="J1", angle=stored)
    assert upright_draw_angle(field) == pytest.approx(drawn)


def test_unlocked_and_board_text_keep_their_angle() -> None:
    assert (
        upright_draw_angle(Property(name="Reference", value="J1", angle=180, unlocked=True)) == 180
    )
    assert upright_draw_angle(PcbText(text_type="", content="board", angle=180)) == 180
    assert upright_draw_angle(PcbText(text_type="user", content="fp", angle=180)) == 0


def test_field_stored_at_180_draws_the_same_strokes_as_at_0() -> None:
    turned = Property(name="Reference", value="J1", position=(10.0, 5.0), angle=180)
    upright = Property(name="Reference", value="J1", position=(10.0, 5.0), angle=0)
    drawn_turned = pcb_text_shapes(turned, identity_map, 6, None, in_footprint=True)
    drawn_upright = pcb_text_shapes(upright, identity_map, 6, None, in_footprint=True)
    assert drawn_turned
    assert drawn_turned == drawn_upright
    # The stored angle is not changed.
    assert turned.angle == 180
