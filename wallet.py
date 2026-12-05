import hashlib
import json
from ecdsa import SigningKey, VerifyingKey, SECP256k1, util
import binascii
import btc

import binascii
import btc
from uuid import uuid4
from time import time # Added import for time

# Base58 Alphabet
BASE58_ALPHABET = '123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz'

def base58_encode(v):
    """Encode a byte string to Base58"""
    if not isinstance(v, bytes):
        raise TypeError("Input must be bytes")
    
    # Count leading zeros
    n_leading_zeros = 0
    for byte in v:
        if byte == 0:
            n_leading_zeros += 1
        else:
            break

    num = int.from_bytes(v, 'big')
    encoded = ''
    while num > 0:
        num, remainder = divmod(num, 58)
        encoded = BASE58_ALPHABET[remainder] + encoded
    
    return ('1' * n_leading_zeros) + encoded

def base58_decode(v):
    """Decode a Base58 string to a byte string"""
    if not isinstance(v, str):
        raise TypeError("Input must be a string")

    num = 0
    for char in v:
        num = num * 58 + BASE58_ALPHABET.index(char)
    
    decoded = num.to_bytes((num.bit_length() + 7) // 8, 'big')

    # Add leading zeros
    n_leading_zeros = 0
    for char in v:
        if char == '1':
            n_leading_zeros += 1
        else:
            break
    
    return b'\0' * n_leading_zeros + decoded

def base58_check_encode(payload, version_byte):
    """Encode a payload with a version byte and Base58Check checksum."""
    if not isinstance(payload, bytes):
        raise TypeError("Payload must be bytes")
    if not isinstance(version_byte, int) or not (0 <= version_byte <= 255):
        raise ValueError("Version byte must be an integer between 0 and 255.")

    versioned_payload = bytes([version_byte]) + payload
    checksum = hashlib.sha256(hashlib.sha256(versioned_payload).digest()).digest()[:4]
    return base58_encode(versioned_payload + checksum)

def base58_check_decode(encoded_string, expected_version_byte):
    """Decode a Base58Check encoded string and verify checksum."""
    decoded = base58_decode(encoded_string)
    if len(decoded) < 5: # 1 version byte + 4 checksum bytes
        raise ValueError("Invalid Base58Check string: too short.")

    version_byte = decoded[0]
    checksum = decoded[-4:]
    payload = decoded[1:-4]

    if version_byte != expected_version_byte:
        raise ValueError(f"Invalid version byte: expected {expected_version_byte}, got {version_byte}.")

    calculated_checksum = hashlib.sha256(hashlib.sha256(decoded[:-4]).digest()).digest()[:4]
    if calculated_checksum != checksum:
        raise ValueError("Invalid Base58Check string: checksum mismatch.")

    return payload

class Wallet:
    def __init__(self, blockchain=None, private_key_hex=None):
        self.blockchain = blockchain # Store blockchain instance
        # ECDSA Key Pair
        if private_key_hex:
            self._private_key = SigningKey.from_string(binascii.unhexlify(private_key_hex), curve=SECP256k1)
        else:
            self._private_key = SigningKey.generate(curve=SECP256k1)
        self._public_key = self._private_key.get_verifying_key()
        self.address = self.get_address_from_public_key(self._public_key)
        
        # Store all key pairs for the initial wallet
        self.address_pairs = [{
            'address': self.address,
            'public_key': self.public_key_hex, # ECDSA public key
            'private_key': self.private_key_hex # ECDSA private key
        }]

    @staticmethod
    def get_address_from_public_key(public_key):
        # Step 7: Use compressed public key (parity of y coordinate and full x coordinate)
        pub_key_bytes = public_key.to_string(encoding='compressed')

        # Step 8: Hash public key twice (SHA256 then RIPEMD160)
        sha256_hash = hashlib.sha256(pub_key_bytes).digest()
        ripemd160_hash = hashlib.new('ripemd160')
        ripemd160_hash.update(sha256_hash)
        hashed_public_key = ripemd160_hash.digest()

        # Step 9: Prepend version byte (0x00 for mainnet P2PKH addresses)
        # Step 10 & 11: Base58Check encode
        return base58_check_encode(hashed_public_key, 0x00)

    

    def generate_new_address_pair(self):
        # Generate new ECDSA key pair
        new_ecdsa_private_key = SigningKey.generate(curve=SECP256k1)
        new_ecdsa_public_key = new_ecdsa_private_key.get_verifying_key()
        new_address = self.get_address_from_public_key(new_ecdsa_public_key) # Correctly derive address
        
        new_pair = {
            'address': new_address,
            'public_key': binascii.hexlify(new_ecdsa_public_key.to_string()).decode(), # Raw hex public key
            'private_key': binascii.hexlify(new_ecdsa_private_key.to_string()).decode() # Raw hex private key
        }
        self.address_pairs.append(new_pair)
        return new_pair

    @property
    def private_key_hex(self):
        # Step 1: Get raw private key bytes
        raw_private_key = self._private_key.to_string()

        # Step 2: Prepend version byte (0x80 for mainnet uncompressed private keys)
        versioned_private_key = b'\x80' + raw_private_key

        # Step 3: Append compression flag (0x01 for compressed public key derivation)
        # Even though we are not using compressed public keys for address derivation yet,
        # WIF typically includes this for compatibility.
        versioned_private_key += b'\x01'

        # Step 4 & 5: Base58Check encode
        return base58_check_encode(raw_private_key + b'\x01', 0x80) # Pass raw_private_key + compression flag, and version byte

    @property
    def public_key(self):
        return self._public_key

    @property
    def public_key_hex(self):
        return binascii.hexlify(self._public_key.to_string()).decode()

    @property
    def raw_private_key_hex(self):
        return binascii.hexlify(self._private_key.to_string()).decode()

    def sign_transaction(self, transaction_data):
        """
        Signs a transaction using the wallet's private key.
        """
        # Process data with consistent types
        processed_data = btc.process_transaction_data(transaction_data)
        
        # Sign the complete transaction data
        hashed_message = btc.custom_transaction_hash(processed_data)
        signature = self._private_key.sign(hashed_message, sigencode=util.sigencode_string)
        return binascii.hexlify(signature).decode()

    @staticmethod
    def verify_transaction(transaction_data, signature, public_key_hex):
        """
        Verifies a transaction signature.
        """
        # Process data with same type handling as signing
        processed_data = btc.process_transaction_data(transaction_data)
        
        # Use the custom multi-algorithm hash for the transaction data
        hashed_message_bytes = btc.custom_transaction_hash(processed_data)
        
        try:
            ecdsa_public_key = VerifyingKey.from_string(binascii.unhexlify(public_key_hex), curve=SECP256k1)
            ecdsa_sig = binascii.unhexlify(signature)
            return ecdsa_public_key.verify(ecdsa_sig, hashed_message_bytes, sigdecode=util.sigdecode_string)
        except Exception as e:
            import logging
            logging.error(f"Signature verification failed: {e}")
            return False

    @staticmethod
    def sign_and_verify_transaction_server_side(transaction_data, encrypted_private_key, salt, iv, passphrase):
        """
        Signs and verifies a transaction on the server side.
        
        Args:
            transaction_data: Dictionary containing transaction details
            encrypted_private_key: Encrypted private key
            salt: Salt used for encryption
            iv: Initialization vector used for encryption
            passphrase: Passphrase for decryption
            
        Returns:
            signed_tx: Signed transaction object
            
        Raises:
            ValueError: If transaction verification fails
        """
        try:
            # Decrypt the private key
            decrypted_private_key_hex = btc.decrypt_private_key(encrypted_private_key, salt, iv, passphrase)
            
            # Create a temporary wallet instance with the decrypted private key
            temp_wallet = Wallet(private_key_hex=decrypted_private_key_hex)

            # Implement signing logic here
            signed_tx = transaction_data.copy()
            signed_tx['signature'] = temp_wallet.sign_transaction(transaction_data)
            signed_tx['public_key'] = temp_wallet.public_key_hex
            signed_tx['algorithm'] = 'ecdsa'
            signed_tx['id'] = str(uuid4())

            # Implement verification logic here
            if not Wallet.verify_transaction(
                signed_tx,
                signed_tx['signature'],
                signed_tx['public_key']
            ):
                raise ValueError("Transaction verification failed")
                
            return signed_tx
        except Exception as e:
            import logging
            

# This global wallet object in app.py will manage all keys, which is not secure but works for our simulation.
# In a real app, each user would have their own wallet instance and manage their own keys.