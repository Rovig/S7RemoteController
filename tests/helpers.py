"""Outils partagés par les tests (importables : `from helpers import ...`)."""

from __future__ import annotations

import argparse
import asyncio
import pathlib
from collections.abc import Callable


async def wait_for(predicate: Callable[[], object], timeout: float = 5.0) -> bool:
    """Attend qu'une condition devienne vraie (sans dormir plus que nécessaire)."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        if predicate():
            return True
        await asyncio.sleep(0.02)
    return bool(predicate())


def make_opts(tmp_path: pathlib.Path, **kw) -> argparse.Namespace:
    base = dict(demo=False, data_dir=tmp_path, robot="", no_gamepad=True, base_path="/")
    base.update(kw)
    return argparse.Namespace(**base)


async def refresh(demo, slow: bool = False) -> None:
    """Un relevé complet (état + carte, et pièces/consommables si slow), comme la boucle du service."""
    demo.service._next_map = 0
    if slow:
        demo.service._next_slow = 0
    await demo.service.tick()


def spy(service) -> list:
    """Enregistre chaque commande envoyée au robot (elle part quand même au simulateur)."""
    sent: list = []
    command = service._device.v1_properties.command
    original = command.send

    async def send(cmd, params=None):
        sent.append((cmd.value if hasattr(cmd, "value") else cmd, params))
        return await original(cmd, params)

    command.send = send
    return sent


def swallow_cancellation_once(original):
    """Imite python-roborock sous Python 3.11 : asyncio.wait_for y avale l'annulation
    quand la réponse du robot arrive au même instant."""
    state = {"entered": asyncio.Event(), "swallowed": False}

    async def call(*args, **kwargs):
        state["entered"].set()
        if not state["swallowed"]:
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                state["swallowed"] = True  # avalée : l'appel se termine normalement
        return await original(*args, **kwargs)

    return call, state
