import logging
import os
import stripe
from flask import Flask, jsonify, request, render_template, send_from_directory
from firebase_admin import firestore
from time import time
from uuid import uuid4
import btc
import wallet
import re
import network # Import the network module
from wallet import base58_check_decode
import binascii
import json
from werkzeug.exceptions import BadRequest
from btc import TRANSACTION_FEE # Import TRANSACTION_FEE
import random


# In-memory data stores
buy_orders = []
sell_orders = []
market_ledger = []
successful_transactions = 0
total_usd_amount = 0
total_qcoin_amount = 0


logging.basicConfig(
    level=logging.DEBUG, # Consider changing to logging.INFO or logging.WARNING for production
    format='%(asctime)s %(levelname)s: %(message)s',
    handlers=[
        logging.FileHandler('app.log'), # Consider log rotation or external logging service for production
        logging.StreamHandler()
    ]
)

# SECURITY NOTE: For production, ensure all sensitive keys (like Stripe API keys and Firebase Admin SDK keys)
# are loaded securely from environment variables or a dedicated secrets management service.
# NEVER hardcode sensitive information directly in the code.
stripe.api_key = os.environ.get('STRIPE_SECRET_KEY')
if not stripe.api_key:
    raise ValueError("STRIPE_SECRET_KEY environment variable not set.")
stripe_webhook_secret = os.environ.get('STRIPE_WEBHOOK_SECRET')
if not stripe_webhook_secret:
    raise ValueError("STRIPE_WEBHOOK_SECRET environment variable not set.")





import threading
import time

def create_app():
    app = Flask(__name__)

    # Initialize blockchain and other components
    blockchain = btc.Blockchain()
    while not blockchain.is_initialized:
        time.sleep(1) # Wait for the blockchain to be initialized
    app.config['blockchain'] = blockchain

    node_wallet = wallet.Wallet(blockchain)
    app.config['node_wallet'] = node_wallet

    P2P_HOST = os.environ.get('P2P_HOST', '127.0.0.1')
    P2P_PORT = int(os.environ.get('P2P_PORT', 6000))
    p2p_node = network.Node(P2P_HOST, P2P_PORT, blockchain, node_wallet)
    p2p_node.start_listening()
    app.config['p2p_node'] = p2p_node

    # Register blueprints and routes
    from app import routes
    app.register_blueprint(routes.bp)

    # Start the background task to monitor escrow deposits
    from app.routes import start_escrow_monitoring
    escrow_thread = threading.Thread(target=start_escrow_monitoring, args=(app,), daemon=True)
    escrow_thread.start()

    return app






















































































# PRODUCTION NOTE: For production deployment, do not use Flask's built-in development server.
# Instead, use a production-ready WSGI server like Gunicorn or uWSGI.
from waitress import serve

if __name__ == '__main__':
    app = create_app()
    serve(app, host='0.0.0.0', port=5000, threads=16, url_scheme='https', clear_untrusted_proxy_headers=True, expose_tracebacks=False)
