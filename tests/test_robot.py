"""Service robot : état partagé, commandes, télécommande, résistance aux pannes."""

import asyncio
import logging
from types import SimpleNamespace

import pytest
from helpers import refresh, swallow_cancellation_once, wait_for
from roborock.data.v1 import RoborockStateCode as S
from roborock.data.v1.v1_code_mappings import RoborockErrorCode

from app import robot, voice
from app.demo import ROOMS, cell_to_mm
from app.robot import RobotError, RobotService, _enum_name


def commands(sent):
    return [c for c, _ in sent]


# ------------------------------------------------------------------ état


def test_snapshot_before_connection():
    svc = RobotService(user_params=None)
    snap = svc.snapshot()
    assert snap["ready"] is False and snap["robot"] is None
    assert snap["message"] == "Connexion au robot…"
    assert svc.family() is None
    assert svc.map_png is None


async def test_snapshot_when_ready(demo):
    snap = demo.service.snapshot()
    assert snap["ready"] and snap["demo"]
    assert snap["robot"]["name"] == "Roborock S7 (démo)"
    st = snap["status"]
    assert st["family"] == "docked" and st["label"] == "En charge"
    assert st["battery"] == 86 and st["mop_attached"] is True and st["error"] is None
    assert [r["name"] for r in snap["rooms"]] == list(ROOMS.values())
    assert snap["map"]["version"].endswith("-1") and snap["map"]["rooms"]
    labels = [o["label"] for o in snap["options"]["fan"]]
    assert "Équilibré" in labels and "Personnalisé" not in labels
    assert {c["key"] for c in snap["consumables"]} == {"main_brush", "side_brush", "filter", "sensor"}


async def test_snapshot_status_details(demo):
    st = demo.service._device.v1_properties.status
    st.error_code = RoborockErrorCode.main_brush_jammed
    st.water_box_status = None
    st.state = S.idle
    snap = demo.service.snapshot()["status"]
    assert snap["family"] == "error"
    assert snap["error_label"] == "La brosse principale est bloquée"
    assert snap["mop_attached"] is None
    st.error_code = RoborockErrorCode.compass_error  # pas de traduction : libellé lisible quand même
    assert demo.service.snapshot()["status"]["error_label"] == "Compass error"


@pytest.mark.parametrize(
    "state, family",
    [
        (S.segment_cleaning, "cleaning"),
        (S.returning_home, "returning"),
        (S.charging, "docked"),
        (S.paused, "paused"),
        (S.error, "error"),
        (S.idle, "idle"),
        (S.remote_control_active, "remote"),
        (S.spot_cleaning, "spot"),
    ],
)
async def test_families(demo, state, family):
    demo.service._device.v1_properties.status.state = state
    assert demo.service.family() == family


async def test_remote_label_while_driving(demo):
    demo.service.rc_active = True
    assert demo.service.snapshot()["status"]["label"] == "Télécommande"


async def test_rooms_without_map_come_from_room_list(demo):
    demo.service._map = None
    rooms = demo.service.snapshot()["rooms"]
    assert {r["name"] for r in rooms} == set(ROOMS.values())
    props = demo.service._device.v1_properties
    props.rooms.rooms = [SimpleNamespace(segment_id=30, raw_name=None)]
    assert demo.service.snapshot()["rooms"] == [{"id": 30, "name": "Pièce 30"}]


def test_options_are_filtered_and_deduplicated():
    opt = lambda value, code: SimpleNamespace(value=value, code=code)  # noqa: E731
    st = SimpleNamespace(fan=[opt("quiet", 101), opt("custom", 106), opt("quiet", 101), opt("strange_mode", 110)])
    assert RobotService._options(st, "fan", {"quiet": "Silencieux"}) == [
        {"code": 101, "value": "quiet", "label": "Silencieux"},
        {"code": 110, "value": "strange_mode", "label": "Strange mode"},
    ]


