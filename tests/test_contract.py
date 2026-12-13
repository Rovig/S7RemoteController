"""Ce que Python et la page doivent garder en accord (une erreur ici casse le plan ou la sécurité)."""

import inspect
import re

from app import gamepad, maprender, zones
from app.robot import RobotService
from app.server import STATIC


def js_const(name: str) -> int:
    match = re.search(rf"^const {name} = (\d+);", (STATIC / "app.js").read_text(encoding="utf-8"), re.M)
    assert match, f"{name} introuvable dans app.js"
    return int(match.group(1))


def test_map_scale_matches():
    """Le navigateur retrouve les pièces pixel par pixel : il doit connaître l'échelle du rendu."""
    assert js_const("MAP_SCALE") == maprender.MAP_SCALE


def test_moves_overlap_so_driving_is_smooth_but_stops_fast():
    """Chaque ordre doit durer plus longtemps que l'intervalle d'envoi (sinon le robot saccade),
    avec de la marge pour la latence, mais rester court pour que le robot s'arrête vite seul."""
    for every_ms in (js_const("SEND_EVERY_MS"), gamepad.TICK_S * 1000):
        assert 2 * every_ms <= gamepad.MOVE_MS
    assert gamepad.MOVE_MS <= 1000
    assert gamepad.STOP_MS < gamepad.MOVE_MS


def test_page_only_uses_state_families_the_server_produces():
    """La page choisit ses boutons selon la « famille » d'état : une faute de frappe d'un côté
    laisserait la page sans bouton adapté."""
    produced = set(re.findall(r'return "(\w+)"', inspect.getsource(RobotService._family)))
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    used = set(re.findall(r'fam(?:ily\(\))? [!=]== "(\w+)"', js))
    assert produced == {"remote", "spot", "cleaning", "returning", "docked", "paused", "error", "idle"}
    assert used and used <= produced


def js_float(name: str) -> float:
    match = re.search(rf"^const {name} = ([\d.]+);", (STATIC / "app.js").read_text(encoding="utf-8"), re.M)
    assert match, f"{name} introuvable dans app.js"
    return float(match.group(1))


def test_smallest_zone_matches():
    """La page refuse d'elle-même une zone que le serveur refuserait (message immédiat sous le doigt)."""
    assert js_float("MIN_ZONE_M") == zones.MIN_SIDE_M


def test_page_actions_exist_on_the_server():
    """Chaque action envoyée par la page doit être connue du service, sinon « Action inconnue »."""
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    sent = set(re.findall(r'act\("(\w+)"', js))
    known = set(RobotService.SIMPLE) | RobotService.LEAVE_REMOTE | {"rc_start", "rc_end"}
    assert sent and sent <= known


def test_page_uses_only_relative_addresses():
    """La page doit marcher à la racine comme sous un chemin (/robot/) : aucune adresse absolue."""
    for name in ("app.js", "index.html", "manifest.webmanifest"):
        text = (STATIC / name).read_text(encoding="utf-8")
        assert not re.search(r"""["'`(]/(api|static)/""", text), name


def test_page_sends_commands_as_json():
    """Le serveur refuse tout POST qui n'est pas du JSON (protection contre les autres sites)."""
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert js.count('method: "POST"') == 1  # un seul endroit envoie : post()
    assert '"Content-Type": "application/json"' in js
