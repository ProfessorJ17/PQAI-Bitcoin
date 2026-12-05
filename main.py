import eventlet
eventlet.monkey_patch(socket=True, select=True)

import logging
import os
import stripe
from flask import Flask
from flask_socketio import SocketIO
import time

def create_app():
    # Initialize Flask app and SocketIO
    app = Flask(__name__)
    socketio = SocketIO(app, async_mode='eventlet', ping_timeout=120)

    # Configure logging
    logging.basicConfig(
        level=logging.DEBUG,
        format='%(asctime)s %(levelname)s: %(message)s',
        handlers=[
            logging.FileHandler('app.log'),
            logging.StreamHandler()
        ]
    )

    # Configure Stripe
    stripe.api_key = os.environ.get('STRIPE_SECRET_KEY')
    if not stripe.api_key:
        raise ValueError("STRIPE_SECRET_KEY environment variable not set.")

    # Import routes and models
    import wallet
    import network
    from initialize import initialize_blockchain

    # Initialize Blockchain, P2P Node, and Wallet
    blockchain = initialize_blockchain()
    while not blockchain.is_initialized:
        time.sleep(1)
    app.config['blockchain'] = blockchain
    logging.info(f"[MAIN] Blockchain initialized. Has users_collection: {'users_collection' in dir(blockchain)}")

    node_wallet = wallet.Wallet(blockchain)
    app.config['node_wallet'] = node_wallet

    # The P2P node is now a separate service.
    # The web server will interact with it via its API or other IPC mechanism if needed.
    # For now, we remove the direct instantiation.
    # p2p_node = network.Node(P2P_HOST, P2P_PORT, blockchain, node_wallet, known_peers=SEED_NODES)
    # p2p_node.start_listening()
    # app.config['p2p_node'] = p2p_node

    # Import and register blueprint after blockchain is initialized
    from app.routes import bp as routes_bp
    app.register_blueprint(routes_bp)

    # Health check endpoint
    @app.route('/health')
    def health_check():
        return 'OK'

    return app


# Gunicorn will be the entry point, so we just need to expose the app factory.
app = create_app()

if __name__ == '__main__':
    # This block is now for local debugging only, not for production.
    # Use 'gunicorn main:app' to run in production.
    socketio.run(app, host='0.0.0.0', port=5001) # Use a different port like 5001 for local testing
