"""La page dans un vrai navigateur : affichage, plan, pièces, commandes, réglages, pannes."""

import pytest
from e2e_helpers import patch_state, poll_now, room_point, tap_room
from helpers import make_opts, spy, wait_for
from roborock.data.v1 import RoborockStateCode as S
from roborock.data.v1.v1_code_mappings import RoborockErrorCode

from app import server
from app.demo import ROOMS

pytestmark = pytest.mark.e2e
expect = pytest.importorskip("playwright.async_api").expect


def sent(live):
    return [c for c, _ in live.sent]


# ------------------------------------------------------------ affichage


async def test_setup_screen_when_no_account(unconfigured, open_page):
    page = await open_page(unconfigured.url)
    await expect(page.locator("#state-label")).to_have_text("À configurer")
    await expect(page.locator(".notice")).to_contain_text("login.py")
    await expect(page.locator("#primary")).to_be_disabled()
    await expect(page.locator("#battery")).to_be_hidden()
    await expect(page.locator("#pad-panel")).to_be_hidden()
    await expect(page.locator("#care li")).to_have_text(
        "Les informations d'entretien arrivent dès que le robot répond."
    )


async def test_dashboard(live, open_page):
    page = await open_page(live.url)
    await expect(page.locator("#state-label")).to_have_text("En charge")
    await expect(page.locator("#robot-name")).to_have_text("Roborock S7 (démo)")
    await expect(page.locator("#battery-text")).to_have_text("86 %")
    await expect(page.locator("#battery")).to_have_attribute("data-charging", "true")  # sur sa base
    await expect(page.locator(".notice[data-tone=demo]")).to_be_visible()
    await expect(page.locator(".room-chip")).to_have_count(len(ROOMS))
    await expect(page.locator("#overlay text.room-label")).to_have_count(len(ROOMS))
    await expect(page.locator("#care li")).to_have_count(4)
    await expect(page.locator("[data-kind=fan] [aria-pressed=true]")).to_have_text("Équilibré")
    await expect(page.locator("#water-note")).to_be_hidden()
    await expect(page.locator("#primary")).to_have_text("Tout nettoyer")
    assert "En charge" in await page.title()


async def test_battery_states(live, open_page):
    page = await open_page(live.url)
    await expect(page.locator("#battery")).to_have_attribute("aria-label", "Batterie 86 %, en charge")
    await patch_state(page, "d.status.battery = 12; d.status.charging = false")
    await expect(page.locator("#battery")).to_have_attribute("data-level", "low")
    await expect(page.locator("#battery")).to_have_attribute("data-charging", "false")
    await expect(page.locator("#battery")).to_have_attribute("aria-label", "Batterie 12 %")


async def test_last_clean_summary(live, open_page):
    page = await open_page(live.url)
    live.world.sim.status.clean_time = 1200
    live.world.sim.status.clean_area = 21_000_000
    await poll_now(page)
    await expect(page.locator("#live")).to_have_text("Dernier nettoyage : 21 m² en 20 min")


# ------------------------------------------------------------ plan et pièces


async def test_select_rooms_on_the_plan_and_clean_them(live, open_page):
    page = await open_page(live.url)
    await expect(page.locator(".room-chip")).to_have_count(len(ROOMS))
    await tap_room(page, 16)
    await page.locator(".room-chip[data-room='17']").click()
    await expect(page.locator(".room-chip[aria-pressed=true]")).to_have_count(2)
    await expect(page.locator("#hint")).to_have_text("2 pièces choisies. Touchez encore pour retirer.")
    await expect(page.locator("#primary")).to_have_text("Nettoyer Salon et Cuisine")
    await expect(page.locator("#overlay text.room-label.on")).to_have_count(2)
    await page.locator("#repeat [data-repeat='2']").click()
    await page.locator("#primary").click()
    await expect(page.locator("#toast")).to_have_text("Nettoyage lancé : Salon et Cuisine")
    assert ("app_segment_clean", [{"segments": [16, 17], "repeat": 2}]) in live.sent
    await expect(page.locator(".room-chip[aria-pressed=true]")).to_have_count(0)  # sélection remise à zéro


