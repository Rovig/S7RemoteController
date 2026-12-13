"""Le faux S7 de la démo : il sert aussi de banc d'essai à tous les autres tests."""

import pytest
from roborock.data.v1 import RoborockStateCode as S

from app import demo


@pytest.fixture
def world():
    sim = demo._DemoSimulator(duid="t", status=demo.replace(demo.DEFAULT_STATUS, state=S.charging, battery=50))
    return demo.DemoWorld(sim)


def call(world, command, params=None):
    return world.sim.custom_handlers[command](params)


def test_map_decodes_with_all_rooms():
    from app.maprender import MapRenderer

    m = MapRenderer().render(demo.build_map((60, 9, 90), [(10, 10)]), demo.ROOMS)
    assert {r["id"] for r in m.rooms} == set(demo.ROOMS)


def test_cell_to_mm_flips_the_y_axis():
    x0, y0 = demo.cell_to_mm(0, 0)
    x1, y1 = demo.cell_to_mm(1, 1)
    assert x1 - x0 == demo.CELL_MM and y0 - y1 == demo.CELL_MM


def test_route_covers_requested_rooms_only():
    route = demo._route([21])
    ((x0, y0, x1, y1),) = demo._ROOM_RECTS[21]
    assert route and all(x0 <= x <= x1 and y0 <= y <= y1 for x, y in route)
    assert demo._route([99]) == []


def test_room_mapping_and_map_handlers(world):
    assert [r[0] for r in call(world, "get_room_mapping")] == list(demo.ROOMS)
    assert call(world, "get_map_v1").startswith(b"rr")
    assert call(world, "find_me") == "ok"
    assert call(world, "app_rc_stop") == "ok"


@pytest.mark.parametrize(
    "params, rooms",
    [([{"segments": [17, 18], "repeat": 2}], [17, 18]), ([19], [19]), (None, list(demo.ROOMS))],
)
def test_segment_clean_accepts_every_param_shape(world, params, rooms):
    call(world, "app_segment_clean", params)
    assert world.target_rooms == rooms
    assert world.sim.status.state == S.segment_cleaning
    assert world.sim.in_cleaning.name == "segment_clean_not_complete"


def test_full_clean_pause_resume_cycle(world):
    call(world, "app_start")
    assert world.sim.status.state == S.cleaning
    assert world.sim.in_cleaning.name == "global_clean_not_complete"
    remaining = len(world.route)
    call(world, "app_pause")
    assert world.sim.status.state == S.paused
    assert world.sim.in_cleaning.name == "global_clean_not_complete"
    call(world, "app_start")  # reprise : la tournée continue au lieu de repartir de zéro
    assert world.sim.status.state == S.cleaning and len(world.route) == remaining


def test_segment_resume(world):
    call(world, "app_segment_clean", [16])
    call(world, "app_pause")
    call(world, "resume_segment_clean")
    assert world.sim.status.state == S.segment_cleaning
    call(world, "resume_zoned_clean")
    assert world.sim.status.state == S.segment_cleaning


def test_stop_and_home(world):
    call(world, "app_start")
    call(world, "app_stop")
    assert world.sim.status.state == S.idle and world.route == []
    assert world.sim.in_cleaning.name == "complete"
    call(world, "app_charge")
    assert world.sim.status.state == S.returning_home


def test_step_cleans_then_returns_then_charges(world):
    call(world, "app_segment_clean", [21])
    st = world.sim.status
    st.battery = 100
    while world.route:
        world.step()
    assert world.path and st.clean_time > 0 and st.clean_area > 0
    assert st.battery < 100  # la batterie baisse en nettoyant
    world.step()
    assert st.state == S.returning_home
    for _ in range(100):
        world.step()
        if st.state == S.charging:
            break
    assert st.state == S.charging
    assert world.robot == (demo.CHARGER[0], demo.CHARGER[1] + 5, 90)
    battery = st.battery
    world.step()
    assert st.battery == min(100, battery + 1)


def test_path_heading_follows_direction(world):
    call(world, "app_segment_clean", [21])
    seen = set()
    while world.route:
        world.step()
        seen.add(world.robot[2])
    assert seen == {0, 180}  # aller-retour en zigzag


def test_step_does_nothing_when_idle(world):
    world.sim.status.state = S.idle
    before = world.robot
    world.step()
    assert world.robot == before


def test_remote_control_moves_and_respects_walls(world):
    call(world, "app_rc_start")
    assert world.sim.status.state == S.remote_control_active
    x, y, _ = world.robot
    call(world, "app_rc_move", [{"velocity": 0.29, "omega": 0, "duration": 600, "seqnum": 1}])
    assert world.robot[0] == x and world.robot[1] < y  # cap 90° : vers le haut de l'écran
    for _ in range(50):  # fonce dans le mur du haut
        call(world, "app_rc_move", [{"velocity": 0.29, "omega": 0, "duration": 600, "seqnum": 2}])
    assert world.robot[1] >= 2  # jamais dans le mur ni dehors
    call(world, "app_rc_move", [{"velocity": 0, "omega": 1.5, "duration": 600, "seqnum": 3}])
    assert world.robot[2] != 90
    assert len(world.rc_log) == 52


