"""Rendu du plan : couleurs uniques par pièce, coordonnées cohérentes, cas limites."""

import io

import pytest
from PIL import Image

from app import demo, maprender
from app.maprender import MAP_SCALE, ROOM_COLORS, MapRenderer


def render(**kw):
    robot = kw.pop("robot", (60, 9, 90))
    path = kw.pop("path", [])
    return MapRenderer().render(demo.build_map(robot, path), kw.pop("names", demo.ROOMS))


def test_each_possible_room_has_a_unique_color():
    colors = [c[:3] for c in ROOM_COLORS.values()]
    assert len(ROOM_COLORS) == 33
    assert len(set(colors)) == len(colors)


def test_rooms_have_name_color_and_box():
    m = render()
    assert {r["id"] for r in m.rooms} == set(demo.ROOMS)
    for room in m.rooms:
        assert room["name"] == demo.ROOMS[room["id"]]
        assert tuple(room["color"]) == ROOM_COLORS[str(room["id"])][:3]
        x0, y0, x1, y1 = room["box"]
        assert 0 <= x0 < x1 <= m.width and 0 <= y0 < y1 <= m.height


def test_room_pixels_carry_the_room_color():
    """Le navigateur retrouve la pièce touchée grâce à la couleur du pixel."""
    m = render()
    img = Image.open(io.BytesIO(m.png)).convert("RGBA")
    assert (img.width, img.height) == (m.width, m.height)
    x, y = 30 * MAP_SCALE, 30 * MAP_SCALE  # milieu du salon (cellule 30, 30)
    assert img.getpixel((x, y))[:3] == ROOM_COLORS["16"][:3]
    assert img.getpixel((0, 0))[3] in (0, 255)  # coin : mur ou transparent, jamais une pièce


def test_robot_charger_and_path_are_in_image_pixels():
    path = [(10, 10), (20, 10), (20, 20)]
    m = render(robot=(20, 20, 45), path=path)
    # Une cellule = MAP_SCALE pixels ; la cellule x=20 est à 20*MAP_SCALE (+/- une demi-cellule)
    assert abs(m.robot["x"] - 20 * MAP_SCALE) <= MAP_SCALE
    assert abs(m.robot["y"] - 20 * MAP_SCALE) <= MAP_SCALE
    assert m.robot["a"] == 45
    assert abs(m.charger["x"] - demo.CHARGER[0] * MAP_SCALE) <= MAP_SCALE
    assert len(m.path) == 3
    assert m.current_room == 16


def test_long_paths_are_downsampled(monkeypatch):
    monkeypatch.setattr(maprender, "MAX_PATH_POINTS", 10)
    m = render(path=[(10 + i % 50, 10) for i in range(100)])
    assert len(m.path) == 10


def test_missing_names_fall_back_to_room_number():
    m = render(names={16: "Salon"})
    names = {r["id"]: r["name"] for r in m.rooms}
    assert names[16] == "Salon"
    assert names[17] == "Pièce 17"


def test_meta_contains_everything_the_page_needs():
    meta = render().meta()
    assert set(meta) == {"width", "height", "px_per_m", "rooms", "robot", "charger", "path", "current_room"}
    assert meta["px_per_m"] == 1000 / 50 * MAP_SCALE


def test_robot_position_in_millimetres_and_back():
    """Le service a besoin des millimètres du robot pour « Aspirer ici » et les zones tracées."""
    m = MapRenderer().render(demo.build_map((37, 81, 0), []))
    assert m.robot_mm == demo.cell_to_mm(37, 81)
    assert m.frame.to_mm(m.robot["x"], m.robot["y"]) == demo.cell_to_mm(37, 81)


def test_empty_map_is_rejected():
    raw = demo.build_map((60, 9, 90), [])
    # même fichier, sans bloc image : le décodeur renvoie une carte vide
    empty = raw[:20] + raw[20 + 8 + 20 + demo.W * demo.H :]
    with pytest.raises(ValueError, match="Carte vide"):
        MapRenderer().render(empty)


def test_map_without_robot_charger_or_path():
    """Un plan peut arriver sans position du robot, sans base ni trajet : pas de plantage."""
    renderer = MapRenderer()
    parsed = renderer._parser.parse(demo.build_map((60, 9, 90), []))
    parsed.vacuum_position = None
    parsed.charger = None
    parsed.path = None
    renderer._parser.parse = lambda raw: parsed
    m = renderer.render(b"raw")
    assert m.robot is None and m.charger is None and m.path == [] and m.robot_mm is None


def test_robot_heading_is_always_provided():
    """Certains robots n'envoient pas leur cap : la page reçoit 0 plutôt que rien."""
    renderer = MapRenderer()
    parsed = renderer._parser.parse(demo.build_map((60, 9, 90), []))
    parsed.vacuum_position.a = None
    renderer._parser.parse = lambda raw: parsed
    assert renderer.render(b"raw").robot["a"] == 0


def test_outside_of_the_flat_is_transparent():
    m = render()
    img = Image.open(io.BytesIO(m.png)).convert("RGBA")
    assert img.getpixel((1, 1))[3] == 0  # bande « dehors » autour de l'appartement
