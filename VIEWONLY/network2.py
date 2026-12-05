# network.py

import socket
import threading
import json
import time
import sys # For sys.exit() in case of critical error

class Node:
    def __init__(self, host, port, blockchain, node_wallet, known_peers=None, max_connections=10, max_message_size=4096):
        self.host = host
        self.port = port
        self.address = (host, port)
        self.known_peers = set(known_peers) if known_peers else set()
        self.connections = {}  # {address: socket_object}
        self.max_connections = max_connections
        self.max_message_size = max_message_size
        self.server_socket = None
        self.running = False
        self.lock = threading.Lock() # To protect shared resources like connections
        self.peer_discovery_interval = 30 # Seconds

        print(f"Node initialized at {self.address}")

    def start_listening(self):
        """Starts the node listening for incoming connections."""
        try:
            self.server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.server_socket.bind(self.address)
            self.server_socket.listen(5) # Max 5 pending connections
            self.running = True
            print(f"Node listening on {self.address}")

            threading.Thread(target=self._accept_connections, daemon=True).start()
            threading.Thread(target=self._connect_to_known_peers_periodically, daemon=True).start()
        except Exception as e:
            print(f"Error starting listener: {e}")
            self.running = False
            sys.exit(1) # Exit if listener can't start

    def _connect_to_known_peers_periodically(self):
        """Periodically attempts to connect to known peers."""
        while self.running:
            time.sleep(self.peer_discovery_interval)
            with self.lock:
                peers_to_try = list(self.known_peers - set(self.connections.keys()))
            
            for peer_address in peers_to_try:
                if self.running:
                    self.connect_to_peer(peer_address)
                else:
                    break # Node stopped while iterating

    def _accept_connections(self):
        """Continuously accepts incoming connections."""
        while self.running:
            try:
                conn, addr = self.server_socket.accept()
                with self.lock:
                    if len(self.connections) >= self.max_connections:
                        print(f"Connection limit reached. Rejecting {addr}")
                        conn.close()
                        continue

                print(f"Accepted connection from {addr}")
                with self.lock:
                    self.connections[addr] = conn
                threading.Thread(target=self.handle_connection, args=(conn, addr), daemon=True).start()
                # Send our known peers to the newly accepted peer
                self.send_message(conn, {"type": "peers", "data": list(self.known_peers)})
                # Request the full chain from the newly accepted peer
                self.send_message(conn, {"type": "chain_request"})
            except socket.timeout:
                continue # Just retry accept
            except Exception as e:
                if self.running: # Only print error if node is still supposed to be running
                    print(f"Error accepting connection: {e}")
                break # Exit loop if server socket is closed or other critical error

    def connect_to_peer(self, peer_address):
        """Initiates a connection to a peer."""
        with self.lock:
            if peer_address == self.address or peer_address in self.connections:
                return False

        try:
            print(f"Attempting to connect to peer {peer_address}")
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(5) # 5 second timeout for connection
            sock.connect(peer_address)
            sock.settimeout(None) # Remove timeout after connection
            
            with self.lock:
                if len(self.connections) >= self.max_connections:
                    print(f"Connection limit reached. Not connecting to {peer_address}")
                    sock.close()
                    return False

                self.connections[peer_address] = sock
                self.known_peers.add(peer_address)
            print(f"Successfully connected to {peer_address}")
            threading.Thread(target=self.handle_connection, args=(sock, peer_address), daemon=True).start()
            # Send our known peers to the newly connected peer
            self.send_message(sock, {"type": "peers", "data": list(self.known_peers)})
            # Request the full chain from the newly connected peer
            self.send_message(sock, {"type": "chain_request"})
            return True
        except Exception as e:
            print(f"Could not connect to peer {peer_address}: {e}")
            return False

    def handle_connection(self, conn, addr):
        """Handles incoming messages from a connected peer."""
        print(f"Handling connection from {addr}")
        try:
            while self.running:
                data = conn.recv(self.max_message_size)
                if not data:
                    print(f"Peer {addr} disconnected.")
                    break
                
                # Basic message size check
                if len(data) >= self.max_message_size:
                    print(f"Received oversized message from {addr}. Disconnecting.")
                    break

                try:
                    message = json.loads(data.decode('utf-8'))
                    print(f"Received from {addr}: {message}")

                    # Process different message types
                    if message.get("type") == "tx":
                        print(f"Processing incoming transaction: {message.get('data')}")
                        # TODO: Add full transaction validation here
                        # For now, just re-broadcast
                        self.broadcast_message(message, exclude_conn=conn)
                    elif message.get("type") == "block":
                        print(f"Processing incoming block: {message.get('data').get('index')}")
                        # TODO: Add full block validation here
                        # For now, just re-broadcast
                        self.broadcast_message(message, exclude_conn=conn)
                                
                    elif message.get("type") == "ping":
                        self.send_message(conn, {"type": "pong", "message": "pong"})
                    elif message.get("type") == "pong":
                        print(f"Received pong from {addr}")
                    elif message.get("type") == "peers":
                        received_peers = [tuple(p) for p in message.get('data', [])]
                        with self.lock:
                            for p in received_peers:
                                if p != self.address and p not in self.known_peers and p not in self.connections:
                                    self.known_peers.add(p)
                                    print(f"Discovered new peer: {p}")
                        self.send_message(conn, {"type": "pong", "message": "peers_received"})
                    elif message.get("type") == "chain_request":
                        print(f"Received chain request from {addr}. Sending our chain.")
                        self.send_message(conn, {"type": "chain_response", "data": self.blockchain.chain})
                    elif message.get("type") == "chain_response":
                        received_chain = message.get('data')
                        print(f"Received chain response from {addr}. Length: {len(received_chain)}")
                        self.resolve_conflicts(received_chain)
                    else:
                        print(f"Received unknown message type from {addr}: {message.get('type')}")

                except json.JSONDecodeError:
                    print(f"Received invalid JSON from {addr}. Disconnecting.")
                    break # Disconnect on invalid message format
                except Exception as e:
                    print(f"Error processing message from {addr}: {e}")
                    break # Disconnect on processing error

        except Exception as e:
            print(f"Connection handler for {addr} error: {e}")
        finally:
            with self.lock:
                if addr in self.connections:
                    self.connections.pop(addr).close()
            print(f"Connection to {addr} closed.")

    def send_message(self, conn, message):
        """Sends a JSON message to a connected peer."""
        try:
            encoded_message = json.dumps(message).encode('utf-8')
            if len(encoded_message) > self.max_message_size:
                print(f"Attempted to send oversized message. Message type: {message.get("type", "unknown")}")
                return False
            conn.sendall(encoded_message)
            return True
        except Exception as e:
            print(f"Error sending message to {conn.getpeername()}: {e}")
            return False

    def broadcast_message(self, message, exclude_conn=None):
        """Broadcasts a message to all connected peers, optionally excluding one."""
        with self.lock:
            peers_to_send = list(self.connections.values())
        
        print(f"Broadcasting message of type '{message.get('type', 'unknown')}' to {len(peers_to_send)} peers.")
        for conn in peers_to_send:
            if conn != exclude_conn:
                self.send_message(conn, message)

    def broadcast_message(self, message, exclude_conn=None):
        """Broadcasts a message to all connected peers, optionally excluding one."""
        with self.lock:
            peers_to_send = list(self.connections.values())
        
        print(f"Broadcasting message of type '{message.get('type', 'unknown')}' to {len(peers_to_send)} peers.")
        for conn in peers_to_send:
            if conn != exclude_conn:
                self.send_message(conn, message)

    def resolve_conflicts(self, new_chain):
        """This is our consensus algorithm, it resolves conflicts
        by replacing our chain with the longest one in the network.
        Returns True if our chain was replaced, False otherwise.
        """
        our_chain = self.blockchain.chain
        replaced = False

        # Check if the new chain is longer and valid
        if len(new_chain) > len(our_chain):
            is_valid, validation_message = self.blockchain.is_chain_valid(new_chain)
            if is_valid:
                print("Our chain was replaced by a longer, valid chain.")
                self.blockchain.chain = new_chain
                replaced = True
            else:
                print(f"Received a longer chain, but it is invalid: {validation_message}")
        else:
            print("Received chain is not longer than ours.")

        return replaced

    def stop(self):
        """Stops the node and closes all connections."""
        self.running = False
        if self.server_socket:
            print("Closing server socket...")
            self.server_socket.close()
        with self.lock:
            for addr, conn in list(self.connections.items()):
                print(f"Closing connection to {addr}...\n")
                conn.close()
            self.connections.clear()
        print("Node stopped.")

