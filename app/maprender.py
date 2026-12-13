"""Rendu de la carte Roborock pour l'interface web.

On réutilise le décodeur de carte de python-roborock (vacuum_map_parser_roborock),
avec une palette à nous : chaque pièce reçoit une couleur unique. Le navigateur
retrouve ainsi la pièce touchée à partir de la couleur du pixel.

Le robot, la base et le trajet ne sont pas dessinés dans l'image : ils sont
renvoyés en coordonnées image et dessinés en SVG par la page, plus net sur mobile.
"""

from __future__ import annotations

import colorsys
import io
import logging
from dataclasses import dataclass, field
from typing import Any

from vacuum_map_parser_base.config.color import ColorsPalette, SupportedColor
from vacuum_map_parser_base.config.image_config import ImageConfig
from vacuum_map_parser_base.config.size import Size, Sizes
from vacuum_map_parser_base.map_data import MapData, Point
from vacuum_map_parser_roborock.map_data_parser import RoborockMapDataParser

from .zones import Frame

_LOGGER = logging.getLogger(__name__)

MAP_SCALE = 4
MAX_PATH_POINTS = 2500

TRANSPARENT = (0, 0, 0, 0)
WALL = (74, 78, 92, 255)
FLOOR = (226, 228, 233, 255)  # sol connu mais pas rattaché à une pièce
CARPET = (205, 208, 216, 255)


def _room_colors() -> dict[str, tuple[int, int, int, int]]:
    """Une couleur pastel par numéro de pièce possible (0 à 32), toutes différentes (vérifié par les tests)."""
    colors: dict[str, tuple[int, int, int, int]] = {}
    for room_id in range(0, 33):
        hue = (room_id * 0.618033988749895 + 0.08) % 1.0  # nombre d'or : teintes bien réparties
        light = 0.80 if room_id % 2 else 0.76
        r, g, b = (round(c * 255) for c in colorsys.hls_to_rgb(hue, light, 0.55))
        colors[str(room_id)] = (r, g, b, 255)
    return colors


ROOM_COLORS = _room_colors()


def _make_parser() -> RoborockMapDataParser:
    palette = ColorsPalette(
        {
            SupportedColor.MAP_OUTSIDE: TRANSPARENT,
            SupportedColor.MAP_INSIDE: FLOOR,
            SupportedColor.SCAN: FLOOR,
            SupportedColor.MAP_WALL: WALL,
            SupportedColor.MAP_WALL_V2: WALL,
            SupportedColor.GREY_WALL: WALL,
            SupportedColor.CARPETS: CARPET,
            SupportedColor.UNKNOWN: FLOOR,
        },
        dict(ROOM_COLORS),
    )
    sizes = Sizes({k: v * MAP_SCALE for k, v in Sizes.SIZES.items() if k != Size.MOP_PATH_WIDTH})
    # Aucun élément dessiné par le décodeur : tout est superposé en SVG côté page.
    return RoborockMapDataParser(palette, sizes, [], ImageConfig(scale=MAP_SCALE), [])


@dataclass
class RenderedMap:
    png: bytes
    width: int
    height: int
    frame: Frame  # pour passer du plan aux millimètres du robot
    rooms: list[dict[str, Any]] = field(default_factory=list)
    robot: dict[str, float] | None = None
    charger: dict[str, float] | None = None
    path: list[list[float]] = field(default_factory=list)
    current_room: int | None = None
    robot_mm: tuple[float, float] | None = None

    def meta(self) -> dict[str, Any]:
        return {
            "width": self.width,
            "height": self.height,
            "px_per_m": self.frame.px_per_m,
            "rooms": self.rooms,
            "robot": self.robot,
            "charger": self.charger,
            "path": self.path,
            "current_room": self.current_room,
        }


class MapRenderer:
    def __init__(self) -> None:
        self._parser = _make_parser()

    def render(self, raw: bytes, room_names: dict[int, str] | None = None) -> RenderedMap:
        """Décode la carte brute du robot et prépare image + métadonnées."""
        room_names = room_names or {}
        map_data: MapData = self._parser.parse(raw)
        if map_data.image is None or map_data.image.is_empty:
            raise ValueError("Carte vide")
        image = map_data.image.data
        dims = map_data.image.dimensions

        def to_img(p: Point | None) -> dict[str, float] | None:
            if p is None:
                return None
            q = p.to_img(dims)
            return {"x": round(q.x, 1), "y": round(q.y, 1)}

        robot = to_img(map_data.vacuum_position)
        if robot is not None:
            robot["a"] = float(map_data.vacuum_position.a or 0)  # cap, toujours fourni à la page

        rooms: list[dict[str, Any]] = []
        for number, room in sorted((map_data.rooms or {}).items()):
            p0 = Point(room.x0, room.y0).to_img(dims)
            p1 = Point(room.x1, room.y1).to_img(dims)
            color = ROOM_COLORS.get(str(number), (0, 0, 0, 255))
            rooms.append(
                {
                    "id": int(number),
                    "name": room_names.get(int(number)) or f"Pièce {number}",
                    "color": list(color[:3]),
                    "box": [
                        round(min(p0.x, p1.x)),
                        round(min(p0.y, p1.y)),
                        round(max(p0.x, p1.x)),
                        round(max(p0.y, p1.y)),
                    ],
                }
            )

        path: list[list[float]] = []
        if map_data.path is not None:
            points = [pt for segment in map_data.path.path for pt in segment]
            step = max(1, len(points) // MAX_PATH_POINTS)
            for pt in points[::step]:
                q = pt.to_img(dims)
                path.append([round(q.x, 1), round(q.y, 1)])

        buf = io.BytesIO()
        image.save(buf, format="PNG")
        return RenderedMap(
            png=buf.getvalue(),
            width=image.width,
            height=image.height,
            frame=Frame(left=dims.left, top=dims.top, width=dims.width, height=dims.height, scale=dims.scale),
            rooms=rooms,
            robot=robot,
            charger=to_img(map_data.charger),
            path=path,
            current_room=map_data.vacuum_room,
            robot_mm=(map_data.vacuum_position.x, map_data.vacuum_position.y) if robot else None,
        )