def test_remote_move_outside_the_map_is_blocked(world):
    call(world, "app_rc_start")
    world.robot = (0.5, 0.5, 180)
    call(world, "app_rc_move", [{"velocity": 0.29, "omega": 0, "duration": 600}])
    assert world.robot[:2] == (0.5, 0.5)


def test_remote_move_requires_remote_mode(world):
    with pytest.raises(ValueError):
        call(world, "app_rc_move", [{"velocity": 0.1}])


def test_remote_end_takes_one_status_read(world):
    """Comme le vrai S7 : juste après app_rc_end, il annonce encore la télécommande."""
    call(world, "app_rc_end")  # sans effet hors télécommande
    assert call(world, "get_status")[0]["state"] == S.charging
    call(world, "app_rc_start")
    call(world, "app_rc_end")
    assert call(world, "get_status")[0]["state"] == S.remote_control_active
    assert call(world, "get_status")[0]["state"] == S.idle


@pytest.mark.parametrize("command", ["app_start", "app_segment_clean", "app_zoned_clean"])
def test_cleaning_orders_are_ignored_while_driving(world, command):
    """Ce que faisait le vrai S7 avec « Aspirer ici » juste après le pilotage : « ok », puis rien."""
    call(world, "app_rc_start")
    assert call(world, command, [[0, 0, 1, 1, 1]]) == "ok"
    assert world.sim.status.state == S.remote_control_active and not world.route


def test_mm_to_cell_is_the_inverse_of_cell_to_mm(world):
    assert demo.mm_to_cell(*demo.cell_to_mm(37, 81)) == (37, 81)


def test_zoned_clean_covers_the_zone_then_returns_home(world):
    (ax, ay), (bx, by) = demo.cell_to_mm(20, 20), demo.cell_to_mm(60, 50)
    call(world, "app_zoned_clean", [[ax, by, bx, ay, 1]])
    st = world.sim.status
    assert st.state == S.zoned_cleaning and world.zones == [[ax, by, bx, ay, 1]]
    assert world.route and all(20 <= x <= 60 and 20 <= y <= 50 for x, y in world.route)
    call(world, "app_pause")
    assert world.sim.in_cleaning.name == "zone_clean_not_complete"
    call(world, "resume_zoned_clean")
    assert st.state == S.zoned_cleaning
    while world.route:
        world.step()
    world.step()
    assert st.state == S.returning_home  # comme le vrai robot après une zone


def test_zone_outside_the_apartment_is_clamped(world):
    (ax, ay), (bx, by) = demo.cell_to_mm(-50, -50), demo.cell_to_mm(10, 10)
    call(world, "app_zoned_clean", [[ax, by, bx, ay, 1]])
    assert all(x >= 0 and y >= 0 for x, y in world.route)


def test_volume_and_test_sound(world):
    assert call(world, "get_sound_volume") == [70]
    call(world, "change_sound_volume", [40])
    call(world, "test_sound_volume")
    assert call(world, "get_sound_volume") == [40] and world.sounds_played == 1


def test_voice_install_progresses_then_switches_voice(world):
    assert call(world, "get_current_sound") == [{"sid_in_use": 3, "sid_version": 1}]
    assert call(world, "get_sound_progress")[0]["state"] == 0  # rien en cours
    voice = demo.DEMO_VOICES[1]
    call(world, "dnld_install_sound", voice.install_params())
    assert call(world, "get_sound_progress")[0] == {"sid_in_progress": 5, "progress": 50, "state": 1, "error": 0}
    assert call(world, "get_sound_progress")[0]["state"] == 3
    assert call(world, "get_current_sound")[0]["sid_in_use"] == 5


def test_voice_install_needs_every_param(world):
    with pytest.raises(ValueError):
        call(world, "dnld_install_sound", {"sid": 5})
    with pytest.raises(ValueError):
        call(world, "dnld_install_sound", [5])


async def test_web_api_stub():
    home = demo.HomeData(
        id=1, name="x", devices=[], products=[], received_devices=[], rooms=[demo.HomeDataRoom(id=1, name="A")]
    )
    api = demo._DemoWebApi(home)
    assert await api.get_home_data() is home
    assert [r.name for r in await api.get_rooms()] == ["A"]
    assert await api.get_shared_device_rooms("x") == []


async def test_start_and_stop_loop(world, monkeypatch):
    import asyncio

    steps = []
    monkeypatch.setattr(world, "step", lambda: steps.append(1))
    monkeypatch.setattr(demo, "STEP_S", 0)
    world.start()
    for _ in range(5):
        await asyncio.sleep(0)
    world.stop()
    assert steps
    world2 = demo.DemoWorld(world.sim)
    world2.stop()  # jamais démarré : sans effet


def test_driving_again_right_after_stopping_stays_in_remote_mode(world):
    call(world, "app_rc_start")
    call(world, "app_rc_end")
    call(world, "app_rc_start")  # reprise du pilotage avant que le robot ait fini de sortir
    call(world, "get_status")
    assert world.sim.status.state == S.remote_control_active