# Example Usage (for testing purposes)
if __name__ == "__main":
    # Define some seed peers (these would be known, stable nodes)
    # For local testing, use different ports on localhost
    seed_peers = [
        ("127.0.0.1", 8001),
        ("127.0.0.1", 8002)
    ]

    # Node 1
    node1 = Node("127.0.0.1", 8000, known_peers=seed_peers)
    node1.start_listening()

    # Node 2 (connects to Node 1)
    node2 = Node("127.0.0.1", 8001, known_peers=[("127.0.0.1", 8000)])
    node2.start_listening()
    time.sleep(1) # Give node1 time to start listening
    node2.connect_to_peer(("127.0.0.1", 8000))

    # Node 3 (connects to Node 1)
    node3 = Node("127.0.0.1", 8002, known_peers=[("127.0.0.1", 8000)])
    node3.start_listening()
    time.sleep(1) # Give node1 time to start listening
    node3.connect_to_peer(("127.0.0.1", 8000))

    # Example message sending
    time.sleep(5) # Give time for connections to establish
    if ("127.0.0.1", 8000) in node2.connections:
        print("\nNode 2 sending message to Node 1...")
        node2.send_message(node2.connections[("127.0.0.1", 8000)], {"type": "ping", "message": "Hello from Node 2!"})

    if ("127.0.0.1", 8000) in node3.connections:
        print("\nNode 3 sending message to Node 1...")
        node3.send_message(node3.connections[("127.0.0.1", 8000)], {"type": "ping", "message": "Hello from Node 3!"})

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nStopping all nodes...")
        node1.stop()
        node2.stop()
        node3.stop()