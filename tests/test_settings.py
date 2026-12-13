"""Réglages enregistrés sur le Pi."""

import json

import pytest

from app.settings import DEFAULT_SPOT_SIZE_M, Settings


def test_defaults_in_memory():
    s = Settings()
    assert s.snapshot() == {"spot_size": 1.5, "spot_sizes": [1.0, 1.5, 2.0, 3.0]}
    s.set_spot_size(2)  # sans fichier : rien n'est écrit
    assert s.spot_size_m == 2


def test_saved_and_reloaded(tmp_path):
    path = tmp_path / "settings.json"
    Settings(path).set_spot_size("3")
    assert json.loads(path.read_text()) == {"spot_size_m": 3.0}
    assert Settings(path).spot_size_m == 3
    assert not list(tmp_path.glob("*.tmp"))  # écriture atomique


@pytest.mark.parametrize("value", [0.7, "grand", None])
def test_invalid_sizes_are_refused(value):
    with pytest.raises(ValueError, match="Taille invalide"):
        Settings().set_spot_size(value)


@pytest.mark.parametrize("content", ["{pas du json", '{"spot_size_m": 9}', "{}"])
def test_unreadable_or_unknown_values_fall_back_to_defaults(tmp_path, content, caplog):
    path = tmp_path / "settings.json"
    path.write_text(content)
    assert Settings(path).spot_size_m == DEFAULT_SPOT_SIZE_M


def test_a_size_that_cannot_be_saved_is_not_kept(tmp_path):
    """Carte SD pleine ou en lecture seule : la page et le fichier ne doivent pas se contredire."""
    s = Settings(tmp_path / "absent" / "settings.json")
    with pytest.raises(OSError):
        s.set_spot_size(3)
    assert s.spot_size_m == DEFAULT_SPOT_SIZE_M
