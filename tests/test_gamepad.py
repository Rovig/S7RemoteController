"""Manette : lecture des entrées, sécurité des mouvements, boutons, branchement à chaud."""

import asyncio
from collections import namedtuple
from types import SimpleNamespace

import pytest
from helpers import swallow_cancellation_once, wait_for
from roborock.data.v1 import RoborockStateCode as S

from app import gamepad as gp
from app.robot import RobotError

AbsInfo = namedtuple("AbsInfo", "value min max fuzz flat resolution")
STICK = AbsInfo(0, -32768, 32767, 16, 128, 0)
Event = namedtuple("Event", "type code value")


@pytest.fixture
def fast_pad(monkeypatch):
    monkeypatch.setattr(gp, "TICK_S", 0.01)
    monkeypatch.setattr(gp, "RESCAN_S", 0.01)


def pad_for(service=None):
    pad = gp.GamepadController(service or SimpleNamespace(rc_active=False))
    pad.attach("Manette test", {gp.ABS_X: STICK, gp.ABS_Y: STICK, gp.ABS_RX: STICK})
    return pad


def queued(pad):
    out = []
    while not pad._queue.empty():
        out.append(pad._queue.get_nowait())
    return out


# ---------------------------------------------------------------- calcul


def test_event_codes_match_the_linux_kernel():
    ecodes = pytest.importorskip("evdev.ecodes")
    for name in (
        "EV_KEY",
        "EV_ABS",
        "ABS_X",
        "ABS_Y",
        "ABS_RX",
        "ABS_HAT0X",
        "ABS_HAT0Y",
        "BTN_SOUTH",
        "BTN_EAST",
        "BTN_NORTH",
        "BTN_WEST",
        "BTN_TL",
        "BTN_TR",
        "BTN_TL2",
        "BTN_TR2",
        "BTN_START",
        "BTN_DPAD_UP",
        "BTN_DPAD_DOWN",
        "BTN_DPAD_LEFT",
        "BTN_DPAD_RIGHT",
    ):
        assert getattr(gp, name) == getattr(ecodes, name), name


def test_to_motion():
    v, w = gp.to_motion(1, 0, fast=False)
    assert v == pytest.approx(gp.MAX_SPEED * gp.NORMAL_FACTOR) and w == 0
    assert gp.to_motion(1, 0, fast=True)[0] == pytest.approx(gp.MAX_SPEED)
    assert gp.to_motion(-5, 0, fast=True)[0] == pytest.approx(-gp.MAX_SPEED)  # borné
    assert gp.to_motion(0, 1, fast=False)[1] == pytest.approx(-gp.TURN_NORMAL)  # à droite = horaire
    assert gp.to_motion(0, 1, fast=True, invert_turn=True)[1] == pytest.approx(gp.TURN_FAST)
    assert gp.to_motion(0.01, 0.01, fast=False) == (0.0, 0.0)  # micro-mouvements ignorés
    small = gp.to_motion(0.3, 0, fast=False)[0]
    assert 0 < small < 0.3 * gp.MAX_SPEED * gp.NORMAL_FACTOR  # courbe : plus fin à faible vitesse


@pytest.mark.parametrize("value, expected", [("1", True), ("oui", True), ("true", True), ("0", False), ("", False)])
def test_invert_turn_setting(monkeypatch, value, expected):
    monkeypatch.setenv("ROBOROCK_PAD_INVERT_TURN", value)
    assert gp.invert_turn_setting() is expected


