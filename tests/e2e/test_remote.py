"""Télécommande depuis la page : joystick tactile, clavier, et toutes les façons d'en sortir."""

import asyncio

import pytest
from e2e_helpers import poll_now
from helpers import wait_for
from roborock.data.v1 import RoborockStateCode as S

pytestmark = pytest.mark.e2e
expect = pytest.importorskip("playwright.async_api").expect


def moves(live, start=0):
    return live.world.rc_log[start:]


async def start_driving(page, live):
    await page.get_by_role("button", name="Télécommander", exact=True).click()
    assert await wait_for(lambda: live.service.rc_active and live.world.sim.status.state == S.remote_control_active)
    await expect(page.locator("#drive")).to_be_visible()


async def stick(page):
    box = await page.locator("#stick").bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, box["width"] / 2


async def test_drive_with_the_finger(live, open_page):
    page = await open_page(live.url)
    await start_driving(page, live)
    await expect(page.locator("#primary")).to_be_hidden()  # le panneau a son propre bouton d'arrêt
    await expect(page.locator("#state-label")).to_have_text("Télécommande")
    await expect(page.locator("#live")).to_have_text("Pilotage manuel")
    cx, cy, r = await stick(page)

    await page.mouse.move(cx, cy)
    await page.mouse.down()
    await page.mouse.move(cx, cy - r * 0.9, steps=5)
    assert await wait_for(lambda: len([m for m in moves(live) if m["velocity"] > 0]) >= 4)
    assert all(m["omega"] == 0 and m["duration"] == 600 for m in moves(live) if m["velocity"])
    await page.mouse.up()
    assert await wait_for(lambda: moves(live)[-1]["velocity"] == 0 and moves(live)[-1]["duration"] == 100)
    count = len(moves(live))
    await page.wait_for_timeout(500)
    assert len(moves(live)) == count  # relâché : plus rien n'est envoyé

    await page.mouse.move(cx, cy)
    await page.mouse.down()
    await page.mouse.move(cx + r * 0.9, cy, steps=5)
    assert await wait_for(lambda: any(m["omega"] < 0 for m in moves(live, count)))  # à droite = horaire
    await page.mouse.up()

    await page.locator("#drive-fast").click()
    await expect(page.locator("#drive-fast")).to_have_attribute("aria-pressed", "true")
    count = len(moves(live))
    await page.mouse.move(cx, cy)
    await page.mouse.down()
    await page.mouse.move(cx, cy + r * 0.9, steps=5)
    assert await wait_for(
        lambda: any(m["velocity"] == -0.29 for m in moves(live, count))
    )  # marche arrière, pleine vitesse
    await page.mouse.up()

    await page.locator("#drive-stop").click()
    await expect(page.locator("#toast")).to_have_text("Pilotage arrêté")
    await expect(page.locator("#drive")).to_be_hidden()
    assert await wait_for(lambda: not live.service.rc_active and live.world.sim.status.state == S.idle)


async def test_clean_here_after_driving(live, open_page):
    """En télécommande le robot n'aspire pas : on le conduit, puis « Aspirer ici »."""
    page = await open_page(live.url)
    await start_driving(page, live)
    await expect(page.locator("#overlay rect.spot-zone")).to_have_count(1)  # ce qui sera nettoyé
    spot = page.locator("#drive-spot")
    await expect(spot).to_have_text("Aspirer ici (1,5 m)")
    await spot.click()
    await expect(page.locator("#toast")).to_have_text("Le robot aspire autour de lui")
    await expect(page.locator("#drive")).to_be_hidden()
    assert [c for c, _ in live.sent][-2:] == ["app_rc_end", "app_zoned_clean"]
    await expect(page.locator("#state-label")).to_have_text("Nettoyage")
    await expect(page.locator("#overlay rect.spot-zone")).to_have_count(0)
    await expect(page.locator("#primary")).to_have_text("Mettre en pause")
    live.world.sim.status.state = S.idle  # arrêté hors de sa base
    await poll_now(page)
    await page.get_by_role("button", name="Aspirer ici").click()  # sans repasser par la télécommande
    await expect(page.locator("#toast")).to_have_text("Le robot aspire autour de lui")
    assert [c for c, _ in live.sent][-1] == "app_zoned_clean"


