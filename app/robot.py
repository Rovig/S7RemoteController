"""Connexion au robot et état partagé entre tous les navigateurs.

Un seul objet RobotService interroge le robot à intervalles réguliers. Les pages
web (Romain, son épouse, plusieurs onglets…) lisent toutes le même état mis en
cache : le robot et le cloud Roborock ne sont donc pas sollicités davantage
quand plusieurs personnes ont la page ouverte.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from roborock.devices.device import RoborockDevice
from roborock.devices.device_manager import DeviceManager, UserParams, create_device_manager
from roborock.roborock_typing import RoborockCommand

from . import labels
from .maprender import MapRenderer, RenderedMap

_LOGGER = logging.getLogger(__name__)

STATUS_ACTIVE_S = 3
STATUS_IDLE_S = 10
MAP_ACTIVE_S = 6
MAP_IDLE_S = 300
MAP_REMOTE_S = 4
RC_SYNC_GRACE_S = 8
RC_IDLE_EXIT_S = 120  # sortie automatique du mode télécommande sans mouvement
SLOW_REFRESH_S = 1800  # pièces et consommables


class RobotError(Exception):
    """Erreur à afficher telle quelle à l'utilisateur."""


def _enum_name(value: Any) -> str | None:
    if value is None:
        return None
    return getattr(value, "name", str(value))