async def test_one_room_and_many_rooms(live, open_page):
    page = await open_page(live.url)
    await expect(page.locator(".room-chip")).to_have_count(len(ROOMS))
    await tap_room(page, 21)
    await expect(page.locator("#hint")).to_have_text("1 pièce choisie. Touchez encore pour retirer.")
    await expect(page.locator("#primary")).to_have_text("Nettoyer Salle de bain")
    for room in (16, 17, 18):
        await tap_room(page, room)
    await expect(page.locator("#primary")).to_have_text("Nettoyer 4 pièces")
    await tap_room(page, 21)  # retoucher retire la pièce
    await expect(page.locator("#primary")).to_have_text("Nettoyer Salon, Cuisine et Chambre parentale")


async def test_tap_on_a_wall_picks_the_nearest_room(live, open_page):
    page = await open_page(live.url)
    await expect(page.locator(".room-chip")).to_have_count(len(ROOMS))
    x, y = await page.evaluate(
        """() => { const c = document.querySelector('#map'); const r = c.getBoundingClientRect();
                   return [r.left + 3 * r.width / c.width, r.top + 120 * r.height / c.height]; }"""
    )  # mur extérieur gauche, à hauteur du salon
    await page.mouse.click(x, y)
    await expect(page.locator(".room-chip[data-room='16']")).to_have_attribute("aria-pressed", "true")
    assert await page.evaluate("roomFromView(-500, -500)") is None  # hors du plan : aucune pièce


async def test_rotation_moves_everything_and_is_remembered(live, open_page):
    page = await open_page(live.url)
    await expect(page.locator(".room-chip")).to_have_count(len(ROOMS))
    w, h = await page.evaluate("[document.querySelector('#map').width, document.querySelector('#map').height]")
    for quarter in (90, 180, 270):
        await page.locator("#rotate").click()
        size = await page.evaluate("[document.querySelector('#map').width, document.querySelector('#map').height]")
        assert size == ([h, w] if quarter % 180 else [w, h])
        await tap_room(page, 17)  # le toucher suit la rotation
        await expect(page.locator(".room-chip[data-room='17']")).to_have_attribute("aria-pressed", "true")
        await tap_room(page, 17)
    second = await open_page(live.url, context=page.context)
    await expect(second.locator(".room-chip")).to_have_count(len(ROOMS))
    assert await second.evaluate("S.rotation") == 270  # mémorisée sur cet appareil
    await second.locator("#rotate").click()
    assert await second.evaluate("S.rotation") == 0


async def test_new_map_is_loaded_when_the_robot_moves(live, open_page):
    page = await open_page(live.url)
    await expect(page.locator(".room-chip")).to_have_count(len(ROOMS))
    version = await page.evaluate("S.mapVersion")
    live.world.robot = (100, 130, 0)
    live.service._next_map = 0
    assert await wait_for(lambda: live.service.map_version != version)
    await poll_now(page)
    await page.wait_for_function("v => S.mapVersion !== v", arg=version)


async def test_tap_outside_the_flat_selects_nothing(live, open_page):
    page = await open_page(live.url)
    await expect(page.locator(".room-chip")).to_have_count(len(ROOMS))
    box = await page.locator("#map").bounding_box()
    await page.mouse.click(box["x"] + 1, box["y"] + 1)  # coin du plan : dehors
    await expect(page.locator(".room-chip[aria-pressed=true]")).to_have_count(0)


async def test_long_name_in_a_small_room_is_shrunk(live, open_page):
    page = await open_page(live.url)
    await expect(page.locator(".room-chip")).to_have_count(len(ROOMS))
    version = live.service.map_version
    live.service._room_names[22] = "Toilettes des invités"  # renommée dans l'application Roborock
    live.service._map_raw = None
    live.service._next_map = 0
    assert await wait_for(lambda: live.service.map_version != version)
    await poll_now(page)
    label = page.locator("#overlay text.room-label", has_text="invités")
    await expect(label).to_have_count(1)
    sizes = await page.evaluate(
        "[...document.querySelectorAll('#overlay text.room-label')].map(t => +t.getAttribute('font-size'))"
    )
    assert min(sizes) < max(sizes)  # le nom long a été réduit pour tenir dans la pièce


