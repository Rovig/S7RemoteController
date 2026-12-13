"""Libellés français pour les états et réglages du robot."""

STATES = {
    "unknown": "Inconnu",
    "starting": "Démarrage",
    "charger_disconnected": "Base débranchée",
    "idle": "En attente",
    "remote_control_active": "Télécommande",
    "cleaning": "Nettoyage",
    "returning_home": "Retour à la base",
    "manual_mode": "Télécommande",
    "charging": "En charge",
    "charging_problem": "Problème de charge",
    "paused": "En pause",
    "spot_cleaning": "Nettoyage",
    "error": "Erreur",
    "shutting_down": "Extinction",
    "updating": "Mise à jour",
    "docking": "Arrivée à la base",
    "going_to_target": "Se déplace",
    "zoned_cleaning": "Nettoyage",
    "segment_cleaning": "Nettoyage",
    "emptying_the_bin": "Vidage du bac",
    "washing_the_mop": "Lavage de la serpillière",
    "going_to_wash_the_mop": "Va laver la serpillière",
    "mapping": "Cartographie",
    "charging_complete": "Chargé",
    "device_offline": "Hors ligne",
    "locked": "Verrouillé",
}

# Familles d'états pour l'interface
CLEANING_STATES = {
    "cleaning",
    "spot_cleaning",
    "zoned_cleaning",
    "segment_cleaning",
    "mapping",
    "going_to_target",
    "washing_the_mop",
    "going_to_wash_the_mop",
    "starting",
}
RETURNING_STATES = {"returning_home", "docking"}
REMOTE_STATES = {"remote_control_active", "manual_mode"}
DOCKED_STATES = {"charging", "charging_complete", "emptying_the_bin"}

FAN = {
    "off": "Aspiration coupée",
    "gentle": "Doux",
    "quiet": "Silencieux",
    "balanced": "Équilibré",
    "turbo": "Turbo",
    "max": "Max",
    "max_plus": "Max+",
    "custom": "Personnalisé",
    "smart_mode": "Intelligent",
    "off_raise_main_brush": "Aspiration coupée",
}

WATER = {
    "off": "Arrêt",
    "low": "Faible",
    "mild": "Faible",
    "medium": "Moyen",
    "standard": "Moyen",
    "high": "Élevé",
    "intense": "Élevé",
    "min": "Minimum",
    "max": "Maximum",
    "custom": "Personnalisé",
    "custom_water_flow": "Personnalisé",
    "extreme": "Extrême",
    "smart_mode": "Intelligent",
    "smart_water": "Intelligent",
}

MOP_ROUTE = {
    "standard": "Standard",
    "deep": "Profond",
    "deep_plus": "Profond+",
    "deep_plus_cn": "Profond+",
    "fast": "Rapide",
    "smart_mode": "Intelligent",
    "custom": "Personnalisé",
}

# On masque les réglages « personnalisé » : ils dépendent de réglages par pièce
# faits dans l'application Roborock.
HIDDEN_OPTIONS = {"custom", "custom_water_flow", "off_raise_main_brush", "smart_mode", "smart_water"}

ERRORS = {
    "lidar_blocked": "Le capteur laser est bloqué",
    "bumper_stuck": "Le pare-chocs est coincé",
    "wheels_suspended": "Une roue est dans le vide",
    "cliff_sensor_error": "Capteurs de vide sales ou en erreur",
    "main_brush_jammed": "La brosse principale est bloquée",
    "side_brush_jammed": "La brosse latérale est bloquée",
    "wheels_jammed": "Une roue est bloquée",
    "robot_trapped": "Le robot est coincé",
    "no_dustbin": "Le bac à poussière n'est pas en place",
    "strainer_error": "Problème de filtre",
    "low_battery": "Batterie faible",
    "charging_error": "Erreur de charge",
    "battery_error": "Erreur de batterie",
    "wall_sensor_dirty": "Capteur de mur sale",
    "robot_tilted": "Le robot est penché",
    "side_brush_error": "Erreur de brosse latérale",
    "fan_error": "Erreur du ventilateur",
    "dock": "Problème avec la base",
    "optical_flow_sensor_dirt": "Capteur optique sale",
    "vertical_bumper_pressed": "Pare-chocs avant enfoncé",
    "dock_locator_error": "Le robot ne trouve pas la base",
    "return_to_dock_fail": "Impossible de rentrer à la base",
    "nogo_zone_detected": "Zone interdite détectée",
    "robot_on_carpet": "Le robot est sur un tapis",
    "filter_blocked": "Filtre bouché",
    "invisible_wall_detected": "Mur virtuel détecté",
    "cannot_cross_carpet": "Impossible de franchir le tapis",
    "internal_error": "Erreur interne",
    "water_carriage_drop": "Le support de serpillière est tombé",
}

CONSUMABLES = {
    "main_brush": "Brosse principale",
    "side_brush": "Brosse latérale",
    "filter": "Filtre",
    "sensor": "Capteurs (nettoyage)",
}


def humanize(name: str | None) -> str:
    if not name:
        return ""
    return name.replace("_", " ").capitalize()
