import threading
import time
from network import Node  # Assuming network.py contains your Node class
from initialize import initialize_blockchain
import wallet

def main():
    """
    Initializes the blockchain and starts the P2P node server.
    """
    print("Initializing blockchain for P2P node...")
    blockchain = initialize_blockchain()
    print("Blockchain initialized.")

    # The host and port should ideally be configurable
    host = '0.0.0.0'
    port = 6000
    
    node_wallet = wallet.Wallet(blockchain)
    node = Node(host=host, port=port, blockchain=blockchain, node_wallet=node_wallet)
    
    # The listener should be started in a way that doesn't block if more tasks are added.
    # If start_listening is blocking, it's fine for a dedicated script.
    print(f"Starting P2P node on {host}:{port}...")
    try:
        node.start_listening()
    except Exception as e:
        print(f"Failed to start P2P node: {e}")
        # Handle exceptions, maybe log them
    
    # Keep the main thread alive if the listener runs in a background thread.
    # If node.start_listening() is a blocking call, this part might not be reached
    # until the server is stopped.
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("Shutting down P2P node.")
        # Add any cleanup logic for the node here if necessary

# Keep the main thread alive.
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("Shutting down P2P node.")
        # Add any cleanup logic for the node here if necessary

if __name__ == '__main__':
    main()