def test_consumables_percent_and_hours():
    c = robot.v1_containers
    cons = SimpleNamespace(
        main_brush_time_left=c.MAIN_BRUSH_REPLACE_TIME // 2,
        side_brush_time_left=-10,  # dépassé : affiché à 0
        filter_time_left=None,  # inconnu : masqué
        sensor_time_left=3600,
    )
    out = {x["key"]: x for x in RobotService._consumables(cons)}
    assert out["main_brush"]["percent"] == 50
    assert out["side_brush"]["percent"] == 0 and out["side_brush"]["hours_left"] == 0
    assert "filter" not in out
    assert out["sensor"]["hours_left"] == 1


def test_enum_name():
    assert _enum_name(None) is None
    assert _enum_name(S.idle) == "idle"
    assert _enum_name(7) == "7"


# ------------------------------------------------------------- commandes


async def test_start_pause_resume_segment(demo):
    await demo.service.action("clean_rooms", rooms=[17, 20])
    assert demo.world.target_rooms == [17, 20]
    await refresh(demo)
    await demo.service.action("pause")
    await refresh(demo)
    assert demo.service.family() == "paused"
    await demo.service.action("start")
    assert commands(demo.sent)[-1] == "resume_segment_clean"
    assert demo.world.sim.status.state == S.segment_cleaning


async def test_resume_zone_and_plain_start(demo):
    await demo.service.action("clean_zone", zone=[80, 80, 240, 200])
    await demo.service.action("pause")
    await demo.service.action("start")
    assert commands(demo.sent)[-1] == "resume_zoned_clean"
    assert demo.world.sim.status.state == S.zoned_cleaning
    demo.world.sim.status.state = S.charging
    await demo.service.action("start")
    assert commands(demo.sent)[-1] == "app_start"
    assert demo.world.sim.status.state == S.cleaning


@pytest.mark.parametrize(
    "action, command",
    [("pause", "app_pause"), ("stop", "app_stop"), ("home", "app_charge"), ("locate", "find_me")],
)
async def test_simple_actions(demo, action, command):
    await demo.service.action(action)
    assert commands(demo.sent)[-1] == command


def zone_around(cell, side_m):
    x, y = cell_to_mm(cell[0], cell[1])
    half = side_m * 500
    return [x - half, y - half, x + half, y + half, 1]


async def test_clean_here_cleans_a_square_around_the_robot(demo):
    """« Aspirer ici » : une zone carrée autour du robot, de la taille choisie dans les réglages."""
    demo.world.robot = (60, 50, 90)
    await demo.service.action("clean_here")
    assert demo.sent[-1] == ("app_zoned_clean", [zone_around((60, 50), 1.5)])
    assert demo.world.sim.status.state == S.zoned_cleaning
    assert demo.service.family() == "cleaning"


async def test_clean_here_uses_the_chosen_size(demo):
    demo.service.settings.set_spot_size(3)
    demo.world.robot = (60, 50, 90)
    await demo.service.action("clean_here")
    assert demo.sent[-1][1] == [zone_around((60, 50), 3)]


async def test_regression_clean_here_after_driving_really_starts(demo):
    """Bug vu sur le vrai S7 : « Aspirer ici » juste après le pilotage ne faisait rien, sans erreur.

    Le robot annonce encore la télécommande juste après en être sorti et ignore alors les ordres
    de nettoyage (voir DemoWorld._unless_driving) : il faut attendre qu'il en soit vraiment sorti.
    """
    await demo.service.rc_start()
    await demo.service.rc_move(0.29, 0, 600)  # le robot a roulé : la carte en cache est périmée
    where = demo.world.robot
    await demo.service.action("clean_here")
    assert commands(demo.sent)[-2:] == ["app_rc_end", "app_zoned_clean"]
    assert demo.world.sim.status.state == S.zoned_cleaning
    assert demo.sent[-1][1] == [zone_around(where, 1.5)]  # autour de sa position actuelle
    assert not demo.service.rc_active


async def test_clean_here_needs_the_robot_position(demo, monkeypatch):
    async def no_map():
        raise RuntimeError("cloud")

    monkeypatch.setattr(demo.service._device.v1_properties.map_content, "refresh", no_map)
    demo.service._map = None
    with pytest.raises(RobotError, match="Position du robot inconnue"):
        await demo.service.action("clean_here")


