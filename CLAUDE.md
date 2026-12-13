# roborock-web : consignes pour Claude Code

Interface web locale pour piloter un aspirateur **Roborock S7**, hébergée sur un **Raspberry Pi 4**
(Raspberry Pi OS Bookworm, donc **Python 3.11**). Utilisée par Romain et son épouse, surtout sur
téléphone, depuis le Wi-Fi de la maison : plan de l'appartement, nettoyage par pièce, réglages,
entretien, télécommande au doigt, au clavier ou à la manette branchée sur le Pi.

Trois exigences guident tout le reste : **solide**, **simple (KISS)**, **entièrement couvert par des tests**.

## Commandes

```bash
make install   # .venv + dépendances de dev + Chromium (une fois)
make check     # TOUT : lint, format, tests Python, tests navigateur. Doit être vert avant de rendre la main.
make test      # tests Python (~10 s), couverture 100 % lignes ET branches exigée
make e2e       # tests dans Chromium (~1 min), couverture 100 % de app/static/app.js exigée
make format    # corrections automatiques (ruff)
make demo      # serveur avec un faux S7 : http://localhost:8081
```

Un seul test : `.venv/bin/python -m pytest tests/test_robot.py -k remote -x`.
Sous Python 3.11 (obligatoire dès qu'on touche à du code async) :
`python3.11 -m venv .venv311 && .venv311/bin/pip install -r requirements-dev.txt && make test PY=.venv311/bin/python`.

## Architecture

```
Téléphone / ordinateur ── HTTP, Wi-Fi maison ──▶ app/server.py (aiohttp)
                                                  /api/state  /api/map.png  /api/action  /api/option  /api/rc/move
                                                  /api/setting  /api/voices  /api/voice  /api/volume
Manette USB/Bluetooth ──▶ app/gamepad.py (evdev) ──┤
                                                  ▼
                                   app/robot.py : RobotService ──▶ python-roborock ──▶ S7
                                                  │                 (TCP local, MQTT cloud pour la carte)
                                   app/maprender.py : carte brute ─▶ PNG + pièces + robot + trajet
```

| Fichier | Une seule responsabilité |
| --- | --- |
| `app/robot.py` | **Seul point d'accès au robot.** Relevés périodiques, état partagé (`snapshot()`), commandes, télécommande, arrêt propre. |
| `app/server.py` | Routes HTTP, validation des entrées (400), erreurs robot (409), démarrage et arrêt de l'application. Aucune logique robot. |
| `app/gamepad.py` | Entrées de la manette → appels à `RobotService`. Calcul vitesse/rotation partagé (`to_motion`). |
| `app/maprender.py` | Fonction pure : octets de la carte → `RenderedMap`. Une couleur unique par pièce. Fournit aussi le repère (`Frame`) et la position du robot en mm. |
| `app/zones.py` | Fonctions pures : pixels du plan ↔ millimètres du robot, carré autour d'un point, validation d'une zone tracée. |
| `app/voice.py` | Liste officielle des voix Roborock (téléchargée par le Pi, gardée 6 h) et lecture des réponses son du robot. |
| `app/settings.py` | Réglages de la page sur le Pi (`data/settings.json`, écriture atomique) : taille de « Aspirer ici ». |
| `app/cache.py` | Cache de la bibliothèque sur disque (`data/cache.pkl`) : écriture atomique, fichier illisible ignoré. |
| `app/labels.py` | Libellés français et familles d'états. Données seulement. |
| `app/demo.py` | Faux S7 et faux appartement (simulateur de python-roborock). Sert au mode démo **et à tous les tests**. |
| `app/static/` | La page : `index.html`, `style.css`, `app.js` (vanilla, sans build), polices et icônes locales. |
| `login.py` | Liaison du compte Roborock (une fois, sur le Pi). |
| `install.sh` | Installation sur le Pi + service systemd `roborock-web`. |

Flux : **un seul** `RobotService` interroge le robot (3 s en activité, 10 s au repos) ; toutes les
pages lisent `/api/state` (toutes les 2,5 s) ; le PNG du plan est mis en cache par version
(`<démarrage>-<n>`). La page choisit ses boutons selon `status.family`
(`cleaning`, `spot`, `paused`, `returning`, `docked`, `remote`, `error`, `idle`).
`spot` ne vient plus que du bouton du robot (nettoyage localisé) : pas de pause, seulement
« Arrêter », car sa reprise est ambiguë. « Aspirer ici » envoie une **zone** (`app_zoned_clean`)
carrée autour du robot, de la taille choisie : le nettoyage localisé Roborock a une taille fixe.

Démarrer un nettoyage passe toujours par `_start_cleaning` / `_confirm_started` : on relit l'état
jusqu'à voir le robot nettoyer, sinon erreur affichée. Avant, `_leave_remote` relit l'état et
attend que le robot ait vraiment quitté la télécommande (voir piège 8).

## Règles non négociables

### Tests

- **Couverture 100 %** : lignes et branches Python (`fail_under = 100`), et 100 % du code de `app.js`
  (mesuré par le profileur de Chromium dans `tests/e2e/conftest.py`). Ne jamais baisser un seuil.
- **Pas de contournement** : pas de nouveau `# pragma: no cover` (seules exclusions existantes : l'import
  d'evdev, impossible à tester sous Linux, et les blocs `if __name__ == "__main__":` réglés dans
  `pyproject.toml`), pas de `skip`/`xfail` pour rendre vert, pas de `sleep` pour attendre.
- **Une ligne impossible à couvrir avec un scénario réaliste est du code mort : on la supprime.**
  On n'écrit pas de test artificiel pour couvrir une branche qui ne peut pas arriver.
- **Bug = test d'abord** : écrire le test, **le voir échouer**, puis corriger. Un test qui passe avec
  l'ancien code ne prouve rien (exemples : `test_stop_works_even_if_the_library_swallows_the_cancellation`,
  `test_finger_landing_on_the_centre_then_sliding`).
