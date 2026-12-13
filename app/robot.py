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

from roborock.data.v1 import v1_containers
from roborock.devices.device import RoborockDevice
from roborock.devices.device_manager import DeviceManager, UserParams, create_device_manager
from roborock.roborock_typing import RoborockCommand

from . import labels, voice, zones
from .maprender import MapRenderer, RenderedMap
from .settings import Settings

_LOGGER = logging.getLogger(__name__)

STATUS_ACTIVE_S = 3
STATUS_IDLE_S = 10
MAP_ACTIVE_S = 6
MAP_IDLE_S = 300
MAP_REMOTE_S = 4
RC_SYNC_GRACE_S = 8
RC_IDLE_EXIT_S = 120  # sortie automatique du mode télécommande sans mouvement
SLOW_REFRESH_S = 1800  # pièces et consommables
STATUS_RETRY_S = 15  # robot injoignable : on réessaie moins souvent
CONNECT_RETRY_S = 5  # premier délai avant de retenter la connexion au cloud (doublé à chaque échec)
RC_PAUSE_WAIT_S = 1.0  # laisse le robot se mettre en pause avant la télécommande
RC_EXIT_TIMEOUT_S = 6  # le S7 met un moment à quitter la télécommande ; avant, il ignore les ordres
START_CONFIRM_S = 10  # délai pour constater qu'un nettoyage a vraiment démarré
CONFIRM_POLL_S = 0.5
VOICE_INSTALL_TIMEOUT_S = 300
MAX_REPEAT = 3
STOP_TIMEOUT_S = 5  # arrêt du service : délai maximal laissé à la boucle pour se terminer


class RobotError(Exception):
    """Erreur à afficher telle quelle à l'utilisateur."""