def test_normalize():
    pad = pad_for()
    assert pad._normalize(gp.ABS_X, 0) == 0  # centre
    assert pad._normalize(gp.ABS_X, 2000) == 0  # zone morte
    assert pad._normalize(gp.ABS_X, 32767) == pytest.approx(1)
    assert pad._normalize(gp.ABS_X, -40000) == pytest.approx(-1)  # au-delà : borné
    assert pad._normalize(gp.ABS_HAT0X, -1) == -1 and pad._normalize(gp.ABS_HAT0Y, 3) == 1
    assert pad._normalize(gp.ABS_Y, 0) == 0
    pad._absinfo[gp.ABS_RX] = AbsInfo(0, 5, 5, 0, 0, 0)
    assert pad._normalize(gp.ABS_RX, 5) == 0  # axe mal décrit
    pad._absinfo.pop(gp.ABS_RX)
    assert pad._normalize(gp.ABS_RX, 100) == 0  # axe inconnu
    unsigned = gp.GamepadController(None)
    unsigned._absinfo = {gp.ABS_X: AbsInfo(0, 0, 255, 0, 0, 0)}
    assert unsigned._normalize(gp.ABS_X, 128) == 0 and unsigned._normalize(gp.ABS_X, 255) == pytest.approx(1)


def test_handle_event_and_motion():
    pad = pad_for()
    pad.handle_event(gp.EV_ABS, gp.ABS_Y, -32768)  # joystick poussé vers le haut
    assert pad.motion()[0] > 0
    pad.handle_event(gp.EV_ABS, gp.ABS_Y, 0)
    pad.handle_event(gp.EV_ABS, gp.ABS_RX, 32767)  # joystick droit : tourner
    assert pad.motion() == (0.0, pytest.approx(-gp.TURN_NORMAL))
    pad.handle_event(gp.EV_ABS, gp.ABS_RX, 0)
    pad.handle_event(gp.EV_ABS, 0x05, 255)  # axe non utilisé (gâchette) : ignoré
    pad.handle_event(0x04, 0, 0)  # autre type d'évènement : ignoré
    assert pad.motion() == (0.0, 0.0)


def test_dpad_buttons_and_hat():
    pad = pad_for()
    pad.handle_event(gp.EV_KEY, gp.BTN_DPAD_UP, 1)
    pad.handle_event(gp.EV_KEY, gp.BTN_DPAD_LEFT, 1)
    v, w = pad.motion()
    assert v > 0 and w > 0  # avance en tournant à gauche
    pad.handle_event(gp.EV_KEY, gp.BTN_DPAD_UP, 0)
    pad.handle_event(gp.EV_KEY, gp.BTN_DPAD_LEFT, 0)
    assert pad.motion() == (0.0, 0.0)
    pad.handle_event(gp.EV_ABS, gp.ABS_HAT0Y, 1)  # croix « chapeau » vers le bas : recule
    assert pad.motion()[0] < 0


def test_boost_buttons():
    pad = pad_for()
    pad.handle_event(gp.EV_ABS, gp.ABS_Y, -32768)
    slow = pad.motion()[0]
    pad.handle_event(gp.EV_KEY, gp.BTN_TR, 1)
    assert pad.motion()[0] > slow
    pad.handle_event(gp.EV_KEY, gp.BTN_TR, 2)  # répétition automatique : ignorée
    pad.handle_event(gp.EV_KEY, gp.BTN_TR, 0)
    assert pad.motion()[0] == slow


def test_buttons_are_queued_on_press_only():
    pad = pad_for()
    for code in (gp.BTN_SOUTH, gp.BTN_EAST, gp.BTN_NORTH, gp.BTN_WEST, gp.BTN_START):
        pad.handle_event(gp.EV_KEY, code, 1)
        pad.handle_event(gp.EV_KEY, code, 0)
    pad.handle_event(gp.EV_KEY, 0x13A, 1)  # Select : rien
    assert queued(pad) == ["toggle", "exit", "home", "locate", "clean"]


def test_attach_detach_and_snapshot():
    pad = pad_for(SimpleNamespace(rc_active=True))
    pad.handle_event(gp.EV_ABS, gp.ABS_Y, -32768)
    assert pad.snapshot() == {
        "available": gp.evdev is not None,
        "connected": True,
        "name": "Manette test",
        "driving": True,
    }
    pad.detach()
    assert pad.motion() == (0.0, 0.0)  # plus aucune entrée en mémoire
    assert pad.snapshot()["connected"] is False
    assert queued(pad) == ["disconnect"]
    pad.detach()  # deux fois : sans effet de bord