async def test_selected_room_that_disappears_is_unselected(live, open_page):
    """Pièces redécoupées dans l'application Roborock : la sélection ne garde pas de fantôme."""
    page = await open_page(live.url)
    await page.locator(".room-chip[data-room='21']").click()
    await expect(page.locator("#primary")).to_have_text("Nettoyer Salle de bain")
    await patch_state(page, "d.rooms = d.rooms.filter(r => r.id !== 21)")
    await expect(page.locator(".room-chip")).to_have_count(len(ROOMS) - 1)
    await expect(page.locator("#primary")).to_have_text("Tout nettoyer")


async def test_robot_without_rooms_yet(live, open_page):
    """Robot neuf, jamais cartographié : la page le dit au lieu d'afficher une liste vide."""
    page = await open_page(live.url)
    await patch_state(page, "d.rooms = []")
    await expect(page.locator("#hint")).to_have_text("Aucune pièce sur la carte pour l'instant.")


async def test_plan_not_loaded_yet(live, open_page, browser):
    context = await browser.new_context(viewport={"width": 390, "height": 844})
    await context.route("**/api/map.png*", lambda route: route.abort())
    page = await open_page(live.url, context=context)
    await expect(page.locator(".room-chip")).to_have_count(len(ROOMS))
    await expect(page.locator("#stage-empty")).to_be_visible()
    await page.locator(".room-chip[data-room='16']").click()  # choisir par la liste marche sans plan
    await expect(page.locator("#primary")).to_have_text("Nettoyer Salon")


async def test_robot_in_an_unnamed_area(live, open_page):
    page = await open_page(live.url)
    await expect(page.locator(".room-chip")).to_have_count(len(ROOMS))
    await patch_state(page, "d.status.family = 'cleaning'; d.status.label = 'Nettoyage'; d.map.current_room = 99")
    await expect(page.locator("#live")).to_contain_text("Pièce en cours : Pièce 99")


# ------------------------------------------------------------ commandes


async def test_full_clean_pause_resume_stop(live, open_page):
    page = await open_page(live.url)
    await page.locator("#primary").click()
    await expect(page.locator("#toast")).to_have_text("Nettoyage lancé")
    await expect(page.locator("#state-label")).to_have_text("Nettoyage")
    await expect(page.locator("#primary")).to_have_text("Mettre en pause")
    await expect(page.locator("#secondary button")).to_have_text(["Rentrer à la base", "Faire sonner", "Télécommander"])
    live.world.step()
    await poll_now(page)
    await expect(page.locator("#live")).to_contain_text("Pièce en cours : Salon")
    await expect(page.locator(".room-chip.here")).to_have_count(1)
    await page.locator("#primary").click()
    await expect(page.locator("#toast")).to_have_text("Robot en pause")
    await expect(page.locator("#primary")).to_have_text("Reprendre")
    await expect(page.locator("#live")).to_contain_text("Depuis")
    await page.locator(".room-chip[data-room='21']").click()
    await expect(page.locator("#secondary .instead")).to_have_text("Nettoyer plutôt Salle de bain")
    await page.locator(".room-chip[data-room='21']").click()
    await page.locator("#primary").click()
    await expect(page.locator("#toast")).to_have_text("Nettoyage repris")
    await expect(page.locator("#primary")).to_have_text("Mettre en pause")
    await page.locator(".room-chip[data-room='21']").click()
    await expect(page.locator("#secondary .instead")).to_have_text("Nettoyer plutôt Salle de bain")
    await page.locator("#secondary .instead").click()
    await expect(page.locator("#toast")).to_have_text("Nettoyage lancé : Salle de bain")
    await page.locator("#primary").click()  # pause
    await expect(page.locator("#primary")).to_have_text("Reprendre")
    await page.get_by_role("button", name="Arrêter", exact=True).click()
    await expect(page.locator("#toast")).to_have_text("Nettoyage arrêté")
    await expect(page.locator("#state-label")).to_have_text("En attente")
    await expect(page.locator("#secondary button")).to_have_text(
        ["Tout aspirer sans eau", "Rentrer à la base", "Aspirer ici", "Faire sonner", "Télécommander"]
    )


