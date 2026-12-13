"""Réglages de la page enregistrés sur le Raspberry Pi (partagés par tous les écrans et la manette)."""

from __future__ import annotations

import json
import logging
import os
import pathlib
from typing import Any

_LOGGER = logging.getLogger(__name__)

SPOT_SIZES_M = (1.0, 1.5, 2.0, 3.0)  # côté du carré nettoyé par « Aspirer ici »
DEFAULT_SPOT_SIZE_M = 1.5


class Settings:
    def __init__(self, path: pathlib.Path | None = None) -> None:
        self._path = path  # None : réglages en mémoire seulement (démo, tests)
        self.spot_size_m = DEFAULT_SPOT_SIZE_M
        self._load()

    def _load(self) -> None:
        if self._path is None or not self._path.exists():
            return
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            size = float(data["spot_size_m"])
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Réglages illisibles (%r) : valeurs par défaut", err)
            return
        if size in SPOT_SIZES_M:
            self.spot_size_m = size

    def set_spot_size(self, value: Any) -> None:
        try:
            size = float(value)
        except (TypeError, ValueError) as err:
            raise ValueError("Taille invalide") from err
        if size not in SPOT_SIZES_M:
            raise ValueError("Taille invalide")
        self._save(size)  # d'abord sur disque : en cas d'échec (OSError), rien ne change
        self.spot_size_m = size

    def _save(self, size: float) -> None:
        if self._path is None:
            return
        tmp = self._path.with_name(self._path.name + ".tmp")
        tmp.write_text(json.dumps({"spot_size_m": size}), encoding="utf-8")
        os.replace(tmp, self._path)  # jamais de fichier à moitié écrit

    def snapshot(self) -> dict[str, Any]:
        return {"spot_size": self.spot_size_m, "spot_sizes": list(SPOT_SIZES_M)}
