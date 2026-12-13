"""Mode démo : un faux S7 dans un faux appartement.

Sert à essayer l'interface sans compte Roborock. On s'appuie sur le simulateur
fourni par python-roborock (roborock.testing) : le serveur web passe donc par
exactement le même code qu'avec le vrai robot.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import math
import struct
from collections.abc import Iterator
from dataclasses import replace
from unittest.mock import patch

from roborock.data import HomeData, HomeDataRoom
from roborock.data.v1 import RoborockStateCode
from roborock.data.v1.v1_code_mappings import RoborockErrorCode, RoborockInCleaning
from roborock.testing.cloud import DEFAULT_USER_DATA
from roborock.testing.v1_simulator import DEFAULT_STATUS, V1VacuumSimulator

CELL_MM = 50
LEFT = 400  # décalage de l'image en cellules (comme sur un vrai robot)
TOP = 400
# L'appartement fait 204 × 164 cellules (5 cm), entouré d'une bande « dehors »
# (transparente sur le plan), comme sur la carte d'un vrai robot.
M = 6
APT_W, APT_H = 204, 164
W, H = APT_W + 2 * M, APT_H + 2 * M

ROOMS = {
    16: "Salon",
    17: "Cuisine",
    18: "Chambre parentale",
    19: "Chambre des enfants",
    20: "Entrée",
    21: "Salle de bain",
    22: "WC",
}


def _shift(rect: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = rect
    return x0 + M, y0 + M, x1 + M, y1 + M


# Rectangles (x0, y0, x1, y1) en cellules dans l'appartement, repère écran (y vers le bas).
_ROOM_RECTS = {
    room: [_shift(r) for r in rects]
    for room, rects in {
        16: [(2, 2, 117, 82), (2, 82, 42, 107)],
        17: [(117, 2, 202, 52)],
        20: [(117, 52, 202, 82), (42, 82, 202, 107)],
        18: [(2, 107, 82, 162)],
        19: [(82, 107, 147, 162)],
        21: [(147, 107, 202, 162)],
        22: [(187, 53, 202, 71)],  # petite pièce : sert aussi à tester les noms trop longs
    }.items()
}
_WALLS = [
    _shift(r)
    for r in [
        (0, 0, APT_W, 2),
        (0, APT_H - 2, APT_W, APT_H),
        (0, 0, 2, APT_H),
        (APT_W - 2, 0, APT_W, APT_H),  # extérieur
        (116, 2, 118, 82),  # salon | cuisine/entrée
        (118, 51, 202, 53),  # cuisine | entrée
        (2, 106, 202, 108),  # couloir | chambres
        (81, 108, 83, 162),  # chambre | chambre
        (146, 108, 148, 162),  # chambre enfants | sdb
        (2, 81, 42, 83),  # bas du salon
        (41, 83, 43, 106),
        (185, 53, 187, 73),  # wc | entrée
        (185, 71, 202, 73),
    ]
]
_DOORS = [  # ouvertures (rectangle, pièce qui remplit l'ouverture)
    (_shift(r), room)
    for r, room in [
        ((116, 60, 118, 78), 20),
        ((150, 51, 168, 53), 17),
        ((20, 106, 36, 108), 18),
        ((100, 106, 116, 108), 19),
        ((160, 106, 176, 108), 21),
        ((41, 86, 43, 102), 20),
        ((185, 58, 187, 66), 22),
    ]
]
CHARGER = (60 + M, 4 + M)  # contre le mur du haut du salon
STEP_S = 1.0  # une étape de simulation par seconde


def _grid() -> list[bytearray]:
    grid = [bytearray(W) for _ in range(H)]
    for room, rects in _ROOM_RECTS.items():
        value = (room << 3) | 7
        for x0, y0, x1, y1 in rects:
            for y in range(y0, y1):
                grid[y][x0:x1] = bytes([value]) * (x1 - x0)
    for x0, y0, x1, y1 in _WALLS:
        for y in range(y0, y1):
            grid[y][x0:x1] = b"\x01" * (x1 - x0)
    for (x0, y0, x1, y1), room in _DOORS:
        value = (room << 3) | 7
        for y in range(y0, y1):
            grid[y][x0:x1] = bytes([value]) * (x1 - x0)
    return grid


GRID = _grid()


def cell_to_mm(x: float, y: float) -> tuple[int, int]:
    """Cellule écran -> coordonnées robot en millimètres (repère y vers le haut)."""
    return int((LEFT + x) * CELL_MM), int((TOP + (H - 1 - y)) * CELL_MM)


def _block(block_type: int, payload: bytes, extra_header: bytes = b"") -> bytes:
    return struct.pack("<HHI", block_type, 8 + len(extra_header), len(payload)) + extra_header + payload


def build_map(robot: tuple[float, float, int], path: list[tuple[float, float]]) -> bytes:
    raw_rows = b"".join(bytes(GRID[H - 1 - r]) for r in range(H))
    image = _block(2, raw_rows, struct.pack("<Iiiii", 0, TOP, LEFT, H, W))
    charger = _block(1, struct.pack("<ii", *cell_to_mm(*CHARGER)))
    rx, ry = cell_to_mm(robot[0], robot[1])
    pose = _block(8, struct.pack("<iii", rx, ry, robot[2]))
    points = b"".join(struct.pack("<HH", *cell_to_mm(x, y)) for x, y in path)
    path_block = _block(3, points, struct.pack("<III", len(path), 4, 0))
    body = image + charger + path_block + pose
    digest_header = struct.pack("<HHI", 1024, 8, 20)
    header = struct.pack("<2sHIHHII", b"rr", 20, len(body) + len(digest_header) + 20, 1, 0, 0, 0)
    data = header + body + digest_header
    return data + hashlib.sha1(data, usedforsecurity=False).digest()


def _route(rooms: list[int]) -> list[tuple[float, float]]:
    """Trajet en zigzag qui couvre les pièces demandées (assez grossier, c'est une démo)."""
    return _zigzag([rect for room in rooms for rect in _ROOM_RECTS.get(room, [])])


SPOT_HALF = 15  # nettoyage localisé : un carré d'environ 1,5 m de côté autour du robot


def _zigzag(rects: list[tuple[float, float, float, float]]) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for x0, y0, x1, y1 in rects:
        y = y0 + 4
        left_to_right = True
        while y < y1 - 3:
            xs = (x0 + 4, x1 - 4) if left_to_right else (x1 - 4, x0 + 4)
            steps = max(2, int(abs(xs[1] - xs[0]) // 3))
            for i in range(steps + 1):
                pts.append((xs[0] + (xs[1] - xs[0]) * i / steps, y))
            y += 6
            left_to_right = not left_to_right
    return pts


class _DemoSimulator(V1VacuumSimulator):
    """Le simulateur de base dit toujours « nettoyage terminé » : on corrige pour la démo."""

    mode = "global"

    @property
    def in_cleaning(self) -> RoborockInCleaning:
        state = self.status.state
        if state in (RoborockStateCode.cleaning, RoborockStateCode.segment_cleaning, RoborockStateCode.paused):
            if self.mode == "segment":
                return RoborockInCleaning.segment_clean_not_complete
            return RoborockInCleaning.global_clean_not_complete
        return RoborockInCleaning.complete


class DemoWorld:
    """Fait bouger le faux robot pendant qu'il « nettoie »."""

    def __init__(self, sim: V1VacuumSimulator) -> None:
        self.sim = sim
        self.robot = (CHARGER[0], CHARGER[1] + 5, 90)
        self.path: list[tuple[float, float]] = []
        self.route: list[tuple[float, float]] = []
        self.target_rooms: list[int] = []
        self.rc_log: list[dict] = []
        self._task: asyncio.Task | None = None
        handlers = {
            "get_map_v1": lambda params: build_map(self.robot, self.path),
            "get_room_mapping": lambda params: [[rid, str(1000 + rid), 14] for rid in ROOMS],
            "app_start": self._start_all,
            "app_segment_clean": self._start_rooms,
            "resume_segment_clean": self._resume,
            "resume_zoned_clean": self._resume,
            "app_pause": self._pause,
            "app_stop": self._stop,
            "app_charge": self._go_home,
            "find_me": lambda params: "ok",
            "app_spot": self._spot,
            "app_rc_start": self._rc_start,
            "app_rc_move": self._rc_move,
            "app_rc_stop": lambda params: "ok",
            "app_rc_end": self._rc_end,
        }
        sim.custom_handlers.update(handlers)

    # --- commandes -------------------------------------------------------
    def _begin(self, rooms: list[int], state: RoborockStateCode) -> str:
        self.target_rooms = rooms
        self.sim.mode = "segment" if state == RoborockStateCode.segment_cleaning else "global"
        return self._new_task(_route(rooms), state)

    def _new_task(self, route: list[tuple[float, float]], state: RoborockStateCode) -> str:
        """Nouvelle tâche de nettoyage : trajet neuf, compteurs remis à zéro (comme le vrai robot)."""
        self.route = route
        self.path = []
        self.sim.status.state = state
        self.sim.status.clean_time = 0
        self.sim.status.clean_area = 0
        return "ok"

    def _start_all(self, params) -> str:
        if self.sim.status.state == RoborockStateCode.paused and self.route and self.sim.mode == "global":
            self.sim.status.state = RoborockStateCode.cleaning
            return "ok"
        return self._begin(list(ROOMS), RoborockStateCode.cleaning)

    def _start_rooms(self, params) -> str:
        rooms: list[int] = []
        if isinstance(params, list) and params:
            first = params[0]
            rooms = list(first.get("segments", [])) if isinstance(first, dict) else [int(p) for p in params]
        return self._begin(rooms or list(ROOMS), RoborockStateCode.segment_cleaning)

    def _resume(self, params) -> str:
        self.sim.status.state = RoborockStateCode.segment_cleaning
        return "ok"

    def _pause(self, params) -> str:
        self.sim.status.state = RoborockStateCode.paused
        return "ok"

    def _stop(self, params) -> str:
        self.sim.status.state = RoborockStateCode.idle
        self.route = []
        return "ok"

    def _go_home(self, params) -> str:
        self.sim.status.state = RoborockStateCode.returning_home
        self.route = []
        return "ok"

    def _spot(self, params) -> str:
        x, y, _ = self.robot
        route = _zigzag([(x - SPOT_HALF, y - SPOT_HALF, x + SPOT_HALF, y + SPOT_HALF)])
        return self._new_task(route, RoborockStateCode.spot_cleaning)

    # --- télécommande -------------------------------------------------
    def _rc_start(self, params) -> str:
        self.route = []
        self.sim.status.state = RoborockStateCode.remote_control_active
        return "ok"

    def _rc_end(self, params) -> str:
        if self.sim.status.state == RoborockStateCode.remote_control_active:
            self.sim.status.state = RoborockStateCode.idle
        return "ok"

    def _rc_move(self, params) -> str:
        if self.sim.status.state != RoborockStateCode.remote_control_active:
            raise ValueError("not in remote control mode")
        move = params[0] if isinstance(params, list) and params else {}
        self.rc_log.append(move)
        dt = min(int(move.get("duration", 0)), 200) / 1000  # le prochain ordre arrive 200 ms après
        x, y, a = self.robot
        heading = math.radians(a) + float(move.get("omega", 0)) * dt
        dist = float(move.get("velocity", 0)) * dt / (CELL_MM / 1000)  # en cellules
        nx, ny = x + math.cos(heading) * dist, y - math.sin(heading) * dist
        cell = GRID[int(ny)][int(nx)] if 0 <= int(ny) < H and 0 <= int(nx) < W else 0
        if cell in (0, 1):  # mur ou extérieur : on tourne sur place
            nx, ny = x, y
        self.robot = (nx, ny, int(round(math.degrees(heading))) % 360)
        return "ok"

    # --- boucle de simulation ------------------------------------------
    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._loop())

    def stop(self) -> None:
        if self._task:
            self._task.cancel()

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(STEP_S)
            self.step()

    def step(self) -> None:
        """Une seconde de simulation."""
        st = self.sim.status
        if st.state in (
            RoborockStateCode.cleaning,
            RoborockStateCode.segment_cleaning,
            RoborockStateCode.spot_cleaning,
        ):
            self._step_cleaning(st)
        elif st.state == RoborockStateCode.returning_home:
            self._step_returning(st)
        elif st.state == RoborockStateCode.charging:
            st.battery = min(100, (st.battery or 0) + 1)

    def _step_cleaning(self, st) -> None:
        if not self.route:  # fini : retour à la base, sauf le nettoyage localisé qui s'arrête sur place
            spot = st.state == RoborockStateCode.spot_cleaning
            st.state = RoborockStateCode.idle if spot else RoborockStateCode.returning_home
            return
        for x, y in self.route[:4]:
            angle = 0 if not self.path or x >= self.path[-1][0] else 180
            self.path.append((x, y))
            self.robot = (x, y, angle)
        del self.route[:4]
        st.clean_time = (st.clean_time or 0) + 15
        st.clean_area = (st.clean_area or 0) + 180_000
        if st.clean_time % 120 == 0:
            st.battery = max(15, (st.battery or 100) - 1)

    def _step_returning(self, st) -> None:
        tx, ty = CHARGER[0], CHARGER[1] + 5
        x, y, _ = self.robot
        dist = math.hypot(tx - x, ty - y)
        if dist < 6:
            self.robot = (tx, ty, 90)
            st.state = RoborockStateCode.charging
            self.sim.mode = "global"
        else:
            self.robot = (x + (tx - x) / dist * 6, y + (ty - y) / dist * 6, 0)


class _DemoWebApi:
    """Remplace l'API web Roborock : renvoie la maison et les pièces de démo."""

    def __init__(self, home: HomeData) -> None:
        self._home = home

    async def get_home_data(self) -> HomeData:
        return self._home

    async def get_rooms(self) -> list[HomeDataRoom]:
        return list(self._home.rooms or [])

    async def get_shared_device_rooms(self, device_id: str) -> list[HomeDataRoom]:
        return []


@contextlib.contextmanager
def demo_cloud() -> Iterator[DemoWorld]:
    """Branche un faux S7 (simulateur de python-roborock) à la place du vrai cloud."""
    status = replace(
        DEFAULT_STATUS,
        state=RoborockStateCode.charging,
        battery=86,
        error_code=RoborockErrorCode.none,
        water_box_status=1,
        water_box_mode=202,
        mop_mode=300,
        fan_power=102,
    )
    sim = _DemoSimulator(duid="demo_s7", status=status)
    sim.device_info = replace(sim.device_info, name="Roborock S7 (démo)")
    sim.connect()
    world = DemoWorld(sim)
    home = HomeData(
        id=123456,
        name="Appartement démo",
        devices=[sim.device_info],
        products=[sim.product],
        received_devices=[],
        rooms=[HomeDataRoom(id=1000 + rid, name=name) for rid, name in ROOMS.items()],
    )
    with (
        patch("roborock.devices.device_manager.create_web_api_wrapper", return_value=_DemoWebApi(home)),
        patch("roborock.devices.device_manager.create_v1_channel", return_value=sim.v1_channel),
    ):
        yield world


DEMO_USER_DATA = DEFAULT_USER_DATA