- **Réalisme** : jamais d'appel au vrai cloud Roborock. Les tests passent par le simulateur
  (`demo`, `live`), donc par le même code qu'avec le vrai robot. On ne simule (monkeypatch) que les
  frontières : une erreur de la bibliothèque, evdev, `input()`, une réponse HTTP pour la page.
- **Déterminisme** : rien ne tourne tout seul dans les tests unitaires (voir « Écrire un test »).
  Attendre avec `wait_for(...)` ou `expect(...)`, jamais avec un délai fixe. `make check` doit passer
  plusieurs fois de suite.
- Une erreur JavaScript non interceptée (`pageerror`) fait échouer le test navigateur concerné :
  on la corrige, on ne la filtre pas.
- Noms de tests en anglais, qui décrivent le comportement ; docstrings et commentaires en français.

### Simplicité (KISS)

- **Aucune nouvelle dépendance sans l'accord de Romain.** Production : `python-roborock` (épinglée,
  apporte aiohttp et Pillow), `aioresponses` (importé par le simulateur), `evdev` (Linux). Dev : pytest
  et ses plugins, ruff, Playwright.
- Page : HTML, CSS et **un seul** `app.js` en JavaScript natif. Pas de framework, pas de build, pas de
  CDN (la page doit marcher sans Internet ; les polices sont dans `app/static/fonts/`).
- Polling HTTP, pas de WebSocket. Pas de base de données, pas de Docker : systemd suffit.
- Les réglages internes sont des constantes de module en MAJUSCULES (modifiables par les tests),
  pas des options de configuration. On n'ajoute une option que si Romain la demande.
- Préférer supprimer du code à en ajouter. Fonctions courtes, une responsabilité par module.
  Un comportement, un seul endroit (ex. `BUTTONS` dans `app.js`, `to_motion` pour manette et téléphone).

### Responsabilités (SOLID, version pragmatique)

