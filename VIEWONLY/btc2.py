import hashlib
import json
from time import time
from uuid import uuid4
import firebase_admin
from firebase_admin import credentials, firestore
import datetime

# --- QCoin Constants ---
MAX_QCOIN_SUPPLY = 1_100_000_000

# --- Genesis Ledger (Pre-Mine) ---
QATOSHI_ACCOUNT_ADDRESS = "Q_unspendable_genesis_address_00000000000000000000000000000"

# --- Evolving Blockchain Lifecycle Constants ---
HIGH_REWARD_END_BLOCK = 3301
HIGH_REWARD_AMOUNT = 330.1
LOW_REWARD_AMOUNT = 0.00001
HALVING_START_BLOCK = 3302
DIFFICULTY_ADJUSTMENT_TO_10_MIN_BLOCK = 3302
NORMAL_HALVING_INTERVAL = 210000

# --- General Blockchain Constants ---
TRANSACTION_FEE = 0.0001
DIFFICULTY_ADJUSTMENT_INTERVAL = 20
BLOCK_COMMIT_THRESHOLD = 1
DIFFICULTY_ADJUSTMENT_WINDOW = 2016 # Adjust difficulty every 2016 blocks (approx. 2 weeks at 10 min/block)
MAX_TARGET_HEX = "0FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF"


