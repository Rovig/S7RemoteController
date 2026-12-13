"""API web : chaque route, chaque erreur, le démarrage et l'arrêt du serveur."""

import asyncio
import json
import logging
import sys

import pytest
from helpers import make_opts, refresh
from roborock.data.v1 import RoborockStateCode as S

from app import gamepad, robot, server, voice
from app.demo import DEMO_USER_DATA


@pytest.fixture
async def unconfigured(aiohttp_client, tmp_path):
    """Serveur sans compte Roborock relié."""
    return await aiohttp_client(server.make_app(make_opts(tmp_path)))


def write_session(tmp_path, **extra):
    data = {"username": "romain@example.com", "user_data": DEMO_USER_DATA.as_dict(), **extra}
    (tmp_path / "session.json").write_text(json.dumps(data), encoding="utf-8")


# ------------------------------------------------------------ pages


async def test_page_and_static_files(unconfigured):
    r = await unconfigured.get("/")
    assert r.status == 200 and "Robot aspirateur" in await r.text()
    assert r.headers["Cache-Control"] == "no-cache"
    for path in (
        "/static/app.js",
        "/static/style.css",
        "/static/manifest.webmanifest",
        "/static/fonts/bricolage.woff2",
    ):
        assert (await unconfigured.get(path)).status == 200, path


@pytest.mark.parametrize(
    "host",
    [
        "raspberrypi.local:8080",
        "ROBOT.LOCAL.",
        "192.168.1.20:8080",
        "[fe80::1]:8080",
        "raspberrypi",
        "localhost:8081",
        "pi.home",
        "pi.lan",
    ],
)
async def test_page_opens_with_a_home_address(unconfigured, host):
    for path in ("/", "/api/state", "/static/app.js"):
        assert (await unconfigured.get(path, headers={"Host": host})).status == 200, path


@pytest.mark.parametrize("host", ["attaque.example.com", "raspberrypi.local.example.com:8080", "pi.ts.net"])
async def test_page_refuses_addresses_of_other_websites(unconfigured, host):
    """« DNS rebinding » : un site peut faire pointer son propre nom vers le Pi, puis lire le plan de
    l'appartement et piloter le robot. Le Pi ne répond donc qu'aux adresses de la maison."""
    for method, path in (("GET", "/"), ("GET", "/api/state"), ("GET", "/static/app.js"), ("POST", "/api/action")):
        r = await unconfigured.request(method, path, json={}, headers={"Host": host})
        assert r.status == 403 and "raspberrypi.local" in await r.text(), path


# ------------------------------------------------------- sans compte


async def test_setup_needed(unconfigured):
    data = await (await unconfigured.get("/api/state")).json()
    assert data["setup_needed"] is True and "login.py" in data["message"]
    for method, path in (
        ("GET", "/api/map.png"),
        ("POST", "/api/action"),
        ("POST", "/api/option"),
        ("POST", "/api/setting"),
        ("GET", "/api/voices"),
        ("POST", "/api/voice"),
        ("POST", "/api/volume"),
        ("POST", "/api/rc/move"),
    ):
        r = await unconfigured.request(method, path, json={})
        assert r.status == 503
        assert "login.py" in (await r.json())["error"]


@pytest.mark.parametrize("content", ["", '{"username": "romain@example.com", "user', '{"username": "x"}', "[]"])
def test_unreadable_session_asks_to_link_the_account_again(tmp_path, content, caplog):
    """Un login.py interrompu ne doit pas faire redémarrer le service en boucle : la page dit quoi faire."""
    (tmp_path / "session.json").write_text(content, encoding="utf-8")
    assert server.load_session(tmp_path) is None
    assert "Session illisible" in caplog.text


def test_load_session(tmp_path):
    assert server.load_session(tmp_path) is None
    write_session(tmp_path, base_url="https://euiot.roborock.com")
    params = server.load_session(tmp_path)
    assert params.username == "romain@example.com"
    assert params.base_url == "https://euiot.roborock.com"
    assert params.user_data.rriot.u == DEMO_USER_DATA.rriot.u


