"""Relie le compte Roborock au Pi (à lancer une seule fois).

    ./venv/bin/python login.py

Le script demande l'e-mail du compte Roborock, envoie un code par e-mail,
puis enregistre le jeton de session dans data/session.json (lisible par ce
seul utilisateur). Le mot de passe n'est jamais demandé ni stocké.
"""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent
DATA = pathlib.Path(os.environ.get("ROBOROCK_WEB_DATA", ROOT / "data"))


async def main() -> int:
    from roborock.devices.device_manager import UserParams, create_device_manager
    from roborock.exceptions import RoborockException
    from roborock.web_api import RoborockApiClient

    DATA.mkdir(parents=True, exist_ok=True)
    print("Liaison du compte Roborock\n")
    email = input("E-mail du compte Roborock (celui de l'application) : ").strip()
    if not email:
        print("E-mail vide, abandon.")
        return 1

    client = RoborockApiClient(username=email)
    try:
        await client.request_code_v4()
    except RoborockException as err:
        print(f"\nImpossible d'envoyer le code : {err}")
        return 1

    code = input("\nUn code vient d'être envoyé par e-mail. Code reçu : ").strip()
    try:
        user_data = await client.code_login_v4(code)
    except RoborockException as err:
        print(f"\nConnexion refusée : {err}")
        return 1

    base_url = None
    try:
        base_url = await client.base_url
    except Exception:  # noqa: BLE001
        pass

    session = {"username": email, "base_url": base_url, "user_data": user_data.as_dict()}
    path = DATA / "session.json"
    path.write_text(json.dumps(session, indent=2), encoding="utf-8")
    os.chmod(path, 0o600)
    print(f"\nCompte relié. Session enregistrée dans {path}")

    print("\nRecherche des robots…")
    try:
        manager = await create_device_manager(UserParams(username=email, user_data=user_data, base_url=base_url))
        devices = await manager.get_devices()
        for device in devices:
            print(f"  - {device.name} ({device.product.model})")
        if not devices:
            print("  Aucun robot trouvé sur ce compte.")
        await manager.close()
    except Exception as err:  # noqa: BLE001
        print(f"  Liste des robots indisponible pour l'instant ({err}). Ce n'est pas bloquant.")

    print("\nC'est fini. Redémarre le service : sudo systemctl restart roborock-web")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        sys.exit(130)
