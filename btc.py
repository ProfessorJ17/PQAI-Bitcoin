import os
import hashlib
import json
from time import time
from uuid import uuid4
import firebase_admin
from firebase_admin import credentials, firestore
import datetime
import wallet
import logging

# --- QCoin Constants ---
MAX_QCOIN_SUPPLY = 111000000
TARGET_BLOCK_TIME_SECONDS = 6 # 6 seconds per block

# --- Premine Constants ---
PREMINE_BLOCKS = 331


# --- Main Chain Halving Schedule Constants ---
HALVING_INTERVAL_BLOCKS = 10_512_000 # 2 years at 6 seconds/block (365*24*60*60 / 6)

# --- Genesis Ledger (Pre-Mine) ---
QATOSHI_ACCOUNT_ADDRESS = "Q_unspendable_genesis_address_00000000000000000000000000000"

# --- General Blockchain Constants ---
TRANSACTION_FEE = 0.0001
DIFFICULTY_ADJUSTMENT_INTERVAL = 3 # Adjust every 3 blocks

BLOCK_COMMIT_THRESHOLD = 1000
MAX_TARGET_HEX = "0x0FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF"
MAX_DIFFICULTY_ADJUSTMENT_PER_BATCH = 10.0 # Maximum absolute change in difficulty per adjustment batch


