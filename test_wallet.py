import wallet
import json
import pytest
import time

def test_wallet_signature_and_verification():
    # 1. Create a new wallet instance
    w = wallet.Wallet()

    # 2. Get the address and public key
    sender_address = w.address
    public_key_hex = w.public_key_hex

    # 3. Create some sample transaction data with all required fields
    transaction_data = {
        'sender': sender_address,
        'recipient': 'some_other_address',
        'amount': 10,
        'inputs': [],  # Assuming empty for this basic test
        'outputs': [], # Assuming empty for this basic test
        'timestamp': str(int(time.time())),
        'fee': '0.001',
        'nonce': '1' # Add a nonce
    }

    # 4. Sign the transaction data
    signature_hex = w.sign_transaction(transaction_data)

    # 5. Verify the signature
    is_valid = wallet.Wallet.verify_transaction(transaction_data, signature_hex, public_key_hex)

    assert is_valid, "Signature verification failed"

def test_sign_and_verify_transaction_server_side():
    # Create a dummy wallet for testing the static method
    w = wallet.Wallet()
    
    # Sample transaction data
    transaction_data = {
        'sender': w.address,
        'recipient': 'another_address',
        'amount': 5,
        'inputs': [],
        'outputs': [],
        'timestamp': str(int(time.time())),
        'fee': '0.0005',
        'nonce': '2' # Another nonce
    }

    # Dummy encrypted_private_key, salt, iv, passphrase for testing
    # In a real scenario, these would be generated and used for actual decryption
    encrypted_private_key = "dummy_encrypted_key"
    salt = "dummy_salt"
    iv = "dummy_iv"
    passphrase = "dummy_passphrase"

    # Mock btc.decrypt_private_key to return the actual private key for testing
    import btc
    original_decrypt_private_key = btc.decrypt_private_key
    btc.decrypt_private_key = lambda epk, s, i, p: w.raw_private_key_hex # Return the actual private key hex

    try:
        signed_tx = wallet.Wallet.sign_and_verify_transaction_server_side(
            transaction_data,
            encrypted_private_key,
            salt,
            iv,
            passphrase
        )

        assert 'signature' in signed_tx
        assert 'public_key' in signed_tx
        assert 'id' in signed_tx
        assert signed_tx['public_key'] == w.public_key_hex

        # Verify the signature of the returned transaction
        is_valid = wallet.Wallet.verify_transaction(
            transaction_data,
            signed_tx['signature'],
            signed_tx['public_key']
        )
        assert is_valid, "Server-side signed transaction verification failed"

    finally:
        # Restore the original decrypt_private_key function
        btc.decrypt_private_key = original_decrypt_private_key
