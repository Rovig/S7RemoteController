"""Aides pour piloter la page dans les tests navigateur."""


async def poll_now(page) -> None:
    """Demande à la page de relire l'état tout de suite (comme au retour sur l'onglet)."""
    await page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")


async def room_point(page, room_id: int) -> tuple[float, float]:
    """Coordonnées écran du centre (étiquette) d'une pièce sur le plan, quelle que soit la rotation."""
    return await page.evaluate(
        """(id) => {
            const p = S.labelAt.get(id);
            const [vx, vy] = toView(p.x, p.y);
            const c = document.querySelector('#map');
            const r = c.getBoundingClientRect();
            return [r.left + vx * r.width / c.width, r.top + vy * r.height / c.height];
        }""",
        room_id,
    )


async def tap_room(page, room_id: int) -> None:
    x, y = await room_point(page, room_id)
    await page.mouse.click(x, y)


async def patch_state(page, change: str) -> None:
    """Modifie chaque réponse de /api/state avant que la page ne la lise.

    `change` est du JavaScript qui modifie `d` (l'état), par exemple "d.status.battery = 12".
    Sert aux cas difficiles à obtenir avec le simulateur (manette branchée, filtre usé…).
    """

    async def handle(route):
        response = await route.fetch()
        data = await response.json()
        data = await page.evaluate(f"(d) => {{ {change}; return d; }}", data)
        await route.fulfill(response=response, json=data)

    await page.unroute("**/api/state")
    await page.route("**/api/state", handle)
    await poll_now(page)