async def test_robot_stuck_in_remote_mode_is_reported(demo):
    await demo.service.rc_start()
    demo.world.sim.custom_handlers["app_rc_end"] = lambda params: "ok"  # le robot ne sort pas
    with pytest.raises(RobotError, match="resté en mode télécommande"):
        await demo.service.action("clean_here")
    assert "app_zoned_clean" not in commands(demo.sent)


@pytest.mark.parametrize(
    "action, command, rooms",
    [("start", "app_start", None), ("clean_rooms", "app_segment_clean", [16]), ("clean_here", "app_zoned_clean", None)],
)
async def test_an_ignored_order_is_never_silent(demo, action, command, rooms):
    """Le robot répond « ok » mais ne part pas : la page doit le dire."""
    demo.world.sim.custom_handlers[command] = lambda params: "ok"
    with pytest.raises(RobotError, match=r"n'a pas démarré \(il est : en charge\)"):
        await demo.service.action(action, rooms=rooms)


async def test_clean_zone_drawn_on_the_plan(demo):
    m = demo.service._map
    k = m.frame.scale
    # rectangle de 40 × 30 cellules (2 m × 1,5 m) tracé de bas en haut : l'ordre des coins est indifférent
    await demo.service.action("clean_zone", zone=[60 * k, 50 * k, 20 * k, 20 * k], repeat=2)
    (ax, ay), (bx, by) = cell_to_mm(20, 50), cell_to_mm(60, 20)
    assert demo.sent[-1] == ("app_zoned_clean", [[ax, ay, bx, by, 2]])
    assert demo.world.sim.status.state == S.zoned_cleaning


@pytest.mark.parametrize(
    "zone, message",
    [([0, 0, 10, 10], "trop petite"), ([0, 0, 4000, 4000], "trop grande"), ("ici", "invalide")],
)
async def test_clean_zone_errors(demo, zone, message):
    with pytest.raises(RobotError, match=message):
        await demo.service.action("clean_zone", zone=zone)


async def test_clean_zone_needs_the_plan(demo):
    demo.service._map = None
    with pytest.raises(RobotError, match="plan n'est pas encore disponible"):
        await demo.service.action("clean_zone", zone=[0, 0, 100, 100])


async def test_vacuum_only_turns_the_water_off_then_starts(demo):
    await demo.service.action("vacuum_only")
    assert demo.sent[-2:] == [("set_water_box_custom_mode", [200]), ("app_start", None)]
    assert demo.world.sim.status.water_box_mode == 200 and demo.world.sim.status.state == S.cleaning


async def test_vacuum_only_for_chosen_rooms_with_water_already_off(demo):
    demo.world.sim.status.water_box_mode = 200
    await refresh(demo)
    await demo.service.action("vacuum_only", rooms=[17], repeat=2)
    assert commands(demo.sent) == ["app_segment_clean"]  # l'eau était déjà coupée


async def test_vacuum_only_needs_a_water_off_setting(demo, monkeypatch):
    st = demo.service._device.v1_properties.status
    monkeypatch.setattr(type(st), "water_mode_options", property(lambda self: []))
    with pytest.raises(RobotError, match="couper l'eau"):
        await demo.service.action("vacuum_only")


async def test_clean_rooms_twice_and_clamped(demo):
    await demo.service.action("clean_rooms", rooms=["16"], repeat=2)
    assert demo.sent[-1] == ("app_segment_clean", [{"segments": [16], "repeat": 2}])
    await demo.service.action("clean_rooms", rooms=[16], repeat=9)
    assert demo.sent[-1][1][0]["repeat"] == 3


async def test_clean_rooms_errors(demo, monkeypatch):
    with pytest.raises(RobotError, match="au moins une pièce"):
        await demo.service.action("clean_rooms", rooms=[])

    async def boom(segments):
        raise RuntimeError("non")

    monkeypatch.setattr(demo.service._device.v1_properties.rooms, "clean_segments", boom)
    with pytest.raises(RobotError, match="refusé"):
        await demo.service.action("clean_rooms", rooms=[16])