class Blockchain:
    def __init__(self):
        if not firebase_admin._apps:
            cred = credentials.Certificate("C:/GeminiCLI/BitCoin/qcoin-mainnet-firebase-adminsdk-fbsvc-05bc8c6e51.json")
            firebase_admin.initialize_app(cred)
        self.db = firestore.client()
        self.blocks_collection = self.db.collection('blocks')
        self.transactions_collection = self.db.collection('transactions')
        self.users_collection = self.db.collection('users')
        self.address_to_uid_map_collection = self.db.collection('address_to_uid_map')
        self.market_orders_collection = self.db.collection('market_orders')

        self.chain = []
        self.mempool = [] # New: Stores all unconfirmed transactions
        self.unconfirmed_transactions = [] # Used for transactions selected for the next block
        self.blocks_since_last_firestore_sync = 0
        self.utxo_set = {} # {tx_id: {output_index: {address: amount}}}

        self.current_target = int(MAX_TARGET_HEX, 16)
        self.current_difficulty = self._calculate_difficulty_from_target(self.current_target)

        print("Loading blockchain from Firestore...")
        blocks_query = self.blocks_collection.order_by('index', direction=firestore.Query.ASCENDING).stream()
        for block_doc in blocks_query:
            block_data = block_doc.to_dict()
            if 'timestamp' in block_data and isinstance(block_data['timestamp'], datetime.datetime):
                block_data['timestamp'] = int(block_data['timestamp'].timestamp())
            self.chain.append(block_data)
        print(f"Loaded {len(self.chain)} blocks from Firestore.")

        if not self.chain:
            print("No blocks found. Creating genesis block...")
            self.create_genesis_block()
        else:
            last_block = self.get_last_block()
            if last_block and 'difficulty' in last_block:
                self.current_difficulty = last_block['difficulty']
                self.current_target = self._calculate_target_from_difficulty(self.current_difficulty)
            print("Blockchain initialized with existing blocks.")

    def create_genesis_block(self):
        genesis_block_data = {
            'index': 1,
            'timestamp': int(time()),
            'transactions': [],
            'proof': 1,
            'previous_hash': '0',
            'miner': QATOSHI_ACCOUNT_ADDRESS, # Assign miner to the unspendable address
            'reward': 10670, # Special 10,670 QCoin reward for the genesis block
            'nonce': 0,
            'signature': 'GENESIS_SIGNATURE',
            'txRoot': self.calculate_merkle_root([]),
            'difficulty': 1,
        }
        genesis_block_hash = self.hash(genesis_block_data)
        genesis_block_data['hash'] = genesis_block_hash
        
        self.chain.append(genesis_block_data)
        self.blocks_collection.document(genesis_block_hash).set(genesis_block_data)
        # Add genesis block reward to UTXO set
        self.utxo_set[genesis_block_hash] = {
            0: {QATOSHI_ACCOUNT_ADDRESS: genesis_block_data['reward']}
        }
        print("Genesis block with 50 QCoin unspendable reward created.")

    def new_block(self, proof, previous_hash, miner_address, transactions_to_add, difficulty, timestamp):
        last_block = self.get_last_block()
        index = (last_block.get('index') or 0) + 1

        # Determine reward based on the new schedule
        if index <= HIGH_REWARD_END_BLOCK:
            current_reward = HIGH_REWARD_AMOUNT
        else:
            # Calculate halvings from the point where normal halving starts
            halvings_after_initial = (index - HALVING_START_BLOCK) // NORMAL_HALVING_INTERVAL
            current_reward = LOW_REWARD_AMOUNT / (2**halvings_after_initial)

        # Add transaction fees to the reward
        transaction_fees = sum(tx.get('fee', 0) for tx in transactions_to_add)
        current_reward += transaction_fees

        block = {
            'index': index, 'timestamp': timestamp, 'transactions': transactions_to_add,
            'proof': proof, 'previous_hash': previous_hash, 'miner': miner_address,
            'reward': current_reward, 'nonce': proof, 'signature': 'MINER_SIGNATURE',
            'txRoot': self.calculate_merkle_root(transactions_to_add), 'difficulty': difficulty,
        }

        block['hash'] = self.hash(block)
        self.chain.append(block)
        self.unconfirmed_transactions = []
        self.blocks_since_last_firestore_sync += 1

        # --- Simplified UTXO Update Logic ---
        # Add new UTXOs (outputs) for transactions in the block
        for tx in transactions_to_add:
            # Transaction output to recipient
            recipient_address = tx['recipient']
            if recipient_address not in self.utxo_set:
                self.utxo_set[recipient_address] = []
            self.utxo_set[recipient_address].append({'tx_id': tx['id'], 'output_index': 0, 'amount': tx['amount']})

            # If there's a sender, and it's not the genesis address, we assume their funds are "spent"
            # In a true UTXO model, inputs would explicitly reference UTXOs.
            # Here, we're just adding outputs. The "spending" will be handled by the balance check.
            sender_address = tx['sender']
            if sender_address != QATOSHI_ACCOUNT_ADDRESS: # Don't "spend" from genesis
                pass # No explicit UTXO removal in new_block for simplicity

        # Add miner reward as a new UTXO
        miner_address = block['miner']
        if miner_address not in self.utxo_set:
            self.utxo_set[miner_address] = []
        self.utxo_set[miner_address].append({'tx_id': block['hash'], 'output_index': 0, 'amount': block['reward']})

        return block

        # Update UTXO set
        # Remove spent UTXOs
        for tx in transactions_to_add:
            # Assuming each transaction has an 'inputs' field for UTXO consumption
            # For simplicity, we'll assume inputs are {tx_id: output_index}
            # In a real system, inputs would also contain signature and public key
            if 'inputs' in tx:
                for input_tx_id, input_output_index in tx['inputs'].items():
                    if input_tx_id in self.utxo_set and input_output_index in self.utxo_set[input_tx_id]:
                        del self.utxo_set[input_tx_id][input_output_index]
                        if not self.utxo_set[input_tx_id]:
                            del self.utxo_set[input_tx_id]

        # Add new UTXOs (outputs)
        # For simplicity, assuming each transaction has a single output to recipient
        # and miner reward is a separate output
        for tx in transactions_to_add:
            # Transaction output
            if tx['recipient'] not in self.utxo_set:
                self.utxo_set[tx['id']] = {}
            self.utxo_set[tx['id']][0] = {tx['recipient']: tx['amount']}

        # Miner reward output
        if block['miner'] not in self.utxo_set:
            self.utxo_set[block['hash']] = {}
        self.utxo_set[block['hash']][0] = {block['miner']: block['reward']}

        return block

    def get_current_target_block_time(self):
        current_height = len(self.chain)
        if current_height < DIFFICULTY_ADJUSTMENT_TO_10_MIN_BLOCK:
            return 2 # 2 seconds for initial blocks
        else:
            era_index = (current_height - DIFFICULTY_ADJUSTMENT_TO_10_MIN_BLOCK) // NORMAL_HALVING_INTERVAL
            base_time = 600 # 10 minutes
            added_time = sum([5 * (2**i) for i in range(era_index)]) * 60 if era_index > 0 else 0
            return base_time + added_time

    def _adjust_difficulty(self):
        # Only adjust difficulty if we have enough blocks for a full window
        if len(self.chain) < DIFFICULTY_ADJUSTMENT_WINDOW: return

        # Get the blocks within the adjustment window
        blocks_for_adjustment = self.chain[-DIFFICULTY_ADJUSTMENT_WINDOW:]

        # Calculate the actual time taken to mine these blocks
        actual_time_taken = blocks_for_adjustment[-1]['timestamp'] - blocks_for_adjustment[0]['timestamp']

        # Target time for the adjustment window (2016 blocks * 10 minutes/block)
        # 10 minutes = 600 seconds
        TARGET_BLOCK_TIME_SECONDS = 600
        expected_time_taken = DIFFICULTY_ADJUSTMENT_WINDOW * TARGET_BLOCK_TIME_SECONDS

        # Calculate the adjustment factor
        # If actual_time_taken is half of expected, difficulty doubles (factor of 2)
        # If actual_time_taken is double of expected, difficulty halves (factor of 0.5)
        adjustment_factor = expected_time_taken / actual_time_taken

        # Apply a dampening factor to prevent drastic changes
        # For example, limit changes to 25% up or down per adjustment
        MAX_ADJUSTMENT_FACTOR = 1.25
        MIN_ADJUSTMENT_FACTOR = 0.75
        adjustment_factor = max(MIN_ADJUSTMENT_FACTOR, min(MAX_ADJUSTMENT_FACTOR, adjustment_factor))

        # Update difficulty
        self.current_difficulty *= adjustment_factor
        # Ensure difficulty doesn't drop below 1
        self.current_difficulty = max(1, self.current_difficulty)

        # Update target based on new difficulty
        self.current_target = self._calculate_target_from_difficulty(self.current_difficulty)
        print(f"Difficulty adjusted to: {self.current_difficulty:.4f}")
        print(f"New Target: {hex(self.current_target)}")

    # --- Other functions remain largely the same ---
    def _commit_blocks_to_firestore(self):
        if self.blocks_since_last_firestore_sync == 0: return
        print(f"Committing {self.blocks_since_last_firestore_sync} blocks to Firestore...")
        batch = self.db.batch()
        blocks_to_commit = self.chain[-self.blocks_since_last_firestore_sync:]
        for block in blocks_to_commit:
            block_ref = self.blocks_collection.document(block['hash'])
            batch.set(block_ref, block)
            # Update balances for miner and transaction participants
            self.update_balance(block['miner'], block['reward'])
            for tx in block.get('transactions', []):
                self.update_balance(tx['sender'], -(tx['amount'] + tx.get('fee', 0)))
                self.update_balance(tx['recipient'], tx['amount'])
        batch.commit()
        print("Blocks and miner rewards committed.")
        self.blocks_since_last_firestore_sync = 0

    def update_balance(self, qcoin_address, amount):
        print(f"Attempting to update balance for QCoin address: {qcoin_address} with amount: {amount}")
        # Find the UID associated with the QCoin address
        address_map_doc = self.address_to_uid_map_collection.document(qcoin_address).get()
        if not address_map_doc.exists:
            print(f"Error: No UID found for QCoin address {qcoin_address}")
            return
        uid = address_map_doc.get('uid')
        print(f"Found UID {uid} for QCoin address {qcoin_address}")

        user_ref = self.users_collection.document(uid)

        @firestore.transactional
        def update_in_transaction(transaction, user_ref, qcoin_address, amount):
            snapshot = user_ref.get(transaction=transaction)
            if not snapshot.exists:
                print(f"Error: User document for UID {uid} not found.")
                return

            wallet_addresses = snapshot.get('wallet_addresses')
            if wallet_addresses is None:
                wallet_addresses = []

            updated_addresses = []
            found = False
            for addr_data in wallet_addresses:
                if addr_data['address'] == qcoin_address:
                    old_balance = addr_data.get('balance', 0.0)
                    addr_data['balance'] = old_balance + amount
                    found = True
                    print(f"Updating balance for {qcoin_address}: {old_balance} -> {addr_data['balance']}")
                updated_addresses.append(addr_data)
            
            if not found:
                print(f"Error: QCoin address {qcoin_address} not found in user's wallet_addresses.")
                return

            transaction.update(user_ref, {'wallet_addresses': updated_addresses})

        try:
            update_in_transaction(self.db.transaction(), user_ref, qcoin_address, amount)
            print(f"Balance for {qcoin_address} updated by {amount} successfully in Firestore.")
        except Exception as e:
            print(f"Error updating balance for {qcoin_address}: {e}")

    def new_transaction(self, sender, recipient, amount, inputs=None):
        # Ensure the sender has enough balance to cover the transaction and the fee
        # With UTXO, we validate inputs directly
        if inputs is None:
            raise ValueError("Transaction inputs are required for UTXO model.")

        total_input_amount = 0
        for tx_id, output_index in inputs.items():
            if tx_id not in self.utxo_set or output_index not in self.utxo_set[tx_id]:
                raise ValueError(f"Unspent output {tx_id}:{output_index} not found.")
            
            utxo_owner, utxo_amount = list(self.utxo_set[tx_id][output_index].items())[0]
            if utxo_owner != sender:
                raise ValueError(f"UTXO {tx_id}:{output_index} does not belong to sender.")
            total_input_amount += utxo_amount

        if total_input_amount < amount + TRANSACTION_FEE:
            raise ValueError("Insufficient funds from provided UTXOs to cover transaction and fee.")

        transaction_id = str(uuid4()).replace('-', '')
        transaction = {
            'id': transaction_id, 'sender': sender, 'recipient': recipient,
            'amount': amount, 'fee': TRANSACTION_FEE, 'timestamp': int(time()), 'blockId': None, 'confirmed': False,
            'inputs': inputs # Store inputs in the transaction
        }
        self.transactions_collection.document(transaction_id).set(transaction)
        self.mempool.append(transaction)

        return transaction_id

    def get_last_block(self):
        return self.chain[-1] if self.chain else None

    def get_unconfirmed_transactions(self):
        # For simplicity, take a few transactions from the mempool for the next block
        # In a real system, this would involve more complex selection (e.g., by fee, age)
        num_transactions_for_block = min(5, len(self.mempool))
        self.unconfirmed_transactions = self.mempool[:num_transactions_for_block]
        # Remove selected transactions from the mempool
        self.mempool = self.mempool[num_transactions_for_block:]
        return self.unconfirmed_transactions

    def get_balance(self, qcoin_address):
        # Find the UID associated with the QCoin address
        address_map_doc = self.address_to_uid_map_collection.document(qcoin_address).get()
        if not address_map_doc.exists:
            return 0.0 # Address not found in map
        uid = address_map_doc.get('uid')

        user_doc = self.users_collection.document(uid).get()
        if user_doc.exists:
            wallet_addresses = user_doc.get('wallet_addresses')
            if wallet_addresses is None:
                wallet_addresses = []

            for addr_data in wallet_addresses:
                if addr_data['address'] == qcoin_address:
                    return addr_data.get('balance', 0.0)
        return 0.0

    @staticmethod
    def hash(block):
        block_string = json.dumps(block, sort_keys=True, separators=(',', ':')).encode()
        first_hash = hashlib.sha256(block_string).digest()
        return hashlib.sha256(first_hash).hexdigest()

    @staticmethod
    def valid_proof(block_hash, target):
        return int(block_hash, 16) <= target

    @staticmethod
    def calculate_merkle_root(transactions):
        if not transactions:
            return '0' * 64
        tx_hashes = [hashlib.sha256(json.dumps(tx, sort_keys=True).encode()).hexdigest() for tx in transactions]
        return hashlib.sha256("".join(tx_hashes).encode()).hexdigest()

    def _calculate_target_from_difficulty(self, difficulty):
        if difficulty <= 0: return int(MAX_TARGET_HEX, 16)
        return int(int(MAX_TARGET_HEX, 16) // difficulty)

    def _calculate_difficulty_from_target(self, target):
        if target <= 0: return int(MAX_TARGET_HEX, 16)
        return int(int(MAX_TARGET_HEX, 16) // target)

    def is_chain_valid(self, chain):
        """Determine if a given blockchain is valid"""
        if not chain: return False

        # Check genesis block
        if chain[0]['previous_hash'] != '0' or chain[0]['index'] != 1:
            return False, "Invalid genesis block"

        for i in range(1, len(chain)):
            current_block = chain[i]
            previous_block = chain[i-1]

            # Check if the previous_hash in the current block matches the hash of the previous block
            if current_block['previous_hash'] != self.hash(previous_block):
                return False, f"Block {current_block['index']}: Previous hash mismatch."

            # Recalculate the hash of the current block and check if it matches the stored hash
            block_data_for_hash = {
                'index': current_block['index'],
                'previous_hash': current_block['previous_hash'],
                'timestamp': current_block['timestamp'],
                'transactions': current_block['transactions'],
                'miner': current_block['miner'],
                'txRoot': current_block['txRoot'],
                'difficulty': current_block['difficulty'],
                'nonce': current_block['nonce'],
            }
            if self.hash(block_data_for_hash) != current_block['hash']:
                return False, f"Block {current_block['index']}: Hash mismatch."

            # Check Proof of Work
            target = self._calculate_target_from_difficulty(current_block['difficulty'])
            if not self.valid_proof(current_block['hash'], target):
                return False, f"Block {current_block['index']}: Invalid proof of work."

        return True, "Chain is valid"

def custom_transaction_hash(transaction_data):
    """Generates a SHA256 hash for transaction data, ensuring consistent key ordering."""
    # Create a new dictionary with sorted keys to ensure consistent hashing
    sorted_transaction_data = {k: transaction_data[k] for k in sorted(transaction_data)}
    tx_string = json.dumps(sorted_transaction_data, sort_keys=True).encode('utf-8')
    return hashlib.sha256(tx_string).hexdigest()