async def test_return_home_and_locate(live, open_page):
    page = await open_page(live.url)
    await page.get_by_role("button", name="Faire sonner").click()
    await expect(page.locator("#toast")).to_have_text("Le robot sonne")
    await expect(page.locator("#toast")).not_to_have_class("toast show", timeout=5000)  # disparaît seul
    live.world.sim.status.state = S.idle
    await poll_now(page)
    await page.get_by_role("button", name="Rentrer à la base").click()
    await expect(page.locator("#toast")).to_have_text("Le robot rentre à la base")
    await expect(page.locator("#state-label")).to_have_text("Retour à la base")
    await expect(page.locator("#live")).to_have_text("21 m² nettoyés en 20 min")  # dernier nettoyage connu
    await page.get_by_role("button", name="Mettre en pause").click()
    await expect(page.locator("#state-label")).to_have_text("En pause")
    assert sent(live)[-3:] == ["find_me", "app_charge", "app_pause"]


async def test_command_refused_shows_the_reason(live, open_page):
    page = await open_page(live.url)
    await page.route(
        "**/api/action",
        lambda route: route.fulfill(status=409, json={"error": "Le robot a refusé la commande (bac absent)."}),
    )
    await page.locator("#primary").click()
    await expect(page.locator("#toast")).to_have_text("Le robot a refusé la commande (bac absent).")
    await expect(page.locator("#toast")).to_have_attribute("data-tone", "error")
    await page.route("**/api/action", lambda route: route.fulfill(status=500, body="pas du json"))
    await page.locator("#primary").click()
    await expect(page.locator("#toast")).to_have_text("Le serveur n'a pas pu envoyer la commande.")


async def test_double_click_sends_one_command(live, open_page):
    page = await open_page(live.url)
    await page.evaluate("S.busy = true")
    assert await page.evaluate("act('locate')") is False  # déjà une commande en cours
    await page.evaluate("S.busy = false")
    assert "find_me" not in sent(live)


# ------------------------------------------------------------ réglages


async def test_settings(live, open_page):
    page = await open_page(live.url)
    await page.locator("[data-kind=fan] button", has_text="Turbo").click()
    await expect(page.locator("#toast")).to_have_text("Turbo : c'est réglé")
    await expect(page.locator("[data-kind=fan] [aria-pressed=true]")).to_have_text("Turbo")
    assert live.world.sim.status.fan_power == 103
    live.world.sim.status.water_box_status = 0  # serpillière retirée
    await poll_now(page)
    await expect(page.locator("#water-note")).to_be_visible()
    await expect(page.locator("[data-kind=water] button").first).to_be_disabled()
    await page.route("**/api/option", lambda route: route.fulfill(status=409, json={"error": "Réglage refusé"}))
    await page.locator("[data-kind=fan] button", has_text="Max").first.click()
    await expect(page.locator("#toast")).to_have_text("Réglage refusé")
    await page.evaluate("document.querySelector('[data-kind=fan]').click()")  # à côté des boutons : rien
    await patch_state(page, "d.options.mop_route = []")
    await expect(page.locator("#set-mop_route")).to_be_hidden()


async def test_repeat_choice(live, open_page):
    page = await open_page(live.url)
    await page.locator("#repeat [data-repeat='2']").click()
    await expect(page.locator("#repeat [data-repeat='2']")).to_have_attribute("aria-pressed", "true")
    await expect(page.locator("#repeat [data-repeat='1']")).to_have_attribute("aria-pressed", "false")
    await page.evaluate("document.querySelector('#repeat').click()")  # clic à côté des boutons : rien
    await expect(page.locator("#repeat [data-repeat='2']")).to_have_attribute("aria-pressed", "true")


# ------------------------------------------------------------ entretien et manette


async def test_maintenance_levels(live, open_page):
    page = await open_page(live.url)
    await patch_state(page, "d.consumables[0].percent = 15; d.consumables[2].percent = 0; d.consumables[3].percent = 3")
    await expect(page.locator("#care li[data-level=warn]")).to_have_count(1)
    await expect(page.locator("#care li[data-level=due] .left")).to_have_text(["À remplacer", "À nettoyer"])


async def test_docked_robot_does_not_offer_clean_here(live, open_page):
    page = await open_page(live.url)
    await expect(page.locator("#secondary button")).to_have_text(
        ["Tout aspirer sans eau", "Faire sonner", "Télécommander"]
    )


