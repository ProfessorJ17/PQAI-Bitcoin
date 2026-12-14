"""PQB restore diagnostic — runs 100% locally, nothing sent anywhere.

Put your 24-word phrase in  mnemonic.txt  (one line, spaces ok)
and your creation passphrase (if any) in  passphrase.txt  (optional).

Then:  python restore_check.py

It prints the address each derivation produces and whether it matches
your funded wallet. Try empty passphrase too if needed.
"""
import hashlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pqbit import crypto, hd  # noqa: E402

TARGET = "PQBP9RNDTspDx7iDrgYc91z3dgBiM6SQeqmx"  # your funded wallet
BASE = os.path.dirname(os.path.abspath(__file__))


def portal_seed(words, passphrase, sigset="ML-DSA-65"):
    """Exact replica of portal.html mnemonicToSeedHex()."""
    pwd = " ".join(words).strip().lower().encode()
    pwd = pwd.decode().encode()  # NFKD approx for ASCII wordlist
    salt = ("mnemonic" + (passphrase or "") +
            "|pqbit:" + sigset).encode()
    bits = hashlib.pbkdf2_hmac("sha512", pwd, salt, 2048, 64)
    return bits[:32].hex()


def portal_address(words, passphrase, sigset="ML-DSA-65"):
    seed = portal_seed(words, passphrase, sigset)
    pk, _sk = crypto.SIG65.key_derive(bytes.fromhex(seed))
    return crypto.address_from_pubkey(pk)


def main():
    mp = os.path.join(BASE, "mnemonic.txt")
    pp = os.path.join(BASE, "passphrase.txt")
    if not os.path.exists(mp):
        sys.exit("create mnemonic.txt with your 24 words first")
    words = open(mp, encoding="utf-8").read().split()
    print(f"words found: {len(words)}")
    if len(words) != 24:
        print("!! wallet requires EXACTLY 24 words")
    # checksum check (same as portal mnemonicValid)
    try:
        from mnemonic import Mnemonic
        ok = Mnemonic("english").check(" ".join(words))
        print("BIP39 checksum:", "VALID" if ok else "INVALID (typo?)")
    except Exception as e:
        print("checksum check skipped:", e)

    passes = [""]
    if os.path.exists(pp):
        p = open(pp, encoding="utf-8").read().strip()
        if p:
            passes.append(p)

    print("\n--- PORTAL derivation (what 'Restore from phrase' uses) ---")
    for p in passes:
        try:
            a = portal_address(words, p)
            mark = "  <== MATCHES YOUR WALLET" if a == TARGET else ""
            print(f"passphrase={p!r:>20}  ->  {a}{mark}")
        except Exception as e:
            print(f"passphrase={p!r}: ERROR {e}")

    print("\n--- SERVER hd.py derivation (vault/admin path) ---")
    for p in passes:
        try:
            a, _pk, _sk, _s = hd.derive_keys(" ".join(words), p, 0,
                                           crypto.SIG65)
            mark = "  <== MATCHES YOUR WALLET" if a == TARGET else ""
            print(f"passphrase={p!r:>20}  ->  {a}{mark}")
        except Exception as e:
            print(f"passphrase={p!r}: ERROR {e}")

    print("\nTarget:", TARGET)


if __name__ == "__main__":
    main()
