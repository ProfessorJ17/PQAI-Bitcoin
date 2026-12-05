#!/bin/bash
sudo apt-get update
sudo apt-get install -y python3 python3-venv python3-dev build-essential libssl-dev libffi-dev
cd ~/BitCoin
python3 -m venv qcoin_venv
source qcoin_venv/bin/activate
pip install -r requirements.txt
deactivate