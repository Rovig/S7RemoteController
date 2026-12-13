# Robot aspirateur : interface web locale pour Roborock S7

Une page web hébergée sur le Raspberry Pi, ouverte depuis n'importe quel téléphone
ou ordinateur du Wi-Fi de la maison. Elle permet de :

- voir le plan de l'appartement, la position du robot et son trajet en direct ;
- toucher les pièces à nettoyer sur le plan, puis lancer le nettoyage ;
- mettre en pause, reprendre, arrêter, renvoyer le robot à la base, le faire sonner ;
- **piloter le robot à la main** : avec un joystick tactile sur le téléphone, les flèches du
  clavier sur ordinateur, ou une manette branchée sur le Pi (USB ou Bluetooth) ;
- régler la puissance d'aspiration, le débit d'eau, le passage de la serpillière, 1 ou 2 passages ;
- suivre l'usure des brosses, du filtre et des capteurs.

Toutes les personnes connectées voient le même état : si l'une lance le robot depuis son
téléphone, l'autre le voit partir.

## Avant de commencer

- **Le robot doit être dans l'application Roborock**, pas dans Xiaomi Home (Mi Home). Si le S7
  est appairé dans Xiaomi Home, il faut d'abord le réinstaller dans l'application Roborock.
- Il faut un Raspberry Pi 4 sous **Raspberry Pi OS Bookworm ou plus récent** (Python 3.11 minimum).
  La version 64 bits est conseillée.
- Le Pi et le robot doivent être sur le même réseau. Les commandes passent en direct sur le
  réseau local quand c'est possible. La connexion au compte et la carte passent par le cloud
  Roborock : le Pi a donc besoin d'Internet.

## Installation

