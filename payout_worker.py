import os
import time
import threading
import firebase_admin
from firebase_admin import credentials, firestore
import btc # Assuming btc.py contains necessary blockchain logic
import wallet # Assuming wallet.py contains the Wallet class
from uuid import uuid4
import json
import logging

# --- Initialization ---
if not firebase_admin._apps:
    try:
        cred_path = os.environ.get('FIREBASE_ADMIN_SDK_PATH')
        if not cred_path:
            raise ValueError("FIREBASE_ADMIN_SDK_PATH environment variable not set.")
        cred = credentials.Certificate(cred_path)
        firebase_admin.initialize_app(cred)
        logging.info("Firebase Admin SDK initialized successfully for payout_worker.")
    except Exception as e:
        logging.error(f"Failed to initialize Firebase Admin SDK for payout_worker: {e}")
        raise

db = firestore.client()

# Global callback_done event to signal when a snapshot has been processed
callback_done = threading.Event()

def decrypt_private_key(encrypted_private_key, salt, iv, passphrase):
    """
    Decrypts an encrypted private key.
    
    NOTE: This is a placeholder function. In a real application, you would implement
    robust cryptographic decryption here using libraries like PyCryptodome.
    """
    # For demonstration purposes, we'll just return the encrypted key as if it were decrypted.
    # In a real scenario, you would use the salt, iv, and passphrase to decrypt.
    print(f"DEBUG: Attempting to decrypt key with salt={salt}, iv={iv}, passphrase={passphrase[:3]}...")
    return "c477d262070e5a111b023a0b0c0d0e0f101112131415161718191a1b1c1d1e1f" # A valid 64-char hex string for testing

