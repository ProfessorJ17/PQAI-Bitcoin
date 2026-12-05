
import wallet
import btc

def test_signature_verification():
    # 1. Generate a new wallet with a key pair
    w = wallet.Wallet()
    public_key = w.public_key_hex
    private_key = w.private_key_hex

    # 2. Create a sample transaction
    transaction_data = {
        'sender': w.address,
        'recipient': '1Q4UjWPqJbzTQBiYptTQ76DJUo6FwE2z7F',
        'amount': 1
    }

    # 3. Sign the transaction
    signature = w.sign_transaction(transaction_data)

    # 4. Verify the signature
    is_valid = wallet.Wallet.verify_signature(public_key, signature, transaction_data)

    # 5. Assert that the signature is valid
    assert is_valid, "Signature verification failed"

    print("Signature verification successful!")

if __name__ == "__main__":
    test_signature_verification()