async def test_clean_here_from_the_secondary_buttons_while_driving_elsewhere(live, open_page, browser):
    """Quelqu'un pilote depuis un autre écran : ici, « Aspirer ici » reste proposé."""
    other = await open_page(live.url)
    await start_driving(other, live)
    page = await open_page(live.url)
    await expect(page.locator("#secondary button")).to_have_text(
        ["Télécommander depuis cet écran", "Aspirer ici", "Rentrer à la base", "Faire sonner"]
    )
    await page.get_by_role("button", name="Aspirer ici").click()
    await expect(page.locator("#toast")).to_have_text("Le robot aspire autour de lui")


async def test_finger_landing_on_the_centre_then_sliding(live, open_page):
    """Régression : un doigt posé pile au centre puis glissé ne faisait plus rien."""
    page = await open_page(live.url)
    await start_driving(page, live)
    cx, cy, r = await stick(page)
    await page.mouse.move(cx, cy)
    await page.mouse.down()
    await page.wait_for_timeout(300)
    assert moves(live) == []  # au centre : rien
    await page.mouse.move(cx, cy - r * 0.9, steps=5)
    assert await wait_for(lambda: any(m["velocity"] > 0 for m in moves(live)))
    await page.mouse.up()


async def test_drive_with_the_keyboard(live, open_page):
    page = await open_page(live.url, desktop=True)
    await page.keyboard.press("z")  # panneau fermé : le clavier ne fait rien
    assert moves(live) == []
    await start_driving(page, live)
    await expect(page.locator(".keys-hint")).to_be_visible()

    await page.keyboard.down("z")
    assert await wait_for(lambda: any(m["velocity"] > 0 for m in moves(live)))
    await page.keyboard.up("z")
    assert await wait_for(lambda: moves(live)[-1]["velocity"] == 0)

    count = len(moves(live))
    await page.keyboard.down("Shift")
    await expect(page.locator("#drive-fast")).to_have_attribute("aria-pressed", "true")
    await page.keyboard.down("ArrowLeft")
    assert await wait_for(lambda: any(m["omega"] == pytest.approx(2.8) for m in moves(live, count)))  # à gauche, vite
    await page.keyboard.up("ArrowLeft")
    await page.keyboard.up("Shift")
    await expect(page.locator("#drive-fast")).to_have_attribute("aria-pressed", "false")
    assert await wait_for(lambda: moves(live)[-1]["velocity"] == 0 and moves(live)[-1]["omega"] == 0)

    count = len(moves(live))
    await page.keyboard.press("Control+s")  # raccourci du navigateur : ignoré
    await page.keyboard.press("x")  # touche sans rôle : ignorée
    await page.wait_for_timeout(300)
    assert len(moves(live)) == count

    await page.keyboard.down("d")  # D : tourner à droite (ZQSD)
    assert await wait_for(lambda: any(m["omega"] < 0 for m in moves(live, count)))
    await page.keyboard.up("d")
    assert await wait_for(lambda: moves(live)[-1]["omega"] == 0)

    count = len(moves(live))
    await page.keyboard.down("ArrowDown")  # Échap en roulant : fin du pilotage, le robot s'arrête
    assert await wait_for(lambda: any(m["velocity"] < 0 for m in moves(live, count)))
    await page.keyboard.press("Escape")
    await page.keyboard.up("ArrowDown")
    await expect(page.locator("#drive")).to_be_hidden()
    assert await wait_for(lambda: not live.service.rc_active and live.world.sim.status.state == S.idle)
    after = len(moves(live))
    await page.wait_for_timeout(400)
    assert len(moves(live)) == after  # plus aucun mouvement après la sortie


async def test_leaving_the_tab_stops_the_robot(live, open_page):
    page = await open_page(live.url, desktop=True)
    await start_driving(page, live)
    await page.keyboard.down("ArrowUp")
    assert await wait_for(lambda: any(m["velocity"] > 0 for m in moves(live)))
    await page.evaluate("window.dispatchEvent(new Event('blur'))")  # autre fenêtre, écran verrouillé…
    assert await wait_for(lambda: moves(live)[-1]["velocity"] == 0)
    await page.keyboard.up("ArrowUp")
    await page.evaluate(
        """() => { Object.defineProperty(document, 'hidden', { configurable: true, get: () => true });
                   document.dispatchEvent(new Event('visibilitychange')); }"""
    )
    assert await page.evaluate("drive.keys.size") == 0


