"""Serveur web local pour piloter un Roborock S7.

Lancement :  python -m app.server [--port 8080] [--demo]
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import ipaddress
import json
import logging
import math
import os
import pathlib
from typing import Any

from aiohttp import web
from roborock.data import UserData
from roborock.devices.cache import InMemoryCache
from roborock.devices.device_manager import UserParams

from . import gamepad, voice
from .cache import SafeFileCache
from .demo import DEMO_USER_DATA, DEMO_VOICES, demo_cloud
from .robot import RobotError, RobotService, with_timeout
from .settings import Settings

_LOGGER = logging.getLogger("roborock_web")
STATIC = pathlib.Path(__file__).parent / "static"
ROOT = pathlib.Path(__file__).resolve().parent.parent

SERVICE = web.AppKey("service", object)
STACK = web.AppKey("stack", contextlib.ExitStack)
OPTIONS = web.AppKey("options", argparse.Namespace)
GAMEPAD = web.AppKey("gamepad", object)
DEMO_WORLD = web.AppKey("demo_world", object)
VERSION = web.AppKey("version", str)


RC_MOVE_TIMEOUT_S = 2
PAGE_FILES = ("index.html", "app.js", "style.css")
HOME_SUFFIXES = (".local", ".lan", ".home", ".home.arpa", ".internal")  # noms du réseau de la maison


def is_home_address(host: str | None) -> bool:
    """Adresse tapée dans le navigateur : une IP, un nom court ou un nom du réseau local.

    Un nom public (attaque.example.com) peut pointer vers le Pi le temps d'une attaque
    (« DNS rebinding ») : le navigateur laisserait alors ce site lire le plan et piloter le robot.
    """
    host = (host or "").rstrip(".").lower()
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return "." not in host or host.endswith(HOME_SUFFIXES)


@web.middleware
async def home_only(request: web.Request, handler):
    if not is_home_address(request.url.host):
        raise web.HTTPForbidden(
            text="Adresse inconnue : ouvrez la page avec http://raspberrypi.local ou l'adresse IP du Raspberry Pi."
        )
    return await handler(request)


def normalize_base_path(path: str) -> str:
    """« robot/ », « /robot » ou « /robot/ » -> « /robot » ; la racine -> « »."""
    parts = [part for part in path.split("/") if part]
    return "/" + "/".join(parts) if parts else ""


def page_version(static: pathlib.Path) -> str:
    """Empreinte de la page : elle change à chaque mise à jour, et avec elle l'adresse de app.js et
    style.css. Un téléphone ne peut donc pas garder en cache un ancien app.js avec un serveur neuf."""
    digest = hashlib.sha256()
    for name in PAGE_FILES:
        digest.update((static / name).read_bytes())
    return digest.hexdigest()[:12]


def load_session(data_dir: pathlib.Path) -> UserParams | None:
    """Session enregistrée par login.py ; illisible = compte à relier de nouveau (la page le dit)."""
    path = data_dir / "session.json"
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return UserParams(
            username=data["username"],
            user_data=UserData.from_dict(data["user_data"]),
            base_url=data.get("base_url"),
        )
    except Exception as err:  # noqa: BLE001 - jamais le contenu : c'est le jeton du compte
        _LOGGER.warning("Session illisible (%s) : relancez login.py", type(err).__name__)
        return None


async def on_startup(app: web.Application) -> None:
    opts = app[OPTIONS]
    stack = contextlib.ExitStack()
    app[STACK] = stack
    service: RobotService | None = None
    app[DEMO_WORLD] = None
    if opts.demo:
        world = stack.enter_context(demo_cloud())
        world.start()
        stack.callback(world.stop)
        app[DEMO_WORLD] = world
        service = RobotService(
            UserParams(username="demo@example.com", user_data=DEMO_USER_DATA),
            cache=InMemoryCache(),
            demo=True,
            voices=voice.StaticCatalog(DEMO_VOICES),
        )
    else:
        params = load_session(opts.data_dir)
        if params is not None:
            service = RobotService(
                params,
                cache=SafeFileCache(opts.data_dir / "cache.pkl"),
                robot_name=opts.robot or None,
                settings=Settings(opts.data_dir / "settings.json"),
                voices=voice.VoiceCatalog(voice.region_of(params.base_url)),
            )
    app[SERVICE] = service
    app[GAMEPAD] = None
    if service:
        await service.start()
        if not opts.no_gamepad:
            pad = gamepad.create(service)
            await pad.start()
            app[GAMEPAD] = pad


async def on_cleanup(app: web.Application) -> None:
    if app[GAMEPAD]:
        await app[GAMEPAD].stop()
    service = app[SERVICE]
    if service:
        await service.stop()
    app[STACK].close()


def _service(request: web.Request) -> RobotService:
    service = request.app[SERVICE]
    if service is None:
        raise web.HTTPServiceUnavailable(
            text=json.dumps({"error": "Compte Roborock pas encore relié : lancez login.py sur le Raspberry Pi."}),
            content_type="application/json",
        )
    return service


async def index(request: web.Request) -> web.Response:
    html = (STATIC / "index.html").read_text(encoding="utf-8").replace("__VERSION__", request.app[VERSION])
    return web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-cache"})


async def api_state(request: web.Request) -> web.Response:
    service = request.app[SERVICE]
    if service is None:
        return web.json_response(
            {
                "version": request.app[VERSION],
                "ready": False,
                "setup_needed": True,
                "message": "Le compte Roborock n'est pas encore relié. Sur le Raspberry Pi, lancez : ./venv/bin/python login.py",
            }
        )
    data = service.snapshot()
    data["version"] = request.app[VERSION]  # la page ouverte se recharge si le Pi a été mis à jour
    pad = request.app[GAMEPAD]
    data["gamepad"] = pad.snapshot() if pad else None
    return web.json_response(data, headers={"Cache-Control": "no-store"})


async def api_map(request: web.Request) -> web.Response:
    service = _service(request)
    png = service.map_png
    if png is None:
        raise web.HTTPNotFound(text="Carte pas encore disponible")
    return web.Response(
        body=png,
        content_type="image/png",
        headers={"Cache-Control": "public, max-age=31536000, immutable"},  # l'URL change à chaque version
    )


async def _json(request: web.Request) -> dict[str, Any]:
    # Un autre site ouvert sur un téléphone de la maison peut envoyer un POST au Pi sans l'accord
    # du navigateur, mais seulement en texte ou en formulaire : exiger du JSON l'en empêche.
    if request.content_type != "application/json":
        raise web.HTTPUnsupportedMediaType(text="JSON attendu")
    try:
        data = await request.json()
    except Exception as err:  # noqa: BLE001
        raise web.HTTPBadRequest(text="JSON invalide") from err
    if not isinstance(data, dict):
        raise web.HTTPBadRequest(text="JSON invalide")
    return data


async def api_action(request: web.Request) -> web.Response:
    service = _service(request)
    data = await _json(request)
    try:
        rooms = data.get("rooms") or []
        if not isinstance(rooms, list):
            raise TypeError("liste de pièces attendue")
        rooms = [int(r) for r in rooms]
        repeat = int(data.get("repeat") or 1)
    except (TypeError, ValueError):
        return web.json_response({"error": "Valeur invalide"}, status=400)
    try:
        await service.action(str(data.get("action", "")), rooms=rooms, repeat=repeat, zone=data.get("zone"))
    except RobotError as err:
        return web.json_response({"error": str(err)}, status=409)
    _LOGGER.info("Action %s depuis %s", data.get("action"), request.remote)
    return web.json_response({"ok": True})


async def api_option(request: web.Request) -> web.Response:
    service = _service(request)
    data = await _json(request)
    try:
        await service.set_option(str(data.get("kind", "")), int(data.get("code")))
    except (TypeError, ValueError):
        return web.json_response({"error": "Valeur invalide"}, status=400)
    except RobotError as err:
        return web.json_response({"error": str(err)}, status=409)
    return web.json_response({"ok": True})


async def api_setting(request: web.Request) -> web.Response:
    service = _service(request)
    data = await _json(request)
    try:
        service.settings.set_spot_size(data.get("spot_size"))
    except ValueError:
        return web.json_response({"error": "Valeur invalide"}, status=400)
    except OSError:
        _LOGGER.warning("Réglages non enregistrés", exc_info=True)
        return web.json_response(
            {"error": "Réglage non enregistré sur le Raspberry Pi (carte SD pleine ?). Réessayez plus tard."},
            status=500,
        )
    return web.json_response({"ok": True})


async def api_voices(request: web.Request) -> web.Response:
    service = _service(request)
    try:
        voices = await service.voices()
    except RobotError as err:
        return web.json_response({"error": str(err)}, status=502)
    return web.json_response({"voices": voices}, headers={"Cache-Control": "no-store"})


async def api_voice(request: web.Request) -> web.Response:
    service = _service(request)
    data = await _json(request)
    voice_id = data.get("id")
    if not isinstance(voice_id, int) or isinstance(voice_id, bool):
        return web.json_response({"error": "Valeur invalide"}, status=400)
    try:
        await service.install_voice(voice_id)
    except RobotError as err:
        return web.json_response({"error": str(err)}, status=409)
    return web.json_response({"ok": True})


async def api_volume(request: web.Request) -> web.Response:
    service = _service(request)
    data = await _json(request)
    try:
        volume = int(data.get("volume"))
    except (TypeError, ValueError):
        return web.json_response({"error": "Valeur invalide"}, status=400)
    try:
        await service.set_volume(volume)
    except RobotError as err:
        return web.json_response({"error": str(err)}, status=409)
    return web.json_response({"ok": True})


async def api_rc_move(request: web.Request) -> web.Response:
    """Un pas de télécommande depuis la page : {forward, turn} entre -1 et 1, fast."""
    service = _service(request)
    data = await _json(request)
    try:
        forward = float(data.get("forward", 0))
        turn = float(data.get("turn", 0))
        if not (math.isfinite(forward) and math.isfinite(turn)):  # NaN passerait les bornes : pleine vitesse
            raise ValueError("valeur non finie")
    except (TypeError, ValueError):
        return web.json_response({"error": "Valeur invalide"}, status=400)
    velocity, omega = gamepad.to_motion(forward, turn, bool(data.get("fast")), gamepad.invert_turn_setting())
    duration = gamepad.MOVE_MS if (velocity or omega) else gamepad.STOP_MS
    try:
        await with_timeout(service.rc_move(velocity, omega, duration, strict=True), RC_MOVE_TIMEOUT_S)
    except RobotError as err:
        return web.json_response({"error": str(err)}, status=409)
    except TimeoutError:
        return web.json_response({"error": "Le robot répond trop lentement."}, status=504)
    return web.json_response({"ok": True})


def make_app(opts: argparse.Namespace) -> web.Application:
    app = web.Application(middlewares=[home_only])
    app[OPTIONS] = opts
    app[VERSION] = page_version(STATIC)
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    base = normalize_base_path(opts.base_path)  # la page n'utilise que des adresses relatives
    if base:

        async def add_slash(request: web.Request) -> web.Response:
            raise web.HTTPMovedPermanently(base + "/")

        app.router.add_get(base, add_slash)
    app.router.add_get(base + "/", index)
    for method, path, handler in (
        ("GET", "/api/state", api_state),
        ("GET", "/api/map.png", api_map),
        ("POST", "/api/action", api_action),
        ("POST", "/api/option", api_option),
        ("POST", "/api/setting", api_setting),
        ("GET", "/api/voices", api_voices),
        ("POST", "/api/voice", api_voice),
        ("POST", "/api/volume", api_volume),
        ("POST", "/api/rc/move", api_rc_move),
    ):
        app.router.add_route(method, base + path, handler)
    app.router.add_static(base + "/static/", STATIC, append_version=False)
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Interface web locale pour Roborock S7")
    parser.add_argument("--host", default=os.environ.get("ROBOROCK_WEB_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("ROBOROCK_WEB_PORT", "8080")))
    parser.add_argument(
        "--data-dir", type=pathlib.Path, default=pathlib.Path(os.environ.get("ROBOROCK_WEB_DATA", ROOT / "data"))
    )
    parser.add_argument(
        "--robot", default=os.environ.get("ROBOROCK_ROBOT_NAME", ""), help="Nom du robot si le compte en a plusieurs"
    )
    parser.add_argument(
        "--base-path",
        default=os.environ.get("ROBOROCK_WEB_PATH", "/"),
        help="Chemin de la page, par exemple /robot (par défaut : la racine)",
    )
    parser.add_argument("--demo", action="store_true", help="Faux robot pour essayer l'interface")
    parser.add_argument("--no-gamepad", action="store_true", help="Ne pas chercher de manette")
    parser.add_argument("--debug", action="store_true")
    opts = parser.parse_args()
    opts.data_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.DEBUG if opts.debug else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    web.run_app(make_app(opts), host=opts.host, port=opts.port, print=lambda *_: None)


if __name__ == "__main__":
    main()