async def test_with_session_the_service_starts(aiohttp_client, tmp_path, monkeypatch):
    write_session(tmp_path, base_url="https://euiot.roborock.com")
    (tmp_path / "settings.json").write_text('{"spot_size_m": 2}', encoding="utf-8")
    started = asyncio.Event()

    async def never_answers(params, cache=None):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(robot, "create_device_manager", never_answers)
    app = server.make_app(make_opts(tmp_path, robot="Roborock S7"))
    client = await aiohttp_client(app)
    await asyncio.wait_for(started.wait(), 2)
    service = app[server.SERVICE]
    assert service._robot_name == "Roborock S7"
    assert service._cache is not None
    assert service.settings.spot_size_m == 2  # réglages relus depuis le Pi
    assert isinstance(service._voices, voice.VoiceCatalog) and service._voices._region == "eu"
    data = await (await client.get("/api/state")).json()
    assert data["ready"] is False and data["message"] == "Connexion au compte Roborock…"


async def test_empty_cache_file_does_not_block_startup(aiohttp_client, fast, tmp_path, monkeypatch):
    """Régression (vu sur le Pi) : un cache vidé par une écriture interrompue bloquait la connexion
    pour toujours (« Connexion au compte Roborock impossible (Ran out of input) »)."""
    write_session(tmp_path)
    (tmp_path / "cache.pkl").write_bytes(b"")
    connected = asyncio.Event()

    async def create(params, cache=None):
        await cache.get()  # la vraie bibliothèque lit le cache dès le début
        connected.set()
        await asyncio.Event().wait()  # la suite ne concerne pas ce test

    monkeypatch.setattr(robot, "create_device_manager", create)
    app = server.make_app(make_opts(tmp_path))
    await aiohttp_client(app)
    async with asyncio.timeout(2):
        await connected.wait()
    assert "impossible" not in app[server.SERVICE].message


# ------------------------------------------------------------ état


async def test_state(demo):
    r = await demo.client.get("/api/state")
    assert r.headers["Cache-Control"] == "no-store"
    data = await r.json()
    assert data["ready"] and data["status"]["family"] == "docked"
    assert data["gamepad"] is None  # serveur lancé avec --no-gamepad


async def test_map_png(demo):
    r = await demo.client.get("/api/map.png?v=1")
    assert r.status == 200 and r.content_type == "image/png"
    assert "immutable" in r.headers["Cache-Control"]
    assert (await r.read()).startswith(b"\x89PNG")
    demo.service._map = None
    assert (await demo.client.get("/api/map.png")).status == 404


# ------------------------------------------------------------ commandes


async def test_action(demo):
    r = await demo.client.post("/api/action", json={"action": "clean_rooms", "rooms": ["17"], "repeat": "2"})
    assert r.status == 200 and await r.json() == {"ok": True}
    assert demo.sent[-1] == ("app_segment_clean", [{"segments": [17], "repeat": 2}])


@pytest.mark.parametrize(
    "body, status",
    [
        ({"action": "clean_rooms", "rooms": []}, 409),
        ({"action": "dance"}, 409),
        ({"action": "clean_rooms", "rooms": ["salon"]}, 400),
        ({"action": "clean_rooms", "rooms": [16], "repeat": "x"}, 400),
        ({"action": "clean_rooms", "rooms": 16}, 400),
        ({"action": "clean_rooms", "rooms": "12"}, 400),  # pas les pièces 1 et 2
    ],
)
async def test_action_errors(demo, body, status):
    r = await demo.client.post("/api/action", json=body)
    assert r.status == status and (await r.json())["error"]


async def test_invalid_json(demo):
    r = await demo.client.post("/api/action", data="pas du json", headers={"Content-Type": "application/json"})
    assert r.status == 400
    assert (await demo.client.post("/api/action", json=[1, 2])).status == 400


