"""HD wallet layer: BIP39 mnemonic -> deterministic ML-DSA (PQ) keys.

Best-practice stack:
  mnemonic (BIP39, 24 words / 256-bit entropy)
    -> PBKDF2-HMAC-SHA512 seed (BIP39 standard, passphrase optional)
    -> SHA3-256 domain-separated DRBG seed
    -> ML-DSA.keygen() via set_drbg_seed  (deterministic, FIPS 204)

This is NOT BIP32/44 (those are ECC-only); it's the PQ equivalent:
same backup phrase always reproduces the same PQ address.
"""
import hashlib
import os
import threading

from mnemonic import Mnemonic

from . import crypto

MN = Mnemonic("english")
# ML-DSA's DRBG is process-global: two concurrent derive_keys calls could
# interleave set_drbg_seed/keygen and derive the WRONG key from a
# mnemonic (funds sent to an address the user can't reproduce). The
# Flask server is threaded, so serialize the whole seed->keygen window.
_DRBG_LOCK = threading.Lock()


def generate_mnemonic(words: int = 24) -> str:
    # 24 words = 256 bits entropy; 12 words = 128 bits
    strength = {12: 128, 15: 160, 18: 192, 21: 224, 24: 256}[words]
    return MN.generate(strength=strength)


def mnemonic_to_seed(mnemonic: str, passphrase: str = "") -> bytes:
    """BIP39 seed: PBKDF2-HMAC-SHA512, 2048 rounds, 'mnemonic'+passphrase."""
    return MN.to_seed(mnemonic, passphrase)


def _drbg_seed(seed64: bytes, account: int, purpose: str) -> bytes:
    # ML-DSA DRBG requires exactly 48 bytes of entropy input
    tag = seed64 + b"|PQBIT|" + purpose.encode() + b"|" + str(account).encode()
    return (crypto.h3(tag) + crypto.h3(tag + b"|b"))[:48]


def derive_keys(mnemonic: str, passphrase: str = "", account: int = 0,
                sig=None):
    """Deterministic PQ keypair from a mnemonic.
    -> (address, pubkey_hex, secretkey_hex, sigset_name)"""
    sig = sig or crypto.VAULT_SIG
    seed64 = mnemonic_to_seed(mnemonic, passphrase)
    with _DRBG_LOCK:
        sig.set_drbg_seed(_drbg_seed(seed64, account, "ML-DSA"))
        try:
            pk, sk = sig.keygen()
        finally:
            # restore forward-secret DRBG — never leave a known seed in
            # the global DRBG state or later keygens become predictable
            sig.set_drbg_seed(os.urandom(48))
    name = {id(crypto.SIG44): "ML-DSA-44",
            id(crypto.SIG65): "ML-DSA-65",
            id(crypto.SIG87): "ML-DSA-87"}[id(sig)]
    return crypto.address_from_pubkey(pk), pk.hex(), sk.hex(), name


def wallet_from_mnemonic(mnemonic: str, passphrase: str = "",
                         account: int = 0, sig=None) -> dict:
    addr, pk, sk, sname = derive_keys(mnemonic, passphrase, account, sig)
    return {"address": addr, "public_key": pk, "secret_key": sk,
            "sigset": sname, "account": account,
            "mnemonic": mnemonic, "passphrase": passphrase}


def validate_mnemonic(mnemonic: str) -> bool:
    return MN.check(mnemonic)
