"""Voix officielles Roborock : liste, filtres de sécurité, cache."""

import gzip
import json

import pytest
from aiohttp import web

from app import voice
from app.voice import StaticCatalog, Voice, VoiceCatalog, VoiceError

MD5 = "e4681aee0381290597475a598fdfdda6"


def item(sid, **kw):
    base = {
        "voice_id": sid,
        "version": 7,
        "lang": "fr",
        "voice_title": "Français",
        "voice_pkg_url": f"https://awsde0.fds.api.xiaomi.com/app/tanoss/voice-pkg/package/{sid}.pkg",
        "voice_pkg_md5": MD5,
    }
    base.update(kw)
    return base


INFO = {"voice_list": [item(3, lang="en", voice_title="English"), item(5)], "special_voice_list": [item(40)]}


@pytest.mark.parametrize(
    "base_url, region",
    [
        ("https://euiot.roborock.com", "eu"),
        ("https://usiot.roborock.com", "us"),
        ("https://cniot.roborock.com", "cn"),
        ("https://ruiot.roborock.com", "us"),
        (None, "us"),
    ],
)
def test_region_of(base_url, region):
    assert voice.region_of(base_url) == region


def test_info_urls_for_the_s7():
    assert voice.info_urls("roborock.vacuum.a15", "eu") == [
        "https://eu-app.roborock.com/app/tanoss/voice-pkg/info",
        "https://awsde0.fds.api.xiaomi.com/app/tanoss/voice-pkg/info",
    ]
    assert voice.info_urls("roborock.vacuum.a15", "xx")[0].startswith("https://us-app.")
    assert voice.info_urls("roborock.vacuum.a999", "eu") == []


def test_parse_voices():
    voices = voice.parse_voices(INFO)
    assert [v.id for v in voices] == [3, 5, 40]
    assert voices[0].public() == {"id": 3, "title": "English", "lang": "en"}
    assert voices[1].install_params() == {"sid": 5, "url": voices[1].url, "md5": MD5, "sver": 7}


def test_parse_voices_skips_anything_unsafe_or_broken():
    bad = [
        "texte",
        item("5"),  # numéro qui n'est pas un entier
        item(6, voice_pkg_url="http://awsde0.fds.api.xiaomi.com/x.pkg"),  # pas https
        item(7, voice_pkg_url="https://example.com/x.pkg"),  # hôte inconnu
        item(8, voice_pkg_url=None),
        item(9, voice_pkg_md5="abc"),
        item(10, voice_pkg_md5=None),
        item(3, voice_title="Doublon"),
    ]
    ok = item(11, voice_title=None, lang=None, version="2", voice_pkg_md5=MD5.upper())
    voices = voice.parse_voices({"voice_list": [item(3), *bad, ok]})
    assert [v.id for v in voices] == [3, 11]
    assert voices[1].title == "Voix 11" and voices[1].version == 1 and voices[1].md5 == MD5


@pytest.mark.parametrize("info", [[], {}, {"voice_list": "x"}])
def test_parse_voices_rejects_unexpected_answers(info):
    with pytest.raises(VoiceError, match="inattendue"):
        voice.parse_voices(info)


def test_first_dict_and_first_int():
    assert voice.first_dict([{"a": 1}]) == {"a": 1}
    assert voice.first_dict({"a": 1}) == {"a": 1}
    assert voice.first_dict([]) == {} and voice.first_dict("ok") == {}
    assert voice.first_int([42]) == 42 and voice.first_int(7) == 7
    assert voice.first_int([True]) is None and voice.first_int("ok") is None and voice.first_int([]) is None


class Fetch:
    def __init__(self, answers):
        self.answers = answers
        self.urls = []

    async def __call__(self, url):
        self.urls.append(url)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


async def test_catalog_falls_back_to_the_mirror_then_caches():
    fetch = Fetch([VoiceError("HTTP 403"), gzip.compress(json.dumps(INFO).encode())])
    now = [0.0]
    catalog = VoiceCatalog("eu", fetch=fetch, clock=lambda: now[0])
    assert [v.id for v in await catalog.voices("roborock.vacuum.a15")] == [3, 5, 40]
    assert len(fetch.urls) == 2 and "fds.api.xiaomi.com" in fetch.urls[1]
    now[0] = voice.LIST_TTL_S - 1
    await catalog.voices("roborock.vacuum.a15")
    assert len(fetch.urls) == 2  # encore en cache
    fetch.answers.append(json.dumps(INFO).encode())
    now[0] = voice.LIST_TTL_S + 1
    await catalog.voices("roborock.vacuum.a15")
    assert len(fetch.urls) == 3  # périmée : redemandée


async def test_catalog_errors(caplog):
    catalog = VoiceCatalog("eu", fetch=Fetch([b"{pas du json", VoiceError("HTTP 500")]))
    with pytest.raises(VoiceError, match="injoignable"):
        await catalog.voices("roborock.vacuum.a15")
    assert "Liste des voix indisponible" in caplog.text
    with pytest.raises(VoiceError, match="pas encore connues"):
        await VoiceCatalog("eu", fetch=Fetch([])).voices("roborock.vacuum.a999")


async def test_static_catalog():
    v = Voice(id=1, title="A", lang="fr", url="https://x.roborock.com/a.pkg", md5=MD5, version=1)
    assert await StaticCatalog([v]).voices("n'importe quel modèle") == [v]


async def test_http_fetch(aiohttp_server):
    async def info(request):
        return web.Response(body=b'{"voice_list": []}', content_type="application/octet-stream")

    async def big(request):
        return web.Response(body=b"x" * (voice.INFO_MAX_BYTES + 1))

    async def moved(request):
        raise web.HTTPFound("/info")

    app = web.Application()
    app.router.add_get("/info", info)
    app.router.add_get("/big", big)
    app.router.add_get("/moved", moved)
    server = await aiohttp_server(app)
    assert await voice.http_fetch(str(server.make_url("/info"))) == b'{"voice_list": []}'
    with pytest.raises(VoiceError, match="trop grande"):
        await voice.http_fetch(str(server.make_url("/big")))
    with pytest.raises(VoiceError, match="HTTP 302"):  # pas de redirection vers un autre hôte
        await voice.http_fetch(str(server.make_url("/moved")))


def test_compressed_answer_cannot_fill_the_memory_of_the_pi():
    """La limite de taille vaut aussi une fois décompressée (2 Mo compressés peuvent faire 2 Go)."""
    bomb = gzip.compress(b" " * (voice.INFO_MAX_BYTES + 1))
    with pytest.raises(VoiceError, match="trop grande"):
        voice._decode(bomb)
    assert voice._decode(gzip.compress(b'{"voice_list": []}')) == {"voice_list": []}
