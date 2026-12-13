"""Voix officielles Roborock : liste publiée par Roborock, installée par le robot lui-même.

Depuis le S6, Roborock signe ses packs de voix : on ne peut installer que les siens.
La page donne seulement le numéro de la voix ; l'adresse du pack vient toujours de la
liste officielle, jamais du navigateur.

La liste est rangée par famille de robot (« tanoss » pour le S7). Pour un autre modèle,
ajouter son identifiant court (fin de `roborock.vacuum.aXX`) dans BUCKETS.
"""

from __future__ import annotations

import json
import logging
import re
import time
import zlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import aiohttp

_LOGGER = logging.getLogger(__name__)

BUCKETS = {"a14": "tanoss", "a15": "tanoss"}  # Roborock S7
HOSTS = {  # serveur de l'application Roborock, puis son miroir
    "eu": ("eu-app.roborock.com", "awsde0.fds.api.xiaomi.com"),
    "us": ("us-app.roborock.com", "awsusor0.fds.api.xiaomi.com"),
    "cn": ("cn-app.roborock.com", "cnbj2.fds.api.xiaomi.com"),
}
PKG_HOST_SUFFIXES = (".roborock.com", ".fds.api.xiaomi.com", ".fds.api.mi-img.com")
LIST_TTL_S = 6 * 3600
FETCH_TIMEOUT_S = 15
INFO_MAX_BYTES = 2 * 1024 * 1024
_MD5 = re.compile(r"^[0-9a-fA-F]{32}$")

# État renvoyé par get_sound_progress
INSTALL_DONE = 3
INSTALL_FAILED = 4


class VoiceError(Exception):
    """Message à afficher tel quel."""


@dataclass(frozen=True)
class Voice:
    id: int
    title: str
    lang: str
    url: str
    md5: str
    version: int

    def public(self) -> dict[str, Any]:
        return {"id": self.id, "title": self.title, "lang": self.lang}

    def install_params(self) -> dict[str, Any]:
        return {"sid": self.id, "url": self.url, "md5": self.md5, "sver": self.version}


def region_of(base_url: str | None) -> str:
    """Région du compte d'après l'adresse de son serveur (https://euiot.roborock.com…)."""
    host = urlparse(base_url or "").hostname or ""
    return next((r for r in HOSTS if host.startswith(r)), "us")


def info_urls(model: str, region: str) -> list[str]:
    bucket = BUCKETS.get(model.rsplit(".", 1)[-1].lower())
    if not bucket:
        return []
    return [f"https://{host}/app/{bucket}/voice-pkg/info" for host in HOSTS.get(region, HOSTS["us"])]


def _allowed_pkg(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme == "https" and (parsed.hostname or "").endswith(PKG_HOST_SUFFIXES)


def parse_voices(info: Any) -> list[Voice]:
    """Voix utilisables de la liste Roborock, sans doublons, dans l'ordre de la liste."""
    if not isinstance(info, dict) or not isinstance(info.get("voice_list"), list):
        raise VoiceError("Réponse inattendue de Roborock.")
    items = info["voice_list"] + (info.get("special_voice_list") or [])
    voices: dict[int, Voice] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        sid, url, md5 = item.get("voice_id"), item.get("voice_pkg_url"), item.get("voice_pkg_md5")
        if not isinstance(sid, int) or sid in voices or not isinstance(url, str) or not _allowed_pkg(url):
            continue
        if not isinstance(md5, str) or not _MD5.match(md5):
            continue
        version = item.get("version")
        lang = str(item.get("lang") or "")
        voices[sid] = Voice(
            id=sid,
            title=str(item.get("voice_title") or lang or f"Voix {sid}"),
            lang=lang,
            url=url,
            md5=md5.lower(),
            version=version if isinstance(version, int) else 1,
        )
    return list(voices.values())


async def http_fetch(url: str) -> bytes:
    timeout = aiohttp.ClientTimeout(total=FETCH_TIMEOUT_S)
    async with aiohttp.ClientSession(timeout=timeout) as session, session.get(url, allow_redirects=False) as resp:
        if resp.status != 200:
            raise VoiceError(f"HTTP {resp.status}")
        data = bytearray()
        async for chunk in resp.content.iter_chunked(64 * 1024):
            data += chunk
            if len(data) > INFO_MAX_BYTES:
                raise VoiceError("réponse trop grande")
    return bytes(data)


def _decode(raw: bytes) -> Any:
    if raw[:2] == b"\x1f\x8b":  # parfois servi compressé, sans le dire
        raw = zlib.decompressobj(wbits=31).decompress(raw, INFO_MAX_BYTES + 1)  # 31 : format gzip
        if len(raw) > INFO_MAX_BYTES:
            raise VoiceError("réponse trop grande")
    return json.loads(raw)


class VoiceCatalog:
    """Liste officielle, gardée quelques heures pour ne pas la redemander à chaque visite."""

    def __init__(
        self,
        region: str,
        fetch: Callable[[str], Awaitable[bytes]] = http_fetch,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._region = region
        self._fetch = fetch
        self._clock = clock
        self._cached: tuple[str, float, list[Voice]] | None = None

    async def voices(self, model: str) -> list[Voice]:
        now = self._clock()
        if self._cached and self._cached[0] == model and now - self._cached[1] < LIST_TTL_S:
            return self._cached[2]
        urls = info_urls(model, self._region)
        if not urls:
            raise VoiceError("Les voix de ce modèle de robot ne sont pas encore connues de la page.")
        errors = []
        for url in urls:
            try:
                voices = parse_voices(_decode(await self._fetch(url)))
            except Exception as err:  # noqa: BLE001
                errors.append(f"{urlparse(url).hostname} : {err}")
                continue
            self._cached = (model, now, voices)
            return voices
        _LOGGER.warning("Liste des voix indisponible : %s", " ; ".join(errors))
        raise VoiceError("Liste des voix Roborock injoignable (Internet ?). Réessayez plus tard.")


class StaticCatalog:
    """Liste fixe (démo, tests) : même interface que VoiceCatalog."""

    def __init__(self, voices: list[Voice]) -> None:
        self._voices = voices

    async def voices(self, model: str) -> list[Voice]:
        return self._voices


def first_dict(result: Any) -> dict[str, Any]:
    """Les réponses du robot arrivent parfois dans une liste d'un seul élément."""
    if isinstance(result, list) and result:
        result = result[0]
    return result if isinstance(result, dict) else {}


def first_int(result: Any) -> int | None:
    if isinstance(result, list) and result:
        result = result[0]
    return result if isinstance(result, int) and not isinstance(result, bool) else None
