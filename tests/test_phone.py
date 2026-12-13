"""Test de bout en bout du joystick de la page (nécessite Playwright, pour le développement)."""
import argparse, asyncio, gc, pathlib, sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from aiohttp import web
from app import robot, server
from app.demo import DemoWorld

PORT = 8097
results = []


def check(name, cond, info=""):
    results.append(bool(cond))
    print(("OK  " if cond else "ÉCHEC ") + name, info)


async def wait_for(pred, timeout=6.0):
    for _ in range(int(timeout / 0.1)):
        if pred():
            return True
        await asyncio.sleep(0.1)
    return False


async def main():
    from playwright.async_api import async_playwright

    opts = argparse.Namespace(demo=True, data_dir=pathlib.Path("/tmp/phonetest"), robot="", no_gamepad=True)
    app = server.make_app(opts)
    runner = web.AppRunner(app); await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", PORT).start()
    svc = app[server.SERVICE]
    await wait_for(lambda: svc.snapshot()["ready"] and svc.map_png, 10)
    world = next(o for o in gc.get_objects() if isinstance(o, DemoWorld))
    state = lambda: world.sim.status.state.name

    async with async_playwright() as p:
        b = await p.chromium.launch()
        m = await b.new_page(viewport={"width": 390, "height": 844}, device_scale_factor=2, has_touch=True, is_mobile=True)
        errors = []
        m.on("pageerror", lambda e: errors.append(str(e)))
        await m.goto(f"http://127.0.0.1:{PORT}/"); await m.wait_for_timeout(2500)

        await m.get_by_role("button", name="Télécommander", exact=True).click()
        ok = await wait_for(lambda: svc.rc_active and state() == "remote_control_active")
        check("« Télécommander » : robot en mode télécommande", ok)
        check("le joystick s'affiche", await m.locator("#drive").is_visible())

        box = await m.locator("#stick").bounding_box()
        cx, cy, r = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, box["width"] / 2
        start = world.robot
        n0 = len(world.rc_log)
        await m.mouse.move(cx, cy); await m.mouse.down()
        await m.mouse.move(cx, cy - r * 0.9, steps=5)
        await m.wait_for_timeout(1500)
        await m.screenshot(path="/tmp/phone_drive.png")
        fwd = [x for x in world.rc_log[n0:] if x["velocity"] > 0]
        check("glisser vers le haut : le robot avance tout droit",
              len(fwd) >= 5 and all(x["omega"] == 0 for x in fwd), f"{len(fwd)} ordres, {fwd[-1]['velocity'] if fwd else 0} m/s")
        await m.mouse.up(); await m.wait_for_timeout(500)
        last = world.rc_log[-1]
        check("relâcher : ordre d'arrêt", last["velocity"] == 0 and last["omega"] == 0 and last["duration"] == 100)
        n1 = len(world.rc_log); await m.wait_for_timeout(1000)
        check("au repos : plus aucun ordre", len(world.rc_log) == n1)

        await m.mouse.move(cx, cy); await m.mouse.down()
        await m.mouse.move(cx + r * 0.9, cy, steps=5); await m.wait_for_timeout(800)
        turn = [x for x in world.rc_log[n1:] if x["omega"] != 0]
        check("glisser à droite : rotation horaire sur place", turn and all(x["omega"] < 0 and x["velocity"] == 0 for x in turn))
        await m.mouse.up(); await m.wait_for_timeout(300)

        await m.click("#drive-fast")
        n2 = len(world.rc_log)
        await m.mouse.move(cx, cy); await m.mouse.down()
        await m.mouse.move(cx, cy + r * 0.9, steps=5); await m.wait_for_timeout(800)
        back = [x["velocity"] for x in world.rc_log[n2:] if x["velocity"] != 0]
        check("« Rapide » + glisser vers le bas : marche arrière à pleine vitesse", back and min(back) == -0.29, f"{min(back) if back else None} m/s")
        await m.mouse.up(); await m.wait_for_timeout(300)
        check("le robot s'est déplacé", world.robot[:2] != start[:2],
              f"{start[:2]} -> {tuple(round(v, 1) for v in world.robot[:2])}")

        await m.locator("#drive-stop").click()
        ok = await wait_for(lambda: not svc.rc_active and state() == "idle")
        check("« Arrêter le pilotage » : fin de la télécommande", ok)
        check("le joystick se cache", await m.locator("#drive").is_hidden())

        # Ordinateur : clavier
        d = await b.new_page(viewport={"width": 1366, "height": 860})
        d.on("pageerror", lambda e: errors.append(str(e)))
        await d.goto(f"http://127.0.0.1:{PORT}/"); await d.wait_for_timeout(2500)
        await d.get_by_role("button", name="Télécommander", exact=True).click()
        await wait_for(lambda: svc.rc_active)
        n3 = len(world.rc_log)
        await d.keyboard.down("z"); await d.wait_for_timeout(900); await d.keyboard.up("z")
        await d.wait_for_timeout(400)
        keyed = world.rc_log[n3:]
        check("clavier : Z fait avancer, puis arrêt au relâchement",
              any(x["velocity"] > 0 for x in keyed) and keyed[-1]["velocity"] == 0)
        await d.screenshot(path="/tmp/desk_drive.png")
        await d.keyboard.press("Escape")
        ok = await wait_for(lambda: not svc.rc_active)
        check("Échap : fin de la télécommande", ok)

        # Sortie automatique sans mouvement (délai raccourci pour le test)
        robot.RC_IDLE_EXIT_S = 2
        await m.get_by_role("button", name="Télécommander", exact=True).click()
        await wait_for(lambda: svc.rc_active)
        ok = await wait_for(lambda: not svc.rc_active, timeout=10)
        check("sans mouvement : sortie automatique", ok)
        await m.wait_for_timeout(7000)
        check("le joystick se ferme tout seul", await m.locator("#drive").is_hidden())
        robot.RC_IDLE_EXIT_S = 120

        check("aucune erreur JavaScript", not errors, "; ".join(errors))
        await b.close()
    await runner.cleanup()
    print(f"\n{sum(results)}/{len(results)} vérifications réussies")
    sys.exit(0 if all(results) else 1)

asyncio.run(main())