class RobotService:
    def __init__(
        self,
        user_params: UserParams,
        cache: Any = None,
        robot_name: str | None = None,
        demo: bool = False,
    ) -> None:
        self._user_params = user_params
        self._cache = cache
        self._robot_name = robot_name
        self.demo = demo
        self._manager: DeviceManager | None = None
        self._device: RoborockDevice | None = None
        self._renderer = MapRenderer()
        self._map: RenderedMap | None = None
        self._map_raw: bytes | None = None
        self._map_version = 0
        self._boot = int(time.time())  # évite qu'un navigateur réutilise une ancienne carte après redémarrage
        self._room_names: dict[int, str] = {}
        self._task: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self._next_map = 0.0
        self._next_slow = 0.0
        self.rc_active = False  # pilotage à la manette en cours
        self._rc_seq = 0
        self._rc_since = 0.0
        self._rc_activity = 0.0
        self.message = "Connexion au robot…"
        self.last_status_ok = 0.0
        self.last_error: str | None = None

    # ------------------------------------------------------------------ cycle
    async def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        if self._cache is not None and hasattr(self._cache, "flush"):
            try:
                await self._cache.flush()
            except Exception:  # noqa: BLE001
                _LOGGER.debug("Cache flush failed", exc_info=True)
        if self._manager:
            await self._manager.close()

    async def _connect(self) -> None:
        backoff = 5
        while self._manager is None:
            try:
                self.message = "Connexion au compte Roborock…"
                self._manager = await create_device_manager(self._user_params, cache=self._cache)
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("Connexion au cloud impossible : %s", err)
                self.message = f"Connexion au compte Roborock impossible ({err}). Nouvel essai dans {backoff} s."
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 300)
        devices = [d for d in await self._manager.get_devices() if d.v1_properties is not None]
        if not devices:
            self.message = "Aucun robot compatible trouvé sur ce compte Roborock."
            raise RobotError(self.message)
        if self._robot_name:
            wanted = [d for d in devices if d.name.lower() == self._robot_name.lower()]
            devices = wanted or devices
        self._device = devices[0]
        _LOGGER.info("Robot sélectionné : %s (%s)", self._device.name, self._device.product.model)
        if self._cache is not None and hasattr(self._cache, "flush"):
            await self._cache.flush()

    async def _run(self) -> None:
        try:
            await self._connect()
        except RobotError:
            return
        assert self._device is not None
        while True:
            props = self._device.v1_properties
            now = time.monotonic()
            try:
                await props.status.refresh()
                self.last_status_ok = time.time()
                self.last_error = None
                self.message = ""
                if (
                    self.rc_active
                    and self._state_name() not in labels.REMOTE_STATES
                    and time.monotonic() - self._rc_since > RC_SYNC_GRACE_S
                ):
                    _LOGGER.info("Le robot a quitté le mode télécommande")
                    self.rc_active = False
                if self.rc_active and time.monotonic() - self._rc_activity > RC_IDLE_EXIT_S:
                    _LOGGER.info("Aucun mouvement depuis %s s : sortie du mode télécommande", RC_IDLE_EXIT_S)
                    try:
                        await self.rc_end()
                    except RobotError:
                        self.rc_active = False
            except Exception as err:  # noqa: BLE001
                self.last_error = str(err) or err.__class__.__name__
                self.message = "Le robot ne répond pas pour l'instant (Wi-Fi ? éteint ?)."
                _LOGGER.info("Statut indisponible : %s", err)

            if self.last_status_ok and now >= self._next_slow:
                await self._refresh_slow(props)
                self._next_slow = now + SLOW_REFRESH_S
                if self._cache is not None and hasattr(self._cache, "flush"):
                    try:
                        await self._cache.flush()
                    except Exception:  # noqa: BLE001
                        _LOGGER.debug("Cache flush failed", exc_info=True)
            if self.last_status_ok and now >= self._next_map:
                await self._refresh_map(props)
                if self._is_remote():
                    map_delay = MAP_REMOTE_S
                elif self._is_active():
                    map_delay = MAP_ACTIVE_S
                else:
                    map_delay = MAP_IDLE_S
                self._next_map = time.monotonic() + map_delay

            delay = STATUS_ACTIVE_S if self._is_active() else STATUS_IDLE_S
            if not self.last_status_ok:
                delay = 15
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=delay)
            except TimeoutError:
                pass

    async def _refresh_slow(self, props) -> None:
        try:
            await props.consumables.refresh()
        except Exception as err:  # noqa: BLE001
            _LOGGER.info("Consommables indisponibles : %s", err)
        try:
            await props.rooms.refresh()
            names = {
                int(r.segment_id): r.raw_name
                for r in (props.rooms.rooms or [])
                if r.raw_name
            }
            if names != self._room_names:
                self._room_names = names
                self._map_raw = None  # force le re-rendu avec les bons noms
        except Exception as err:  # noqa: BLE001
            _LOGGER.info("Liste des pièces indisponible : %s", err)

    async def _refresh_map(self, props) -> None:
        try:
            await props.map_content.refresh()
        except Exception as err:  # noqa: BLE001
            _LOGGER.info("Carte indisponible : %s", err)
            return
        raw = props.map_content.raw_api_response
        if not raw or raw == self._map_raw:
            return
        try:
            rendered = await asyncio.to_thread(self._renderer.render, raw, dict(self._room_names))
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Rendu de la carte impossible : %s", err)
            return
        self._map_raw = raw
        self._map = rendered
        self._map_version += 1

    def _poke(self, map_soon: bool = True) -> None:
        if map_soon:
            self._next_map = min(self._next_map, time.monotonic() + 2)
        self._wake.set()

    # ------------------------------------------------------------------ état
    def _state_name(self) -> str | None:
        if not self._device or not self.last_status_ok:
            return None
        return _enum_name(self._device.v1_properties.status.state)

    def _is_active(self) -> bool:
        name = self._state_name()
        return bool(name) and (
            name in labels.CLEANING_STATES or name in labels.RETURNING_STATES or name in labels.REMOTE_STATES
        )

    def _is_remote(self) -> bool:
        return self.rc_active or self._state_name() in labels.REMOTE_STATES

    def family(self) -> str | None:
        """Famille d'état utilisée par l'interface : cleaning, paused, remote…"""
        if not self._device or not self.last_status_ok:
            return None
        st = self._device.v1_properties.status
        return self._family(_enum_name(st.state) or "unknown", self._error_name(st))

    @staticmethod
    def _error_name(st) -> str | None:
        error = _enum_name(st.error_code)
        return None if error in (None, "none", "unknown") else error

    def _family(self, state: str, error: str | None) -> str:
        if self.rc_active or state in labels.REMOTE_STATES:
            return "remote"
        if state in labels.CLEANING_STATES:
            return "cleaning"
        if state in labels.RETURNING_STATES:
            return "returning"
        if state in labels.DOCKED_STATES:
            return "docked"
        if state == "paused":
            return "paused"
        if state == "error" or error:
            return "error"
        return "idle"

    @property
    def map_png(self) -> bytes | None:
        return self._map.png if self._map else None

    @property
    def map_version(self) -> str:
        return f"{self._boot}-{self._map_version}"

    def snapshot(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "demo": self.demo,
            "ready": False,
            "message": self.message,
            "robot": None,
            "status": None,
            "options": None,
            "consumables": [],
            "rooms": [],
            "map": None,
        }
        if not self._device:
            return out
        out["robot"] = {"name": self._device.name, "model": self._device.product.model}
        if not self.last_status_ok:
            return out
        props = self._device.v1_properties
        st = props.status
        state = _enum_name(st.state) or "unknown"
        error = self._error_name(st)
        family = self._family(state, error)
        charging = False
        try:
            charging = bool(st.is_battery_charging)
        except Exception:  # noqa: BLE001
            charging = state == "charging"

        out["ready"] = True
        out["status"] = {
            "state": state,
            "label": "Télécommande" if family == "remote" else labels.STATES.get(state, labels.humanize(state)),
            "family": family,
            "battery": st.battery,
            "charging": charging,
            "fan": st.fan_power,
            "water": st.water_box_mode,
            "mop_route": st.mop_mode,
            "mop_attached": st.water_box_status == 1 if st.water_box_status is not None else None,
            "error": error,
            "error_label": labels.ERRORS.get(error, labels.humanize(error)) if error else None,
            "clean_minutes": round((st.clean_time or 0) / 60),
            "clean_area": round(st.square_meter_clean_area or 0, 1),
            "clean_percent": st.clean_percent,
            "in_cleaning": _enum_name(st.in_cleaning),
            "remote": self.rc_active,
            "updated": self.last_status_ok,
        }
        out["options"] = {
            "fan": self._options(st, "fan_speed_options", labels.FAN),
            "water": self._options(st, "water_mode_options", labels.WATER),
            "mop_route": self._options(st, "mop_route_options", labels.MOP_ROUTE),
        }
        out["consumables"] = self._consumables(props.consumables)
        if self._map:
            out["map"] = {"version": self.map_version, **self._map.meta()}
            out["rooms"] = [{"id": r["id"], "name": r["name"]} for r in self._map.rooms]
        else:
            out["rooms"] = [
                {"id": int(r.segment_id), "name": r.raw_name or f"Pièce {r.segment_id}"}
                for r in (props.rooms.rooms or [])
            ]
        return out

    @staticmethod
    def _options(st, attr: str, names: dict[str, str]) -> list[dict[str, Any]]:
        try:
            options = getattr(st, attr) or []
        except Exception:  # noqa: BLE001
            return []
        result, seen = [], set()
        for opt in options:
            value = getattr(opt, "value", None)
            code = getattr(opt, "code", None)
            if code is None or value in labels.HIDDEN_OPTIONS or code in seen:
                continue
            seen.add(code)
            result.append({"code": code, "label": names.get(value, labels.humanize(value))})
        return result

    @staticmethod
    def _consumables(cons) -> list[dict[str, Any]]:
        from roborock.data.v1 import v1_containers as c

        items = [
            ("main_brush", cons.main_brush_time_left, c.MAIN_BRUSH_REPLACE_TIME),
            ("side_brush", cons.side_brush_time_left, c.SIDE_BRUSH_REPLACE_TIME),
            ("filter", cons.filter_time_left, c.FILTER_REPLACE_TIME),
            ("sensor", cons.sensor_time_left, c.SENSOR_DIRTY_REPLACE_TIME),
        ]
        out = []
        for key, left, total in items:
            if left is None:
                continue
            left = max(0, left)
            out.append(
                {
                    "key": key,
                    "label": labels.CONSUMABLES[key],
                    "percent": round(100 * left / total),
                    "hours_left": round(left / 3600),
                }
            )
        return out

    # ------------------------------------------------------------- commandes
    def _props(self):
        if not self._device or not self.last_status_ok:
            raise RobotError("Le robot n'est pas joignable pour l'instant.")
        return self._device.v1_properties

    async def _send(self, command: RoborockCommand, params: Any = None) -> None:
        props = self._props()
        try:
            await props.command.send(command, params)
        except Exception as err:  # noqa: BLE001
            raise RobotError(f"Le robot a refusé la commande ({err}).") from err

    async def action(self, action: str, rooms: list[int] | None = None, repeat: int = 1) -> None:
        props = self._props()
        st = props.status
        if action == "rc_end":
            await self.rc_end()
            return
        if action == "rc_start":
            if not self.rc_active:
                await self.rc_start()
            return
        if self.rc_active and action in ("start", "clean_rooms", "home", "stop"):
            try:
                await self.rc_end()
            except RobotError:
                pass
            await asyncio.sleep(0.5)
        if action == "start":
            in_cleaning = _enum_name(st.in_cleaning)
            if _enum_name(st.state) == "paused" and in_cleaning == "segment_clean_not_complete":
                await self._send(RoborockCommand.RESUME_SEGMENT_CLEAN)
            elif _enum_name(st.state) == "paused" and in_cleaning == "zone_clean_not_complete":
                await self._send(RoborockCommand.RESUME_ZONED_CLEAN)
            else:
                await self._send(RoborockCommand.APP_START)
        elif action == "pause":
            await self._send(RoborockCommand.APP_PAUSE)
        elif action == "stop":
            await self._send(RoborockCommand.APP_STOP)
        elif action == "home":
            await self._send(RoborockCommand.APP_CHARGE)
        elif action == "locate":
            await self._send(RoborockCommand.FIND_ME)
        elif action == "clean_rooms":
            segments = [int(r) for r in rooms or []]
            if not segments:
                raise RobotError("Choisis au moins une pièce.")
            repeat = max(1, min(3, int(repeat or 1)))
            if repeat == 1:
                try:
                    await props.rooms.clean_segments(segments)
                except Exception as err:  # noqa: BLE001
                    raise RobotError(f"Le robot a refusé la commande ({err}).") from err
            else:
                await self._send(RoborockCommand.APP_SEGMENT_CLEAN, [{"segments": segments, "repeat": repeat}])
        else:
            raise RobotError(f"Action inconnue : {action}")
        self._poke()
        asyncio.get_running_loop().call_later(1.5, self._poke)

    async def set_option(self, kind: str, code: int) -> None:
        commands = {
            "fan": RoborockCommand.SET_CUSTOM_MODE,
            "water": RoborockCommand.SET_WATER_BOX_CUSTOM_MODE,
            "mop_route": RoborockCommand.SET_MOP_MODE,
        }
        if kind not in commands:
            raise RobotError(f"Réglage inconnu : {kind}")
        await self._send(commands[kind], [int(code)])
        try:
            await self._props().status.refresh()
        except Exception:  # noqa: BLE001
            pass
        self._poke(map_soon=False)

    # ------------------------------------------------------- télécommande
    async def rc_start(self) -> None:
        """Passe le robot en mode télécommande (il quitte la base si besoin)."""
        self._props()
        if self.family() == "cleaning":
            await self._send(RoborockCommand.APP_PAUSE)
            await asyncio.sleep(1)
        await self._send(RoborockCommand.APP_RC_START)
        self.rc_active = True
        self._rc_seq = 0
        self._rc_since = self._rc_activity = time.monotonic()
        _LOGGER.info("Mode télécommande activé")
        self._poke()

    async def rc_move(self, velocity: float, omega: float, duration_ms: int, strict: bool = False) -> None:
        """Un mouvement court : vitesse en m/s (±0,29), rotation en rad/s, durée en ms.

        Le robot s'arrête de lui-même à la fin de la durée : si plus rien n'arrive
        (manette débranchée, Pi planté), il ne part pas tout droit.
        """
        if not self.rc_active:
            if strict:
                raise RobotError("Le robot n'est plus en mode télécommande.")
            return
        if velocity or omega:
            self._rc_activity = time.monotonic()
        self._rc_seq += 1
        params = {
            "omega": round(float(omega), 2),
            "velocity": round(max(-0.29, min(0.29, float(velocity))), 3),
            "duration": int(duration_ms),
            "seqnum": self._rc_seq,
        }
        await self._send(RoborockCommand.APP_RC_MOVE, [params])

    async def rc_end(self) -> None:
        was_active = self.rc_active
        self.rc_active = False
        try:
            await self._send(RoborockCommand.APP_RC_END)
        finally:
            if was_active:
                _LOGGER.info("Mode télécommande désactivé")
            self._poke()
