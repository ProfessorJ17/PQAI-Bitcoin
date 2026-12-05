#!/bin/bash
# This script assumes you have already cloned your repository to ~/BitCoin
# and that you have your Firebase Admin SDK JSON file in ~/BitCoin/qcoin-mainnet-firebase-adminsdk-fbsvc-05bc8c6e51.json

# Run dependency installation
echo "Installing dependencies..."
bash ~/BitCoin/install_dependencies.sh

# Setup systemd service
echo "Setting up systemd service..."
bash ~/BitCoin/setup_service.sh

# Setup Nginx
echo "Setting up Nginx..."
bash ~/BitCoin/setup_nginx.sh

# Setup firewall
echo "Setting up firewall..."
bash ~/BitCoin/setup_firewall.sh

# Start the Q-Coin service
echo "Starting Q-Coin service..."
sudo systemctl daemon-reload
sudo systemctl start qcoin
sudo systemctl enable qcoin

echo "Deployment complete!"