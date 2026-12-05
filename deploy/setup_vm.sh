#!/usr/bin/env bash
# PQAI-Bitcoin node setup — Ubuntu 22.04/24.04 on GCP.
# Run as root or with sudo on a fresh VM:
#   git clone https://github.com/ProfessorJ17/PQAI-Bitcoin.git /opt/pqbit
#   bash /opt/pqbit/deploy/setup_vm.sh
set -euo pipefail

APP_DIR=/opt/pqbit
PYBIN=/opt/pqbit/venv/bin/python

echo "==> system packages"
apt-get update -y
apt-get install -y python3 python3-venv python3-pip git nginx \
    build-essential

# Python 3.12 via deadsnakes (dilithium-py/kyber-py need >=3.11 wheels;
# Ubuntu 22.04 ships 3.10). Skip if already >=3.11.
if ! python3 -c 'import sys; exit(0 if sys.version_info >= (3,11) else 1)'; then
    apt-get install -y software-properties-common
    add-apt-repository -y ppa:deadsnakes/ppa
    apt-get update -y
    apt-get install -y python3.12 python3.12-venv
    PYBIN=/opt/pqbit/venv/bin/python3.12
fi

echo "==> python venv + deps"
python3 -m venv "$APP_DIR/venv"
"$PYBIN" -m pip install --upgrade pip
"$PYBIN" -m pip install -r "$APP_DIR/requirements.txt"

echo "==> directories"
mkdir -p "$APP_DIR/data"
# secrets are NOT in git — copy them over manually after this script:
#   pqbit/.env            (Stripe keys, PQB_APP_URL, NODE_TOKEN, ROLE)
#   data/genesis_vault.json
#   *-firebase-adminsdk-*.json  (Firebase Admin SDK key)

echo "==> systemd service"
cp "$APP_DIR/deploy/pqbit.service" /etc/systemd/system/pqbit.service
systemctl daemon-reload
systemctl enable pqbit

echo "==> done. Next:"
echo "    1. copy secrets into $APP_DIR (see comment above)"
echo "    2. systemctl start pqbit"
echo "    3. configure nginx (deploy/nginx-pqb.conf) + DNS"
