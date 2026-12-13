"""Manette branchée sur le Pi (USB ou Bluetooth) : télécommande du robot.

Commandes (noms par position, valables pour Xbox, PlayStation, 8BitDo…) :

  joystick gauche ou croix   avancer, reculer, tourner
  joystick droit             tourner
  bouton du bas  (A / ✕)     commencer ou arrêter le pilotage
  bouton de droite (B / ○)   arrêter le pilotage
  bouton du haut (Y / △)     retour à la base
  bouton de gauche (X / □)   faire sonner le robot
  gâchette haute (RB / R1)   maintenue : plus vite
  Start / Options            pendant le pilotage : aspirer ici (nettoyage localisé) ;
                             sinon lancer, mettre en pause ou reprendre le nettoyage

Sécurité : chaque mouvement envoyé dure au plus MOVE_MS et n'est répété que tant
que le joystick est poussé. Joystick relâché, manette débranchée ou Pi planté :
le robot s'arrête de lui-même.
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import time
from typing import Any

from .robot import STOP_TIMEOUT_S, RobotError, RobotService, with_timeout

_LOGGER = logging.getLogger(__name__)

try:  # evdev n'existe que sous Linux
    import evdev
except ImportError:  # pragma: no cover - dépend de la plateforme (Mac, Windows)
    evdev = None

TICK_S = 0.2  # cadence d'envoi des mouvements
MOVE_MS = 600  # durée de chaque mouvement (le robot s'arrête après)
STOP_MS = 100
MAX_SPEED = 0.29  # m/s, limite du robot
NORMAL_FACTOR = 0.55  # vitesse sans la gâchette
TURN_NORMAL = 1.6  # rad/s (environ 90°/s)
TURN_FAST = 2.8
DEADZONE = 0.18
RESCAN_S = 3
MAX_FAILURES = 5
CALL_TIMEOUT_S = 2

# Codes evdev (linux/input-event-codes.h), ici pour que le module reste importable sans evdev
EV_KEY, EV_ABS = 0x01, 0x03
ABS_X, ABS_Y, ABS_RX, ABS_HAT0X, ABS_HAT0Y = 0x00, 0x01, 0x03, 0x10, 0x11
BTN_SOUTH, BTN_EAST, BTN_NORTH, BTN_WEST = 0x130, 0x131, 0x133, 0x134
BTN_TL, BTN_TR, BTN_TL2, BTN_TR2 = 0x136, 0x137, 0x138, 0x139
BTN_START = 0x13B
BTN_DPAD_UP, BTN_DPAD_DOWN, BTN_DPAD_LEFT, BTN_DPAD_RIGHT = 0x220, 0x221, 0x222, 0x223

BUTTON_ACTIONS = {
    BTN_SOUTH: "toggle",
    BTN_EAST: "exit",
    BTN_NORTH: "home",
    BTN_WEST: "locate",
    BTN_START: "clean",
}
BOOST_BUTTONS = {BTN_TR, BTN_TR2, BTN_TL, BTN_TL2}
DPAD_BUTTONS = {BTN_DPAD_UP: (0, -1), BTN_DPAD_DOWN: (0, 1), BTN_DPAD_LEFT: (-1, 0), BTN_DPAD_RIGHT: (1, 0)}


def _curve(v: float) -> float:
    """Réponse progressive : plus de précision à faible vitesse."""
    return 0.4 * v + 0.6 * v**3


def invert_turn_setting() -> bool:
    return os.environ.get("ROBOROCK_PAD_INVERT_TURN", "") in ("1", "true", "oui")


def to_motion(forward: float, turn: float, fast: bool, invert_turn: bool = False) -> tuple[float, float]:
    """Entrées normalisées (-1..1) -> (vitesse m/s, rotation rad/s). Sert à la manette et au téléphone."""
    forward = max(-1.0, min(1.0, forward))
    turn = max(-1.0, min(1.0, turn))
    velocity = MAX_SPEED * (1.0 if fast else NORMAL_FACTOR) * _curve(forward)
    # Vers la droite = sens horaire = rotation négative.
    omega = -(TURN_FAST if fast else TURN_NORMAL) * _curve(turn)
    if invert_turn:
        omega = -omega
    if abs(velocity) < 0.005:
        velocity = 0.0
    if abs(omega) < 0.02:
        omega = 0.0
    return velocity, omega


class GamepadController:
    def __init__(self, service: RobotService, invert_turn: bool = False, wanted_name: str = "") -> None:
        self.service = service
        self.invert_turn = invert_turn
        self.wanted_name = wanted_name.lower()
        self.name: str | None = None
        self._absinfo: dict[int, Any] = {}
        self._axes: dict[int, float] = {}
        self._dpad: dict[int, tuple[int, int]] = {}
        self._boost: set[int] = set()
        self._moving = False
        self._failures = 0
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._tasks: list[asyncio.Task] = []
        self._stopping = False

    @property
    def available(self) -> bool:
        return evdev is not None

    def snapshot(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "connected": self.name is not None,
            "name": self.name,
            "driving": self.service.rc_active,
        }

    # ---------------------------------------------------------------- cycle
    async def start(self, reader: bool = True) -> None:
        if reader and not self.available:
            _LOGGER.info("Module evdev absent : manette désactivée")
            return
        if reader:
            self._tasks.append(asyncio.create_task(self._reader()))
        self._tasks.append(asyncio.create_task(self._driver()))
        self._tasks.append(asyncio.create_task(self._buttons()))

    async def stop(self) -> None:
        self._stopping = True  # pour la file des boutons, voir _buttons
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.wait(self._tasks, timeout=STOP_TIMEOUT_S)
        if self.service.rc_active:
            try:
                await self.service.rc_end()
            except RobotError:
                pass

    # ------------------------------------------------------------- lecture
    def _find_device(self):
        for path in evdev.list_devices():
            try:
                dev = evdev.InputDevice(path)
            except OSError:
                continue
            caps = dev.capabilities(absinfo=False)
            keys = set(caps.get(EV_KEY, []))
            axes = set(caps.get(EV_ABS, []))
            is_pad = BTN_SOUTH in keys and (ABS_X in axes or ABS_HAT0X in axes or BTN_DPAD_UP in keys)
            if is_pad and (not self.wanted_name or self.wanted_name in dev.name.lower()):
                return dev
            dev.close()
        return None

    async def _reader(self) -> None:
        announced = False
        while True:
            try:
                dev = self._find_device()
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("Recherche de manette impossible : %s", err)
                dev = None
            if dev is None:
                if not announced:
                    _LOGGER.info("Aucune manette pour l'instant, recherche toutes les %s s", RESCAN_S)
                    announced = True
                await asyncio.sleep(RESCAN_S)
                continue
            announced = False
            self.attach(dev.name, dict(dev.capabilities(absinfo=True).get(EV_ABS, [])))
            try:
                async for event in dev.async_read_loop():
                    self.handle_event(event.type, event.code, event.value)
            except OSError:
                pass
            finally:
                try:
                    dev.close()
                except OSError:  # déjà débranchée
                    pass
                self.detach()

    def attach(self, name: str, absinfo: dict[int, Any]) -> None:
        self.name = name
        self._absinfo = absinfo
        self._reset_inputs()
        _LOGGER.info("Manette connectée : %s", name)

    def detach(self) -> None:
        if self.name:
            _LOGGER.info("Manette déconnectée : %s", self.name)
        self.name = None
        self._reset_inputs()
        self._queue.put_nowait("disconnect")

    def _reset_inputs(self) -> None:
        self._axes.clear()
        self._dpad.clear()
        self._boost.clear()

    # ---------------------------------------------------------- évènements
    def _normalize(self, code: int, value: int) -> float:
        if code in (ABS_HAT0X, ABS_HAT0Y):
            return float(max(-1, min(1, value)))
        info = self._absinfo.get(code)
        if info is None or info.max == info.min:
            return 0.0
        center = (info.max + info.min) / 2
        half = (info.max - info.min) / 2
        v = max(-1.0, min(1.0, (value - center) / half))
        if abs(v) < DEADZONE:
            return 0.0
        return math.copysign((abs(v) - DEADZONE) / (1 - DEADZONE), v)

    def handle_event(self, etype: int, code: int, value: int) -> None:
        if etype == EV_ABS and code in (ABS_X, ABS_Y, ABS_RX, ABS_HAT0X, ABS_HAT0Y):
            self._axes[code] = self._normalize(code, value)
        elif etype == EV_KEY:
            if value == 2:  # répétition automatique
                return
            pressed = value == 1
            if code in BOOST_BUTTONS:
                if pressed:
                    self._boost.add(code)
                else:
                    self._boost.discard(code)
            elif code in DPAD_BUTTONS:
                if pressed:
                    self._dpad[code] = DPAD_BUTTONS[code]
                else:
                    self._dpad.pop(code, None)
            elif pressed and code in BUTTON_ACTIONS:
                self._queue.put_nowait(BUTTON_ACTIONS[code])

    def motion(self) -> tuple[float, float]:
        """(vitesse m/s, rotation rad/s) voulues à cet instant."""
        dx = sum(d[0] for d in self._dpad.values())
        dy = sum(d[1] for d in self._dpad.values())
        forward_inputs = [-self._axes.get(ABS_Y, 0.0), -self._axes.get(ABS_HAT0Y, 0.0), float(-dy)]
        turn_inputs = [
            self._axes.get(ABS_X, 0.0),
            self._axes.get(ABS_RX, 0.0),
            self._axes.get(ABS_HAT0X, 0.0),
            float(dx),
        ]
        return to_motion(max(forward_inputs, key=abs), max(turn_inputs, key=abs), bool(self._boost), self.invert_turn)

    # ------------------------------------------------------------- envoi
    async def _call(self, coro) -> bool:
        try:
            await with_timeout(coro, CALL_TIMEOUT_S)
            self._failures = 0
            return True
        except (RobotError, TimeoutError) as err:
            self._failures += 1
            _LOGGER.info("Commande manette refusée : %s", err)
            if self._failures >= MAX_FAILURES and self.service.rc_active:
                _LOGGER.warning("Trop d'échecs : sortie du mode télécommande")
                try:  # rc_end coupe rc_active d'abord, puis prévient le robot s'il répond encore
                    await with_timeout(self.service.rc_end(), CALL_TIMEOUT_S)
                except (RobotError, TimeoutError):
                    pass
            return False

    async def _driver(self) -> None:
        # Pas besoin du drapeau d'arrêt ici : chaque mouvement passe par with_timeout,
        # qui isole l'appel à la bibliothèque dans sa propre tâche.
        while True:
            started = time.monotonic()
            if self.service.rc_active:
                velocity, omega = self.motion()
                if velocity or omega:
                    self._moving = True
                    await self._call(self.service.rc_move(velocity, omega, MOVE_MS))
                elif self._moving:
                    self._moving = False
                    await self._call(self.service.rc_move(0.0, 0.0, STOP_MS))  # arrêt net
            else:
                self._moving = False
            await asyncio.sleep(max(0.02, TICK_S - (time.monotonic() - started)))

    async def _buttons(self) -> None:
        handlers = {
            "toggle": self._toggle,
            "exit": self._exit,
            "disconnect": self._exit,
            "home": lambda: self.service.action("home"),
            "locate": lambda: self.service.action("locate"),
            "clean": self._clean,
        }
        # Un bouton appelle la bibliothèque directement : elle peut avaler l'annulation
        # (voir RobotService.stop), d'où le drapeau.
        while not self._stopping:
            action = await self._queue.get()
            try:
                await handlers[action]()
            except RobotError as err:
                _LOGGER.info("Bouton « %s » sans effet : %s", action, err)

    async def _toggle(self) -> None:
        if self.service.rc_active:
            await self.service.rc_end()
        else:
            await self.service.rc_start()

    async def _exit(self) -> None:
        if self.service.rc_active:
            await self.service.rc_end()

    async def _clean(self) -> None:
        if self.service.rc_active:  # en télécommande le robot n'aspire pas : « Aspirer ici »
            await self.service.action("clean_here")
        elif self.service.family() == "cleaning":
            await self.service.action("pause")
        else:
            await self.service.action("start")


def create(service: RobotService) -> GamepadController:
    return GamepadController(
        service,
        invert_turn=invert_turn_setting(),
        wanted_name=os.environ.get("ROBOROCK_PAD_NAME", ""),
    )
