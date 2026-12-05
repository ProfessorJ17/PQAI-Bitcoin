# network.py

import socket
import threading
import json
import time
import sys # For sys.exit()

class Node:
    def __init__(self, host, port, blockchain, node_wallet, known_peers=None, max_connections=10, max_message_size=4096, message_callback=None):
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
        self.blockchain = blockchain
        self.node_wallet = node_wallet
        self.message_callback = message_callback # New callback for handling messages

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
                self.send_message(conn, {"type": "peers", "data": list(self.known_peers)})
                self.send_message(conn, {"type": "chain_request"})
            except socket.timeout:
                continue
            except Exception as e:
                if self.running:
                    print(f"Error accepting connection: {e}")
                break

    def connect_to_peer(self, peer_address):
        """Initiates a connection to a peer."""
        with self.lock:
            if peer_address == self.address or peer_address in self.connections:
                return False

        try:
            print(f"Attempting to connect to peer {peer_address}")
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(5)
            sock.connect(peer_address)
            sock.settimeout(None)
            
            with self.lock:
                if len(self.connections) >= self.max_connections:
                    print(f"Connection limit reached. Not connecting to {peer_address}")
                    sock.close()
                    return False

                self.connections[peer_address] = sock
                self.known_peers.add(peer_address)
            print(f"Successfully connected to {peer_address}")
            threading.Thread(target=self.handle_connection, args=(sock, peer_address), daemon=True).start()
            self.send_message(sock, {"type": "peers", "data": list(self.known_peers)})
            self.send_message(sock, {"type": "chain_request"})
            return True
        except Exception as e:
            print(f"Could not connect to peer {peer_address}: {e}")
            return False

    def handle_connection(self, conn, addr):
        """Handles incoming messages from a connected peer."""
        print(f"Handling connection from {addr}")
        buffer = ""
        try:
            while self.running:
                data = conn.recv(self.max_message_size)
                if not data:
                    break
                
                buffer += data.decode('utf-8')
                
                while '\n' in buffer:
                    message_str, buffer = buffer.split('\n', 1)
                    if not message_str:
                        continue

                    try:
                        message = json.loads(message_str)
                        print(f"Received from {addr}: {message}")

                        if self.message_callback:
                            self.message_callback(message, conn)
                        else:
                            print("Warning: No message callback set for P2P node.")

                    except json.JSONDecodeError:
                        print(f"Received invalid JSON from {addr}: {message_str}. Disconnecting.")
                        break 
                    except Exception as e:
                        print(f"Error processing message from {addr}: {e}")
                        break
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
            encoded_message = json.dumps(message).encode('utf-8') + b'\n'
            if len(encoded_message) > 1_000_000:
                print(f"Attempted to send oversized message. Message type: {message.get('type', 'unknown')}")
                return
            conn.sendall(encoded_message)
            return True
        except Exception as e:
            peer_address = 'unknown peer'
            try:
                peer_address = conn.getpeername()
            except Exception:
                pass
            print(f"Error sending message to {peer_address}: {e}")
            return False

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