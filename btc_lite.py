# btc_lite.py
# A lightweight version of the blockchain logic for standalone miners.
# This version removes all dependencies on Firebase and server-side components.

import hashlib
import json
from time import time

# --- QCoin Constants (Copied from btc.py) ---
MAX_QCOIN_SUPPLY = 111000000
TRANSACTION_FEE = 0.0001

class BlockchainLite:
    def __init__(self):
        self.chain = []
        self.mempool = []
        self.total_coins_mined = 0.0
        self.current_difficulty = 1 # Start with a default
        self.current_target = self._calculate_target_from_difficulty(self.current_difficulty)

    def get_block_reward(self, block_index):
        """
        Calculates the block reward based on the block index.
        NOTE: This is a simplified version. A real node would need to sync
        the `total_coins_mined` from the network to be perfectly accurate.
        """
        if self.total_coins_mined >= MAX_QCOIN_SUPPLY:
            return 0.0
        if 1 <= block_index <= 331:
            return 11064.0
        else:
            return 2.0

    def get_last_block(self):
        return self.chain[-1] if self.chain else None

    def get_unconfirmed_transactions(self):
        # In this lite version, the node will receive transactions from the network
        # and add them to its mempool. For now, we'll just return the current mempool.
        return self.mempool

    @staticmethod
    def hash(block):
        block_string = json.dumps(block, sort_keys=True, separators=(',', ':')).encode()
        first_hash = hashlib.sha256(block_string).digest()
        return hashlib.sha256(first_hash).hexdigest()

    @staticmethod
    def calculate_merkle_root(transactions):
        if not transactions:
            return '0' * 64
        sorted_transactions = sorted(transactions, key=lambda x: x.get('id', ''))
        tx_hashes = [hashlib.sha256(json.dumps(tx, sort_keys=True, separators=(',', ':')).encode()).hexdigest() for tx in sorted_transactions]
        return hashlib.sha256("".join(tx_hashes).encode()).hexdigest()

    def _calculate_target_from_difficulty(self, difficulty):
        MAX_TARGET_HEX = "0x000FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF"
        if difficulty <= 0: return int(MAX_TARGET_HEX, 16)
        return int(int(MAX_TARGET_HEX, 16) // difficulty)

    def is_chain_valid(self, chain_to_validate):
        """Basic chain validation for syncing."""
        if not chain_to_validate: return False, "Chain is empty"
        if chain_to_validate[0]['previous_hash'] != '0':
             return False, "Invalid genesis block"
        for i in range(1, len(chain_to_validate)):
            current_block = chain_to_validate[i]
            previous_block = chain_to_validate[i-1]
            if current_block['previous_hash'] != self.hash(previous_block):
                return False, f"Block {current_block['index']}: Previous hash mismatch."
        return True, "Chain is valid"