async def test_remote_started_elsewhere(live, open_page):
    """La manette a lancé la télécommande : le téléphone peut prendre la main ou l'arrêter."""
    page = await open_page(live.url)
    await live.service.rc_start()
    await poll_now(page)
    await expect(page.locator("#primary")).to_have_text("Arrêter le pilotage")
    await expect(page.locator("#drive")).to_be_hidden()
    await expect(page.locator("#secondary button")).to_have_text(
        ["Télécommander depuis cet écran", "Aspirer ici", "Rentrer à la base", "Faire sonner"]
    )
    await page.get_by_role("button", name="Télécommander depuis cet écran").click()
    await expect(page.locator("#drive")).to_be_visible()
    assert [c for c, _ in live.sent].count("app_rc_start") == 1  # pas de nouveau démarrage
    await page.locator("#drive-stop").click()
    await expect(page.locator("#drive")).to_be_hidden()
    await live.service.rc_start()
    await poll_now(page)
    await page.locator("#primary").click()  # « Arrêter le pilotage » hors panneau
    assert await wait_for(lambda: not live.service.rc_active)


async def test_panel_closes_when_the_robot_leaves_remote_control(live, open_page):
    page = await open_page(live.url)
    await start_driving(page, live)
    await live.service.rc_end()  # par la manette, ou la sortie automatique après 2 minutes
    await poll_now(page)
    await expect(page.locator("#drive")).to_be_visible()  # tolérance juste après l'ouverture
    await page.evaluate("drive.openedAt -= 7000")
    await poll_now(page)
    await expect(page.locator("#drive")).to_be_hidden()


async def test_refused_move_closes_the_panel(live, open_page):
    page = await open_page(live.url)
    await start_driving(page, live)
    await page.route(
        "**/api/rc/move",
        lambda route: route.fulfill(status=409, json={"error": "Le robot n'est plus en mode télécommande."}),
    )
    cx, cy, r = await stick(page)
    await page.mouse.move(cx, cy)
    await page.mouse.down()
    await page.mouse.move(cx, cy - r, steps=3)
    await expect(page.locator("#toast")).to_have_text("Le robot n'est plus en mode télécommande.")
    await expect(page.locator("#drive")).to_be_hidden()
    await page.mouse.up()


async def test_refused_start_closes_the_panel(live, open_page):
    page = await open_page(live.url)
    await page.route(
        "**/api/action",
        lambda route: route.fulfill(status=409, json={"error": "Le robot a refusé la commande (sur sa base)."}),
    )
    await page.get_by_role("button", name="Télécommander", exact=True).click()
    await expect(page.locator("#toast")).to_have_text("Le robot a refusé la commande (sur sa base).")
    await expect(page.locator("#drive")).to_be_hidden()


async def test_opening_scrolls_to_the_plan_with_reduced_motion(live, open_page):
    page = await open_page(live.url, reduced_motion="reduce")
    await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    await start_driving(page, live)
    top = await page.evaluate("document.querySelector('#stage').getBoundingClientRect().top")
    assert abs(top) < 5  # le plan est en haut, au-dessus du joystick


async def test_key_pressed_while_the_stop_is_being_sent(live, open_page):
    """Régression (test instable) : une touche enfoncée pendant l'envoi de l'arrêt était ignorée,
    la boucle d'envoi se terminait juste après l'arrêt sans relire le clavier."""
    page = await open_page(live.url, desktop=True)
    await start_driving(page, live)
    await page.keyboard.down("z")
    assert await wait_for(lambda: any(m["velocity"] > 0 for m in moves(live)))
    held = asyncio.Event()

    async def slow_stop(route):
        if route.request.post_data_json["forward"] == 0:
            held.set()
            await asyncio.sleep(0.4)  # l'arrêt met du temps à partir
        await route.continue_()

    await page.route("**/api/rc/move", slow_stop)
    await page.keyboard.up("z")
    await held.wait()
    count = len(moves(live))
    await page.keyboard.down("ArrowDown")  # pendant que l'arrêt est en route
    assert await wait_for(lambda: any(m["velocity"] < 0 for m in moves(live, count)))
    await page.keyboard.up("ArrowDown")
