"""Tests navigateur : la vraie page, dans Chromium, contre le vrai serveur et le faux S7.

Lancement : pytest -m e2e   (il faut avoir fait : python -m playwright install chromium)

Deux garanties en plus des assertions de chaque test :
  - aucune erreur JavaScript ne doit apparaître dans la console (vérifié à la fin de chaque test) ;
  - la couverture de app/static/app.js est mesurée par le profileur de Chromium (CDP),
    cumulée sur tous les tests, et doit atteindre JS_COVERAGE_MIN (sinon la session échoue).
"""

from __future__ import annotations

import pathlib
from types import SimpleNamespace
from urllib.parse import urlparse

import pytest
from helpers import make_opts, spy, wait_for

from app import server

APP_JS = pathlib.Path(__file__).resolve().parents[2] / "app" / "static" / "app.js"
JS_COVERAGE_MIN = 100.0

MOBILE = dict(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True, has_touch=True)
DESKTOP = dict(viewport={"width": 1366, "height": 860})


class JsCoverage:
    """Cumule la couverture « par bloc » de V8 pour app.js, sur toutes les pages ouvertes."""

    def __init__(self, source: str) -> None:
        # V8 compte les positions en unités UTF-16 et Python en caractères : identiques tant
        # que app.js n'a pas de caractère hors du plan de base (émoji…). Sinon, adapter add().
        assert all(ord(c) <= 0xFFFF for c in source), "app.js : caractère hors BMP, voir JsCoverage"
        self.source = source
        self.hit = bytearray(len(source))
        self.pages = 0

    def add(self, profile: dict) -> None:
        n = len(self.source)
        for script in profile["result"]:
            if urlparse(script["url"]).path != "/static/app.js":  # adresse versionnée : /static/app.js?v=…
                continue
            # V8 donne des plages imbriquées, de l'extérieur vers l'intérieur : la dernière gagne.
            counts = [1] * n
            for function in script["functions"]:
                for r in function["ranges"]:
                    start, end = r["startOffset"], min(r["endOffset"], n)
                    counts[start:end] = [r["count"]] * (end - start)
            for i, c in enumerate(counts):
                if c:
                    self.hit[i] = 1
            self.pages += 1

    def report(self) -> tuple[float, list[int]]:
        """(pourcentage de code exécuté, lignes contenant du code jamais exécuté)."""
        total = covered = 0
        missing: list[int] = []
        offset = 0
        for number, line in enumerate(self.source.splitlines(keepends=True), start=1):
            code = line.strip()
            if code and not code.startswith("//"):
                chars = [i for i in range(offset, offset + len(line)) if not line[i - offset].isspace()]
                hit = sum(self.hit[i] for i in chars)
                total += len(chars)
                covered += hit
                if hit < len(chars):
                    missing.append(number)
            offset += len(line)
        return (100.0 * covered / total if total else 100.0), missing


COVERAGE = JsCoverage(APP_JS.read_text(encoding="utf-8"))


def pytest_terminal_summary(terminalreporter):
    if not COVERAGE.pages:
        return
    percent, missing = COVERAGE.report()
    terminalreporter.write_sep("-", "couverture JavaScript (app/static/app.js)")
    terminalreporter.write_line(
        f"{percent:.2f} % du code exécuté ({COVERAGE.pages} pages ouvertes), minimum {JS_COVERAGE_MIN} %"
    )
    if missing:
        terminalreporter.write_line("lignes pas entièrement couvertes : " + ", ".join(map(str, missing)))


def pytest_sessionfinish(session, exitstatus):
    if COVERAGE.pages and COVERAGE.report()[0] < JS_COVERAGE_MIN:
        session.exitstatus = 1


# ------------------------------------------------------------------ fixtures


@pytest.fixture
async def live(aiohttp_server, fast, tmp_path):
    """Serveur réel sur un port local, faux S7 figé (les tests le font bouger avec world.step())."""
    app = server.make_app(make_opts(tmp_path, demo=True))
    srv = await aiohttp_server(app)
    service, world = app[server.SERVICE], app[server.DEMO_WORLD]
    world.stop()
    assert await wait_for(lambda: service.snapshot()["ready"] and service.map_png, 10)
    return SimpleNamespace(url=str(srv.make_url("/")), app=app, service=service, world=world, sent=spy(service))


@pytest.fixture
async def unconfigured(aiohttp_server, tmp_path):
    srv = await aiohttp_server(server.make_app(make_opts(tmp_path)))
    return SimpleNamespace(url=str(srv.make_url("/")))


@pytest.fixture
async def browser():
    playwright = pytest.importorskip("playwright.async_api")
    async with playwright.async_playwright() as p:
        b = await p.chromium.launch()
        yield b
        await b.close()


@pytest.fixture
async def open_page(browser):
    """open_page(url, desktop=False, init_script=None, context=None, **options) -> page.

    Chaque page mesure la couverture JS et échoue si une erreur JavaScript survient.
    """
    opened = []

    async def _open(url, desktop=False, init_script=None, context=None, **options):
        ctx = context or await browser.new_context(**(DESKTOP if desktop else MOBILE), **options)
        page = await ctx.new_page()
        if init_script:
            await page.add_init_script(init_script)
        cdp = await ctx.new_cdp_session(page)
        await cdp.send("Profiler.enable")
        await cdp.send("Profiler.startPreciseCoverage", {"callCount": True, "detailed": True})
        errors: list[str] = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        opened.append((page, cdp, errors))
        await page.goto(url)
        return page

    yield _open
    for page, cdp, _errors in opened:
        if not page.is_closed():
            COVERAGE.add(await cdp.send("Profiler.takePreciseCoverage"))
    problems = [e for _, _, errors in opened for e in errors]
    assert not problems, f"erreurs JavaScript : {problems}"