1. Copier le dossier sur le Pi, depuis le Mac (remplacer `pi` et `raspberrypi` par
   l'utilisateur et le nom du Pi) :

   ```bash
   scp roborock-web.zip pi@raspberrypi.local:~
   ssh pi@raspberrypi.local
   unzip roborock-web.zip && cd roborock-web
   ```

2. Installer (sans `sudo` : le script le demande quand il en a besoin) :

   ```bash
   chmod +x install.sh
   ./install.sh
   ```

   Le script crée un environnement Python, installe les dépendances et un service qui
   démarre tout seul avec le Pi. Pour un autre port que 8080 : `PORT=8090 ./install.sh`.

3. Relier le compte Roborock (une seule fois) :

   ```bash
   ./venv/bin/python login.py
   sudo systemctl restart roborock-web
   ```

   Le script demande l'e-mail du compte, puis le code reçu par e-mail. Aucun mot de passe
   n'est demandé ni stocké. La session est enregistrée dans `data/session.json`, lisible par
   ton seul utilisateur.

4. Ouvrir `http://raspberrypi.local:8080` (ou `http://<adresse-ip-du-pi>:8080`).

### Sur le téléphone de ton épouse

Ouvrir l'adresse ci-dessus dans Safari ou Chrome, puis :

- iPhone : bouton Partager, puis « Sur l'écran d'accueil » ;
- Android : menu ⋮, puis « Ajouter à l'écran d'accueil ».

La page s'ouvre alors comme une application, avec sa propre icône.

Si `raspberrypi.local` ne répond pas sur un téléphone Android, utiliser l'adresse IP du Pi.
Le mieux est de lui réserver une adresse fixe dans la box (bail DHCP statique).

### Mettre la page sous un chemin

Par défaut, la page est à la racine (`http://raspberrypi.local:8080/`). Pour la mettre sous
un chemin, par exemple `http://raspberrypi.local:8080/robot/` :

```bash
sudo mkdir -p /etc/systemd/system/roborock-web.service.d
printf '[Service]\nEnvironment=ROBOROCK_WEB_PATH=/robot\n' | sudo tee /etc/systemd/system/roborock-web.service.d/chemin.conf
sudo systemctl daemon-reload && sudo systemctl restart roborock-web
```

La racine ne sert alors plus rien. Une page ajoutée à l'écran d'accueil avec l'ancienne adresse
est à supprimer puis à ajouter de nouveau. Pour revenir à la racine : supprimer `chemin.conf`,
puis relancer les deux dernières commandes.

## Essayer sans le robot

Un mode démo simule un S7 dans un appartement fictif, avec les mêmes écrans :

```bash
./venv/bin/python -m app.server --demo --port 8081
```

puis ouvrir `http://raspberrypi.local:8081`. Ça fonctionne aussi sur le Mac :
`python3 -m venv venv && ./venv/bin/pip install -r requirements.txt` puis la même commande.

## Utilisation

- **Toucher une pièce** sur le plan (ou son nom sous le plan) l'ajoute à la sélection. Le gros
  bouton devient « Nettoyer Cuisine et Entrée ». Sans sélection, il propose « Tout nettoyer ».
- Pendant le nettoyage, le gros bouton devient « Mettre en pause », puis « Reprendre ».
- **Le bouton cadre** (à côté de ⟳) sert à tracer une zone : glisser le doigt sur le plan dessine
  un rectangle, puis « Nettoyer la zone » l'envoie au robot (50 cm de côté au minimum). « Passages »
  dans les réglages vaut aussi pour les zones.
- **« Tout aspirer sans eau »** (ou « Aspirer Cuisine sans eau ») coupe l'eau de la serpillière, puis
  lance le nettoyage. Le bouton n'apparaît que si la serpillière est en place et l'eau ouverte.
  Le débit d'eau reste ensuite sur « Arrêt » : le remettre dans les réglages pour laver.
- **Le bouton ⟳** tourne le plan d'un quart de tour, pour qu'il corresponde à la façon dont
  vous voyez l'appartement. Le choix est mémorisé par appareil.
- Les noms des pièces sont ceux de l'application Roborock. Pour renommer ou redécouper les
  pièces, le faire dans l'application : la page suit au bout de quelques minutes, ou tout de
  suite après `sudo systemctl restart roborock-web`.

## Piloter depuis le téléphone

Le bouton **« Télécommander »** passe le robot en télécommande et ouvre un joystick en bas
de l'écran. Le plan reste visible au-dessus.

- Glisser le rond pour conduire : vers le haut pour avancer, sur les côtés pour tourner sur place.
- **Le robot n'aspire pas pendant le pilotage** : le S7 n'a aucune commande pour ça (c'est pareil
  dans l'application Roborock). Une fois à l'endroit voulu, **« Aspirer ici »** fait nettoyer un
  carré autour du robot, dessiné en pointillés sur le plan. Sa taille (1 m, 1,5 m, 2 m ou 3 m de
  côté) se choisit dans les réglages. Ensuite, le robot rentre à sa base. Le même bouton apparaît
  quand le robot est arrêté hors de sa base.
- Relâcher pour arrêter.
- **Rapide** passe à pleine vitesse.
- **Arrêter le pilotage** rend la main au robot.

Sur ordinateur, les flèches du clavier (ou ZQSD) conduisent, Maj accélère, Échap arrête.

La sécurité est la même qu'avec la manette (voir plus bas) : si le téléphone perd le Wi-Fi,
se verrouille ou change d'application, le robot s'arrête de lui-même en moins d'une seconde.

## Piloter à la manette

N'importe quelle manette reconnue par Linux convient : Xbox, PlayStation, 8BitDo, ou une
manette USB générique. Elle est détectée toute seule, même branchée après le démarrage.

| Sur la manette | Effet |
| --- | --- |
| Bouton du bas (A, ✕) | Commencer ou arrêter le pilotage |
| Joystick gauche ou croix | Avancer, reculer, tourner |
| Joystick droit | Tourner |
| Gâchette haute (RB, R1), maintenue | Aller plus vite |
| Bouton de droite (B, ○) | Arrêter le pilotage |
| Bouton du haut (Y, △) | Retour à la base |
| Bouton de gauche (X, □) | Faire sonner le robot |
| Start ou Options | Pendant le pilotage : aspirer ici. Sinon : lancer, mettre en pause ou reprendre le nettoyage |

Le même tableau s'affiche sur la page web dès qu'une manette est branchée. Pendant le
pilotage, la page affiche « Télécommande » et un bouton « Arrêter le pilotage ». Manette et
téléphone peuvent s'utiliser tour à tour sans rien régler.

**Sécurité.** Chaque ordre de mouvement dure au plus 0,6 seconde et n'est répété que tant
que le joystick est poussé. Si le joystick est relâché, la manette débranchée ou le Pi
planté, le robot s'arrête de lui-même. Le mode télécommande se coupe tout seul après 2 minutes
sans aucun mouvement (manette ou téléphone). Si le robot était en train de nettoyer, il se met en pause avant de
passer en télécommande.

Pour essayer sans le robot, le mode démo réagit aussi à la manette et au joystick (voir
« Essayer sans le robot »).

### Associer une manette Bluetooth

Mettre la manette en mode appairage (Xbox : bouton d'appairage sur le dessus ; PlayStation :
Share + PS jusqu'au clignotement), puis sur le Pi :

```bash
bluetoothctl
  scan on          # attendre que la manette apparaisse, noter son adresse
  pair AA:BB:CC:DD:EE:FF
  trust AA:BB:CC:DD:EE:FF
  connect AA:BB:CC:DD:EE:FF
  exit
```

Grâce à `trust`, elle se reconnecte toute seule ensuite. En cas de doute, commencer avec un
câble USB : rien à configurer.

### Réglages de la manette

Ils se mettent dans le service, avec `sudo systemctl edit roborock-web`, puis :

```ini
[Service]
# Si le robot tourne à gauche quand on pousse le joystick à droite :
Environment=ROBOROCK_PAD_INVERT_TURN=1
# Si plusieurs manettes sont branchées, choisir par une partie du nom :
Environment=ROBOROCK_PAD_NAME=Xbox
```

et `sudo systemctl restart roborock-web`. Pour désactiver complètement la manette, ajouter
`--no-gamepad` à la ligne `ExecStart`.

## Commandes utiles sur le Pi

```bash
sudo systemctl status roborock-web     # le service tourne-t-il ?
journalctl -u roborock-web -f          # journal en direct
sudo systemctl restart roborock-web    # redémarrer
```

Mettre à jour la bibliothèque Roborock (si Roborock change quelque chose de son côté) :

```bash
./venv/bin/pip install --upgrade python-roborock
sudo systemctl restart roborock-web
```

## Voix et volume

Le panneau **Voix et volume** règle le volume (le robot joue un son pour qu'on l'entende) et
change sa voix parmi celles que Roborock propose pour le S7. Le robot télécharge lui-même la
voix choisie ; la page affiche la progression.

Il n'est pas possible de lui faire dire d'autres phrases : depuis le S6, Roborock signe ses packs
de voix, et le robot refuse tout pack qui ne vient pas de Roborock (il faudrait le rooter).

## Sécurité

- La page n'a pas de mot de passe : **toute personne connectée au Wi-Fi de la maison peut
  piloter le robot.** Ne pas ouvrir ce port sur Internet dans la box.
- La page ne répond qu'aux adresses de la maison : `raspberrypi.local`, l'adresse IP du Pi, ou un
  nom court (`raspberrypi`). Toute autre adresse affiche « Adresse inconnue ». Cela empêche un site
  Internet ouvert sur un téléphone de lire le plan ou de piloter le robot.
- `data/session.json` donne accès au compte Roborock. Ne pas le partager. Pour couper l'accès,
  supprimer ce fichier et redémarrer le service.

## Bon à savoir

- Le plan se met à jour toutes les 6 secondes pendant un nettoyage, toutes les 5 minutes au
  repos, et juste après chaque commande.
- Les modes « personnalisé » et « intelligent » de l'application Roborock ne sont pas proposés :
  ils dépendent de réglages par pièce faits dans l'application.
- L'interface repose sur [python-roborock](https://github.com/Python-roborock/python-roborock),
  une bibliothèque libre et non officielle (celle qu'utilise Home Assistant). Une mise à jour
  côté Roborock peut demander de mettre à jour la bibliothèque.

## Dépannage

| Ce que la page affiche | Quoi faire |
| --- | --- |
| « À configurer » | Lancer `login.py`, puis redémarrer le service. |
| « Le serveur ne répond pas » | Le Pi est éteint, ou le téléphone n'est pas sur le Wi-Fi de la maison. |
| « Injoignable » / « Le robot ne répond pas » | Le robot est éteint ou hors Wi-Fi. Vérifier dans l'application Roborock. |
| Le plan n'apparaît pas | Le robot n'a pas encore de carte enregistrée : lancer une cartographie depuis l'application. |
| La manette n'apparaît pas | Vérifier qu'elle est vue par le Pi : `ls /dev/input/` doit lister des `event*`, et `journalctl -u roborock-web` dit « Manette connectée ». Après la première installation, redémarrer le Pi une fois (droits d'accès aux manettes). |
| Le robot ne bouge pas à la manette | Le S7 refuse parfois la télécommande quand il est sur sa base ou en erreur : l'éloigner un peu de la base, puis réessayer. |
| « Action inconnue : … » juste après une mise à jour | Le téléphone affiche encore l'ancienne page : la recharger. Depuis cette version, une page ouverte se recharge seule après une mise à jour. |
| « Le robot a reçu l'ordre mais n'a pas démarré » | Le robot a répondu sans partir (bac, brosse, erreur en cours…). Regarder l'application Roborock, puis réessayer. |
| « Liste des voix Roborock injoignable » | Le Pi n'arrive pas au serveur de Roborock : vérifier son accès à Internet, puis « Réessayer ». |
| `login.py` refuse le code | Vérifier qu'il s'agit bien du compte de l'application Roborock (pas Xiaomi Home), et que les conditions d'utilisation ont été acceptées dans l'application. |

## Contenu du dossier

```
app/server.py      serveur web (aiohttp) et API
app/robot.py       connexion au robot, état partagé, commandes
app/gamepad.py     manette sur le Pi -> télécommande
app/maprender.py   décodage et rendu du plan
app/zones.py       zones : du plan aux millimètres du robot
app/voice.py       liste des voix officielles Roborock
app/settings.py    réglages de la page enregistrés sur le Pi (taille de « Aspirer ici »)
app/demo.py        faux robot pour le mode démo
app/labels.py      libellés en français
app/static/        la page (HTML, CSS, JS, polices, icônes)
login.py           liaison du compte Roborock
install.sh         installation sur le Pi
tests/             tests automatiques (Python et navigateur), sur le robot de démo
CLAUDE.md          règles du projet pour Claude Code (tests, simplicité, sécurité)
Makefile           commandes de développement : make check, make test, make e2e, make demo
```

## Développement

Sur un ordinateur (pas besoin du Pi ni du robot) :

```bash
make install   # environnement de développement, une fois
make check     # tout vérifier : style, tests Python, tests dans un vrai navigateur
make demo      # la page avec un faux robot : http://localhost:8081
```

Chaque ligne du code Python et du JavaScript de la page est exécutée par au moins un test
(couverture 100 %, vérifiée automatiquement). Les règles à suivre pour modifier le projet,
avec ou sans Claude Code, sont dans `CLAUDE.md`.

Polices : Bricolage Grotesque et Atkinson Hyperlegible, sous licence SIL Open Font License
(voir `app/static/fonts/`).