- Seul `robot.py` parle à python-roborock pour piloter le robot. `server.py` et `gamepad.py`
  n'utilisent que l'interface publique de `RobotService` : `snapshot`, `family`, `action`,
  `set_option`, `rc_start`, `rc_move`, `rc_end`, `voices`, `install_voice`, `set_volume`, `settings`,
  `map_png`, `map_version`, `start`, `stop`.
  (`demo.py`, `login.py` et le démarrage dans `server.py` touchent aussi la bibliothèque : c'est voulu.)
- Le serveur normalise les données ; la page leur fait confiance. Exemple : le cap du robot est
  toujours fourni (`0` s'il manque), la page ne le vérifie pas.
- Toute valeur partagée entre Python et JavaScript est protégée par `tests/test_contract.py`
  (échelle du plan, cadence et durée des mouvements, familles d'états, plus petite zone, actions
  envoyées par la page). Une nouvelle valeur partagée, c'est un nouveau test de contrat.
- Voix : la page n'envoie qu'un numéro ; l'adresse du pack vient de la liste Roborock (hôtes
  Roborock/Xiaomi en https uniquement). Ne jamais accepter une adresse venant du navigateur.

### Sécurité du robot (critique : il roule dans une maison avec des enfants)

- Télécommande : chaque mouvement dure au plus `MOVE_MS` (600 ms) et n'est renvoyé (toutes les 200 ms)
  **que tant que l'entrée est maintenue**. Relâcher envoie un arrêt de 100 ms. Sortie automatique après
  `RC_IDLE_EXIT_S` (120 s) sans mouvement. Ne jamais allonger ces durées ni supprimer l'expiration :
  si le réseau, le téléphone ou le Pi lâche, le robot doit s'arrêter seul.
- **Jamais `asyncio.wait_for` ni `asyncio.timeout`** autour d'un appel au robot ou dans une boucle :
  sous Python 3.11, ils peuvent avaler une annulation. Utiliser `robot.with_timeout`.
- python-roborock utilise lui-même `wait_for` : une annulation peut se perdre dans la bibliothèque.
  Toute boucle qui appelle la bibliothèque directement s'arrête donc sur un **drapeau**
  (`_stopping`) en plus de l'annulation, et `stop()` attend au plus `STOP_TIMEOUT_S`.
  Sinon `systemctl restart` reste bloqué.

### Données et réseau

- `data/session.json` (jeton du compte) : créé en 0600, ignoré par git, **jamais** journalisé,
  affiché, ni renvoyé par l'API.
- La page n'a pas d'authentification : elle est faite pour le réseau local **uniquement** (choix de
  Romain : pas d'accès depuis l'extérieur). Ne rien ajouter qui l'expose à Internet.
- **Le serveur ne répond qu'aux adresses de la maison** (`server.home_only`) : IP, nom court,
  `.local`, `.lan`, `.home`, `.home.arpa`, `.internal`. Sinon 403. Protège du « DNS rebinding »
  (un site fait pointer son nom vers le Pi pour lire le plan et piloter le robot). Ne pas l'assouplir.
- **Tout POST passe par `_json()`, qui exige `Content-Type: application/json` (415 sinon).** Sans ça,
  n'importe quel site ouvert sur un téléphone de la maison pourrait piloter le robot (un POST en
  `text/plain` part sans l'accord du navigateur). Ne jamais l'assouplir ni ajouter d'en-têtes CORS.
  Une nouvelle route POST appelle `_json()` et s'ajoute à `test_commands_from_another_website_are_refused`.
- Nombres venant du navigateur : refuser `NaN` et l'infini (`math.isfinite`) avant de borner,
  car `min`/`max` traitent mal `NaN` (dans `to_motion`, il devenait « pleine vitesse »).

### Compatibilité

- **Python ≥ 3.11.** Vérifier sous 3.11 dès qu'on touche à de l'async (les deux bugs d'arrêt
  n'apparaissaient qu'en 3.11).
- **python-roborock est épinglée (7.40.1).** La mettre à jour est une tâche à part : lire le changelog,
  `make check`, essayer `make demo`.
- Navigateurs : Safari et Chrome mobiles récents. Toute API facultative est détectée et a son test
  sans elle (localStorage, `Intl.ListFormat`, `ResizeObserver`, `navigator.vibrate`).

### Interface

- Français, **vouvoiement**, phrases courtes en minuscules (pas de capitales de titre), verbes qui
  disent ce qui va se passer. Une action garde le même nom tout du long (« Mettre en pause » →
  « Robot en pause »). Un message d'erreur dit quoi faire.
- Cibles tactiles ≥ 44 px, focus clavier visible, `prefers-reduced-motion` respecté.
- Couleurs, typographie et rayons : réutiliser les variables de `:root` dans `style.css`.
  Le plan est l'élément fort de la page ; le reste reste sobre.

## Écrire un test

Fixtures (`tests/conftest.py`, `tests/e2e/conftest.py`) et aides (`tests/helpers.py`, `tests/e2e/e2e_helpers.py`) :

| Outil | Rôle |
| --- | --- |
| `demo` | Vrai serveur + vrai `RobotService` + faux S7. **Rien ne tourne seul** : `await refresh(demo)` fait un relevé (`slow=True` : pièces et consommables aussi), `demo.world.step()` avance la simulation d'une seconde. |
| `demo.sent` | Commandes envoyées au robot, dans l'ordre : `[("app_start", None), ...]`. |
| `demo.world` | L'appartement simulé : `sim.status` (état du robot), `robot` (position), `rc_log` (mouvements reçus). |
| `fast` | Raccourcit toutes les cadences du service (inclus dans `demo` et `live`). |
| `swallow_cancellation_once` | Imite python-roborock qui avale une annulation sous 3.11. |
| `live` + `open_page` | Serveur sur un vrai port + page dans Chromium (mobile par défaut, `desktop=True` sinon). Ici le service tourne : la page suit l'état réel. |
| `poll_now(page)` | La page relit `/api/state` tout de suite. |
| `tap_room(page, id)` | Touche une pièce sur le plan, quelle que soit la rotation. |
| `patch_state(page, "d.x = …")` | Modifie l'état vu par la page, pour les cas que le simulateur ne sait pas produire (manette branchée, filtre usé…). |

Nouvelle commande robot : l'ajouter dans `RobotService` **et** son effet dans `DemoWorld`
(`app/demo.py`), pour que la démo et les tests la reflètent fidèlement.

```python
async def test_locate_from_the_page(demo):
    r = await demo.client.post("/api/action", json={"action": "locate"})
    assert r.status == 200
    assert demo.sent[-1] == ("find_me", None)
```

## Pièges connus (déjà rencontrés)

1. **Arrêt bloqué sous Python 3.11** : `wait_for` et `asyncio.timeout` peuvent avaler une annulation,
   y compris dans python-roborock. D'où `with_timeout` et les drapeaux `_stopping`.
2. **Robot injoignable** : la page garde le plan et les pièces (données en cache) mais désactive les
   commandes (`ready: false`). Ne pas renvoyer un état périmé comme s'il était frais.
3. **Joystick et clavier** : un doigt posé pile au centre puis glissé doit relancer les envois
   (`pointermove`), et la boucle d'envoi relit l'entrée après chaque arrêt (une touche enfoncée
   pendant l'envoi de l'arrêt était perdue : `test_key_pressed_while_the_stop_is_being_sent`).
4. **aioresponses** ne fonctionne pas avec aiohttp ≥ 3.14 : la démo remplace directement
   `create_web_api_wrapper` et `create_v1_channel`. aioresponses reste installé car `roborock.testing` l'importe.
5. Couverture JS : V8 compte en unités UTF-16. Pas de caractère hors BMP (émoji) dans `app.js`
   (une assertion le vérifie).
6. Plan de la démo : numéros de pièce ≤ 30 (la pièce 31 s'écrirait `0xFF`, l'octet « sol sans pièce »).
7. **Cache corrompu (vu sur le Pi)** : python-roborock 7.40.1 range un objet interne impossible à
   enregistrer dans son cache (le trait `device_features`), et son `FileCache` vide le fichier avant
   d'écrire : chaque arrêt laissait un fichier vide, et le démarrage suivant échouait (« Ran out of
   input »). `app/cache.py` enregistre tout le reste, écrit de façon atomique et ignore un fichier
   illisible. Règles générales : un fichier facultatif illisible ne doit jamais empêcher le service de
   démarrer ; tout fichier écrit par le service l'est de façon atomique ; tester avec les vrais
   chemins de la bibliothèque (le simulateur), pas seulement avec `InMemoryCache`.
