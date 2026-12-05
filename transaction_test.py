import requests
import json
import time

# --- Configuration ---
BASE_URL = "http://127.0.0.1:5000"
TRANSACTION_AMOUNT = 100
TRANSACTION_FEE = 0.0001

# --- Helper Functions ---
def get_wallet():
    """Generates a new wallet."""
    response = requests.get(f"{BASE_URL}/wallet/generate_address")
    response.raise_for_status()
    return response.json()

def get_block_template(miner_address):
    """Gets a block template for a given miner address."""
    response = requests.get(f"{BASE_URL}/get_block_template?miner_address={miner_address}")
    response.raise_for_status()
    return response.json()

def submit_block(block_data):
    """Submits a mined block to the blockchain."""
    response = requests.post(f"{BASE_URL}/submit_block", json=block_data)
    response.raise_for_status()
    return response.json()

def sign_and_send_transaction(wallet_a, wallet_b):
    """Creates, signs, and sends a transaction from Wallet A to Wallet B."""
    transaction_data = {
        "from_address": wallet_a['address'],
        "to_address": wallet_b['address'],
        "amount": str(TRANSACTION_AMOUNT),
        "encrypted_private_key": "placeholder", # Not used by the placeholder decrypt function
        "salt": "placeholder",
        "iv": "placeholder",
        "passphrase": "placeholder"
    }
    response = requests.post(f"{BASE_URL}/wallet/sign_and_send_transaction", json=transaction_data)
    response.raise_for_status()
    return response.json()

def get_balance(address):
    """Gets the balance of a given address."""
    response = requests.get(f"{BASE_URL}/get_account_stats?address={address}")
    response.raise_for_status()
    return response.json()['balance']

# --- Main Test Logic ---
def main():
    print("--- Starting Comprehensive Transaction Test ---")

    # 1. Create Wallets
    print("Step 1: Creating Wallet A (Sender) and Wallet B (Receiver)...")
    wallet_a = get_wallet()
    wallet_b = get_wallet()
    print(f"  - Wallet A Address: {wallet_a['address']}")
    print(f"  - Wallet B Address: {wallet_b['address']}")

    # 2. Fund Wallet A by mining a block
    print("\nStep 2: Funding Wallet A by mining a block...")
    block_template = get_block_template(wallet_a['address'])
    block_template['proof'] = 1 # Simple proof for low difficulty
    block_template['nonce'] = 1
    block_template['mining_time'] = 0.1
    submit_block(block_template)
    print("  - Block mined and submitted.")
    time.sleep(2) # Give the server a moment to process

    # 3. Create and send transaction
    print("\nStep 3: Creating and sending transaction from Wallet A to Wallet B...")
    tx_response = sign_and_send_transaction(wallet_a, wallet_b)
    print(f"  - Transaction submitted. ID: {tx_response['transaction_id']}")
    time.sleep(2)

    # 4. Mine the block with the transaction
    print("\nStep 4: Mining the next block to confirm the transaction...")
    block_template_2 = get_block_template(wallet_a['address']) # Miner can be anyone
    block_template_2['proof'] = 1
    block_template_2['nonce'] = 1
    block_template_2['mining_time'] = 0.1
    submit_block(block_template_2)
    print("  - Block with transaction mined and submitted.")
    time.sleep(2)

    # 5. Verify final balances
    print("\nStep 5: Verifying final balances...")
    balance_a = get_balance(wallet_a['address'])
    balance_b = get_balance(wallet_b['address'])

    expected_balance_a = 6502.0
    expected_balance_b = TRANSACTION_AMOUNT

    print(f"  - Wallet A Final Balance: {balance_a}")
    print(f"  - Wallet B Final Balance: {balance_b}")

    if abs(balance_a - expected_balance_a) < 0.00001 and abs(balance_b - expected_balance_b) < 0.00001:
        print("\n--- TEST PASSED: Transaction lifecycle completed successfully! ---")
    else:
        print("\n--- TEST FAILED: Balances do not match expected values. ---")
        print(f"  - Expected Wallet A: {expected_balance_a}")
        print(f"  - Expected Wallet B: {expected_balance_b}")

if __name__ == "__main__":
    main()
