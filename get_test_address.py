import binascii
from ecdsa import SigningKey, SECP256k1
import hashlib
from wallet import base58_check_encode

private_key_hex = 'c477d262070e5a111b023a0b0c0d0e0f101112131415161718191a1b1c1d1e1f'
_private_key = SigningKey.from_string(binascii.unhexlify(private_key_hex), curve=SECP256k1)
_public_key = _private_key.get_verifying_key()
pub_key_bytes = _public_key.to_string(encoding='compressed')
sha256_hash = hashlib.sha256(pub_key_bytes).digest()
ripemd160_hash = hashlib.new('ripemd160')
ripemd160_hash.update(sha256_hash)
hashed_public_key = ripemd160_hash.digest()
address = base58_check_encode(hashed_public_key, 0x00)
print(address)