@pytest.mark.parametrize(
    "path, body",
    [
        ("/api/action", '{"action": "locate"}'),
        ("/api/rc/move", '{"forward": 1}'),
        ("/api/option", '{"kind": "fan", "code": 104}'),
        ("/api/setting", '{"spot_size": 3}'),
        ("/api/voice", '{"id": 5}'),
        ("/api/volume", '{"volume": 100}'),
    ],
)
@pytest.mark.parametrize("content_type", ["text/plain", "application/x-www-form-urlencoded", None])
async def test_commands_from_another_website_are_refused(demo, path, body, content_type):
    """Un site visité depuis la maison peut envoyer un POST au Pi sans demander la permission au
    navigateur, mais seulement en text/plain ou formulaire. Exiger du JSON l'en empêche."""
    await demo.service.rc_start()
    sent = len(demo.sent)
    headers = {"Content-Type": content_type} if content_type else {}
    r = await demo.client.post(path, data=body.encode(), headers=headers)
    assert r.status == 415
    assert len(demo.sent) == sent and demo.service.settings.spot_size_m != 3


async def test_clean_here_and_zone(demo):
    r = await demo.client.post("/api/action", json={"action": "clean_here"})
    assert r.status == 200 and demo.sent[-1][0] == "app_zoned_clean"
    r = await demo.client.post("/api/action", json={"action": "clean_zone", "zone": [80, 80, 240, 200], "repeat": 2})
    assert r.status == 200 and demo.sent[-1][1][0][4] == 2
    r = await demo.client.post("/api/action", json={"action": "clean_zone", "zone": [0, 0, 1, 1]})
    assert r.status == 409 and "trop petite" in (await r.json())["error"]


async def test_setting(demo):
    r = await demo.client.post("/api/setting", json={"spot_size": 2})
    assert r.status == 200 and demo.service.settings.spot_size_m == 2
    data = await (await demo.client.get("/api/state")).json()
    assert data["settings"]["spot_size"] == 2
    assert (await demo.client.post("/api/setting", json={"spot_size": 9})).status == 400


async def test_voices(demo):
    data = await (await demo.client.get("/api/voices")).json()
    assert [v["title"] for v in data["voices"]] == ["English", "Français", "Deutsch"]

    class Down:
        async def voices(self, model):
            raise voice.VoiceError("Liste des voix Roborock injoignable (Internet ?).")

    demo.service._voices = Down()
    r = await demo.client.get("/api/voices")
    assert r.status == 502 and "injoignable" in (await r.json())["error"]


async def test_voice_install(demo):
    r = await demo.client.post("/api/voice", json={"id": 7})
    assert r.status == 200 and demo.sent[-1][0] == "dnld_install_sound"
    data = await (await demo.client.get("/api/state")).json()
    assert data["voice"]["install"]["title"] == "Deutsch"
    r = await demo.client.post("/api/voice", json={"id": 5})
    assert r.status == 409 and "déjà en cours" in (await r.json())["error"]
    for bad in ({"id": "7"}, {"id": True}, {}):
        assert (await demo.client.post("/api/voice", json=bad)).status == 400


async def test_volume(demo):
    r = await demo.client.post("/api/volume", json={"volume": "40"})
    assert r.status == 200 and demo.world.volume == 40
    assert (await demo.client.post("/api/volume", json={"volume": "fort"})).status == 400
    demo.service.online = False
    r = await demo.client.post("/api/volume", json={"volume": 40})
    assert r.status == 409 and "pas joignable" in (await r.json())["error"]


async def test_option(demo):
    r = await demo.client.post("/api/option", json={"kind": "fan", "code": 104})
    assert r.status == 200 and demo.world.sim.status.fan_power == 104
    assert (await demo.client.post("/api/option", json={"kind": "fan"})).status == 400
    assert (await demo.client.post("/api/option", json={"kind": "fan", "code": "fort"})).status == 400
    assert (await demo.client.post("/api/option", json={"kind": "couleur", "code": 1})).status == 409