async def with_timeout(aw, seconds: float):
    """Attend `aw` au plus `seconds` secondes, sinon TimeoutError.

    Évite asyncio.wait_for : sous Python 3.11 (Raspberry Pi OS Bookworm), wait_for
    avale l'annulation de l'appelant si le résultat arrive au même instant.
    asyncio.wait n'annule jamais rien lui-même, donc ne peut rien avaler.
    """
    task = asyncio.ensure_future(aw)
    try:
        done, _ = await asyncio.wait({task}, timeout=seconds)
    finally:
        if not task.done():
            task.cancel()
    if not done:
        raise TimeoutError
    return task.result()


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
        settings: Settings | None = None,
        voices: Any = None,
    ) -> None:
        self._user_params = user_params
        self._cache = cache
        self._robot_name = robot_name
        self.demo = demo
        self.settings = settings or Settings()
        self._voices = voices or voice.StaticCatalog([])
        self.volume: int | None = None
        self.current_voice: int | None = None
        self.voice_install: dict[str, Any] | None = None  # installation de voix en cours ou terminée
        self._voice_deadline = 0.0
        self._manager: DeviceManager | None = None
        self._device: RoborockDevice | None = None
        self._renderer = MapRenderer()
        self._map: RenderedMap | None = None
        self._map_raw: bytes | None = None
        self._map_version = 0
        self._boot = int(time.time())  # évite qu'un navigateur réutilise une ancienne carte après redémarrage
        self._room_names: dict[int, str] = {}
        self._task: asyncio.Task | None = None
        self._stopping = False
        self._wake = asyncio.Event()
        self._next_map = 0.0
        self._next_slow = 0.0
        self.rc_active = False  # pilotage à la manette en cours
        self._rc_seq = 0
        self._rc_since = 0.0
        self._rc_activity = 0.0
        self.message = "Connexion au robot…"
        self.online = False  # le dernier relevé d'état a réussi
        self.last_status_ok = 0.0  # heure du dernier relevé réussi

    # ------------------------------------------------------------------ cycle
    async def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        # Le drapeau ne suffit pas seul (la boucle peut dormir) et l'annulation non plus :
        # python-roborock utilise asyncio.wait_for, qui sous Python 3.11 peut avaler
        # l'annulation. Les deux ensemble, avec un délai borné, garantissent l'arrêt.
        self._stopping = True
        self._wake.set()
        if self._task:
            self._task.cancel()
            await asyncio.wait({self._task}, timeout=STOP_TIMEOUT_S)
        await self._flush_cache()
        if self._manager:
            await self._manager.close()

    async def _flush_cache(self) -> None:
        """Enregistre sur disque ce que la bibliothèque a appris (évite de tout redemander au cloud)."""
        flush = getattr(self._cache, "flush", None)
        if flush is None:
            return
        try:
            await flush()
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Écriture du cache impossible", exc_info=True)

    async def _connect(self) -> None:
        backoff = CONNECT_RETRY_S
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
        await self._flush_cache()

    async def _run(self) -> None:
        try:
            await self._connect()
        except RobotError:
            return
        while True:
            await self.tick()
            if self._stopping:  # annulation peut-être avalée pendant le relevé : voir stop()
                return
            self._wake.clear()
            try:  # dort jusqu'au prochain relevé, ou moins si une commande réveille la boucle
                await with_timeout(self._wake.wait(), self._next_delay())
            except TimeoutError:
                pass

    async def tick(self) -> None:
        """Un cycle : l'état du robot, puis pièces, consommables et carte quand c'est l'heure."""
        props = self._device.v1_properties
        now = time.monotonic()
        await self._refresh_status(props)
        if not self.online:
            return
        await self._check_remote()
        await self._follow_voice_install()
        if now >= self._next_slow:
            await self._refresh_slow(props)
            await self._flush_cache()
            self._next_slow = now + SLOW_REFRESH_S
        if now >= self._next_map:
            await self._refresh_map(props)
            self._next_map = time.monotonic() + self._map_delay()

    def _next_delay(self) -> float:
        if not self.online:
            return STATUS_RETRY_S
        return STATUS_ACTIVE_S if self._is_active() else STATUS_IDLE_S

    def _map_delay(self) -> float:
        if self._is_remote():
            return MAP_REMOTE_S
        return MAP_ACTIVE_S if self._is_active() else MAP_IDLE_S

    async def _refresh_status(self, props) -> None:
        try:
            await props.status.refresh()
        except Exception as err:  # noqa: BLE001
            self.online = False
            self.message = "Le robot ne répond pas pour l'instant (Wi-Fi ? éteint ?)."
            _LOGGER.info("Statut indisponible : %s", err)
            return
        self.online = True
        self.last_status_ok = time.time()
        self.message = ""

    async def _check_remote(self) -> None:
        """Garde rc_active cohérent avec le robot, et coupe la télécommande oubliée."""
        if not self.rc_active:
            return
        since = time.monotonic()
        if self._state_name() not in labels.REMOTE_STATES and since - self._rc_since > RC_SYNC_GRACE_S:
            _LOGGER.info("Le robot a quitté le mode télécommande")
            self.rc_active = False
        elif since - self._rc_activity > RC_IDLE_EXIT_S:
            _LOGGER.info("Aucun mouvement depuis %s s : sortie du mode télécommande", RC_IDLE_EXIT_S)
            try:
                await self.rc_end()
            except RobotError:
                self.rc_active = False

    async def _refresh_slow(self, props) -> None:
        try:
            await props.consumables.refresh()
        except Exception as err:  # noqa: BLE001
            _LOGGER.info("Consommables indisponibles : %s", err)
        try:
            await props.rooms.refresh()
            names = {int(r.segment_id): r.raw_name for r in (props.rooms.rooms or []) if r.raw_name}
            if names != self._room_names:
                self._room_names = names
                self._map_raw = None  # force le re-rendu avec les bons noms
        except Exception as err:  # noqa: BLE001
            _LOGGER.info("Liste des pièces indisponible : %s", err)
        await self._refresh_sound(props)

    async def _refresh_sound(self, props) -> None:
        """Volume et voix en service : ils ne changent que par une commande, d'ici ou de l'application."""
        try:
            self.volume = voice.first_int(await props.command.send(RoborockCommand.GET_SOUND_VOLUME))
            current = voice.first_dict(await props.command.send(RoborockCommand.GET_CURRENT_SOUND))
            sid = current.get("sid_in_use")
            self.current_voice = sid if isinstance(sid, int) else None
        except Exception as err:  # noqa: BLE001
            _LOGGER.info("Voix et volume indisponibles : %s", err)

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
        if not self.online:
            return None
        return _enum_name(self._device.v1_properties.status.state)

    def _is_active(self) -> bool:
        name = self._state_name()
        installing = bool(self.voice_install and self.voice_install["state"] == "installing")
        return installing or (
            bool(name)
            and (name in labels.CLEANING_STATES or name in labels.RETURNING_STATES or name in labels.REMOTE_STATES)
        )

    def _is_remote(self) -> bool:
        return self.rc_active or self._state_name() in labels.REMOTE_STATES

    def family(self) -> str | None:
        """Famille d'état utilisée par l'interface : cleaning, paused, remote…"""
        if not self.online:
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
        if state == "spot_cleaning":  # à part : sa reprise après une pause serait ambiguë
            return "spot"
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
            "settings": self.settings.snapshot(),
            "voice": {"current": self.current_voice, "volume": self.volume, "install": self.voice_install},
        }
        if not self._device:
            return out
        props = self._device.v1_properties
        out["robot"] = {"name": self._device.name, "model": self._device.product.model}
        # Plan et pièces sont des données en cache : on les garde même si le robot ne répond plus.
        if self._map:
            out["map"] = {"version": self.map_version, **self._map.meta()}
            out["rooms"] = [{"id": r["id"], "name": r["name"]} for r in self._map.rooms]
        else:
            out["rooms"] = [
                {"id": int(r.segment_id), "name": r.raw_name or f"Pièce {r.segment_id}"}
                for r in (props.rooms.rooms or [])
            ]
        if not self.online:
            return out
        st = props.status
        state = _enum_name(st.state) or "unknown"
        error = self._error_name(st)
        family = self._family(state, error)
        out["ready"] = True
        out["status"] = {
            "state": state,
            "label": "Télécommande" if family == "remote" else labels.STATES.get(state, labels.humanize(state)),
            "family": family,
            "battery": st.battery,
            "charging": bool(st.is_battery_charging),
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
        return out

    @staticmethod
    def _options(st, attr: str, names: dict[str, str]) -> list[dict[str, Any]]:
        """Réglages proposés par ce modèle, sans doublons ni modes « personnalisé »."""
        result, seen = [], set()
        for opt in getattr(st, attr):
            if opt.value in labels.HIDDEN_OPTIONS or opt.code in seen:
                continue
            seen.add(opt.code)
            label = names.get(opt.value, labels.humanize(opt.value))
            result.append({"code": opt.code, "value": opt.value, "label": label})
        return result

    @staticmethod
    def _consumables(cons) -> list[dict[str, Any]]:
        c = v1_containers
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
        if not self.online:
            raise RobotError("Le robot n'est pas joignable pour l'instant.")
        return self._device.v1_properties

    async def _send(self, command: RoborockCommand, params: Any = None) -> None:
        props = self._props()
        try:
            await props.command.send(command, params)
        except Exception as err:  # noqa: BLE001
            raise RobotError(f"Le robot a refusé la commande ({err}).") from err

    SIMPLE = {
        "pause": RoborockCommand.APP_PAUSE,
        "stop": RoborockCommand.APP_STOP,
        "home": RoborockCommand.APP_CHARGE,
        "locate": RoborockCommand.FIND_ME,
    }
    LEAVE_REMOTE = {"start", "clean_rooms", "clean_here", "clean_zone", "vacuum_only", "home", "stop"}

    async def action(self, action: str, rooms: list[int] | None = None, repeat: int = 1, zone: Any = None) -> None:
        props = self._props()
        if action == "rc_end":
            await self.rc_end()
            return
        if action == "rc_start":
            if not self.rc_active:
                await self.rc_start()
            return
        if action in self.LEAVE_REMOTE:
            await self._leave_remote()
        repeat = max(1, min(MAX_REPEAT, int(repeat or 1)))
        if action in self.SIMPLE:
            await self._send(self.SIMPLE[action])
        elif action == "start":
            await self._start(props.status)
        elif action == "clean_rooms":
            await self._clean_rooms(props, rooms, repeat)
        elif action == "clean_here":  # « Aspirer ici » : une zone carrée autour du robot
            await self._clean_here(props)
        elif action == "clean_zone":  # zone tracée sur le plan
            await self._clean_zone(zone, repeat)
        elif action == "vacuum_only":  # eau coupée, puis nettoyage
            await self._water_off(props.status)
            if rooms:
                await self._clean_rooms(props, rooms, repeat)
            else:
                await self._start_cleaning(RoborockCommand.APP_START)
        else:
            raise RobotError(f"Action inconnue : {action}")
        self._poke()
        asyncio.get_running_loop().call_later(1.5, self._poke)

    async def _leave_remote(self) -> None:
        """En télécommande, le S7 accepte les ordres de nettoyage mais les ignore : on en sort d'abord.

        L'état en cache ne suffit pas : juste après « Arrêter le pilotage », il dit déjà « sorti »
        alors que le robot, lui, n'a pas fini d'en sortir. On relit donc l'état.
        """
        await self._refresh_status(self._device.v1_properties)
        if not self._is_remote():
            return
        try:
            await self.rc_end()
        except RobotError:
            pass  # peut-être déjà sorti : l'état du robot tranche
        if not await self._wait_state(lambda s: s not in labels.REMOTE_STATES, RC_EXIT_TIMEOUT_S):
            raise RobotError("Le robot est resté en mode télécommande. Réessayez dans quelques secondes.")

    async def _wait_state(self, accept, limit_s: float) -> bool:
        """Relève l'état jusqu'à ce qu'il convienne, au plus `limit_s` secondes."""
        props = self._device.v1_properties
        end = time.monotonic() + limit_s
        while True:
            await self._refresh_status(props)
            if self.online and accept(self._state_name() or "unknown"):
                return True
            if time.monotonic() >= end:
                return False
            await asyncio.sleep(CONFIRM_POLL_S)

    async def _start_cleaning(self, command: RoborockCommand, params: Any = None) -> None:
        await self._send(command, params)
        await self._confirm_started()

    async def _confirm_started(self) -> None:
        """Vérifie que le robot nettoie vraiment après un ordre : jamais d'échec silencieux."""
        if not await self._wait_state(lambda s: s in labels.CLEANING_STATES, START_CONFIRM_S):
            state = self._state_name() or "unknown"
            label = labels.STATES.get(state, labels.humanize(state)).lower()
            raise RobotError(f"Le robot a reçu l'ordre mais n'a pas démarré (il est : {label}). Réessayez.")

    async def _start(self, st) -> None:
        in_cleaning = _enum_name(st.in_cleaning)
        if _enum_name(st.state) == "paused" and in_cleaning == "segment_clean_not_complete":
            await self._start_cleaning(RoborockCommand.RESUME_SEGMENT_CLEAN)
        elif _enum_name(st.state) == "paused" and in_cleaning == "zone_clean_not_complete":
            await self._start_cleaning(RoborockCommand.RESUME_ZONED_CLEAN)
        else:
            await self._start_cleaning(RoborockCommand.APP_START)

    async def _clean_rooms(self, props, rooms: list[int] | None, repeat: int) -> None:
        segments = [int(r) for r in rooms or []]
        if not segments:
            raise RobotError("Choisissez au moins une pièce.")
        if repeat > 1:
            await self._start_cleaning(RoborockCommand.APP_SEGMENT_CLEAN, [{"segments": segments, "repeat": repeat}])
            return
        try:
            await props.rooms.clean_segments(segments)
        except Exception as err:  # noqa: BLE001
            raise RobotError(f"Le robot a refusé la commande ({err}).") from err
        await self._confirm_started()

    async def _clean_here(self, props) -> None:
        await self._refresh_map(props)  # position à jour : le robot vient peut-être de rouler
        if not self._map or not self._map.robot_mm:
            raise RobotError("Position du robot inconnue : attendez que le plan s'affiche, puis réessayez.")
        x, y = self._map.robot_mm
        zone = zones.square_around(x, y, self.settings.spot_size_m)
        await self._start_cleaning(RoborockCommand.APP_ZONED_CLEAN, [[*zone, 1]])

    async def _clean_zone(self, rect: Any, repeat: int) -> None:
        if not self._map:
            raise RobotError("Le plan n'est pas encore disponible.")
        try:
            zone = zones.zone_from_image(self._map.frame, rect)
        except zones.ZoneError as err:
            raise RobotError(str(err)) from err
        await self._start_cleaning(RoborockCommand.APP_ZONED_CLEAN, [[*zone, repeat]])

    async def _water_off(self, st) -> None:
        off = next((o.code for o in st.water_mode_options if o.value == "off"), None)
        if off is None:
            raise RobotError("Ce robot ne permet pas de couper l'eau de la serpillière.")
        if st.water_box_mode != off:
            await self._send(RoborockCommand.SET_WATER_BOX_CUSTOM_MODE, [off])

    async def set_option(self, kind: str, code: int) -> None:
        commands = {
            "fan": RoborockCommand.SET_CUSTOM_MODE,
            "water": RoborockCommand.SET_WATER_BOX_CUSTOM_MODE,
            "mop_route": RoborockCommand.SET_MOP_MODE,
        }
        if kind not in commands:
            raise RobotError(f"Réglage inconnu : {kind}")
        await self._send(commands[kind], [int(code)])
        await self._refresh_status(self._device.v1_properties)  # la page voit le nouveau réglage tout de suite
        self._poke(map_soon=False)

    # ------------------------------------------------------------ voix et son
    async def voices(self) -> list[dict[str, Any]]:
        try:
            found = await self._voices.voices(self._device.product.model)
        except voice.VoiceError as err:
            raise RobotError(str(err)) from err
        return [v.public() for v in found]

    async def install_voice(self, voice_id: int) -> None:
        self._props()
        if self.voice_install and self.voice_install["state"] == "installing":
            raise RobotError("Une voix est déjà en cours d'installation.")
        try:
            found = await self._voices.voices(self._device.product.model)
        except voice.VoiceError as err:
            raise RobotError(str(err)) from err
        chosen = next((v for v in found if v.id == voice_id), None)
        if chosen is None:
            raise RobotError("Cette voix n'est pas dans la liste Roborock.")
        await self._send(RoborockCommand.DNLD_INSTALL_SOUND, chosen.install_params())
        _LOGGER.info("Installation de la voix %s (%s)", chosen.title, chosen.id)
        self.voice_install = {"id": chosen.id, "title": chosen.title, "state": "installing", "progress": 0}
        self._voice_deadline = time.monotonic() + VOICE_INSTALL_TIMEOUT_S
        self._poke(map_soon=False)

    async def _follow_voice_install(self) -> None:
        """Le robot télécharge le pack lui-même : on suit sa progression à chaque relevé."""
        job = self.voice_install
        if not job or job["state"] != "installing":
            return
        try:
            info = voice.first_dict(await self._device.v1_properties.command.send(RoborockCommand.GET_SOUND_PROGRESS))
        except Exception as err:  # noqa: BLE001
            _LOGGER.info("Progression de la voix indisponible : %s", err)
            info = {}
        progress = info.get("progress")
        if isinstance(progress, int):
            job["progress"] = max(0, min(100, progress))
        if info.get("state") == voice.INSTALL_DONE:
            job.update(state="done", progress=100)
            self.current_voice = job["id"]
        elif info.get("state") == voice.INSTALL_FAILED or info.get("error"):
            job["state"] = "failed"
            job["message"] = f"Le robot n'a pas pu installer la voix (erreur {info.get('error', '?')})."
        elif time.monotonic() > self._voice_deadline:
            job["state"] = "failed"
            job["message"] = "Le robot n'a pas fini d'installer la voix. Vérifiez son Wi-Fi, puis réessayez."
        if job["state"] != "installing":
            _LOGGER.info("Installation de la voix %s : %s", job["id"], job["state"])

    async def set_volume(self, volume: int) -> None:
        """Règle le volume, puis le robot joue un son pour qu'on l'entende."""
        volume = max(0, min(100, int(volume)))
        await self._send(RoborockCommand.CHANGE_SOUND_VOLUME, [volume])
        self.volume = volume
        await self._send(RoborockCommand.TEST_SOUND_VOLUME)

    # ------------------------------------------------------- télécommande
    async def rc_start(self) -> None:
        """Passe le robot en mode télécommande (il quitte la base si besoin)."""
        self._props()
        if self.family() == "cleaning":
            await self._send(RoborockCommand.APP_PAUSE)
            await asyncio.sleep(RC_PAUSE_WAIT_S)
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
