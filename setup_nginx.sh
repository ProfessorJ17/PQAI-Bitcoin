#!/bin/bash

# This script configures Nginx as a reverse proxy for the Q-Coin application
# and sets up a free SSL certificate with Certbot.

# Check if a domain name is provided
if [ -z "$1" ]; then
    echo "Error: No domain name provided."
    echo "Usage: sudo bash setup_nginx.sh your_domain.com"
    exit 1
fi

DOMAIN_NAME=$1

# Step 1: Create a temporary Nginx configuration for HTTP only.
# This is required for Certbot to perform its initial validation.
sudo tee /etc/nginx/sites-available/qcoin > /dev/null << EOT
server {
    listen 80;
    server_name $DOMAIN_NAME www.$DOMAIN_NAME;

    location / {
        proxy_pass http://127.0.0.1:5000;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
    }
}
EOT

# Enable the new configuration
sudo ln -sfn /etc/nginx/sites-available/qcoin /etc/nginx/sites-enabled/qcoin

# Remove the default Nginx site if it exists
if [ -f /etc/nginx/sites-enabled/default ]; then
    sudo rm /etc/nginx/sites-enabled/default
fi

# Test and restart Nginx with the temporary config
sudo nginx -t
sudo systemctl restart nginx

# Step 2: Obtain the SSL certificate from Let's Encrypt using Certbot.
# Certbot will automatically modify the Nginx configuration to add HTTPS.
echo "Running Certbot to obtain SSL certificate..."
sudo certbot --nginx -d $DOMAIN_NAME -d www.$DOMAIN_NAME --non-interactive --agree-tos -m orderofanarchy@gmail.com --redirect

# Step 3: Final restart of Nginx to apply all changes.
sudo systemctl restart nginx

echo "Nginx and HTTPS setup is complete!"