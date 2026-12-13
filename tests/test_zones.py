"""Zones : du plan de la page aux millimètres du robot."""

import pytest

from app import demo
from app.maprender import MapRenderer
from app.zones import Frame, ZoneError, square_around, zone_from_image

FRAME = Frame(left=400, top=400, width=216, height=176, scale=4)


def test_frame_matches_the_map_decoder():
    """Même repère que le décodeur de carte : un point du robot revient à sa place."""
    m = MapRenderer().render(demo.build_map((50, 60, 0), []))
    assert m.frame == FRAME
    assert FRAME.to_mm(m.robot["x"], m.robot["y"]) == demo.cell_to_mm(50, 60)
    assert FRAME.px_per_m == 80


def test_square_around():
    assert square_around(25000, 30000, 1.5) == [24250, 29250, 25750, 30750]


def test_zone_from_image_orders_corners_and_flips_y():
    zone = zone_from_image(FRAME, [240, 200, 80, 80])  # tracée de droite à gauche, de bas en haut
    (ax, ay), (bx, by) = demo.cell_to_mm(20, 50), demo.cell_to_mm(60, 20)
    assert zone == [ax, ay, bx, by] and ax < bx and ay < by


def test_zone_is_clamped_to_the_plan():
    zone = zone_from_image(FRAME, [-500, -500, 80, 80])
    assert zone == zone_from_image(FRAME, [0, 0, 80, 80])


@pytest.mark.parametrize(
    "rect, message",
    [
        ([0, 0, 39, 400], "trop petite"),
        ([0, 0, 801, 100], "trop grande"),
        ([0, 0, 100], "invalide"),
        ("0,0,1,1", "invalide"),
        ([0, 0, "x", 1], "invalide"),
        ([0, 0, None, 1], "invalide"),
        ([0, 0, float("nan"), 100], "invalide"),
    ],
)
def test_bad_zones(rect, message):
    with pytest.raises(ZoneError, match=message):
        zone_from_image(FRAME, rect)
