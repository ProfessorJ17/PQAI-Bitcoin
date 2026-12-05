import tkinter as tk
from tkinter import scrolledtext, messagebox, ttk, simpledialog
import threading
import time
import queue
import requests
import json
import logging
import sys
import base64
import hashlib
from Crypto.Cipher import AES
from Crypto.Protocol.KDF import PBKDF2
from Crypto.Random import get_random_bytes
from Crypto.Hash import SHA256

# --- Debug Logging Setup ---
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    filename='miner_debug.log',
    filemode='w'
)

# --- Global Exception Hook ---
def handle_exception(exc_type, exc_value, exc_traceback):
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_traceback)
        return
    logging.error("Uncaught exception", exc_info=(exc_type, exc_value, exc_traceback))
sys.excepthook = handle_exception

# --- Configuration ---
API_BASE_URL = "http://34.172.154.3:5000"
FIREBASE_CONFIG = {
    "apiKey": "AIzaSyAuchlY4jt-szhMwR63i9ALP2_rKZDUkwE",
    "authDomain": "qcoin-mainnet.firebaseapp.com",
}

def encrypt_private_key(private_key_hex, passphrase):
    try:
        salt = get_random_bytes(16)
        key = PBKDF2(passphrase, salt, dkLen=32, count=1000000, hmac_hash_module=SHA256)
        cipher = AES.new(key, AES.MODE_GCM)
        ciphertext, tag = cipher.encrypt_and_digest(bytes.fromhex(private_key_hex))
        return {
            'salt': salt.hex(),
            'iv': cipher.nonce.hex(),
            'tag': tag.hex(),
            'ciphertext': ciphertext.hex()
        }
    except Exception as e:
        logging.error(f"Error encrypting private key: {e}", exc_info=True)
        raise

class MinerNode:
    def __init__(self, gui, mining_address):
        self.gui = gui
        self.mining_address = mining_address
        self.mining_event = threading.Event()

    def start(self):
        self.mining_event.set()
        threading.Thread(target=self._mining_loop, daemon=True).start()

    def _mining_loop(self):
        self.gui.log("Starting Real Mining Operation...")
        while self.mining_event.is_set():
            work_data = self.get_work()
            if not work_data:
                self.gui.log("Failed to get work from server. Retrying in 10s...")
                time.sleep(10)
                continue

            self.gui.log(f"New work received. Mining block {work_data['index']}...")
            self.gui.update_status("Current Difficulty", f"{work_data['difficulty']:.2f}")

            solution = self.find_solution(work_data)
            if solution:
                self.submit_solution(work_data, solution)
            else:
                self.gui.log("Mining for current block stopped.")

    def get_work(self):
        try:
            headers = {"Authorization": f"Bearer {self.gui.id_token}"}
            url = f"{API_BASE_URL}/get_block_template?miner_address={self.mining_address}"
            response = requests.get(url, headers=headers)
            response.raise_for_status()
            return response.json()
        except requests.exceptions.RequestException as e:
            self.gui.log(f"Error getting work: {e}")
            return None

    def find_solution(self, work_data):
        target = int(work_data['target'], 16)
        nonce = 0
        hash_count = 0
        start_time = time.time()

        while self.mining_event.is_set():
            block_header_str = f"{work_data['index']}{work_data['previous_hash']}{work_data['timestamp']}{nonce}{work_data['txRoot']}"
            hash_result = hashlib.sha256(block_header_str.encode()).hexdigest()
            hash_int = int(hash_result, 16)
            hash_count += 1

            if hash_int < target:
                end_time = time.time()
                mining_time = end_time - start_time
                self.gui.log(f"Solution found! Nonce: {nonce} in {mining_time:.2f}s")
                return {"nonce": nonce, "hash": hash_result, "mining_time": mining_time}
            
            nonce += 1
            if nonce % 10000 == 0:
                elapsed_time = time.time() - start_time
                if elapsed_time > 0:
                    hashes_per_second = hash_count / elapsed_time
                    self.gui.update_status("Hashrate", f"{hashes_per_second:.2f} H/s")
                    self.gui.update_status("Current Block Status", f"Mining (Nonce: {nonce})")
        return None

    def submit_solution(self, work_data, solution):
        try:
            uid = self.gui.get_uid_from_token()
            if not uid:
                self.gui.log("Could not verify user identity. Aborting submission.")
                return

            try:
            uid = self.gui.get_uid_from_token()
            if not uid:
                self.gui.log("Could not verify user identity. Aborting submission.")
                return

            payload = {
                "address": self.mining_address,
                "nonce": solution['nonce'],
                "hash": solution['hash'],
                "index": work_data['index'],
                "uid": uid,
                "mining_time": solution['mining_time']
            }
            headers = {"Authorization": f"Bearer {self.gui.id_token}"}
            response = requests.post(f"{API_BASE_URL}/mining/submit_block", json=payload, headers=headers)
            response.raise_for_status()
            result = response.json()
            if result.get("success"):
                self.gui.log(result.get("message"))
                self.gui.found_block()
            else:
                self.gui.log(f"Block submission failed: {result.get('error')}")
        except requests.exceptions.RequestException as e:
            self.gui.log(f"Error submitting solution: {e}")

    def stop(self):
        self.gui.log("Stopping miner...")
        self.mining_event.clear()

class MinerGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("Q-Coin Desktop Client")
        self.miner_node = None
        self.gui_queue = queue.Queue()
        self.id_token = None
        self.update_job_id = None
        self.wallet_widgets = {}
        self.session_blocks_mined = 0

        self.style = ttk.Style(self.root)
        self.style.theme_use('clam')

        self.main_frame = ttk.Frame(root, padding="10")
        self.main_frame.pack(fill="both", expand=True)

        self.create_auth_section()
        self.create_app_section()

        self.root.protocol("WM_DELETE_WINDOW", self.on_closing)
        self.process_queue()

    def create_auth_section(self):
        self.auth_frame = ttk.Frame(self.main_frame, padding="10")
        self.auth_frame.pack(fill="both", expand=True)
        self.email_label = ttk.Label(self.auth_frame, text="Email:")
        self.email_label.pack(fill="x", expand=True)
        self.email_entry = ttk.Entry(self.auth_frame, width=40)
        self.email_entry.pack(fill="x", expand=True, pady=5)
        self.password_label = ttk.Label(self.auth_frame, text="Password:")
        self.password_label.pack(fill="x", expand=True)
        self.password_entry = ttk.Entry(self.auth_frame, width=40, show="*")
        self.password_entry.pack(fill="x", expand=True, pady=5)
        self.login_button = ttk.Button(self.auth_frame, text="Login", command=self.start_login_thread)
        self.login_button.pack(pady=20)
        self.auth_status_label = ttk.Label(self.auth_frame, text="Status: Not Logged In")
        self.auth_status_label.pack()

    def create_app_section(self):
        self.app_frame = ttk.Frame(self.main_frame, padding="10")
        self.app_frame.pack_forget()

        self.status_frame = ttk.LabelFrame(self.app_frame, text="Live Status", padding="10")
        self.status_frame.pack(fill="x", expand=True, pady=5)
        self.status_vars = {
            "Status": tk.StringVar(value="Idle"), "Hashrate": tk.StringVar(value="0.00 H/s"),
            "Current Difficulty": tk.StringVar(value="N/A"), "Current Block Reward": tk.StringVar(value="N/A"),
            "Remaining Supply": tk.StringVar(value="N/A"), "Total Blocks Mined": tk.StringVar(value="N/A"),
            "Current Block Status": tk.StringVar(value="Idle"), "Blocks Mined This Session": tk.StringVar(value="0"),
        }
        for name, var in self.status_vars.items():
            row_frame = ttk.Frame(self.status_frame)
            row_frame.pack(fill="x", expand=True, pady=2)
            ttk.Label(row_frame, text=f"{name}:", width=30, anchor="w").pack(side="left")
            ttk.Label(row_frame, textvariable=var, anchor="e").pack(side="right", fill="x", expand=True)

        self.mining_frame = ttk.LabelFrame(self.app_frame, text="Mining", padding="10")
        self.mining_frame.pack(fill="x", expand=True, pady=5)
        self.address_label = ttk.Label(self.mining_frame, text="Mining Address:")
        self.address_label.pack(fill="x", expand=True)
        self.mining_address_var = tk.StringVar()
        self.mining_address_dropdown = ttk.Combobox(self.mining_frame, textvariable=self.mining_address_var, state="readonly", width=58)
        self.mining_address_dropdown.pack(fill="x", expand=True, pady=5)
        self.start_button = ttk.Button(self.mining_frame, text="Start Mining", command=self.start_mining)
        self.start_button.pack(side="left", fill="x", expand=True, padx=5)
        self.stop_button = ttk.Button(self.mining_frame, text="Stop Mining", command=self.stop_mining, state=tk.DISABLED)
        self.stop_button.pack(side="left", fill="x", expand=True, padx=5)

        self.wallet_frame = ttk.LabelFrame(self.app_frame, text="Wallet Management", padding="10")
        self.wallet_frame.pack(fill="x", expand=True, pady=5)
        self.generate_wallet_button = ttk.Button(self.wallet_frame, text="Generate New Wallet", command=self.generate_new_wallet)
        self.generate_wallet_button.pack(pady=10)

        self.log_frame = ttk.LabelFrame(self.app_frame, text="Log", padding="10")
        self.log_frame.pack(fill="both", expand=True, pady=5)
        self.log_area = scrolledtext.ScrolledText(self.log_frame, width=80, height=10, state=tk.DISABLED)
        self.log_area.pack(fill="both", expand=True)

    def log(self, message):
        self.gui_queue.put(("log", message))

    def update_status(self, key, value):
        self.gui_queue.put(("status", (key, value)))

    def found_block(self):
        self.gui_queue.put(("block_found", None))

    def process_queue(self):
        try:
            while True:
                msg_type, data = self.gui_queue.get_nowait()
                if msg_type == "log":
                    self.log_area.config(state=tk.NORMAL)
                    self.log_area.insert(tk.END, f"{time.strftime('%H:%M:%S')} - {data}\n")
                    self.log_area.see(tk.END)
                    self.log_area.config(state=tk.DISABLED)
                elif msg_type == "status":
                    key, value = data
                    if key in self.status_vars:
                        self.status_vars[key].set(value)
                elif msg_type == "block_found":
                    self.handle_block_found()
                elif msg_type == "login_success":
                    self.id_token = data
                    self.auth_frame.pack_forget()
                    self.app_frame.pack(fill="both", expand=True)
                    self.log("Login successful.")
                    self.update_stats()
                elif msg_type == "login_failed":
                    self.log(f"Login failed: {data}")
                    messagebox.showerror("Login Failed", data)
        except queue.Empty:
            pass
        finally:
            self.root.after(100, self.process_queue)

    def handle_block_found(self):
        self.session_blocks_mined += 1
        self.status_vars["Blocks Mined This Session"].set(str(self.session_blocks_mined))
        self.log("Block found! Refreshing stats and wallet balance...")
        self.update_stats()

    def start_login_thread(self):
        self.log("Attempting to log in...")
        threading.Thread(target=self.firebase_login, daemon=True).start()

    def firebase_login(self):
        try:
            email = self.email_entry.get()
            password = self.password_entry.get()
            if not email or not password:
                self.gui_queue.put(("login_failed", "Please enter both email and password."))
                return

            firebase_auth_url = f"https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key={FIREBASE_CONFIG['apiKey']}"
            payload = {"email": email, "password": password, "returnSecureToken": True}
            response = requests.post(firebase_auth_url, json=payload)
            response.raise_for_status()
            auth_data = response.json()
            self.gui_queue.put(("login_success", auth_data.get("idToken")))

        except requests.exceptions.RequestException as e:
            self.gui_queue.put(("login_failed", str(e)))

    def fetch_wallet_info(self):
        if not self.id_token: return
        try:
            headers = {"Authorization": f"Bearer {self.id_token}"}
            response = requests.get(f"{API_BASE_URL}/wallet/addresses", headers=headers)
            response.raise_for_status()
            wallets = response.json().get("addresses", [])
            
            for wallet in wallets:
                address = wallet['address']
                balance = wallet.get('balance', 0)
                if address not in self.wallet_widgets:
                    w_frame = ttk.Frame(self.wallet_frame)
                    w_frame.pack(fill="x", expand=True, pady=2)
                    ttk.Label(w_frame, text=f"{address}:", width=45, anchor="w").pack(side="left")
                    balance_var = tk.StringVar(value=f"{balance:.8f} Q-Coin")
                    ttk.Label(w_frame, textvariable=balance_var, anchor="e").pack(side="right", fill="x", expand=True)
                    self.wallet_widgets[address] = {'balance_var': balance_var, 'frame': w_frame}
                else:
                    self.wallet_widgets[address]['balance_var'].set(f"{balance:.8f} Q-Coin")
            
            self.update_address_dropdowns([w['address'] for w in wallets])

        except requests.exceptions.RequestException as e:
            self.log(f"Error fetching wallet info: {e}")

    def update_address_dropdowns(self, address_list):
        self.mining_address_dropdown['values'] = address_list
        if address_list and not self.mining_address_var.get():
            self.mining_address_dropdown.set(address_list[0])

    def generate_new_wallet(self):
        if not self.id_token: return
        passphrase = simpledialog.askstring("Passphrase", "Create a secure passphrase for your new wallet:", show='*')
        if not passphrase:
            self.log("Wallet generation cancelled.")
            return
        if passphrase != simpledialog.askstring("Confirm Passphrase", "Please confirm your passphrase:", show='*'):
            messagebox.showerror("Error", "Passphrases do not match.")
            return

        try:
            headers = {"Authorization": f"Bearer {self.id_token}"}
            response_gen = requests.get(f"{API_BASE_URL}/wallet/generate_address", headers=headers)
            response_gen.raise_for_status()
            new_wallet = response_gen.json()
            
            encrypted_key = encrypt_private_key(new_wallet['private_key'], passphrase)
            
            uid = self.get_uid_from_token()
            if not uid:
                messagebox.showerror("Error", "Could not verify user identity.")
                return

            payload = {"address": new_wallet['address'], "public_key": new_wallet['public_key'], "encrypted_private_key": json.dumps(encrypted_key)}
            response_reg = requests.post(f"{API_BASE_URL}/wallet/register_address?uid={uid}", json=payload, headers=headers)
            response_reg.raise_for_status()

            self.log(f"Successfully generated and registered new wallet: {new_wallet['address']}")
            self.fetch_wallet_info()
        except (requests.exceptions.RequestException, Exception) as e:
            self.log(f"Error during wallet generation: {e}")
            messagebox.showerror("Error", f"Failed to generate new wallet: {e}")

    def get_uid_from_token(self):
        try:
            _, payload, _ = self.id_token.split('.')
            decoded_payload = base64.b64decode(payload + '==').decode('utf-8')
            return json.loads(decoded_payload).get('user_id')
        except Exception as e:
            self.log(f"Error decoding JWT: {e}")
            return None

    def schedule_next_update(self):
        if self.update_job_id:
            self.root.after_cancel(self.update_job_id)
        
        is_mining = self.miner_node and self.miner_node.mining_event.is_set()
        interval = 5000 if is_mining else 30000
        self.update_job_id = self.root.after(interval, self.update_stats)

    def update_stats(self):
        if self.id_token:
            self.fetch_wallet_info()
            try:
                response = requests.get(f"{API_BASE_URL}/get_qcoin_stats")
                response.raise_for_status()
                stats = response.json()
                
                self.status_vars["Current Block Reward"].set(f"{stats.get('current_block_reward', 'N/A')} Q-BitCoin")
                self.status_vars["Remaining Supply"].set(f"{stats.get('remaining_supply', 'N/A'):,}")
                self.status_vars["Total Blocks Mined"].set(f"{stats.get('total_blocks_mined', 'N/A'):,}")

            except requests.exceptions.RequestException as e:
                self.log(f"Error fetching global stats: {e}")
        
        self.schedule_next_update()

    def start_mining(self):
        if self.miner_node and self.miner_node.mining_event.is_set():
            self.log("Miner is already running.")
            return
            
        address = self.mining_address_var.get()
        if not address:
            messagebox.showerror("Error", "Please select a mining address.")
            return
        
        self.start_button.config(state=tk.DISABLED)
        self.stop_button.config(state=tk.NORMAL)
        
        self.session_blocks_mined = 0
        self.status_vars["Blocks Mined This Session"].set("0")

        self.miner_node = MinerNode(self, mining_address=address)
        self.miner_node.start()
        self.status_vars["Status"].set("Mining")
        self.schedule_next_update()

        try:
            headers = {"Authorization": f"Bearer {self.id_token}"}
            requests.post(f"{API_BASE_URL}/pool/join", json={"miner_address": address}, headers=headers)
        except requests.exceptions.RequestException as e:
            self.log(f"Error joining pool: {e}")

    def stop_mining(self):
        if self.miner_node:
            self.miner_node.stop()
            self.miner_node = None
        self.start_button.config(state=tk.NORMAL)
        self.stop_button.config(state=tk.DISABLED)
        self.status_vars["Status"].set("Idle")
        self.status_vars["Hashrate"].set("0.00 H/s")
        self.status_vars["Current Block Status"].set("Idle")
        self.update_stats()
        self.schedule_next_update()

        try:
            headers = {"Authorization": f"Bearer {self.id_token}"}
            requests.post(f"{API_BASE_URL}/pool/leave", json={"miner_address": self.miner_node.mining_address}, headers=headers)
        except requests.exceptions.RequestException as e:
            self.log(f"Error leaving pool: {e}")

    def send_transaction(self):
        self.log("Send transaction feature not fully implemented yet.")
        pass

    def on_closing(self):
        if self.update_job_id:
            self.root.after_cancel(self.update_job_id)
        if self.miner_node:
            self.miner_node.stop()
        self.root.destroy()

if __name__ == "__main__":
    root = tk.Tk()
    app = MinerGUI(root)
    root.mainloop()