async def test_unknown_action(demo):
    with pytest.raises(RobotError, match="Action inconnue"):
        await demo.service.action("dance")


async def test_actions_need_an_online_robot(demo):
    demo.service.online = False
    for call in (demo.service.action("start"), demo.service.rc_start(), demo.service.set_option("fan", 101)):
        with pytest.raises(RobotError, match="pas joignable"):
            await call


async def test_robot_refusal_becomes_a_readable_error(demo):
    demo.service.rc_active = True  # le robot, lui, n'est pas en télécommande : il refuse
    with pytest.raises(RobotError, match="refusé"):
        await demo.service.rc_move(0.1, 0, 600)


@pytest.mark.parametrize(
    "kind, code, field", [("fan", 104, "fan_power"), ("water", 203, "water_box_mode"), ("mop_route", 301, "mop_mode")]
)
async def test_set_option(demo, kind, code, field):
    await demo.service.set_option(kind, code)
    assert getattr(demo.world.sim.status, field) == code
    assert demo.service.snapshot()["status"][kind] == code


async def test_set_unknown_option(demo):
    with pytest.raises(RobotError, match="Réglage inconnu"):
        await demo.service.set_option("color", 1)


# ---------------------------------------------------------- télécommande


async def test_remote_control_cycle(demo):
    await demo.service.action("rc_start")
    assert demo.service.rc_active and demo.world.sim.status.state == S.remote_control_active
    await demo.service.action("rc_start")  # déjà actif : rien de plus
    assert commands(demo.sent).count("app_rc_start") == 1
    await demo.service.rc_move(1.0, -1.234, 600)
    await demo.service.rc_move(-1.0, 0, 600)
    moves = [p[0] for c, p in demo.sent if c == "app_rc_move"]
    assert moves[0] == {"omega": -1.23, "velocity": 0.29, "duration": 600, "seqnum": 1}
    assert moves[1]["velocity"] == -0.29 and moves[1]["seqnum"] == 2
    await demo.service.action("rc_end")
    assert not demo.service.rc_active
    await refresh(demo)  # le robot met un relevé à quitter la télécommande
    assert demo.world.sim.status.state == S.idle


async def test_remote_start_pauses_a_running_clean(demo):
    await demo.service.action("start")
    await refresh(demo)
    await demo.service.rc_start()
    assert commands(demo.sent)[-2:] == ["app_pause", "app_rc_start"]


async def test_move_when_not_driving(demo):
    await demo.service.rc_move(0.2, 0, 600)  # manette : ignoré sans bruit
    assert "app_rc_move" not in commands(demo.sent)
    with pytest.raises(RobotError, match="plus en mode télécommande"):
        await demo.service.rc_move(0.2, 0, 600, strict=True)  # page : erreur affichée


async def test_only_real_moves_count_as_activity(demo):
    await demo.service.rc_start()
    before = demo.service._rc_activity
    await demo.service.rc_move(0, 0, 100)
    assert demo.service._rc_activity == before
    await demo.service.rc_move(0.1, 0, 600)
    assert demo.service._rc_activity > before


async def test_other_actions_leave_remote_control_first(demo, monkeypatch):
    await demo.service.rc_start()
    await demo.service.action("home")
    assert commands(demo.sent)[-2:] == ["app_rc_end", "app_charge"]
    await demo.service.rc_start()

    async def failing_end():
        demo.service.rc_active = False
        raise RobotError("non")

    monkeypatch.setattr(demo.service, "rc_end", failing_end)
    with pytest.raises(RobotError, match="resté en mode télécommande"):  # le robot y est toujours
        await demo.service.action("start")
    demo.service.rc_active = True
    demo.world.sim.status.state = S.idle  # déjà sorti tout seul : la sortie ratée ne gêne pas
    await demo.service.action("start")
    assert commands(demo.sent)[-1] == "app_start"


async def test_rc_end_is_sent_even_when_not_driving(demo):
    """« Arrêter le pilotage » prévient toujours le robot, au cas où on se serait désynchronisés."""
    await demo.service.action("rc_end")
    assert commands(demo.sent) == ["app_rc_end"]