class Blockchain:
    def __init__(self):
        self.is_initialized = False
        logging.info("--- Blockchain Initialization Start ---")
        
        # Firebase should be initialized before this class is instantiated.
        if not firebase_admin._apps:
            raise RuntimeError("Firebase Admin SDK must be initialized before creating a Blockchain instance.")
        
        self.db = firestore.client()
        self.blocks_collection = self.db.collection('blocks')
        self.utxos_collection = self.db.collection('utxos')
        self.users_collection = self.db.collection('users')
        self.rhd20_collection = self.db.collection('rhd20_balances')
        self.qrc20_registry_collection = self.db.collection('qrc20_registry')
        self.qrc20_balances_collection = self.db.collection('qrc20_balances')
        self.pool_ledger_collection = self.db.collection('pool_ledger') # New collection for pool rewards
        self.active_miners_collection = self.db.collection('active_miners')
        self.pool_ledger_collection = self.db.collection('pool_ledger') # New collection for pool rewards
        self.active_miners_collection = self.db.collection('active_miners')
        self.pool_ledger_collection = self.db.collection('pool_ledger') # New collection for pool rewards
        self.pool_ledger_collection = self.db.collection('pool_ledger') # New collection for pool rewards
        self.chain = []
        self.mempool = []
        self.utxo_set = {}
        self.rhd20_balances = {}
        self.qrc20_registry = {}
        self.qrc20_balances = {} # Nested dict: {token_symbol: {address: balance}}
        self.total_coins_mined = 0.0

        logging.info("Attempting to load blockchain from Firestore...")
        self.load_from_firestore()
        self.load_rhd20_balances()
        self.load_qrc20_data()

    def load_qrc20_data(self):
        logging.info("Loading QRC20 data from Firestore...")
        try:
            # Load token registry
            registry_ref = self.qrc20_registry_collection.stream()
            for token_doc in registry_ref:
                self.qrc20_registry[token_doc.id] = token_doc.to_dict()
            logging.info(f"Loaded {len(self.qrc20_registry)} QRC20 tokens into registry.")

            # Load all QRC20 balances
            balances_ref = self.qrc20_balances_collection.stream()
            for balance_doc in balances_ref:
                doc_data = balance_doc.to_dict()
                token_symbol = doc_data.get('token_symbol')
                address = doc_data.get('address')
                balance = doc_data.get('balance')
                if token_symbol and address:
                    if token_symbol not in self.qrc20_balances:
                        self.qrc20_balances[token_symbol] = {}
                    self.qrc20_balances[token_symbol][address] = balance
            logging.info(f"Loaded QRC20 balances for {len(self.qrc20_balances)} tokens.")
        except Exception as e:
            logging.error(f"Failed to load QRC20 data: {e}", exc_info=True)

    def get_qrc20_token_list(self):
        """Returns a list of all registered QRC20 tokens."""
        return list(self.qrc20_registry.values())

    def load_rhd20_balances(self):
        logging.info("Loading RHD20 balances from Firestore...")
        try:
            balances_ref = self.rhd20_collection.stream()
            for balance_doc in balances_ref:
                self.rhd20_balances[balance_doc.id] = balance_doc.to_dict().get('balance', 0)
            logging.info(f"Loaded {len(self.rhd20_balances)} RHD20 balance entries.")
        except Exception as e:
            logging.error(f"Failed to load RHD20 balances: {e}", exc_info=True)
            # Continue initialization even if this fails

    def get_rhd20_balance(self, address):
        """Gets the RHD20 balance for a given address."""
        return self.rhd20_balances.get(address, 0)

    def load_from_firestore(self):
        logging.info("Loading blockchain from Firestore...")
        try:
            blocks_ref = self.blocks_collection.order_by('index').stream()
            loaded_blocks = [block.to_dict() for block in blocks_ref]

            if loaded_blocks:
                self.chain = loaded_blocks
                for block in self.chain:
                    logging.info(f"[LOAD_FROM_FIRESTORE] Loaded block {block.get('index')}. Reward: {block.get('reward')} (Type: {type(block.get('reward'))})")
                
                # Set difficulty from the last block on the chain
                last_block = self.chain[-1]
                self.current_difficulty = last_block.get('difficulty', 1)
                self.current_target = self._calculate_target_from_difficulty(self.current_difficulty)
                logging.info(f"Blockchain loaded from Firestore. {len(self.chain)} blocks found. Difficulty set to {self.current_difficulty}")
                self.is_initialized = True
            else:
                logging.info("No blocks found in Firestore. Creating genesis block...")
                self.create_genesis_block(commit_to_db=True)
                self.current_difficulty = 1 # Ensure initial difficulty is 1 for genesis
                self.current_target = self._calculate_target_from_difficulty(self.current_difficulty)
            
            # Calculate total coins mined from the loaded chain
            self.total_coins_mined = sum(float(block.get('reward', 0)) for block in self.chain)
            logging.info(f"Initial total_coins_mined calculated: {self.total_coins_mined}")

            # Load UTXOs from Firestore
            utxos_ref = self.utxos_collection.stream()
            self.utxo_set = {}
            for utxo_doc in utxos_ref:
                utxo_data = utxo_doc.to_dict()
                address = utxo_data['script_pubkey'] # Assuming script_pubkey is the address
                if address not in self.utxo_set:
                    self.utxo_set[address] = []
                self.utxo_set[address].append(utxo_data)
            logging.info(f"Loaded {sum(len(v) for v in self.utxo_set.values())} UTXOs from Firestore.")

        except Exception as e:
            logging.error(f"Failed to load blockchain from Firestore: {e}", exc_info=True)
            self.is_initialized = False
            raise

    

    def create_genesis_block(self, commit_to_db=True):
        logging.info(f"--- Attempting to Create Genesis Block (Commit to DB: {commit_to_db}) ---")
        try:
            genesis_block = {
                'index': 1,
                'timestamp': int(time()),
                'transactions': [],
                'proof': 1,
                'previous_hash': '0',
                'miner': QATOSHI_ACCOUNT_ADDRESS,
                'reward': float(10670),
                'nonce': 0,
                'signature': 'GENESIS_SIGNATURE',
                'txRoot': self.calculate_merkle_root([]),
                'difficulty': 1,
            }
            genesis_block['hash'] = self.hash(genesis_block)
            
            self.chain = [genesis_block]
            self.current_difficulty = genesis_block['difficulty']
            self.current_target = self._calculate_target_from_difficulty(self.current_difficulty)
            self.total_coins_mined = genesis_block['reward']
            logging.info(f"In-memory genesis block created successfully. Hash: {genesis_block['hash']}")

            if commit_to_db:
                logging.info("Attempting to commit genesis block to Firestore...")
                self.blocks_collection.document(genesis_block['hash']).set(genesis_block)
                self._add_utxo(
                    address=QATOSHI_ACCOUNT_ADDRESS,
                    tx_id=genesis_block['hash'],
                    output_index=0,
                    amount=genesis_block['reward'],
                    script_pubkey=QATOSHI_ACCOUNT_ADDRESS
                )
                logging.info("Genesis block successfully committed to Firestore.")
            
            self.is_initialized = True
            logging.info("Blockchain initialization flag set to True.")
            return genesis_block
        except Exception as e:
            logging.error(f"CRITICAL: Failed to create genesis block: {e}", exc_info=True)
            self.is_initialized = False # Ensure we are not in a partially initialized state
            raise

    def new_block(self, proof, previous_hash, miner_address, transactions_to_add, timestamp, mining_time=None, reward=None, commit_immediately=False):
        last_block = self.get_last_block()
        index = (last_block.get('index') or 0) + 1

        # Adjust difficulty BEFORE creating the new block, so the block stores the adjusted difficulty
        # This ensures the difficulty in the block header is the one calculated for that block's mining
        self._adjust_difficulty()

        logging.info(f"[NEW_BLOCK] Creating block {index}.")

        block = {
            'index': index, 'timestamp': timestamp, 'transactions': transactions_to_add,
            'proof': proof, 'previous_hash': previous_hash, 'miner': miner_address,
            'reward': reward, 'nonce': proof, 'signature': 'MINER_SIGNATURE',
            'txRoot': self.calculate_merkle_root(transactions_to_add), 'difficulty': self.current_difficulty, # Use the adjusted difficulty
            'mining_time': mining_time, # Use the actual mining_time passed
        }
        logging.info(f"[NEW_BLOCK] Final block reward: {block['reward']}")

        block['hash'] = self.hash(block)
        self.chain.append(block)
        self.total_coins_mined += block['reward'] # Increment the total supply
        # Remove confirmed transactions from the mempool
        self.mempool = [tx for tx in self.mempool if tx not in transactions_to_add]
        self.unconfirmed_transactions = []

        self.commit_block_to_firestore(block) # Always commit immediately

        # --- UTXO Update Logic ---
        # 1. Remove spent UTXOs (inputs)
        for tx in transactions_to_add:
            # Assuming transaction inputs are structured as a list of dictionaries
            # Each input should have 'tx_id', 'output_index', and 'address' (of the owner)
            if 'inputs' in tx:
                for tx_input in tx['inputs']:
                    self._remove_utxo(
                        address=tx_input['address'],
                        tx_id=tx_input['tx_id'],
                        output_index=tx_input['output_index']
                    )

        # 2. Add new UTXOs (outputs) for transactions in the block
        for tx in transactions_to_add:
            # Assuming transaction outputs are structured as a list of dictionaries
            # Each output should have 'amount' and 'recipient' (which is the script_pubkey for now)
            if 'outputs' in tx:
                for i, tx_output in enumerate(tx['outputs']):
                    self._add_utxo(
                        address=tx_output['recipient'],
                        tx_id=tx['id'], # Use transaction ID as the UTXO's transaction ID
                        output_index=i, # Index of the output within this transaction
                        amount=tx_output['amount'],
                        script_pubkey=tx_output['recipient'] # For simplicity, address is script_pubkey
                    )

        # 3. Add miner reward as a new UTXO to the pool wallet
        # 3. Add miner reward as a new UTXO to the pool wallet
        try:
            pool_admin_uid = os.environ.get('POOL_ADMIN_UID')
            if not pool_admin_uid:
                raise ValueError("CRITICAL: POOL_ADMIN_UID environment variable not set.")

            user_doc = self.users_collection.document(pool_admin_uid).get()
            if not user_doc.exists:
                raise ValueError(f"Admin user with UID {pool_admin_uid} not found.")

            user_data = user_doc.to_dict()
            wallet_addresses = user_data.get('wallet_addresses', [])
            if len(wallet_addresses) < 3:
                raise ValueError("Admin user does not have at least 3 wallet addresses for the pool.")

            pool_wallet_address = wallet_addresses[2]['address']
        except Exception as e:
            logging.error(f"Error fetching pool wallet address: {e}")
            pool_wallet_address = "1error_address_see_logs" # Fallback to prevent crash

        self._add_utxo(
            address=pool_wallet_address,
            tx_id=block['hash'], # Use block hash as the UTXO's transaction ID
            output_index=0, # Miner reward is the first (and usually only) output of the coinbase transaction
            amount=block['reward'],
            script_pubkey=pool_wallet_address 
        )

        # 4. Process special transaction types (e.g., RHD20 purchase)
        for tx in transactions_to_add:
            if tx.get('type') == 'buy_rhd20':
                user_address = tx['sender'] # The user who initiated the purchase
                current_balance = self.rhd20_balances.get(user_address, 0)
                new_balance = current_balance + 1
                self.rhd20_balances[user_address] = new_balance
                self.rhd20_collection.document(user_address).set({'balance': new_balance})
                logging.info(f"Processed 'buy_rhd20' transaction for {user_address} in block {index}. New RHD20 balance: {new_balance}")
            
            elif tx.get('type') == 'create_qrc20_token':
                creator_address = tx['creator']
                rhd20_to_spend = int(tx['rhd20_spent'])
                
                # 1. Burn RHD20
                self.rhd20_balances[creator_address] -= rhd20_to_spend
                self.rhd20_collection.document(creator_address).set({'balance': self.rhd20_balances[creator_address]})

                # 2. Register the new token
                token_symbol = tx['token_symbol']
                token_data = {
                    'name': tx['token_name'],
                    'symbol': token_symbol,
                    'total_supply': tx['total_supply'],
                    'creator': creator_address
                }
                self.qrc20_registry[token_symbol] = token_data
                self.qrc20_registry_collection.document(token_symbol).set(token_data)

                # 3. Mint the total supply to the creator
                if token_symbol not in self.qrc20_balances:
                    self.qrc20_balances[token_symbol] = {}
                self.qrc20_balances[token_symbol][creator_address] = tx['total_supply']
                self.qrc20_balances_collection.document(f"{token_symbol}_{creator_address}").set({
                    'token_symbol': token_symbol,
                    'address': creator_address,
                    'balance': tx['total_supply']
                })
                logging.info(f"Processed 'create_qrc20_token' for {token_symbol} by {creator_address}. Supply: {tx['total_supply']}")

        return block

    def get_block_reward(self, block_index):
        """
        Calculates the block reward based on the block index, enforcing the MAX_QCOIN_SUPPLY.
        """
        # --- Monetary Policy ---
        # Check if the total supply has been reached. If so, reward is 0.
        if self.total_coins_mined >= MAX_QCOIN_SUPPLY:
            return 0.0

        # Block 1-331: A pre-mine period with a fixed reward.
        if 1 <= block_index <= 331:
            reward = 11064.0
        # Block 332 onwards: A perpetual, fixed reward until the max supply is reached.
        else:
            reward = 2.0
        
        # Ensure the final reward doesn't exceed the max supply
        if self.total_coins_mined + reward > MAX_QCOIN_SUPPLY:
            reward = MAX_QCOIN_SUPPLY - self.total_coins_mined

        logging.info(f"[REWARD_DEBUG] get_block_reward for index {block_index} calculated as: {reward}")
        return reward

    def get_current_target_block_time(self):
        return TARGET_BLOCK_TIME_SECONDS

    def _adjust_difficulty(self):
        last_block = self.get_last_block()
        if not last_block or (last_block['index'] + 1) % DIFFICULTY_ADJUSTMENT_INTERVAL != 0:
            logging.info(f"[DIFFICULTY_ADJUST] Skipping adjustment. Last block index: {last_block['index'] if last_block else 'N/A'}, Next index: {last_block['index'] + 1 if last_block else 'N/A'}, Interval: {DIFFICULTY_ADJUSTMENT_INTERVAL}")
            return

        # Ensure we have enough blocks to calculate the average
        if len(self.chain) < DIFFICULTY_ADJUSTMENT_INTERVAL:
            logging.info(f"[DIFFICULTY_ADJUST] Not enough blocks ({len(self.chain)}) for adjustment. Need {DIFFICULTY_ADJUSTMENT_INTERVAL}.")
            return

        # Get the last DIFFICULTY_ADJUSTMENT_INTERVAL blocks
        blocks_for_adjustment = self.chain[-DIFFICULTY_ADJUSTMENT_INTERVAL:]
        
        total_mining_time = 0
        for block in blocks_for_adjustment:
            total_mining_time += block.get('mining_time', TARGET_BLOCK_TIME_SECONDS) # Use target if mining_time is missing

        average_mining_time = total_mining_time / DIFFICULTY_ADJUSTMENT_INTERVAL
        
        logging.info(f"[DIFFICULTY_ADJUST] Average mining time over last {DIFFICULTY_ADJUSTMENT_INTERVAL} blocks: {average_mining_time:.2f}s, Target: {TARGET_BLOCK_TIME_SECONDS}s")

        initial_difficulty = self.current_difficulty

        # Calculate adjustment factor
        # If average_mining_time is 0 (shouldn't happen with TARGET_BLOCK_TIME_SECONDS fallback), avoid division by zero
        if average_mining_time <= 0:
            adjustment_factor = 1.0 # No change
        else:
            adjustment_factor = TARGET_BLOCK_TIME_SECONDS / average_mining_time

        # Apply adjustment, with a dampening factor to prevent wild swings
        # A simple dampening could be to not adjust by more than a certain percentage
        # For example, max 20% change per adjustment
        max_adjustment_ratio = 1.2 # Max 20% increase or decrease
        min_adjustment_ratio = 1.0 / max_adjustment_ratio # Max 20% decrease

        if adjustment_factor > max_adjustment_ratio:
            adjustment_factor = max_adjustment_ratio
        elif adjustment_factor < min_adjustment_ratio:
            adjustment_factor = min_adjustment_ratio

        new_difficulty = self.current_difficulty * adjustment_factor
        
        # Ensure difficulty doesn't go below 1
        self.current_difficulty = max(1, new_difficulty) 
        self.current_target = self._calculate_target_from_difficulty(self.current_difficulty)
        logging.info(f"[DIFFICULTY_ADJUST] Difficulty adjusted from {initial_difficulty:.2f} to {self.current_difficulty:.2f}. New target: {hex(self.current_target)}")

    def _add_utxo(self, address, tx_id, output_index, amount, script_pubkey=None):
        """Adds a UTXO to the in-memory UTXO set and Firestore."""
        utxo_data = {
            'tx_id': tx_id,
            'output_index': output_index,
            'amount': float(amount),
            'script_pubkey': script_pubkey # This will be the address for now
        }
        if address not in self.utxo_set:
            self.utxo_set[address] = []
        self.utxo_set[address].append(utxo_data)

        # Add to Firestore
        utxo_doc_id = f"{tx_id}-{output_index}"
        self.utxos_collection.document(utxo_doc_id).set(utxo_data)
        logging.info(f"[UTXO_DEBUG] Added UTXO: {tx_id}:{output_index} for {address} with {amount} QCoin. Current UTXO set for {address}: {self.utxo_set.get(address)}")

    def _remove_utxo(self, address, tx_id, output_index):
        """Removes a UTXO from the in-memory UTXO set and Firestore."""
        if address in self.utxo_set:
            original_len = len(self.utxo_set[address])
            self.utxo_set[address] = [
                utxo for utxo in self.utxo_set[address]
                if not (utxo['tx_id'] == tx_id and utxo['output_index'] == output_index)
            ]
            if len(self.utxo_set[address]) < original_len:
                logging.info(f"[UTXO_DEBUG] Removed UTXO: {tx_id}:{output_index} from {address}. Current UTXO set for {address}: {self.utxo_set.get(address)}")
                # Remove from Firestore
                utxo_doc_id = f"{tx_id}-{output_index}"
                self.utxos_collection.document(utxo_doc_id).delete()
            if not self.utxo_set[address]:
                del self.utxo_set[address] # Remove address entry if no UTXOs left
                logging.info(f"[UTXO_DEBUG] Removed all UTXOs for {address}. Address removed from UTXO set.")

    def _get_utxo(self, address, tx_id, output_index):
        """Retrieves a specific UTXO for an address."""
        if address in self.utxo_set:
            for utxo in self.utxo_set[address]:
                if utxo['tx_id'] == tx_id and utxo['output_index'] == output_index:
                    return utxo
        return None

    def get_utxos_for_address(self, address):
        """Returns all unspent transaction outputs for a given address."""
        return self.utxo_set.get(address, [])

    def commit_block_to_firestore(self, block):
        """Commits a single block to Firestore."""
        self.blocks_collection.document(block['hash']).set(block)

    def add_signed_transaction_to_mempool(self, transaction_data, signature):
        """
        Verifies a signed transaction and adds it to the mempool.
        """
        # 1. --- Get Public Key from an Input ---
        sender_address = transaction_data.get('from_address')
        if not sender_address:
            raise ValueError("Transaction data must include a 'from_address'.")

        public_key = None
        users_ref = self.users_collection.stream()
        for user_doc in users_ref:
            user_data = user_doc.to_dict()
            wallet_addresses = user_data.get('wallet_addresses', [])
            for wallet_data in wallet_addresses:
                if wallet_data.get('address') == sender_address:
                    public_key = wallet_data.get('public_key')
                    break
            if public_key:
                break
        
        if not public_key:
            raise ValueError(f"Public key for sender address {sender_address} not found.")

        # 2. --- Verify Signature ---
        if not wallet.Wallet.verify_transaction(transaction_data, signature, public_key):
            raise ValueError('Invalid transaction signature')

        # 3. --- Construct Full Transaction ---
        full_transaction = {
            'id': str(uuid4()),
            'signature': signature,
            'public_key': public_key,
            **transaction_data
        }

        # 4. --- Validate UTXOs and Add to Mempool ---
        if not self.validate_transaction_utxos(full_transaction):
            raise ValueError("Invalid transaction: UTXO validation failed.")

        self.mempool.append(full_transaction)
        logging.info(f"Transaction {full_transaction.get('id', 'N/A')} added to mempool. Current mempool size: {len(self.mempool)}")
        return full_transaction['id']

    def new_transaction(self, transaction):
        # Validate the transaction using the UTXO model
        if not self.validate_transaction_utxos(transaction):
            raise ValueError("Invalid transaction: UTXO validation failed.")

        self.mempool.append(transaction)
        logging.info(f"Transaction {transaction.get('id', 'N/A')} added to mempool. Current mempool size: {len(self.mempool)}")
        last_block = self.get_last_block()
        if last_block:
            return last_block['index'] + 1
        return 1 # If it's the very first transaction after genesis

    def validate_transaction_utxos(self, transaction):
        """Validates a transaction based on the UTXO model."""
        tx_type = transaction.get('type', 'standard') # Default to 'standard' if no type is specified

        if tx_type == 'buy_rhd20':
            # This is a special transaction that burns QBTC to create an RHD20 token.
            # It still uses the UTXO model for its inputs and outputs.
            required_fields = ['inputs', 'outputs', 'timestamp', 'sender']
            if not all(field in transaction for field in required_fields):
                raise ValueError("Validation Error: Missing required fields for buy_rhd20 transaction.")

            # Validate that the inputs cover the 100 QBTC cost
            input_value = 0.0
            for tx_input in transaction['inputs']:
                utxo = self._get_utxo(tx_input['address'], tx_input['tx_id'], tx_input['output_index'])
                if not utxo:
                    raise ValueError(f"Validation Error: Referenced UTXO not found or already spent for buy_rhd20: {tx_input['tx_id']}:{tx_input['output_index']}")
                input_value += float(utxo['amount'])

            # Validate that the outputs correctly burn 100 QBTC and return change
            output_value = 0.0
            burn_amount = 0.0
            for tx_output in transaction['outputs']:
                output_value += float(tx_output['amount'])
                if tx_output['recipient'] == "Q_rhd20_burn_address_00000000000000000000000000000":
                    burn_amount = float(tx_output['amount'])
            
            if burn_amount != 100.0:
                raise ValueError(f"Validation Error: buy_rhd20 transaction must burn exactly 100.0 QBTC. Found: {burn_amount}")

            if abs(input_value - output_value) > 0.00000001: # Check for dust differences
                raise ValueError(f"Validation Error: Input value ({input_value}) does not match output value ({output_value}) for buy_rhd20 tx.")

            # Signature verification would happen here in a real scenario, but we use a placeholder
            return True

        if tx_type == 'create_qrc20_token':
            required_fields = ['creator', 'token_name', 'token_symbol', 'rhd20_spent', 'total_supply', 'timestamp']
            if not all(field in transaction for field in required_fields):
                raise ValueError("Validation Error: Missing required fields for create_qrc20_token transaction.")
            
            # Check if token symbol already exists
            if transaction['token_symbol'] in self.qrc20_registry:
                raise ValueError(f"Validation Error: Token symbol '{transaction['token_symbol']}' already exists.")

            # Check if creator has enough RHD20
            creator_rhd20_balance = self.get_rhd20_balance(transaction['creator'])
            if creator_rhd20_balance < int(transaction['rhd20_spent']):
                raise ValueError(f"Insufficient RHD20 balance. Needs {transaction['rhd20_spent']}, has {creator_rhd20_balance}.")

            # Check that the supply matches the RHD20 spent
            expected_supply = int(transaction['rhd20_spent']) * 1_000_000
            if int(transaction['total_supply']) != expected_supply:
                raise ValueError("Validation Error: Total supply does not match RHD20 spent.")

            # Signature verification would happen here
            return True

        # --- Standard Transaction Validation ---
        required_tx_fields = ['inputs', 'outputs', 'timestamp', 'fee', 'nonce', 'signature', 'public_key']
        if not all(field in transaction for field in required_tx_fields):
            raise ValueError("Validation Error: Missing required transaction fields.")

        # Skip signature verification for server-generated transactions with placeholder signatures
        placeholder_signatures = ['placeholder_for_treasury_sale', 'placeholder_for_pool_payout', 'placeholder_for_special_tx']
        if transaction['signature'] not in placeholder_signatures:
            # Extract the core data for verification, matching the client-side structure
            verification_data = {
                'from_address': transaction.get('from_address'),
                'to_address': transaction.get('to_address'),
                'amount': transaction.get('amount'),
                'inputs': transaction['inputs'],
                'outputs': transaction['outputs'],
                'timestamp': transaction['timestamp'],
                'fee': transaction['fee'],
                'nonce': transaction['nonce']
            }
            if not wallet.Wallet.verify_transaction(
                verification_data,
                transaction['signature'],
                transaction['public_key']
            ):
                raise ValueError('Invalid transaction signature')

        # 2. Validate inputs
        input_value = 0.0
        spent_utxos_in_this_tx = set() # To prevent double-spending within the same transaction

        for tx_input in transaction['inputs']:
            required_input_fields = ['tx_id', 'output_index', 'address']
            if not all(field in tx_input for field in required_input_fields):
                raise ValueError("Validation Error: Missing required input fields.")

            utxo_key = (tx_input['tx_id'], tx_input['output_index'])
            if utxo_key in spent_utxos_in_this_tx:
                raise ValueError(f"Validation Error: Double-spending UTXO within same transaction: {utxo_key}")
            spent_utxos_in_this_tx.add(utxo_key)

            # Check if UTXO exists and is unspent in our current UTXO set
            utxo = self._get_utxo(tx_input['address'], tx_input['tx_id'], tx_input['output_index'])
            if not utxo:
                raise ValueError(f"Validation Error: Referenced UTXO not found or already spent: {utxo_key}")

            input_value += float(utxo['amount'])

        # 3. Validate outputs
        output_value = 0.0
        logging.info(f"[VALIDATE_TX_UTXO] Transaction outputs: {transaction['outputs']}")
        for i, tx_output in enumerate(transaction['outputs']):
            # Check for required fields
            if 'amount' not in tx_output or 'recipient' not in tx_output:
                raise ValueError(f"Validation Error: Output {i} missing required fields (amount or recipient).")

            # Validate amount type and value
            if not isinstance(tx_output['amount'], str):
                raise ValueError(f"Validation Error: Output {i} amount must be a string.")
            try:
                amount_float = float(tx_output['amount'])
                if amount_float <= 0:
                    raise ValueError(f"Validation Error: Output {i} amount must be positive.")
            except ValueError:
                raise ValueError(f"Validation Error: Output {i} amount must be a valid number string.")

            # Validate recipient type
            if not isinstance(tx_output['recipient'], str):
                raise ValueError(f"Validation Error: Output {i} recipient must be a string.")

            output_value += amount_float
            logging.info(f"[VALIDATE_TX_UTXO] Output {i} amount: {amount_float}, Current output_value: {output_value}")

        logging.info(f"[VALIDATE_TX_UTXO] Final input_value: {input_value}, Final output_value: {output_value}, Fee: {float(transaction['fee'])}")
        # 4. Check amounts and fees
        if abs(input_value - (output_value + float(transaction['fee']))) > 0.00000001: # Use a small tolerance for float comparison
            raise ValueError(f"Validation Error: Insufficient funds or incorrect change. Input: {input_value}, Output+Fee: {output_value + float(transaction['fee'])}")

        # 5. Check for double-spending in mempool (if any of the inputs are already spent by another mempool transaction)
        for mempool_tx in self.mempool:
            # Canonicalize mempool transaction for consistent comparison
            canonical_mempool_tx = process_transaction_data(mempool_tx)
            for mempool_input in canonical_mempool_tx.get('inputs', []):
                mempool_utxo_key = (mempool_input['tx_id'], mempool_input['output_index'])
                if mempool_utxo_key in spent_utxos_in_this_tx:
                    raise ValueError(f"Validation Error: Double-spending UTXO in mempool: {mempool_utxo_key}")

        return True

    def get_last_block(self):
        print(f"get_last_block() called. Current chain length: {len(self.chain)}")
        return self.chain[-1] if self.chain else None

    def get_block_by_hash(self, block_hash):
        """Retrieves a single block from the chain by its hash."""
        for block in self.chain:
            if block['hash'] == block_hash:
                return block
        return None

    def get_unconfirmed_transactions(self):
        """Selects valid unconfirmed transactions from the mempool for the next block.
        Prioritizes transactions and prevents double-spending within the block.
        """
        selected_transactions = []
        spent_utxos_in_block = set() # Keep track of UTXOs spent by transactions in this block

        # Sort mempool by fee (descending) or other criteria if desired
        # For simplicity, we'll just iterate for now.

        for tx in list(self.mempool): # Iterate over a copy to allow modification
            is_valid_for_block = True
            current_tx_spent_utxos = set()

            # Check if inputs are available and not already spent in this block
            for tx_input in tx.get('inputs', []):
                utxo_key = (tx_input['tx_id'], tx_input['output_index'])
                
                # Check if UTXO is already spent by another transaction in this block
                if utxo_key in spent_utxos_in_block:
                    is_valid_for_block = False
                    break
                
                # Check if UTXO exists in the global UTXO set
                utxo = self._get_utxo(tx_input['address'], tx_input['tx_id'], tx_input['output_index'])
                if not utxo:
                    is_valid_for_block = False
                    # If UTXO is not found, it might be already spent by a confirmed block
                    # or an invalid transaction. Remove from mempool.
                    self.mempool.remove(tx)
                    break
                current_tx_spent_utxos.add(utxo_key)

            if is_valid_for_block:
                # Add transaction to selected list and mark its UTXOs as spent for this block
                selected_transactions.append(tx)
                spent_utxos_in_block.update(current_tx_spent_utxos)

            # Limit the number of transactions per block for now
            if len(selected_transactions) >= 5: # Max 5 transactions per block
                break

        self.unconfirmed_transactions = selected_transactions
        return self.unconfirmed_transactions

    def get_balance(self, qcoin_address):
        """Calculates the balance of a Q-BitCoin address by summing its unspent UTXOs."""
        total_balance = 0.0
        utxos = self.get_utxos_for_address(qcoin_address)
        for utxo in utxos:
            total_balance += float(utxo['amount'])
        return total_balance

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
        # Sort transactions by a consistent key (e.g., transaction ID) before hashing
        sorted_transactions = sorted(transactions, key=lambda x: x.get('id', ''))
        tx_hashes = [hashlib.sha256(json.dumps(tx, sort_keys=True, separators=(',', ':')).encode()).hexdigest() for tx in sorted_transactions]
        return hashlib.sha256("".join(tx_hashes).encode()).hexdigest()

    def _calculate_target_from_difficulty(self, difficulty):
        if difficulty <= 0: return int(MAX_TARGET_HEX, 16)
        return int(int(MAX_TARGET_HEX, 16) // difficulty)

    def _calculate_difficulty_from_target(self, target):
        if target <= 0: return int(MAX_TARGET_HEX, 16)
        return int(int(MAX_TARGET_HEX, 16) // target)

    def is_chain_valid(self, chain_to_validate):
        """Determine if a given QuantaChain is valid"""
        if not chain_to_validate: return False, "Chain is empty"

        # If the chain is longer than 100 blocks, we only validate the last 100
        if len(chain_to_validate) > 100:
            chain_to_validate = chain_to_validate[-100:]

        # Check genesis block if it's in the provided chain
        if chain_to_validate[0]['index'] == 1:
            if chain_to_validate[0]['previous_hash'] != '0':
                return False, "Invalid genesis block"

        for i in range(1, len(chain_to_validate)):
            current_block = chain_to_validate[i]
            previous_block = chain_to_validate[i-1]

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
                
                'difficulty': current_block['difficulty'],
                'nonce': current_block['nonce'],
                'reward': current_block['reward']
            }
            if self.hash(block_data_for_hash) != current_block['hash']:
                return False, f"Block {current_block['index']}: Hash mismatch."

            # Check Proof of Work
            target = self._calculate_target_from_difficulty(current_block['difficulty'])
            if not self.valid_proof(current_block['hash'], target):
                return False, f"Block {current_block['index']}: Invalid proof of work."

        return True, "Chain is valid"

def validate_transaction_structure(transaction_data):
    required_fields = {
        'inputs': list,
        'outputs': list,
        'timestamp': str,
        'fee': str,
        'nonce': str
    }
    
    # Check for missing top-level fields
    missing_fields = []
    for field, expected_type in required_fields.items():
        if field not in transaction_data:
            missing_fields.append(field)
        elif not isinstance(transaction_data[field], expected_type):
            raise ValueError(f"{field} must be of type {expected_type.__name__}")
    
    if missing_fields:
        raise ValueError(f"Missing required fields: {', '.join(missing_fields)}")

    # Validate inputs structure
    for i, tx_input in enumerate(transaction_data['inputs']):
        input_required_fields = {'tx_id': str, 'output_index': int, 'address': str}
        for field, expected_type in input_required_fields.items():
            if field not in tx_input:
                raise ValueError(f"Input {i} missing required field: {field}")
            if not isinstance(tx_input[field], expected_type):
                raise ValueError(f"Input {i} field {field} must be of type {expected_type.__name__}")

    # Validate outputs structure
    for i, tx_output in enumerate(transaction_data['outputs']):
        output_required_fields = {'amount': str, 'recipient': str}
        for field, expected_type in output_required_fields.items():
            if field not in tx_output:
                raise ValueError(f"Output {i} missing required field: {field}")
            if not isinstance(tx_output[field], expected_type):
                raise ValueError(f"Output {i} field {field} must be of type {expected_type.__name__}")
            try:
                float(tx_output['amount'])
            except ValueError:
                raise ValueError(f"Output {i} amount must be a valid number string")
        if not isinstance(tx_output['recipient'], str):
            raise ValueError(f"Validation Error: Output {i} recipient must be a string.")

def process_transaction_data(data):
    # Validate structure first
    validate_transaction_structure(data)
    
    # Ensure consistent string formatting
    processed_data = {
        'inputs': data['inputs'],
        'outputs': data['outputs'],
        'timestamp': data['timestamp'],
        'fee': data['fee'],
        'nonce': data['nonce']
    }
    
    return processed_data

def custom_transaction_hash(transaction_data):
    """Generates a SHA256 hash for transaction data, ensuring consistent key ordering and handling nested structures."""
    # Helper to sort nested dictionaries and lists
    def sort_data(data):
        if isinstance(data, dict):
            return {k: sort_data(data[k]) for k in sorted(data)}
        elif isinstance(data, list):
            # Sort list of dictionaries by a consistent key if possible, otherwise just sort the list
            if all(isinstance(item, dict) and 'tx_id' in item and 'output_index' in item for item in data):
                return sorted([sort_data(item) for item in data], key=lambda x: (x['tx_id'], x['output_index']))
            elif all(isinstance(item, dict) and 'amount' in item and 'recipient' in item for item in data):
                return sorted([sort_data(item) for item in data], key=lambda x: (x['recipient'], x['amount']))
            else:
                return sorted([sort_data(item) for item in data], key=str) # Fallback for other lists
        else:
            return data

    sorted_transaction_data = sort_data(transaction_data)
    tx_string = json.dumps(sorted_transaction_data, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(tx_string).digest()