async def test_gamepad_panel(live, open_page):
    page = await open_page(live.url)
    await expect(page.locator("#pad-panel")).to_be_hidden()  # serveur sans manette
    await patch_state(page, "d.gamepad = {available: true, connected: false, name: null, driving: false}")
    await expect(page.locator("#pad-status")).to_contain_text("Branchez une manette")
    await expect(page.locator("#pad-keys")).to_be_hidden()
    await patch_state(
        page, "d.gamepad = {available: true, connected: true, name: 'Xbox Wireless Controller', driving: false}"
    )
    await expect(page.locator("#pad-status")).to_contain_text("Xbox Wireless Controller est branchée")
    await expect(page.locator("#pad-keys")).to_be_visible()
    await patch_state(
        page, "d.gamepad = {available: true, connected: true, name: 'Xbox', driving: true}; d.status.family = 'remote'"
    )
    await expect(page.locator("#pad-status")).to_have_text("Pilotage en cours avec Xbox.")
    await expect(page.locator("#live")).to_have_text("Pilotage à la manette")


# ------------------------------------------------------------ pannes


async def test_robot_error(live, open_page):
    page = await open_page(live.url)
    live.world.sim.status.state = S.error
    live.world.sim.status.error_code = RoborockErrorCode.main_brush_jammed
    await poll_now(page)
    await expect(page.locator(".notice[data-tone=error]")).to_contain_text("La brosse principale est bloquée.")
    await expect(page.locator("#state-dot")).to_have_attribute("data-family", "error")


async def test_robot_unreachable(live, open_page):
    page = await open_page(live.url)
    await expect(page.locator(".room-chip")).to_have_count(len(ROOMS))
    await patch_state(page, 'd.ready = false; d.status = null; d.message = "Le robot ne répond pas pour l\'instant."')
    await expect(page.locator("#state-label")).to_have_text("Injoignable")
    await expect(page.locator(".notice").first).to_contain_text("ne répond pas")
    await expect(page.locator("#primary")).to_be_disabled()
    await expect(page.locator(".room-chip")).to_have_count(len(ROOMS))  # le plan et les pièces restent


async def test_server_unreachable(live, open_page):
    page = await open_page(live.url)
    await expect(page.locator("#state-label")).to_have_text("En charge")
    await page.route("**/api/state", lambda route: route.abort())
    await poll_now(page)
    await expect(page.locator("#state-label")).to_have_text("Hors de portée")
    await expect(page.locator(".notice[data-tone=error]")).to_contain_text("Le serveur ne répond pas")
    await expect(page.locator("#battery")).to_be_hidden()
    await page.unroute("**/api/state")
    await page.route("**/api/state", lambda route: route.fulfill(status=500, body="erreur"))
    await poll_now(page)
    await expect(page.locator("#state-label")).to_have_text("Hors de portée")
    await page.unroute("**/api/state")
    await poll_now(page)
    await expect(page.locator("#state-label")).to_have_text("En charge")


# ------------------------------------------------------------ robustesse du navigateur


async def test_works_without_storage_listformat_resizeobserver_or_vibration(live, open_page):
    """Navigation privée stricte, vieux navigateurs : la page doit fonctionner quand même."""
    page = await open_page(
        live.url,
        init_script="""
            Object.defineProperty(window, 'localStorage', { get() { throw new Error('bloqué'); } });
            delete Intl.ListFormat;
            delete window.ResizeObserver;
            delete Navigator.prototype.vibrate;
        """,
    )
    await expect(page.locator(".room-chip")).to_have_count(len(ROOMS))
    await page.locator("#rotate").click()  # rotation sans stockage : pas d'erreur
    await tap_room(page, 16)
    await tap_room(page, 17)
    await expect(page.locator("#primary")).to_have_text("Nettoyer Salon, Cuisine")


async def test_hidden_tab_polls_less_and_resumes(live, open_page):
    page = await open_page(live.url)
    await expect(page.locator("#state-label")).to_have_text("En charge")
    await page.evaluate(
        """() => { Object.defineProperty(document, 'hidden', { configurable: true, get: () => true });
                   document.dispatchEvent(new Event('visibilitychange')); }"""
    )
    live.world.sim.status.state = S.idle
    assert await wait_for(lambda: live.service.family() == "idle")
    await page.evaluate("poll()")  # l'onglet caché relit quand même, moins souvent
    await expect(page.locator("#state-label")).to_have_text("En attente")
    await page.evaluate("Object.defineProperty(document, 'hidden', { configurable: true, get: () => false })")
    await poll_now(page)


