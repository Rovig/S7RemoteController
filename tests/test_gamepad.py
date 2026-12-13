"""Test de bout en bout : fausse manette -> serveur -> service robot -> faux S7 (démo)."""
import argparse, asyncio, pathlib, sys
from collections import namedtuple

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from aiohttp import web
from app import gamepad as gp
from app import server

AbsInfo = namedtuple("AbsInfo", "value min max fuzz flat resolution")
Ev = namedtuple("Ev", "type code value")
SCRIPT: asyncio.Queue = None


class FakePad:
    name = "Manette de test"
    path = "/dev/input/event99"

    def capabilities(self, absinfo=True, verbose=False):
        info = AbsInfo(0, -32768, 32767, 16, 128, 0)
        if absinfo:
            return {gp.EV_KEY: [gp.BTN_SOUTH, gp.BTN_EAST, gp.BTN_NORTH, gp.BTN_WEST, gp.BTN_START, gp.BTN_TR],
                    gp.EV_ABS: [(gp.ABS_X, info), (gp.ABS_Y, info), (gp.ABS_RX, info)]}
        return {gp.EV_KEY: [gp.BTN_SOUTH, gp.BTN_START], gp.EV_ABS: [gp.ABS_X, gp.ABS_Y, gp.ABS_RX]}

    async def async_read_loop(self):
        while True:
            ev = await SCRIPT.get()
            if ev is None:
                raise OSError(19, "No such device")  # débranchée
            yield ev

    def close(self):
        pass


class FakeEvdev:
    plugged = True
    @staticmethod
    def list_devices():
        return ["/dev/input/event99"] if FakeEvdev.plugged else []
    @staticmethod
    def InputDevice(path):
        return FakePad()


