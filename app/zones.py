"""Zones de nettoyage : passage du plan affiché par la page au repère du robot.

Le robot compte en millimètres, avec y vers le haut. L'image du plan compte en
pixels, avec y vers le bas : une cellule de 5 cm fait MAP_SCALE pixels.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

CELL_MM = 50  # une cellule du plan Roborock = 5 cm
MIN_SIDE_M = 0.5  # en dessous, le robot ne ferait qu'un aller-retour
MAX_SIDE_M = 10.0


class ZoneError(ValueError):
    """Zone impossible : message à afficher tel quel."""


@dataclass(frozen=True)
class Frame:
    """Repère de l'image du plan (valeurs fournies par le décodeur de carte)."""

    left: int  # décalage de l'image, en cellules
    top: int
    width: int  # taille de l'image, en cellules
    height: int
    scale: float  # pixels par cellule

    @property
    def px_per_m(self) -> float:
        return 1000 / CELL_MM * self.scale

    def to_mm(self, x: float, y: float) -> tuple[int, int]:
        """Pixel de l'image -> millimètres robot (inverse de ImageDimensions.to_img)."""
        return (
            round((x / self.scale + self.left) * CELL_MM),
            round((self.height - 1 - y / self.scale + self.top) * CELL_MM),
        )


def square_around(x_mm: float, y_mm: float, side_m: float) -> list[int]:
    """Carré de `side_m` mètres de côté centré sur un point du robot : [x0, y0, x1, y1] en mm."""
    half = side_m * 500
    return [round(x_mm - half), round(y_mm - half), round(x_mm + half), round(y_mm + half)]


def zone_from_image(frame: Frame, rect: object) -> list[int]:
    """Rectangle tracé sur le plan (pixels image) -> zone robot [x0, y0, x1, y1] en mm."""
    if not isinstance(rect, list | tuple) or len(rect) != 4:
        raise ZoneError("Zone invalide.")
    try:
        x0, y0, x1, y1 = (float(v) for v in rect)
    except (TypeError, ValueError) as err:
        raise ZoneError("Zone invalide.") from err
    if not all(math.isfinite(v) for v in (x0, y0, x1, y1)):
        raise ZoneError("Zone invalide.")
    w, h = frame.width * frame.scale, frame.height * frame.scale
    x0, x1 = sorted((min(max(x0, 0), w), min(max(x1, 0), w)))
    y0, y1 = sorted((min(max(y0, 0), h), min(max(y1, 0), h)))
    side_x, side_y = (x1 - x0) / frame.px_per_m, (y1 - y0) / frame.px_per_m
    if min(side_x, side_y) < MIN_SIDE_M:
        raise ZoneError("Zone trop petite : tracez au moins 50 cm de côté.")
    if max(side_x, side_y) > MAX_SIDE_M:
        raise ZoneError("Zone trop grande : 10 m de côté au plus.")
    ax, ay = frame.to_mm(x0, y1)  # coin bas-gauche à l'écran = plus petit y robot
    bx, by = frame.to_mm(x1, y0)
    return [ax, ay, bx, by]
