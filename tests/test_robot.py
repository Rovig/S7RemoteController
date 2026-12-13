"""Service robot : état partagé, commandes, télécommande, résistance aux pannes."""

import asyncio
import logging
from types import SimpleNamespace

import pytest
from helpers import refresh, swallow_cancellation_once, wait_for
from roborock.data.v1 import RoborockStateCode as S
from roborock.data.v1.v1_code_mappings import RoborockErrorCode, RoborockInCleaning

from app import robot
from app.demo import ROOMS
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
        {"code": 101, "label": "Silencieux"},
        {"code": 110, "label": "Strange mode"},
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
    st = demo.service._device.v1_properties.status
    st.state, st.in_cleaning = S.paused, RoborockInCleaning.zone_clean_not_complete
    await demo.service.action("start")
    assert commands(demo.sent)[-1] == "resume_zoned_clean"
    st.state, st.in_cleaning = S.charging, RoborockInCleaning.complete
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


async def test_clean_here(demo):
    """« Aspirer ici » : nettoyage localisé autour du robot."""
    await demo.service.action("spot")
    assert commands(demo.sent)[-1] == "app_spot"
    await refresh(demo)
    assert demo.service.family() == "spot"


async def test_clean_here_leaves_remote_control_first(demo):
    """En télécommande le robot n'aspire pas : il faut en sortir avant le nettoyage localisé."""
    await demo.service.rc_start()
    await demo.service.action("spot")
    assert commands(demo.sent)[-2:] == ["app_rc_end", "app_spot"]
    assert not demo.service.rc_active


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
    assert not demo.service.rc_active and demo.world.sim.status.state == S.idle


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
        raise RobotError("non")

    monkeypatch.setattr(demo.service, "rc_end", failing_end)
    await demo.service.action("start")  # la sortie échoue : on lance quand même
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
    assert not demo.service.rc_active and demo.world.sim.status.state == S.idle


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