def test_create_reads_environment(monkeypatch):
    monkeypatch.setenv("ROBOROCK_PAD_NAME", "Xbox")
    monkeypatch.setenv("ROBOROCK_PAD_INVERT_TURN", "1")
    pad = gp.create(SimpleNamespace(rc_active=False))
    assert pad.wanted_name == "xbox" and pad.invert_turn is True


# ---------------------------------------------------------------- pilotage


async def test_driving_sends_short_moves_then_stops(demo, fast_pad):
    pad = pad_for(demo.service)
    await pad.start(reader=False)
    await demo.service.rc_start()
    pad.handle_event(gp.EV_ABS, gp.ABS_Y, -32768)
    assert await wait_for(lambda: len(demo.world.rc_log) >= 3)
    assert all(m["duration"] == gp.MOVE_MS and m["velocity"] > 0 for m in demo.world.rc_log)
    pad.handle_event(gp.EV_ABS, gp.ABS_Y, 0)
    assert await wait_for(lambda: demo.world.rc_log[-1]["velocity"] == 0)
    assert demo.world.rc_log[-1]["duration"] == gp.STOP_MS
    count = len(demo.world.rc_log)
    await asyncio.sleep(0.1)
    assert len(demo.world.rc_log) == count  # au repos : plus rien n'est envoyé
    await pad.stop()
    assert not demo.service.rc_active


async def test_stick_ignored_when_not_driving(demo, fast_pad):
    pad = pad_for(demo.service)
    await pad.start(reader=False)
    pad.handle_event(gp.EV_ABS, gp.ABS_Y, -32768)
    await asyncio.sleep(0.1)
    assert demo.world.rc_log == [] and "app_rc_move" not in [c for c, _ in demo.sent]
    await pad.stop()


async def test_repeated_failures_end_driving(fast_pad, monkeypatch):
    calls = []

    class Service:
        rc_active = True

        async def rc_move(self, *args):
            calls.append(args)
            raise RobotError("refusé")

        async def rc_end(self):
            self.rc_active = False
            raise RobotError("refusé aussi")

    pad = pad_for(Service())
    pad.handle_event(gp.EV_ABS, gp.ABS_Y, -32768)
    await pad.start(reader=False)
    assert await wait_for(lambda: not pad.service.rc_active)
    assert len(calls) == gp.MAX_FAILURES
    await pad.stop()


async def test_repeated_failures_tell_the_robot_to_leave_remote_control(demo, fast_pad, monkeypatch):
    """Sans cet ordre, le robot restait en télécommande, sans la sortie automatique après 2 min."""
    await demo.service.rc_start()

    async def refused(*args, **kwargs):
        raise RobotError("refusé")

    monkeypatch.setattr(demo.service, "rc_move", refused)
    pad = pad_for(demo.service)
    pad.handle_event(gp.EV_ABS, gp.ABS_Y, -32768)
    await pad.start(reader=False)
    assert await wait_for(lambda: not demo.service.rc_active)
    assert ("app_rc_end", None) in demo.sent
    await pad.stop()


async def test_slow_robot_counts_as_failure(monkeypatch):
    monkeypatch.setattr(gp, "CALL_TIMEOUT_S", 0.01)
    pad = pad_for(SimpleNamespace(rc_active=True))
    assert await pad._call(asyncio.sleep(1)) is False and pad._failures == 1
    assert await pad._call(asyncio.sleep(0)) is True and pad._failures == 0


# ---------------------------------------------------------------- boutons


async def press(pad, code):
    pad.handle_event(gp.EV_KEY, code, 1)
    pad.handle_event(gp.EV_KEY, code, 0)
    await asyncio.sleep(0.05)