8. **« Aspirer ici » ne faisait rien, sans erreur (vu sur le vrai S7)** : l'ancienne version envoyait
   `app_spot` 0,5 s après `app_rc_end`. Cause la plus probable : le robot n'a pas fini de quitter la
   télécommande et ignore l'ordre (il se peut aussi que le S7 ignore `app_spot`, d'où le passage aux
   zones). L'état en cache dit déjà « sorti » (`rc_active` repasse à faux tout de suite). D'où : relire
   l'état, attendre la vraie sortie (`RC_EXIT_TIMEOUT_S`), puis vérifier le démarrage
   (`START_CONFIRM_S`) pour qu'un ordre ignoré ne soit plus jamais silencieux. La démo imite ce
   comportement (`DemoWorld._unless_driving`, `_status`) : ne pas le « simplifier ».
9. **Ancienne page gardée par le téléphone (vu sur le Pi)** : après une mise à jour, le navigateur
   réutilisait l'ancien `app.js` en cache (« Action inconnue : spot »). `index.html` porte maintenant
   l'empreinte de la page (`server.page_version`) dans l'adresse de `app.js` et `style.css`, et
   `/api/state` renvoie `version` : une page ouverte avec une autre version se recharge seule.
   Ne jamais référencer un fichier de `static/` modifiable sans `?v=__VERSION__`.