async def test_rc_end_marks_inactive_even_if_robot_refuses(demo, monkeypatch):
    demo.service.rc_active = True

    async def boom(cmd, params=None):
        raise RuntimeError("perdu")

    monkeypatch.setattr(demo.service._device.v1_properties.command, "send", boom)
    with pytest.raises(RobotError):
        await demo.service.rc_end()
    assert not demo.service.rc_active


async def test_robot_leaving_remote_mode_is_noticed(demo, monkeypatch):
    await demo.service.rc_start()
    demo.world.sim.status.state = S.idle  # quitté depuis l'application Roborock, par exemple
    await refresh(demo)
    assert demo.service.rc_active  # délai de grâce : le robot met un peu de temps à changer d'état
    monkeypatch.setattr(robot, "RC_SYNC_GRACE_S", 0)
    await refresh(demo)
    assert not demo.service.rc_active


async def test_forgotten_remote_control_switches_off(demo, monkeypatch):
    monkeypatch.setattr(robot, "RC_IDLE_EXIT_S", 0)
    await demo.service.rc_start()
    await refresh(demo)
    assert not demo.service.rc_active and commands(demo.sent)[-1] == "app_rc_end"


async def test_forgotten_remote_control_when_robot_does_not_answer(demo, monkeypatch):
    monkeypatch.setattr(robot, "RC_IDLE_EXIT_S", 0)
    await demo.service.rc_start()

    async def failing_end():
        raise RobotError("non")

    monkeypatch.setattr(demo.service, "rc_end", failing_end)
    await refresh(demo)
    assert not demo.service.rc_active


# ---------------------------------------------------------- cycle et pannes


async def test_offline_robot_keeps_plan_and_rooms(demo, monkeypatch):
    props = demo.service._device.v1_properties

    async def boom():
        raise TimeoutError

    monkeypatch.setattr(props.status, "refresh", boom)
    await refresh(demo)
    snap = demo.service.snapshot()
    assert not snap["ready"] and snap["status"] is None
    assert "ne répond pas" in snap["message"]
    assert snap["map"] and len(snap["rooms"]) == len(ROOMS)
    assert demo.service._next_delay() == robot.STATUS_RETRY_S
    assert demo.service._map_delay() == robot.MAP_IDLE_S and demo.service.family() is None
    monkeypatch.undo()
    await refresh(demo)
    assert demo.service.snapshot()["ready"]


async def test_delays_follow_activity(demo, monkeypatch):
    delays = {"STATUS_ACTIVE_S": 3, "STATUS_IDLE_S": 10, "MAP_ACTIVE_S": 6, "MAP_IDLE_S": 300, "MAP_REMOTE_S": 4}
    for name, value in delays.items():
        monkeypatch.setattr(robot, name, value)
    st = demo.service._device.v1_properties.status
    st.state = S.charging
    assert (demo.service._next_delay(), demo.service._map_delay()) == (10, 300)
    st.state = S.segment_cleaning
    assert (demo.service._next_delay(), demo.service._map_delay()) == (3, 6)
    demo.service.rc_active = True
    assert demo.service._map_delay() == 4


async def test_map_updates_only_when_it_changes(demo, monkeypatch):
    svc = demo.service
    version = svc.map_version
    await refresh(demo)
    assert svc.map_version == version  # même carte : pas de nouvelle version
    demo.world.robot = (30, 30, 0)
    await refresh(demo)
    assert svc.map_version != version
    assert svc.snapshot()["map"]["robot"]["x"] == pytest.approx(30 * 4, abs=4)


async def test_map_errors_keep_the_previous_map(demo, monkeypatch):
    svc, props = demo.service, demo.service._device.v1_properties
    version, png = svc.map_version, svc.map_png

    async def boom():
        raise RuntimeError("cloud")

    monkeypatch.setattr(props.map_content, "refresh", boom)
    await refresh(demo)
    monkeypatch.undo()
    demo.world.robot = (30, 30, 0)
    monkeypatch.setattr(svc._renderer, "render", lambda raw, names: (_ for _ in ()).throw(ValueError("Carte vide")))
    await refresh(demo)
    assert (svc.map_version, svc.map_png) == (version, png)