async def test_buttons_drive_the_robot(demo, fast_pad):
    pad = pad_for(demo.service)
    await pad.start(reader=False)
    await press(pad, gp.BTN_SOUTH)
    assert demo.service.rc_active and demo.world.sim.status.state == S.remote_control_active
    await press(pad, gp.BTN_SOUTH)
    assert not demo.service.rc_active
    await press(pad, gp.BTN_SOUTH)
    await press(pad, gp.BTN_EAST)
    assert not demo.service.rc_active
    await press(pad, gp.BTN_EAST)  # déjà arrêté : rien
    await press(pad, gp.BTN_WEST)
    assert [c for c, _ in demo.sent][-1] == "find_me"
    await press(pad, gp.BTN_START)
    assert await wait_for(lambda: demo.service.family() == "cleaning")
    await press(pad, gp.BTN_START)
    assert [c for c, _ in demo.sent][-1] == "app_pause"
    await press(pad, gp.BTN_NORTH)
    assert [c for c, _ in demo.sent][-1] == "app_charge"
    await pad.stop()


async def test_start_while_driving_cleans_here(demo, fast_pad):
    pad = pad_for(demo.service)
    await pad.start(reader=False)
    await press(pad, gp.BTN_SOUTH)  # pilotage
    await press(pad, gp.BTN_START)  # « Aspirer ici »
    assert await wait_for(lambda: demo.world.sim.status.state == S.zoned_cleaning)
    assert [c for c, _ in demo.sent][-2:] == ["app_rc_end", "app_zoned_clean"]
    assert not demo.service.rc_active
    await pad.stop()


async def test_unplugging_while_driving_stops_remote_control(demo, fast_pad):
    pad = pad_for(demo.service)
    await pad.start(reader=False)
    await press(pad, gp.BTN_SOUTH)
    pad.detach()
    assert await wait_for(lambda: not demo.service.rc_active)
    pad._queue.put_nowait("disconnect")  # débranchée hors pilotage : rien
    await asyncio.sleep(0.05)
    await pad.stop()


async def test_button_errors_are_not_fatal(demo, fast_pad, caplog):
    import logging

    caplog.set_level(logging.INFO)
    pad = pad_for(demo.service)
    await pad.start(reader=False)
    demo.service.online = False
    await press(pad, gp.BTN_WEST)
    assert "Bouton « locate » sans effet" in caplog.text
    demo.service.online = True
    await press(pad, gp.BTN_WEST)
    assert [c for c, _ in demo.sent][-1] == "find_me"  # la file de boutons tourne toujours
    await pad.stop()


async def test_stop_works_even_if_a_move_swallows_the_cancellation(demo, fast_pad):
    """Même régression que pour le service : sous Python 3.11 la bibliothèque peut avaler
    l'annulation ; la manette doit s'arrêter quand même, en plein mouvement…"""
    call, state = swallow_cancellation_once(demo.service.rc_move)
    demo.service.rc_move = call
    pad = pad_for(demo.service)
    await demo.service.rc_start()
    pad.handle_event(gp.EV_ABS, gp.ABS_Y, -32768)
    await pad.start(reader=False)
    await state["entered"].wait()
    async with asyncio.timeout(1):
        await pad.stop()
    assert all(t.done() for t in pad._tasks)


async def test_stop_works_even_if_a_button_swallows_the_cancellation(demo, fast_pad):
    """… et pendant l'action d'un bouton."""
    call, state = swallow_cancellation_once(demo.service.action)
    demo.service.action = call
    pad = pad_for(demo.service)
    await pad.start(reader=False)
    pad.handle_event(gp.EV_KEY, gp.BTN_WEST, 1)
    await state["entered"].wait()
    async with asyncio.timeout(1):
        await pad.stop()
    assert state["swallowed"] and all(t.done() for t in pad._tasks)


async def test_stop_ends_driving_even_if_robot_refuses():
    class Service:
        rc_active = True

        async def rc_end(self):
            raise RobotError("perdu")

    pad = pad_for(Service())
    await pad.stop()  # pas d'exception


# ---------------------------------------------------------------- matériel


