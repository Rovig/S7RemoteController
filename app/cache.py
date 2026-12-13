"""Cache de python-roborock sur disque, qui ne peut pas bloquer le démarrage.

Remplace roborock.devices.file_cache.FileCache, qui vide le fichier avant de l'écrire.
Or python-roborock 7.40.1 range dans le cache un objet interne impossible à enregistrer
(le trait « device_features ») : chaque écriture échouait et laissait un fichier vide, et
le démarrage suivant échouait avec « Ran out of input ». Ici :
  - ce qui ne peut pas s'enregistrer est laissé de côté (la bibliothèque le redemande au robot) ;
  - l'écriture passe par un fichier temporaire remplacé d'un coup (jamais de fichier à moitié écrit) ;
  - un fichier illisible est ignoré : ce n'est qu'un cache, la bibliothèque redemande au cloud.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import os
import pathlib
import pickle

from roborock.devices.cache import CacheData

_LOGGER = logging.getLogger(__name__)


class SafeFileCache:
    """Implémente le protocole roborock.devices.cache.Cache (get, set), plus flush()."""

    def __init__(self, path: pathlib.Path) -> None:
        self._path = path
        self._data: CacheData | None = None

    async def get(self) -> CacheData:
        if self._data is None:
            self._data = await asyncio.to_thread(self._load)
        return self._data

    async def set(self, value: CacheData) -> None:
        self._data = value

    async def flush(self) -> None:
        if self._data is not None:
            await asyncio.to_thread(self._store, self._data)

    def _load(self) -> CacheData:
        try:
            data = pickle.loads(self._path.read_bytes())
        except FileNotFoundError:
            return CacheData()
        except Exception as err:  # noqa: BLE001 - fichier vide, tronqué, d'une autre version…
            _LOGGER.warning("Cache illisible (%r) : il sera recréé", err)
            return CacheData()
        if not isinstance(data, CacheData):
            _LOGGER.warning("Cache inattendu (%s) : il sera recréé", type(data).__name__)
            return CacheData()
        return data

    def _store(self, data: CacheData) -> None:
        payload = _dumps(data)  # avant de toucher au fichier : une erreur ici ne casse rien
        tmp = self._path.with_name(self._path.name + ".tmp")
        tmp.write_bytes(payload)
        os.replace(tmp, self._path)  # atomique : l'ancien ou le nouveau fichier, jamais un mélange


def _dumps(data: CacheData) -> bytes:
    try:
        return pickle.dumps(data)
    except Exception:  # noqa: BLE001 - voir l'en-tête : objet interne de la bibliothèque
        _LOGGER.debug("Cache : données non enregistrables laissées de côté", exc_info=True)
    return pickle.dumps(_scrub(data))


def _scrub(value):
    """Copie de `value` où ce qui ne peut pas s'enregistrer est remplacé par None."""
    if _picklable(value):
        return value
    if dataclasses.is_dataclass(value):
        fields = {f.name: _scrub(getattr(value, f.name)) for f in dataclasses.fields(value) if f.init}
        try:
            return dataclasses.replace(value, **fields)
        except TypeError:  # objet interne qui ressemble à une donnée (le trait device_features)
            return None
    if isinstance(value, dict):
        return {key: _scrub(item) for key, item in value.items()}
    return None


def _picklable(value) -> bool:
    try:
        pickle.dumps(value)
    except Exception:  # noqa: BLE001
        return False
    return True