# ------------------------------------------------------------ télécommande


async def test_rc_move(demo):
    r = await demo.client.post("/api/rc/move", json={"forward": 1, "turn": 0})
    assert r.status == 409  # pas en mode télécommande
    await demo.client.post("/api/action", json={"action": "rc_start"})
    assert demo.world.sim.status.state == S.remote_control_active
    r = await demo.client.post("/api/rc/move", json={"forward": 1, "turn": 0, "fast": True})
    assert r.status == 200
    assert demo.world.rc_log[-1]["velocity"] == 0.29 and demo.world.rc_log[-1]["duration"] == gamepad.MOVE_MS
    await demo.client.post("/api/rc/move", json={"forward": 0, "turn": 0})
    assert demo.world.rc_log[-1]["velocity"] == 0 and demo.world.rc_log[-1]["duration"] == gamepad.STOP_MS
    assert (await demo.client.post("/api/rc/move", json={"forward": "vite"})).status == 400


@pytest.mark.parametrize("body", ['{"forward": "nan"}', '{"forward": NaN}', '{"turn": "-inf"}', '{"forward": 1e999}'])
async def test_rc_move_refuses_values_that_are_not_numbers(demo, body):
    """`NaN` passait les bornes et devenait « tout droit, pleine vitesse »."""
    await demo.service.rc_start()
    r = await demo.client.post("/api/rc/move", data=body, headers={"Content-Type": "application/json"})
    assert r.status == 400 and demo.world.rc_log == []


async def test_setting_that_cannot_be_saved(demo, tmp_path):
    demo.service.settings = server.Settings(tmp_path / "absent" / "settings.json")
    r = await demo.client.post("/api/setting", json={"spot_size": 3})
    assert r.status == 500 and "carte SD" in (await r.json())["error"]
    assert demo.service.settings.spot_size_m == 1.5  # rien n'a changé


async def test_rc_move_respects_invert_setting(demo, monkeypatch):
    await demo.service.rc_start()
    await demo.client.post("/api/rc/move", json={"forward": 0, "turn": 1})
    normal = demo.world.rc_log[-1]["omega"]
    monkeypatch.setenv("ROBOROCK_PAD_INVERT_TURN", "1")
    await demo.client.post("/api/rc/move", json={"forward": 0, "turn": 1})
    assert normal < 0 < demo.world.rc_log[-1]["omega"]


async def test_rc_move_timeout(demo, monkeypatch):
    await demo.service.rc_start()
    monkeypatch.setattr(server, "RC_MOVE_TIMEOUT_S", 0.01)

    async def slow(*args, **kwargs):
        await asyncio.sleep(1)

    monkeypatch.setattr(demo.service, "rc_move", slow)
    r = await demo.client.post("/api/rc/move", json={"forward": 1})
    assert r.status == 504 and "lentement" in (await r.json())["error"]


async def test_state_after_commands(demo):
    await demo.client.post("/api/action", json={"action": "start"})
    await refresh(demo)
    data = await (await demo.client.get("/api/state")).json()
    assert data["status"]["family"] == "cleaning"


# ------------------------------------------------------------ manette


async def test_gamepad_is_reported_and_stopped(aiohttp_client, fast, tmp_path, monkeypatch):
    monkeypatch.setattr(gamepad, "evdev", None)  # pas de lecteur : le module ne fait qu'exposer son état
    app = server.make_app(make_opts(tmp_path, demo=True, no_gamepad=False))
    client = await aiohttp_client(app)
    data = await (await client.get("/api/state")).json()
    assert data["gamepad"] == {"available": False, "connected": False, "name": None, "driving": False}
    pad = app[server.GAMEPAD]
    stopped = []
    original = pad.stop

    async def spy_stop():
        stopped.append(1)
        await original()

    pad.stop = spy_stop
    await client.close()
    assert stopped == [1]


# ------------------------------------------------------------ lancement