async def test_empty_map_answer_is_ignored(demo, monkeypatch):
    props = demo.service._device.v1_properties

    async def empty():
        props.map_content.raw_api_response = None

    version = demo.service.map_version
    monkeypatch.setattr(props.map_content, "refresh", empty)
    await refresh(demo)
    assert demo.service.map_version == version


async def test_room_names_change_rerenders_the_map(demo, monkeypatch):
    svc = demo.service
    rooms = svc._device.v1_properties.rooms

    async def renamed():
        rooms.rooms = [SimpleNamespace(segment_id=16, raw_name="Séjour")]

    monkeypatch.setattr(rooms, "refresh", renamed)
    await refresh(demo, slow=True)
    assert svc.snapshot()["map"]["rooms"][0]["name"] == "Séjour"


async def test_unchanged_room_names_do_not_rerender(demo, monkeypatch):
    svc = demo.service
    await refresh(demo, slow=True)
    raw = svc._map_raw
    await refresh(demo, slow=True)
    assert svc._map_raw is raw  # mêmes noms : la carte en cache reste valable


async def test_slow_refresh_survives_errors(demo, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    props = demo.service._device.v1_properties

    async def boom():
        raise RuntimeError("cloud")

    monkeypatch.setattr(props.consumables, "refresh", boom)
    monkeypatch.setattr(props.rooms, "refresh", boom)
    await refresh(demo, slow=True)
    assert "Consommables indisponibles" in caplog.text and "Liste des pièces indisponible" in caplog.text
    assert demo.service.snapshot()["ready"]


async def test_cache_flush(demo, caplog):
    flushed = []

    class Cache:
        async def flush(self):
            flushed.append(1)

    demo.service._cache = Cache()
    await demo.service._flush_cache()
    assert flushed == [1]

    class BrokenCache:
        async def flush(self):
            raise OSError("disque plein")

    demo.service._cache = BrokenCache()
    await demo.service._flush_cache()  # pas d'exception : juste un avertissement
    assert "Écriture du cache impossible" in caplog.text
    demo.service._cache = object()  # cache sans flush : rien à faire
    await demo.service._flush_cache()


async def test_plan_follows_the_robot_without_any_command(demo):
    """La boucle relève état et carte d'elle-même : le robot bouge, la page le voit."""
    version = demo.service.map_version
    await demo.service.start()
    demo.world.robot = (30, 30, 0)
    assert await wait_for(lambda: demo.service.map_version != version, 2)


async def test_stop_works_even_if_the_library_swallows_the_cancellation(demo, monkeypatch):
    """Régression : sans drapeau d'arrêt, la boucle repartait et `systemctl restart` restait bloqué."""
    status = demo.service._device.v1_properties.status
    call, state = swallow_cancellation_once(status.refresh)
    monkeypatch.setattr(status, "refresh", call)
    await demo.service.start()
    await state["entered"].wait()
    async with asyncio.timeout(1):
        await demo.service.stop()
    assert state["swallowed"] and demo.service._task.done()


async def test_stop_gives_up_after_a_bounded_wait(demo, monkeypatch):
    """Un appel bloqué dans la bibliothèque ne doit pas empêcher l'arrêt du service."""
    monkeypatch.setattr(robot, "STOP_TIMEOUT_S", 0.05)
    status = demo.service._device.v1_properties.status
    release = asyncio.Event()

    async def stuck():
        while not release.is_set():
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                pass  # ignore toutes les annulations

    monkeypatch.setattr(status, "refresh", stuck)
    await demo.service.start()
    await asyncio.sleep(0.01)
    async with asyncio.timeout(1):
        await demo.service.stop()
    assert not demo.service._task.done()
    release.set()  # libère la tâche pour finir proprement le test
    demo.service._task.cancel()
    await asyncio.wait({demo.service._task}, timeout=1)


async def test_with_timeout():
    assert await robot.with_timeout(asyncio.sleep(0, result=42), 1) == 42
    inner = asyncio.ensure_future(asyncio.sleep(10))
    with pytest.raises(TimeoutError):
        await robot.with_timeout(inner, 0.01)
    await asyncio.sleep(0)
    assert inner.cancelled()  # rien ne reste en arrière-plan
    with pytest.raises(ValueError):
        await robot.with_timeout(asyncio.ensure_future(_raise(ValueError("x"))), 1)


async def _raise(err):
    raise err


async def test_with_timeout_lets_the_caller_be_cancelled():
    inner = asyncio.ensure_future(asyncio.sleep(10))
    outer = asyncio.ensure_future(robot.with_timeout(inner, 10))
    await asyncio.sleep(0.01)
    outer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await outer
    await asyncio.sleep(0)
    assert inner.cancelled()


async def test_loop_wakes_up_after_a_command(demo, monkeypatch):
    """Après une commande, la page voit le nouvel état sans attendre le prochain relevé."""
    monkeypatch.setattr(robot, "STATUS_IDLE_S", 60)
    monkeypatch.setattr(robot, "STATUS_ACTIVE_S", 60)
    await demo.service.start()  # la vraie boucle, avec de longs délais
    await asyncio.sleep(0.1)
    await demo.service.action("start")
    assert await wait_for(lambda: demo.service.family() == "cleaning", 2)


# ---------------------------------------------------------------- connexion


class FakeManager:
    def __init__(self, devices):
        self.devices = devices
        self.closed = False

    async def get_devices(self):
        return self.devices

    async def close(self):
        self.closed = True


def fake_device(name, v1=True):
    return SimpleNamespace(
        name=name, v1_properties=object() if v1 else None, product=SimpleNamespace(model="roborock.vacuum.a15")
    )


async def test_connect_retries_until_the_cloud_answers(fast, monkeypatch):
    attempts = []

    async def create(params, cache=None):
        attempts.append(1)
        if len(attempts) < 3:
            raise ConnectionError("pas d'Internet")
        return FakeManager([fake_device("S7")])

    monkeypatch.setattr(robot, "create_device_manager", create)
    svc = RobotService(user_params=None)
    await svc._connect()
    assert len(attempts) == 3 and svc._device.name == "S7"


async def test_connect_picks_the_named_robot(fast, monkeypatch):
    devices = [fake_device("Q7"), fake_device("Mop only", v1=False), fake_device("Roborock S7")]

    async def create(params, cache=None):
        return FakeManager(devices)

    monkeypatch.setattr(robot, "create_device_manager", create)
    svc = RobotService(user_params=None, robot_name="roborock s7")
    await svc._connect()
    assert svc._device.name == "Roborock S7"
    svc = RobotService(user_params=None, robot_name="inconnu")
    await svc._connect()
    assert svc._device.name == "Q7"  # nom introuvable : premier robot compatible


async def test_account_without_robot(fast, monkeypatch):
    async def create(params, cache=None):
        return FakeManager([fake_device("Mop", v1=False)])

    monkeypatch.setattr(robot, "create_device_manager", create)
    svc = RobotService(user_params=None)
    await svc.start()
    assert await wait_for(lambda: "Aucun robot" in svc.message)
    assert svc._task.done() and svc.snapshot()["ready"] is False
    await svc.stop()


async def test_stop_closes_everything(fast, monkeypatch):
    manager = FakeManager([fake_device("S7")])

    async def create(params, cache=None):
        return manager

    monkeypatch.setattr(robot, "create_device_manager", create)
    svc = RobotService(user_params=None)
    await svc._connect()
    await svc.stop()  # sans tâche lancée
    assert manager.closed
    svc2 = RobotService(user_params=None)
    await svc2.stop()  # jamais connecté : rien à fermer


async def test_cleaning_right_after_stopping_the_remote_waits_for_the_robot(demo):
    """« Arrêter le pilotage » puis « Tout nettoyer » aussitôt : le robot n'a pas encore fini d'en sortir."""
    await demo.service.rc_start()
    await demo.service.action("rc_end")  # l'état en cache n'a pas bougé depuis
    await demo.service.action("start")
    assert demo.world.sim.status.state == S.cleaning


# ------------------------------------------------------------ voix et son


async def test_volume_and_voice_are_read_with_the_slow_refresh(demo):
    snap = demo.service.snapshot()
    assert snap["voice"] == {"current": 3, "volume": 70, "install": None}
    assert snap["settings"]["spot_size"] == 1.5


async def test_sound_errors_are_only_logged(demo, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    demo.world.sim.custom_handlers["get_current_sound"] = lambda params: [{"sid_in_use": "?"}]
    await refresh(demo, slow=True)
    assert demo.service.current_voice is None
    demo.world.sim.custom_handlers["get_sound_volume"] = lambda params: (_ for _ in ()).throw(ValueError("non"))
    await refresh(demo, slow=True)
    assert "Voix et volume indisponibles" in caplog.text


async def test_set_volume_plays_a_sound(demo):
    await demo.service.set_volume(130)
    assert demo.sent[-2:] == [("change_sound_volume", [100]), ("test_sound_volume", None)]
    assert demo.service.snapshot()["voice"]["volume"] == 100 and demo.world.sounds_played == 1


async def test_voices_list(demo):
    voices = await demo.service.voices()
    assert voices[1] == {"id": 5, "title": "Français", "lang": "fr"}


async def test_voices_list_unavailable(demo):
    class Down:
        async def voices(self, model):
            raise voice.VoiceError("Liste des voix Roborock injoignable")

    demo.service._voices = Down()
    with pytest.raises(RobotError, match="injoignable"):
        await demo.service.voices()
    with pytest.raises(RobotError, match="injoignable"):
        await demo.service.install_voice(5)


async def test_install_voice_follows_the_robot_progress(demo, monkeypatch):
    monkeypatch.setattr(robot, "STATUS_ACTIVE_S", 3)
    monkeypatch.setattr(robot, "STATUS_IDLE_S", 10)
    await demo.service.install_voice(5)
    params = demo.sent[-1][1]
    assert demo.sent[-1][0] == "dnld_install_sound" and params["sid"] == 5 and params["url"].endswith("/fr.pkg")
    job = demo.service.snapshot()["voice"]["install"]
    assert job == {"id": 5, "title": "Français", "state": "installing", "progress": 0}
    assert demo.service._next_delay() == 3  # relevés rapprochés pendant l'installation
    with pytest.raises(RobotError, match="déjà en cours"):
        await demo.service.install_voice(7)
    await refresh(demo)
    assert demo.service.voice_install["progress"] == 50
    await refresh(demo)
    assert demo.service.voice_install["state"] == "done" and demo.service.current_voice == 5
    assert demo.service._next_delay() == 10
    await refresh(demo)  # terminé : plus rien à suivre
    assert commands(demo.sent).count("get_sound_progress") == 2
    await demo.service.install_voice(3)  # une autre installation est de nouveau possible


async def test_install_voice_unknown(demo):
    with pytest.raises(RobotError, match="pas dans la liste"):
        await demo.service.install_voice(99)


@pytest.mark.parametrize("answer", [[{"state": 4, "progress": 20, "error": 2}], [{"state": 1, "error": 3}]])
async def test_install_voice_failure(demo, answer):
    await demo.service.install_voice(5)
    demo.world.sim.custom_handlers["get_sound_progress"] = lambda params: answer
    await refresh(demo)
    job = demo.service.voice_install
    assert job["state"] == "failed" and "pas pu installer" in job["message"]
    assert demo.service.current_voice == 3


async def test_install_voice_gives_up_after_a_while(demo, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    await demo.service.install_voice(5)
    demo.world.sim.custom_handlers["get_sound_progress"] = lambda params: (_ for _ in ()).throw(ValueError("perdu"))
    await refresh(demo)
    assert demo.service.voice_install["state"] == "installing"
    assert "Progression de la voix indisponible" in caplog.text
    demo.service._voice_deadline = 0
    await refresh(demo)
    assert demo.service.voice_install["state"] == "failed"
    assert "pas fini" in demo.service.voice_install["message"]
