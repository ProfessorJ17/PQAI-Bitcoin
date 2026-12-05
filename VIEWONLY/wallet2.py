import hashlib
import json
from ecdsa import SigningKey, VerifyingKey, SECP256k1
import binascii
import btc

import binascii
import btc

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
    def __init__(self, private_key_hex=None):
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

    def sign_transaction(self, transaction_data, algorithm='ecdsa'):
        # Use the custom multi-algorithm hash for the transaction data
        hashed_message = btc.custom_transaction_hash(transaction_data).encode('utf-8')

        if algorithm == 'ecdsa':
            signature = binascii.hexlify(self._private_key.sign(hashed_message)).decode()
        else:
            raise ValueError("Unsupported signing algorithm")
        return signature

    @staticmethod
    def verify_signature(public_key_hex, signature_hex, transaction_data, algorithm='ecdsa'):
        print(f"Server: Verifying signature...")
        print(f"Server: Public Key Hex: {public_key_hex}")
        print(f"Server: Signature Hex: {signature_hex}")
        print(f"Server: Transaction Data: {transaction_data}")

        # Use the custom multi-algorithm hash for the transaction data
        hashed_message = btc.custom_transaction_hash(transaction_data) # This is now a hex string
        print(f"Server: Hashed Message (hex from btc.py): {hashed_message}")
        hashed_message_bytes = binascii.unhexlify(hashed_message) # Convert hex string to bytes
        print(f"Server: Hashed Message (bytes for verification): {hashed_message_bytes.hex()}")

        try:
            if algorithm == 'ecdsa':
                # Remove the '04' prefix for uncompressed public keys before unhexlifying
                if public_key_hex.startswith('04'):
                    public_key_hex = public_key_hex[2:]
                ecdsa_public_key = VerifyingKey.from_string(binascii.unhexlify(public_key_hex), curve=SECP256k1)
                ecdsa_sig = binascii.unhexlify(signature_hex)
                print(f"Server: Decoded Signature (bytes): {ecdsa_sig.hex()}")
                return ecdsa_public_key.verify(ecdsa_sig, hashed_message_bytes)
            else:
                print(f"Server: Unsupported signing algorithm: {algorithm}")
                return False
        except Exception as e:
            print(f"Server: Signature verification failed: {e}")
            return False

# This global wallet object in app.py will manage all keys, which is not secure but works for our simulation.
# In a real app, each user would have their own wallet instance and manage their own keys.