10. **Page sous un chemin** (`ROBOROCK_WEB_PATH=/robot`, demandé par Romain) : la page n'utilise que
   des adresses **relatives** (`api/state`, `static/app.js`, jamais `/api/…`), sinon elle casse sous
   `/robot/`. Vérifié par `test_page_uses_only_relative_addresses` et l'e2e `test_page_under_a_path`.

**Pas encore vérifié sur le vrai S7** (ne pas « corriger » sans retour de Romain sur le vrai robot) :
le sens de rotation (sinon `ROBOROCK_PAD_INVERT_TURN=1`), le fait que numéro de pièce sur la carte =
numéro de segment pour le nettoyage par pièce, la télécommande quand le robot est sur sa base,
le sens des coordonnées d'une zone (la démo suit le décodeur de carte), l'adresse de la liste des
voix (`/app/tanoss/voice-pkg/info`, reprise de local_roborock_server) et les états de
`get_sound_progress` (3 = installée, 4 = échec, d'après python-miio).
Constaté sur le vrai S7 : **il n'aspire pas en mode télécommande**, et aucune commande ne le permet.

## Définition de « terminé »

- [ ] Bug : un test qui échouait avant la correction. Fonctionnalité : ses tests, chemins d'erreur compris.
- [ ] `make check` vert (ruff, format, 100 % Python, 100 % JS), et stable si relancé.
- [ ] Code async touché : `make test` aussi sous Python 3.11.
- [ ] Interface touchée : essayée avec `make demo`, sur téléphone (390 px) et grand écran.
- [ ] `README.md` à jour si l'installation ou l'usage change ; ce fichier à jour si une règle ou un piège apparaît.
- [ ] Aucune nouvelle dépendance non validée, aucun secret dans le code, les journaux ou l'API.

## Hors périmètre (demander à Romain avant)

Comptes et authentification, accès depuis Internet, WebSocket, framework ou build pour la page,
base de données, Docker, interface multi-robots (aujourd'hui : le premier robot du compte, ou `--robot`).