async def main():
    global SCRIPT
    SCRIPT = asyncio.Queue()
    gp.evdev = FakeEvdev
    gp.ecodes = type("E", (), {"EV_KEY": gp.EV_KEY, "EV_ABS": gp.EV_ABS})
    opts = argparse.Namespace(demo=True, data_dir=pathlib.Path("/tmp/padtest"), robot="", no_gamepad=False)
    app = server.make_app(opts)
    runner = web.AppRunner(app); await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 8095).start()
    svc = app[server.SERVICE]; pad = app[server.GAMEPAD]
    import app.demo as demo_mod
    # retrouver le monde de démo (le simulateur expose ses handlers)
    for _ in range(40):
        if svc.snapshot()["ready"] and pad.name: break
        await asyncio.sleep(0.25)
    import gc
    world = next(o for o in gc.get_objects() if isinstance(o, demo_mod.DemoWorld))
    results = []
    def check(name, cond, info=""):
        results.append((name, bool(cond))); print(("OK  " if cond else "ÉCHEC ") + name, info)

    check("manette détectée", pad.name == "Manette de test" and pad.snapshot()["connected"])
    send = SCRIPT.put_nowait
    send(Ev(gp.EV_KEY, gp.BTN_SOUTH, 1)); send(Ev(gp.EV_KEY, gp.BTN_SOUTH, 0))
    await asyncio.sleep(1.2)
    check("A : mode télécommande", svc.rc_active and str(world.sim.status.state.name) == "remote_control_active")
    start_pose = world.robot
    # tourner à droite sur place
    send(Ev(gp.EV_ABS, gp.ABS_X, 32767)); await asyncio.sleep(1.0); send(Ev(gp.EV_ABS, gp.ABS_X, 0))
    turn_moves = [m for m in world.rc_log if m["omega"] != 0]
    check("joystick à droite : rotation négative (horaire)", turn_moves and all(m["omega"] < 0 for m in turn_moves), f"omega={turn_moves[-1]['omega'] if turn_moves else None}")
    await asyncio.sleep(0.5)
    check("relâché : ordre d'arrêt", world.rc_log[-1]["velocity"] == 0 and world.rc_log[-1]["omega"] == 0 and world.rc_log[-1]["duration"] == gp.STOP_MS)
    n = len(world.rc_log); await asyncio.sleep(1.0)
    check("au repos : plus aucun ordre envoyé", len(world.rc_log) == n)
    # avancer normalement puis avec la gâchette
    send(Ev(gp.EV_ABS, gp.ABS_Y, -32768)); await asyncio.sleep(1.0)
    slow = world.rc_log[-1]["velocity"]
    send(Ev(gp.EV_KEY, gp.BTN_TR, 1)); await asyncio.sleep(0.6)
    fast = world.rc_log[-1]["velocity"]
    send(Ev(gp.EV_KEY, gp.BTN_TR, 0)); send(Ev(gp.EV_ABS, gp.ABS_Y, 0))
    check("avancer : vitesse positive, gâchette = plus vite", 0 < slow < fast <= 0.29, f"{slow} puis {fast} m/s")
    seqs = [m["seqnum"] for m in world.rc_log]
    check("numéros de séquence croissants", seqs == sorted(seqs) and len(set(seqs)) == len(seqs))
    check("durée de chaque mouvement <= 600 ms", all(m["duration"] <= 600 for m in world.rc_log))
    await asyncio.sleep(0.5)
    check("le robot s'est déplacé sur la carte", world.robot[:2] != start_pose[:2], f"{start_pose} -> {tuple(round(v,1) for v in world.robot)}")
    # l'API web voit le pilotage
    import aiohttp
    async with aiohttp.ClientSession() as http:
        async with http.get("http://127.0.0.1:8095/api/state") as r:
            data = await r.json()
    check("API : état Télécommande + manette", data["status"]["family"] == "remote" and data["gamepad"]["driving"], data["status"]["label"])
    # capture pour l'œil (facultatif : seulement si Playwright est installé)
    try:
        from playwright.async_api import async_playwright
        async with async_playwright() as p:
            b = await p.chromium.launch()
            m = await b.new_page(viewport={"width": 390, "height": 844}, device_scale_factor=2)
            await m.goto("http://127.0.0.1:8095/"); await m.wait_for_timeout(2500)
            await m.screenshot(path="/tmp/pad1.png")
            await m.locator("#pad-panel").scroll_into_view_if_needed(); await m.wait_for_timeout(300)
            await m.screenshot(path="/tmp/pad2.png")
            await b.close()
    except Exception as err:  # noqa: BLE001
        print("(capture d'écran ignorée :", type(err).__name__, ")")
    # B : fin du pilotage
    send(Ev(gp.EV_KEY, gp.BTN_EAST, 1)); await asyncio.sleep(1.0)
    check("B : fin du pilotage", not svc.rc_active and world.sim.status.state.name == "idle")
    # A puis débranchement
    send(Ev(gp.EV_KEY, gp.BTN_SOUTH, 1)); await asyncio.sleep(1.0)
    FakeEvdev.plugged = False
    send(Ev(gp.EV_ABS, gp.ABS_Y, -32768)); send(None)  # débranchée en plein mouvement
    await asyncio.sleep(1.5)
    check("débranchée : fin du pilotage", not svc.rc_active and pad.name is None and world.sim.status.state.name == "idle")
    FakeEvdev.plugged = True; await asyncio.sleep(gp.RESCAN_S + 0.5)
    check("rebranchée : détectée à nouveau", pad.name == "Manette de test")
    # Start : lancer puis mettre en pause
    send(Ev(gp.EV_KEY, gp.BTN_START, 1)); await asyncio.sleep(1.5)
    st1 = world.sim.status.state.name
    send(Ev(gp.EV_KEY, gp.BTN_START, 1)); await asyncio.sleep(1.5)
    st2 = world.sim.status.state.name
    check("Start : lance puis met en pause", st1 == "cleaning" and st2 == "paused", f"{st1} -> {st2}")
    send(Ev(gp.EV_KEY, gp.BTN_NORTH, 1)); await asyncio.sleep(1.5)
    check("Y : retour à la base", world.sim.status.state.name in ("returning_home", "charging"))
    await runner.cleanup()
    failed = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} vérifications réussies")
    sys.exit(1 if failed else 0)

asyncio.run(main())