def test_main(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(
        server.web, "run_app", lambda app, host, port, print: seen.update(app=app, host=host, port=port)
    )
    monkeypatch.setattr(server.logging, "basicConfig", lambda **kw: seen.update(level=kw["level"]))
    data_dir = tmp_path / "nouveau"
    monkeypatch.setattr(
        sys, "argv", ["server", "--demo", "--port", "9000", "--data-dir", str(data_dir), "--no-gamepad", "--debug"]
    )
    server.main()
    assert seen["port"] == 9000 and seen["host"] == "0.0.0.0"
    assert data_dir.is_dir()
    opts = seen["app"][server.OPTIONS]
    assert opts.demo and opts.no_gamepad
    assert seen["level"] == logging.DEBUG


def test_main_defaults_from_environment(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(server.web, "run_app", lambda app, host, port, print: seen.update(app=app, port=port))
    monkeypatch.setattr(server.logging, "basicConfig", lambda **kw: seen.update(level=kw["level"]))
    monkeypatch.setenv("ROBOROCK_WEB_PORT", "8123")
    monkeypatch.setenv("ROBOROCK_WEB_DATA", str(tmp_path))
    monkeypatch.setenv("ROBOROCK_ROBOT_NAME", "Roborock S7")
    monkeypatch.setenv("ROBOROCK_WEB_PATH", "/robot")
    monkeypatch.setattr(sys, "argv", ["server"])
    server.main()
    opts = seen["app"][server.OPTIONS]
    assert seen["port"] == 8123 and opts.robot == "Roborock S7" and opts.data_dir == tmp_path
    assert opts.base_path == "/robot"
    assert not opts.demo and seen["level"] == logging.INFO


async def test_regression_phone_keeps_an_old_page_after_an_update(aiohttp_client, tmp_path, monkeypatch):
    """Vu sur le téléphone de Romain : après une mise à jour, le navigateur gardait l'ancien app.js
    en cache (« Action inconnue : spot »). La page doit pointer vers des fichiers dont l'adresse
    change avec leur contenu, et dire sa version pour que la page ouverte se recharge seule."""
    static = tmp_path / "static"
    static.mkdir()
    for name in ("index.html", "app.js", "style.css"):
        (static / name).write_bytes((server.STATIC / name).read_bytes())
    monkeypatch.setattr(server, "STATIC", static)

    async def page(app):
        client = await aiohttp_client(app)
        html = await (await client.get("/")).text()
        state = await (await client.get("/api/state")).json()
        return html, state["version"]

    html, version = await page(server.make_app(make_opts(tmp_path)))
    assert f'"static/app.js?v={version}"' in html and f'"static/style.css?v={version}"' in html
    assert f'<meta name="app-version" content="{version}">' in html
    (static / "app.js").write_text("// nouvelle version", encoding="utf-8")
    html2, version2 = await page(server.make_app(make_opts(tmp_path)))
    assert version2 != version and f"app.js?v={version2}" in html2


@pytest.mark.parametrize("given", ["/robot", "robot/", "/robot/"])
async def test_page_under_a_path(aiohttp_client, tmp_path, given):
    """La page peut vivre sous un chemin (http://pi:8080/robot/) : la racine ne sert alors plus rien."""
    client = await aiohttp_client(server.make_app(make_opts(tmp_path, base_path=given)))
    r = await client.get("/robot/")
    assert r.status == 200 and "Robot aspirateur" in await r.text()
    r = await client.get("/robot", allow_redirects=False)
    assert r.status == 301 and r.headers["Location"] == "/robot/"
    assert (await client.get("/robot/static/app.js")).status == 200
    assert (await (await client.get("/robot/api/state")).json())["setup_needed"] is True
    assert (await client.get("/")).status == 404
    assert (await client.get("/api/state")).status == 404


@pytest.mark.parametrize("given, prefix", [("/", ""), ("", ""), ("//", ""), ("/a/b/", "/a/b")])
def test_base_path_is_normalized(given, prefix):
    assert server.normalize_base_path(given) == prefix
