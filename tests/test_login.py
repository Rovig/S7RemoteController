"""Liaison du compte Roborock (login.py), sans réseau : l'API Roborock est simulée."""

import json
import pathlib
import stat
from types import SimpleNamespace

import pytest
from roborock.exceptions import RoborockException

import login
from app.demo import DEMO_USER_DATA
from app.server import load_session


class FakeClient:
    """Imite RoborockApiClient ; chaque test règle ses réponses."""

    fail_request = fail_login = fail_base_url = False

    def __init__(self, username):
        self.username = username

    async def request_code_v4(self):
        if self.fail_request:
            raise RoborockException("trop de demandes")

    async def code_login_v4(self, code):
        if self.fail_login or code != "123456":
            raise RoborockException("code invalide")
        return DEMO_USER_DATA

    @property
    async def base_url(self):
        if self.fail_base_url:
            raise RoborockException("région inconnue")
        return "https://euiot.roborock.com"


class FakeManager:
    def __init__(self, devices):
        self.devices = devices
        self.closed = False

    async def get_devices(self):
        return self.devices

    async def close(self):
        self.closed = True


@pytest.fixture
def run(monkeypatch, tmp_path):
    """Lance login.main() avec des réponses tapées au clavier et une API simulée."""
    FakeClient.fail_request = FakeClient.fail_login = FakeClient.fail_base_url = False
    monkeypatch.setattr(login, "RoborockApiClient", FakeClient)
    managers = []

    async def create(params, cache=None):
        if getattr(run_, "manager_error", None):
            raise run_.manager_error
        managers.append(FakeManager(run_.devices))
        return managers[-1]

    monkeypatch.setattr(login, "create_device_manager", create)

    async def run_(*answers, devices=None, manager_error=None):
        run_.devices = (
            devices
            if devices is not None
            else [SimpleNamespace(name="Roborock S7", product=SimpleNamespace(model="roborock.vacuum.a15"))]
        )
        run_.manager_error = manager_error
        replies = iter(answers)
        monkeypatch.setattr("builtins.input", lambda prompt="": next(replies))
        return await login.main(tmp_path)

    run_.managers = managers
    run_.dir = tmp_path
    return run_


async def test_successful_login_writes_a_private_session(run, capsys):
    assert await run("  romain@example.com ", "123456") == 0
    path = run.dir / "session.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    data = json.loads(path.read_text())
    assert data["username"] == "romain@example.com" and data["base_url"] == "https://euiot.roborock.com"
    params = load_session(run.dir)  # le serveur relit exactement ce fichier
    assert params.user_data.rriot.u == DEMO_USER_DATA.rriot.u
    out = capsys.readouterr().out
    assert "Roborock S7 (roborock.vacuum.a15)" in out and "systemctl restart" in out
    assert run.managers[0].closed


async def test_existing_session_is_replaced_and_stays_private(run):
    path = run.dir / "session.json"
    path.write_text("ancien")
    path.chmod(0o644)
    assert await run("romain@example.com", "123456") == 0
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and "ancien" not in path.read_text()


async def test_empty_email(run, capsys):
    assert await run("   ") == 1
    assert "E-mail vide" in capsys.readouterr().out
    assert not (run.dir / "session.json").exists()


async def test_code_cannot_be_sent(run, capsys):
    FakeClient.fail_request = True
    assert await run("romain@example.com") == 1
    assert "Impossible d'envoyer le code" in capsys.readouterr().out


async def test_wrong_code(run, capsys):
    assert await run("romain@example.com", "000000") == 1
    assert "Connexion refusée" in capsys.readouterr().out
    assert not (run.dir / "session.json").exists()


async def test_region_unknown_is_not_blocking(run):
    FakeClient.fail_base_url = True
    assert await run("romain@example.com", "123456") == 0
    assert json.loads((run.dir / "session.json").read_text())["base_url"] is None


async def test_account_without_robot(run, capsys):
    assert await run("romain@example.com", "123456", devices=[]) == 0
    assert "Aucun robot trouvé" in capsys.readouterr().out


async def test_robot_list_unavailable_is_not_blocking(run, capsys):
    assert await run("romain@example.com", "123456", manager_error=ConnectionError("hors ligne")) == 0
    assert "Ce n'est pas bloquant" in capsys.readouterr().out
    assert (run.dir / "session.json").exists()


async def test_interrupted_write_keeps_the_previous_session(run, monkeypatch):
    """Carte SD pleine ou coupure pendant l'écriture : l'ancienne session reste utilisable."""
    assert await run("romain@example.com", "123456") == 0
    path = run.dir / "session.json"
    before = path.read_text()
    real_write = pathlib.Path.write_text

    def half_write(self, text, *args, **kwargs):
        real_write(self, text[:20], *args, **kwargs)
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(pathlib.Path, "write_text", half_write)
    with pytest.raises(OSError):
        await run("autre@example.com", "123456")
    assert path.read_text() == before
    assert stat.S_IMODE((run.dir / "session.json.tmp").stat().st_mode) == 0o600