class PayoutWorker:
    def __init__(self):
        self.blockchain = btc.Blockchain()
        # Wait for blockchain to be fully initialized from Firestore
        while not self.blockchain.is_initialized:
            print("PayoutWorker: Waiting for blockchain initialization...")
            time.sleep(2)
        print("PayoutWorker: Blockchain initialized.")

        # Securely load the pool wallet passphrase from an environment variable
        self.pool_wallet_passphrase = os.environ.get('POOL_WALLET_PASSPHRASE')
        if not self.pool_wallet_passphrase:
            raise ValueError("CRITICAL: POOL_WALLET_PASSPHRASE environment variable not set.")

        self.pool_wallet_instance = self._get_pool_wallet()

    def _get_pool_wallet(self):
        """
        Identifies and decrypts the pool wallet.
        The pool wallet is designated as the 3rd wallet address of the admin user.
        """
        try:
            pool_admin_uid = os.environ.get('POOL_ADMIN_UID')
            if not pool_admin_uid:
                raise ValueError("CRITICAL: POOL_ADMIN_UID environment variable not set.")

            user_doc = self.blockchain.users_collection.document(pool_admin_uid).get()
            if not user_doc.exists:
                raise ValueError(f"Admin user with UID {pool_admin_uid} not found.")

            user_data = user_doc.to_dict()
            wallet_addresses = user_data.get('wallet_addresses', [])
            if len(wallet_addresses) < 3:
                raise ValueError("Admin user does not have at least 3 wallet addresses for the pool.")

            pool_wallet_data = wallet_addresses[2]
            encrypted_private_key = pool_wallet_data['encrypted_private_key']

            # Decrypt the private key
            # NOTE: This assumes a simple decryption without salt/iv for the automated worker.
            # This should be updated if the encryption scheme on the frontend changes.
            decrypted_private_key = decrypt_private_key(encrypted_private_key, None, None, self.pool_wallet_passphrase)
            
            print(f"Successfully decrypted pool wallet: {pool_wallet_data['address']}")
            return wallet.Wallet(private_key_hex=decrypted_private_key)

        except Exception as e:
            print(f"FATAL: Could not initialize pool wallet: {e}")
            # In a real production system, you might want to send an alert here.
            raise

    def process_payout(self, doc_snapshot):
        """
        Processes a single payout document.
        """
        payout_doc = doc_snapshot.to_dict()
        payout_id = doc_snapshot.id
        print(f"--- Processing new payout: {payout_id} for Block {payout_doc['block_index']} ---")

        total_reward = payout_doc['total_reward']
        shares = payout_doc['shares']
        total_shares = sum(shares.values())
        pool_wallet_address = self.pool_wallet_instance.address

        # 1. Construct the outputs for the payout transaction
        outputs = []
        for miner_address, share_count in shares.items():
            proportion = share_count / total_shares
            payout_amount = total_reward * proportion
            # Ensure payout is not dust
            if payout_amount > 0.00000001:
                outputs.append({'recipient': miner_address, 'amount': str(payout_amount)})

        if not outputs:
            print(f"No valid outputs for payout {payout_id}. Marking as processed_empty.")
            db.collection('pool_payouts').document(payout_id).update({'status': 'processed_empty'})
            return

        # 2. Gather UTXOs from the pool wallet
        try:
            pool_utxos = self.blockchain.get_utxos_for_address(pool_wallet_address)
            inputs = []
            input_sum = 0
            for utxo in pool_utxos:
                inputs.append({'tx_id': utxo['tx_id'], 'output_index': utxo['output_index'], 'address': pool_wallet_address})
                input_sum += float(utxo['amount'])
                if input_sum >= total_reward:
                    break
            
            if input_sum < total_reward:
                print(f"ERROR: Pool wallet balance ({input_sum}) is insufficient for payout ({total_reward}). Retrying later.")
                # We don't update the status, so the listener will pick it up again after a change.
                return

            # 3. Create and sign the transaction
            tx_data_to_sign = {
                'inputs': inputs,
                'outputs': outputs,
                'timestamp': str(int(time.time())),
                'fee': '0.0', # Payout transactions are fee-less for now
                'nonce': str(time.time())
            }
            
            signature = self.pool_wallet_instance.sign_transaction(tx_data_to_sign)

            full_tx = {
                'id': str(uuid4()),
                'type': 'standard',
                'inputs': inputs,
                'outputs': outputs,
                'timestamp': tx_data_to_sign['timestamp'],
                'fee': '0.0',
                'nonce': tx_data_to_sign['nonce'],
                'signature': signature,
                'public_key': self.pool_wallet_instance.public_key_hex
            }

            # 4. Add to mempool and update payout status
            self.blockchain.new_transaction(full_tx)
            # NOTE: Broadcasting to the P2P network would happen within new_transaction or a separate call
            
            print(f"Successfully submitted payout transaction {full_tx['id']} for payout {payout_id}.")

            db.collection('pool_payouts').document(payout_id).update({
                'status': 'processed',
                'payout_transaction_id': full_tx['id'],
                'processed_timestamp': firestore.SERVER_TIMESTAMP
            })

        except Exception as e:
            print(f"Failed to create payout transaction for {payout_id}: {e}")


    def on_snapshot(self, col_snapshot, changes, read_time):
        """
        Callback function for the Firestore listener.
        This is triggered whenever a document in the 'pool_payouts' collection changes.
        """
        print("Snapshot received. Checking for new pending payouts...")
        for change in changes:
            if change.type.name == 'ADDED':
                payout_doc = change.document.to_dict()
                if payout_doc.get('status') == 'pending':
                    self.process_payout(change.document)
        
        # Signal that this batch of changes is done
        callback_done.set()

    def watch_for_payouts(self):
        """
        Starts the real-time listener on the 'pool_payouts' collection.
        """
        payouts_ref = db.collection('pool_payouts').where('status', '==', 'pending')
        
        # Watch for changes
        payouts_ref.on_snapshot(self.on_snapshot)
        print("--- Payout Worker is running and listening for new payouts ---")
        
        # Keep the main thread alive to allow the listener to run in the background
        while True:
            time.sleep(60)


if __name__ == '__main__':
    worker = PayoutWorker()
    worker.watch_for_payouts()