class FakeDevice:
    def __init__(
        self,
        name="Xbox Wireless Controller",
        keys=(gp.BTN_SOUTH,),
        axes=(gp.ABS_X, gp.ABS_Y),
        events=(),
        close_error=False,
        unplug=True,
    ):
        self.name, self.keys, self.axes = name, list(keys), list(axes)
        self.events = list(events)
        self.close_error = close_error
        self.unplug = unplug
        self.closed = False

    def capabilities(self, absinfo=True):
        axes = [(a, STICK) for a in self.axes] if absinfo else self.axes
        return {gp.EV_KEY: self.keys, gp.EV_ABS: axes}

    async def async_read_loop(self):
        for event in self.events:
            yield event
            await asyncio.sleep(0)
        if self.unplug:
            raise OSError(19, "No such device")  # débranchée

    def close(self):
        self.closed = True
        if self.close_error:
            raise OSError("déjà fermée")


def fake_evdev(devices):
    def open_device(path):
        dev = devices[path]
        if isinstance(dev, Exception):
            raise dev
        return dev

    return SimpleNamespace(list_devices=lambda: list(devices), InputDevice=open_device)


def test_find_device_picks_the_gamepad(monkeypatch):
    keyboard = FakeDevice("Clavier", keys=[30, 31], axes=[])
    touchpad = FakeDevice("Wireless Controller Touchpad", keys=[0x14A], axes=[gp.ABS_X, gp.ABS_Y])
    retro = FakeDevice("8BitDo", keys=[gp.BTN_SOUTH, gp.BTN_DPAD_UP], axes=[])
    xbox = FakeDevice()
    monkeypatch.setattr(
        gp, "evdev", fake_evdev({"/0": PermissionError("refusé"), "/1": keyboard, "/2": touchpad, "/3": xbox})
    )
    pad = gp.GamepadController(None)
    assert pad._find_device() is xbox
    assert keyboard.closed and touchpad.closed and not xbox.closed
    monkeypatch.setattr(gp, "evdev", fake_evdev({"/1": retro}))
    assert pad._find_device() is retro  # croix seule, sans joystick
    pad.wanted_name = "ps5"
    monkeypatch.setattr(gp, "evdev", fake_evdev({"/3": FakeDevice()}))
    assert pad._find_device() is None  # pas la manette demandée


async def test_reader_handles_plug_unplug_and_errors(fast_pad, monkeypatch, caplog):
    import logging

    caplog.set_level(logging.INFO)
    events = [Event(gp.EV_KEY, gp.BTN_SOUTH, 1)]
    device = FakeDevice(events=events, close_error=True)
    quiet = FakeDevice(name="Manette calme", unplug=False)  # flux qui se termine sans erreur
    plan = [RuntimeError("udev"), None, device, None, quiet]

    pad = gp.GamepadController(SimpleNamespace(rc_active=False))

    def find():
        step = plan.pop(0) if plan else None
        if isinstance(step, Exception):
            raise step
        return step

    monkeypatch.setattr(pad, "_find_device", find)
    task = asyncio.create_task(pad._reader())
    assert await wait_for(lambda: not plan and pad.name is None, 2)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert "Recherche de manette impossible" in caplog.text
    assert "Manette connectée : Xbox Wireless Controller" in caplog.text
    assert "Manette déconnectée" in caplog.text
    assert caplog.text.count("Aucune manette pour l'instant") == 3  # une fois par absence, pas à chaque essai
    assert device.closed and quiet.closed
    assert queued(pad) == ["toggle", "disconnect", "disconnect"]


async def test_start_without_evdev(monkeypatch, caplog):
    import logging

    caplog.set_level(logging.INFO)
    monkeypatch.setattr(gp, "evdev", None)
    pad = gp.GamepadController(SimpleNamespace(rc_active=False))
    await pad.start()
    assert pad._tasks == [] and not pad.available
    assert "evdev absent" in caplog.text


async def test_start_with_evdev_launches_the_reader(monkeypatch, fast_pad):
    monkeypatch.setattr(gp, "evdev", fake_evdev({}))
    pad = gp.GamepadController(SimpleNamespace(rc_active=False))
    await pad.start()
    assert len(pad._tasks) == 3
    await pad.stop()
    assert all(t.done() for t in pad._tasks)