async def test_desktop_layout(live, open_page):
    page = await open_page(live.url, desktop=True)
    await expect(page.locator(".room-chip")).to_have_count(len(ROOMS))
    box = await page.locator(".controls").bounding_box()
    plan = await page.locator(".plan").bounding_box()
    assert box["x"] > plan["x"] + plan["width"] - 1  # commandes à droite du plan
    x, y = await room_point(page, 18)
    await page.mouse.click(x, y)
    await expect(page.locator("#primary")).to_have_text("Nettoyer Chambre parentale")
    await page.set_viewport_size({"width": 1000, "height": 860})  # redimensionnement : étiquettes recalculées
    await expect(page.locator("#overlay text.room-label")).to_have_count(len(ROOMS))


# ------------------------------------------------------------ zones, aspiration seule, voix


async def drag(page, start, end):
    await page.mouse.move(*start)
    await page.mouse.down()
    await page.mouse.move(*end, steps=6)
    await page.mouse.up()


async def test_draw_a_zone_and_clean_it(live, open_page):
    page = await open_page(live.url)
    await expect(page.locator(".room-chip")).to_have_count(len(ROOMS))
    await tap_room(page, 17)  # une pièce choisie avant : la zone la remplace
    await page.locator("#zone-btn").click()
    await expect(page.locator("#zone-btn")).to_have_attribute("aria-pressed", "true")
    await expect(page.locator(".room-chip[aria-pressed=true]")).to_have_count(0)
    await expect(page.locator("#hint")).to_have_text("Glissez sur le plan pour tracer la zone à nettoyer.")
    (x0, y0), (x1, y1) = await room_point(page, 16), await room_point(page, 20)
    await drag(page, (x0, y0), (x1, y1))
    await expect(page.locator("#overlay rect.zone-rect")).to_have_count(1)
    await expect(page.locator("#hint")).to_contain_text("Glissez à nouveau pour la retracer.")
    await expect(page.locator(".room-chip[aria-pressed=true]")).to_have_count(0)  # tracer n'est pas choisir
    await expect(page.locator("#primary")).to_have_text("Nettoyer la zone")
    await expect(page.locator("#secondary button").first).to_have_text("Effacer la zone")
    await page.locator("#primary").click()
    await expect(page.locator("#toast")).to_have_text("Nettoyage de la zone lancé")
    assert sent(live)[-1] == "app_zoned_clean"
    await expect(page.locator("#zone-btn")).to_have_attribute("aria-pressed", "false")
    await expect(page.locator("#overlay rect.zone-rect")).to_have_count(0)
    await expect(page.locator("#state-label")).to_have_text("Nettoyage")
    ax, ay, bx, by, repeat = live.sent[-1][1][0]
    assert ax < bx and ay < by and repeat == 1


async def test_zone_too_small_erased_or_replaced(live, open_page):
    page = await open_page(live.url)
    await expect(page.locator(".room-chip")).to_have_count(len(ROOMS))
    await page.locator("#zone-btn").click()
    await tap_room(page, 16)  # un simple toucher : pas de zone
    await expect(page.locator("#hint")).to_have_text("Zone trop petite : tracez au moins 50 cm de côté.")
    (x0, y0), (x1, y1) = await room_point(page, 18), await room_point(page, 19)
    await drag(page, (x0, y0), (x1, y1 + 40))
    await page.get_by_role("button", name="Effacer la zone").click()
    await expect(page.locator("#zone-btn")).to_have_attribute("aria-pressed", "false")
    await expect(page.locator("#primary")).to_have_text("Tout nettoyer")
    await page.locator("#zone-btn").click()
    await page.locator("#zone-btn").click()  # second appui : on sort du mode zone
    await expect(page.locator("#zone-btn")).to_have_attribute("aria-pressed", "false")
    await page.locator("#zone-btn").click()
    await page.locator(".room-chip[data-room='21']").click()  # choisir une pièce quitte le mode zone
    await expect(page.locator("#zone-btn")).to_have_attribute("aria-pressed", "false")
    await expect(page.locator("#primary")).to_have_text("Nettoyer Salle de bain")


