"""Cache sur disque : ne doit jamais empêcher le service de démarrer, ni se corrompre."""

import logging
import pickle

import pytest
from roborock.devices.cache import CacheData

from app.cache import SafeFileCache


@pytest.fixture
def path(tmp_path):
    return tmp_path / "cache.pkl"


async def test_missing_file_gives_an_empty_cache(path):
    data = await SafeFileCache(path).get()
    assert isinstance(data, CacheData) and data.home_data is None


async def test_roundtrip(path):
    cache = SafeFileCache(path)
    data = await cache.get()
    data.network_info = {"robot": "info"}
    await cache.set(data)
    await cache.flush()
    again = await SafeFileCache(path).get()
    assert again.network_info == {"robot": "info"}
    assert not path.with_name("cache.pkl.tmp").exists()


@pytest.mark.parametrize(
    "content, reason",
    [
        (b"", "Ran out of input"),  # écriture interrompue : le cas vu sur le Pi
        (b"\x80\x04\x95 tronque", "pickle"),
        (pickle.dumps({"ancien": "format"}), "inattendu"),
    ],
)
async def test_unreadable_file_is_replaced_by_an_empty_cache(path, caplog, content, reason):
    path.write_bytes(content)
    cache = SafeFileCache(path)
    data = await cache.get()
    assert isinstance(data, CacheData)
    assert "il sera recréé" in caplog.text and reason in caplog.text
    await cache.flush()  # le fichier abîmé est remplacé par un bon
    assert isinstance(pickle.loads(path.read_bytes()), CacheData)


async def test_failed_write_keeps_the_previous_file(path, monkeypatch):
    cache = SafeFileCache(path)
    await cache.get()
    await cache.flush()
    good = path.read_bytes()

    def boom(_data):
        raise pickle.PicklingError("objet impossible à enregistrer")

    monkeypatch.setattr("app.cache.pickle.dumps", boom)
    with pytest.raises(pickle.PicklingError):
        await cache.flush()
    assert path.read_bytes() == good  # l'ancien cache est intact


async def test_flush_before_anything_was_read_writes_nothing(path):
    await SafeFileCache(path).flush()
    assert not path.exists()


async def test_get_reads_the_disk_only_once(path, caplog):
    caplog.set_level(logging.WARNING)
    path.write_bytes(b"")
    cache = SafeFileCache(path)
    first = await cache.get()
    assert await cache.get() is first
    assert caplog.text.count("il sera recréé") == 1


async def test_cache_is_saved_although_the_library_puts_an_internal_object_in_it(tmp_path, fast):
    """Régression (vu sur le Pi) : python-roborock 7.40.1 range dans le cache un objet interne
    (le trait « device_features ») impossible à enregistrer. Toute écriture échouait, et le
    FileCache de la bibliothèque laissait alors un fichier vide qui bloquait le démarrage suivant."""
    from helpers import wait_for
    from roborock.devices.device_manager import UserParams

    from app.demo import DEMO_USER_DATA, demo_cloud
    from app.robot import RobotService

    path = tmp_path / "cache.pkl"
    with demo_cloud():
        service = RobotService(UserParams(username="d@e.com", user_data=DEMO_USER_DATA), cache=SafeFileCache(path))
        await service.start()
        assert await wait_for(lambda: service.snapshot()["ready"])
        await service.stop()  # enregistre le cache, comme `systemctl restart`
    saved = pickle.loads(path.read_bytes())
    assert isinstance(saved, CacheData) and saved.home_data is not None
    assert saved.home_data.devices[0].duid == "demo_s7"


def test_scrub_keeps_everything_that_can_be_saved():
    from dataclasses import dataclass, field

    from app.cache import _scrub

    @dataclass
    class Inner:
        ok: int = 1
        bad: object = None

    @dataclass
    class Outer:
        name: str = "S7"
        devices: dict = field(default_factory=dict)

    def local_function():  # comme l'objet interne de la bibliothèque : impossible à enregistrer
        pass

    @dataclass
    class Trait(Inner):  # comme DeviceFeaturesTrait : une donnée en apparence, mais pas reconstructible
        def __init__(self, channel):
            super().__init__(bad=channel)

    clean = _scrub(Outer(devices={"a": Inner(bad=local_function), "b": Inner(), "c": Trait(local_function)}))
    assert clean == Outer(devices={"a": Inner(bad=None), "b": Inner(), "c": None})
    assert _scrub(local_function) is None
    assert _scrub([1, 2]) == [1, 2]
