"""Fixtures partagées.

`demo` démarre le vrai serveur sur un faux S7 (simulateur de python-roborock) :
les tests passent par exactement le même code qu'avec le vrai robot.

Pour des tests déterministes, rien ne tourne tout seul : la simulation avance
avec `world.step()` et le service fait un relevé avec `await refresh(demo)`.
"""

from __future__ import annotations

import asyncio
import pathlib
import sys
from types import SimpleNamespace

import pytest

TESTS = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent))  # le projet (app, login)
sys.path.insert(0, str(TESTS))  # helpers

from helpers import make_opts, spy, wait_for  # noqa: E402

from app import robot, server  # noqa: E402


@pytest.fixture
def fast(monkeypatch):
    """Cadences du service raccourcies pour que les tests restent rapides."""
    monkeypatch.setattr(robot, "STATUS_ACTIVE_S", 0.05)
    monkeypatch.setattr(robot, "STATUS_IDLE_S", 0.05)
    monkeypatch.setattr(robot, "MAP_ACTIVE_S", 0.05)
    monkeypatch.setattr(robot, "MAP_IDLE_S", 0.05)
    monkeypatch.setattr(robot, "MAP_REMOTE_S", 0.05)
    monkeypatch.setattr(robot, "RC_SYNC_GRACE_S", 0.3)
    monkeypatch.setattr(robot, "RC_PAUSE_WAIT_S", 0)
    monkeypatch.setattr(robot, "RC_EXIT_TIMEOUT_S", 0.2)
    monkeypatch.setattr(robot, "START_CONFIRM_S", 0.2)
    monkeypatch.setattr(robot, "CONFIRM_POLL_S", 0.01)
    monkeypatch.setattr(robot, "CONNECT_RETRY_S", 0)


@pytest.fixture
async def demo(aiohttp_client, fast, tmp_path):
    app = server.make_app(make_opts(tmp_path, demo=True))
    client = await aiohttp_client(app)
    service = app[server.SERVICE]
    world = app[server.DEMO_WORLD]
    world.stop()  # simulation pilotée par les tests
    assert await wait_for(lambda: service.snapshot()["ready"] and service.map_png, 10)
    service._task.cancel()  # relevés pilotés par les tests
    await asyncio.gather(service._task, return_exceptions=True)
    return SimpleNamespace(client=client, app=app, service=service, world=world, sent=spy(service))