async def test_zone_instead_of_the_running_clean(live, open_page):
    page = await open_page(live.url)
    await page.locator("#primary").click()
    await expect(page.locator("#primary")).to_have_text("Mettre en pause")
    await page.locator("#zone-btn").click()
    (x0, y0), (x1, y1) = await room_point(page, 18), await room_point(page, 19)
    await drag(page, (x0, y0), (x1, y1 + 40))
    await expect(page.locator("#secondary .instead")).to_have_text("Nettoyer plutôt la zone")
    await page.locator("#secondary .instead").click()
    await expect(page.locator("#toast")).to_have_text("Nettoyage de la zone lancé")
    assert sent(live)[-1] == "app_zoned_clean"


async def test_vacuum_only(live, open_page):
    """« Aspirer sans eau » : coupe l'eau de la serpillière, puis lance le nettoyage."""
    page = await open_page(live.url)
    await page.get_by_role("button", name="Tout aspirer sans eau").click()
    await expect(page.locator("#toast")).to_have_text("Nettoyage lancé sans eau. Le débit d'eau reste sur Arrêt.")
    assert live.sent[-2:] == [("set_water_box_custom_mode", [200]), ("app_start", None)]
    await expect(page.locator("[data-kind=water] [aria-pressed=true]")).to_have_text("Arrêt")
    live.world.sim.status.state = S.charging  # de retour sur sa base
    await poll_now(page)
    await expect(page.locator("#state-label")).to_have_text("En charge")
    await expect(page.get_by_role("button", name="Tout aspirer sans eau")).to_have_count(0)  # eau déjà coupée
    live.world.sim.status.water_box_mode = 202
    await poll_now(page)
    await page.locator(".room-chip[data-room='17']").click()
    await page.get_by_role("button", name="Aspirer Cuisine sans eau").click()
    await expect(page.locator("#toast")).to_have_text("Nettoyage lancé sans eau. Le débit d'eau reste sur Arrêt.")
    assert sent(live)[-1] == "set_water_box_custom_mode" and live.world.target_rooms == [17]
    await expect(page.locator(".room-chip[aria-pressed=true]")).to_have_count(0)


async def test_clean_here_size(live, open_page):
    page = await open_page(live.url)
    await expect(page.locator("#spot-size [aria-pressed=true]")).to_have_text("1,5 m")
    await page.locator("#spot-size button", has_text="3 m").click()
    await expect(page.locator("#toast")).to_have_text("« Aspirer ici » : 3 m de côté")
    await expect(page.locator("#spot-size [aria-pressed=true]")).to_have_text("3 m")
    assert live.service.settings.spot_size_m == 3
    await page.route("**/api/setting", lambda route: route.fulfill(status=400, json={"error": "Valeur invalide"}))
    await page.locator("#spot-size button", has_text="1 m").click()
    await expect(page.locator("#toast")).to_have_text("Valeur invalide")
    await expect(page.locator("#spot-size [aria-pressed=true]")).to_have_text("3 m")


async def test_spot_clean_started_on_the_robot_itself(live, open_page):
    """Le bouton du S7 lance un nettoyage localisé : pas de pause, sa reprise serait ambiguë."""
    page = await open_page(live.url)
    await patch_state(page, 'd.status.family = "spot"; d.status.state = "spot_cleaning"; d.status.label = "Nettoyage"')
    await expect(page.locator("#live")).to_have_text("Nettoyage localisé depuis 20 min")
    await expect(page.locator("#primary")).to_have_text("Arrêter")
    await expect(page.locator("#secondary button")).to_have_text(["Rentrer à la base", "Faire sonner", "Télécommander"])


async def test_volume(live, open_page):
    page = await open_page(live.url)
    await expect(page.locator("#volume-out")).to_have_text("70 %")
    await page.locator("#volume").fill("40")
    await expect(page.locator("#toast")).to_have_text("Volume réglé à 40 %")
    assert live.world.volume == 40 and live.world.sounds_played == 1
    await page.route("**/api/volume", lambda route: route.fulfill(status=409, json={"error": "Robot occupé"}))
    await page.locator("#volume").fill("60")
    await expect(page.locator("#toast")).to_have_text("Robot occupé")


