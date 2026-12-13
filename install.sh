#!/usr/bin/env bash
# Installe l'interface Roborock sur le Raspberry Pi et la lance au démarrage.
# Usage :  ./install.sh            (port 8080)
#          PORT=8090 ./install.sh  (autre port)
set -euo pipefail

cd "$(dirname "$0")"
APP_DIR="$(pwd)"
PORT="${PORT:-8080}"
SERVICE=roborock-web

if [ "$(id -u)" -eq 0 ]; then
  echo "Lance ce script sans sudo (il demandera le mot de passe quand il en a besoin)."
  exit 1
fi
RUN_USER="$(whoami)"

if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; then
  echo "Python 3.11 ou plus récent est nécessaire (Raspberry Pi OS Bookworm ou plus récent)."
  exit 1
fi

echo "==> Paquets système"
sudo apt-get update -qq
sudo apt-get install -y -qq python3-venv python3-dev build-essential

echo "==> Accès aux manettes pour $RUN_USER"
sudo usermod -aG input "$RUN_USER"

echo "==> Environnement Python (quelques minutes sur un Pi)"
python3 -m venv venv
./venv/bin/pip install --quiet --upgrade pip
./venv/bin/pip install --quiet -r requirements.txt
mkdir -p data
chmod 700 data

echo "==> Service systemd « $SERVICE »"
sudo tee /etc/systemd/system/$SERVICE.service > /dev/null <<EOF
[Unit]
Description=Interface web Roborock
After=network-online.target
Wants=network-online.target

[Service]
User=$RUN_USER
WorkingDirectory=$APP_DIR
ExecStart=$APP_DIR/venv/bin/python -m app.server --port $PORT
SupplementaryGroups=input
Restart=on-failure
RestartSec=10
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable --now $SERVICE
sudo systemctl restart $SERVICE

IP="$(hostname -I | awk '{print $1}')"
echo
echo "C'est installé."
if [ ! -f data/session.json ]; then
  echo
  echo "Étape suivante : relier le compte Roborock"
  echo "    ./venv/bin/python login.py"
  echo "    sudo systemctl restart $SERVICE"
fi
echo
echo "Ouvre ensuite, depuis n'importe quel appareil du Wi-Fi de la maison :"
echo "    http://$(hostname).local:$PORT"
echo "    http://$IP:$PORT"