async def test_change_the_robot_voice(live, open_page):
    page = await open_page(live.url)
    select, apply, note = page.locator("#voice-select"), page.locator("#voice-apply"), page.locator("#voice-note")
    await expect(select.locator("option")).to_have_text(["English (actuelle)", "Français", "Deutsch"])
    await expect(apply).to_be_disabled()  # c'est déjà la voix du robot
    await expect(note).to_have_text("Voix proposées par Roborock. Le robot télécharge celle que vous choisissez.")
    await select.select_option(label="Deutsch")
    await expect(apply).to_be_enabled()
    await apply.click()
    await expect(page.locator("#toast")).to_have_text("Installation de la voix lancée")
    await expect(note).to_have_text("Voix « Deutsch » installée.")
    await expect(select.locator("option")).to_have_text(["English", "Français", "Deutsch (actuelle)"])
    assert live.world.voice == 7
    await patch_state(page, 'd.voice.install = {id: 5, title: "Français", state: "installing", progress: 50}')
    await expect(note).to_have_text("Installation de « Français » : 50 %")
    await expect(select).to_be_disabled()
    await patch_state(
        page, 'd.voice.install = {id: 5, title: "Français", state: "failed", message: "Échec (erreur 2)."}'
    )
    await expect(note).to_have_text("Échec (erreur 2).")
    await expect(note).to_have_attribute("data-tone", "error")
    await page.route("**/api/voice", lambda route: route.fulfill(status=409, json={"error": "Robot occupé"}))
    await select.select_option(label="Français")
    await apply.click()
    await expect(page.locator("#toast")).to_have_text("Robot occupé")


async def test_voice_list_unavailable_then_retry(live, open_page, browser):
    context = await browser.new_context(viewport={"width": 390, "height": 844})
    await context.route(
        "**/api/voices", lambda route: route.fulfill(status=502, json={"error": "Liste des voix Roborock injoignable."})
    )
    page = await open_page(live.url, context=context)
    await expect(page.locator("#voice-note")).to_have_text("Liste des voix Roborock injoignable.")
    await expect(page.locator("#voice-apply")).to_have_text("Réessayer")
    await expect(page.locator("#voice-select")).to_be_disabled()
    await context.unroute("**/api/voices")
    await page.locator("#voice-apply").click()
    await expect(page.locator("#voice-select option")).to_have_count(3)
    await expect(page.locator("#voice-apply")).to_have_text("Installer")


async def test_open_page_reloads_itself_after_an_update(live, open_page):
    """Le Pi est mis à jour pendant que la page est ouverte (téléphone en veille, application sur
    l'écran d'accueil) : elle se recharge au lieu d'envoyer des ordres que le serveur ne connaît plus."""
    page = await open_page(live.url)
    await expect(page.locator("#state-label")).to_have_text("En charge")
    patched = []

    async def handle(route):
        response = await route.fetch()
        data = await response.json()
        if not patched:  # une seule réponse « nouvelle version », sinon la page rechargerait sans fin
            patched.append(1)
            data["version"] = "nouvelle-version"
        await route.fulfill(response=response, json=data)

    await page.route("**/api/state", handle)
    async with page.expect_event("load"):
        await poll_now(page)
    await expect(page.locator("#state-label")).to_have_text("En charge")
    assert patched


async def test_page_under_a_path(aiohttp_server, fast, tmp_path, open_page):
    """Servie sous /robot/ : plan, état, réglages et commandes passent par des adresses relatives."""
    app = server.make_app(make_opts(tmp_path, demo=True, base_path="/robot"))
    srv = await aiohttp_server(app)
    service = app[server.SERVICE]
    app[server.DEMO_WORLD].stop()
    assert await wait_for(lambda: service.snapshot()["ready"] and service.map_png, 10)
    sent_here = spy(service)
    page = await open_page(str(srv.make_url("/robot")))  # sans barre finale : redirigée
    await expect(page.locator("#state-label")).to_have_text("En charge")
    await expect(page.locator("#overlay text.room-label")).to_have_count(len(ROOMS))  # plan chargé
    await expect(page.locator("#voice-select option")).to_have_count(3)
    await page.get_by_role("button", name="Faire sonner").click()
    await expect(page.locator("#toast")).to_have_text("Le robot sonne")
    assert [c for c, _ in sent_here][-1] == "find_me"
    assert page.url.endswith("/robot/")
