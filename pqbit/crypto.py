"""Post-quantum cryptography layer for PQ-Bitcoin.

Signatures : ML-DSA (FIPS 204 Dilithium) via dilithium-py
Encryption : ML-KEM-768 (FIPS 203 Kyber) via kyber-py  -> wallet secret backup
Hashing    : SHA3-256 (FIPS 202) everywhere; SHA3-512 for block headers
Encoding   : Base58Check with 'PQB' human prefix (no vanity grind needed)
"""
import hashlib
import hmac
import json
import os

from dilithium_py.ml_dsa import ML_DSA_44, ML_DSA_65, ML_DSA_87
from kyber_py.ml_kem import ML_KEM_768

from . import config

# Parameter sets: 44=~128bit, 65=~192bit, 87=~256bit classical-equivalent.
SIG44, SIG65, SIG87 = ML_DSA_44, ML_DSA_65, ML_DSA_87
DEFAULT_SIG = SIG65                       # balance of size vs strength for tx sigs
VAULT_SIG = SIG87                         # genesis/admin/vault keys
KEM = ML_KEM_768

# Algorithm registry — the crypto-agility contract.
#
# Every signature on-chain carries a `sigset` tag and the chain dispatches
# verification per-tag. Verification is NEVER deprecated: every scheme ever
# used stays valid forever, so old keys/txs never brick when a new primitive
# ships. `preferred` only controls what NEW wallets/transactions use — the
# hot-swap path. When a new FIPS PQ primitive lands (new ML-DSA parameter
# set, SLH-DSA hash-based fallback, a lattice+code hybrid, whatever comes
# next), it is added HERE by a reviewed software release — there is NO
# automatic detection or adoption at the consensus layer — and the admin
# rotates `preferred_sigset` via M-of-N before clients pick it up for new
# keys; history keeps verifying either way.
SIGSETS = {
    "ML-DSA-44": {"cls": ML_DSA_44, "role": "sign_message",
                  "security_bits": 128, "status": "active"},
    "ML-DSA-65": {"cls": ML_DSA_65, "role": "sign_message",
                  "security_bits": 192, "status": "preferred"},
    "ML-DSA-87": {"cls": ML_DSA_87, "role": "sign_message+vault",
                  "security_bits": 256, "status": "active"},
}

KEMSETS = {
    "ML-KEM-768": {"cls": ML_KEM_768, "role": "key_encapsulation",
                   "security_bits": 192, "status": "preferred"},
}


def sigset_cls(name: str):
    """Look up a signature scheme by its on-chain tag. None if unknown —
    callers MUST reject unknown tags (no silent fallback: an attacker could
    otherwise tag a signature with a bogus scheme name)."""
    entry = SIGSETS.get(name)
    return entry["cls"] if entry else None


# ---------------------------------------------------------------- base58check
_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def _b58encode(b: bytes) -> str:
    n = int.from_bytes(b, "big")
    out = ""
    while n:
        n, r = divmod(n, 58)
        out = _B58[r] + out
    pad = 0
    for c in b:
        if c == 0:
            pad += 1
        else:
            break
    return "1" * pad + (out or "")


def _b58decode(s: str) -> bytes:
    n = 0
    for c in s:
        n = n * 58 + _B58.index(c)
    b = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    pad = len(s) - len(s.lstrip("1"))
    return b"\x00" * pad + b


def _checksum(payload: bytes) -> bytes:
    # SHA3-based address checksum — zero classical primitives in the
    # address encoding. (Was double-SHA256 pre-v2.0; every address
    # changed when this landed, coordinated with a chain reset.)
    return hashlib.sha3_256(hashlib.sha3_256(payload).digest()).digest()[:4]


def b58check_encode(payload: bytes) -> str:
    body = payload + _checksum(payload)
    return _b58encode(body)


def b58check_decode(s: str):
    # length cap BEFORE decode: _b58decode builds a bigint with one
    # multiply per char — a multi-MB "address" would pin a worker
    # thread for minutes (quadratic bigint growth). Real payloads are
    # ~40 chars; 128 is generous headroom.
    if not isinstance(s, str) or not s or len(s) > 128:
        return None
    try:
        raw = _b58decode(s)
    except (ValueError, TypeError):
        return None
    if len(raw) < 5:
        return None
    payload, check = raw[:-4], raw[-4:]
    if not hmac.compare_digest(_checksum(payload), check):
        return None
    return payload


# ------------------------------------------------------------------ hashing
def h256(b: bytes) -> bytes:
    # Legacy name kept for API compatibility — now SHA3-256 doubly
    # applied (32-byte digest, same shape as the old double-SHA256).
    return hashlib.sha3_256(hashlib.sha3_256(b).digest()).digest()


def h3(b: bytes) -> bytes:
    return hashlib.sha3_256(b).digest()


def canonical(obj) -> bytes:
    """Deterministic serialization — the malleability fix."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def txid_of(tx_sans_sigs: dict) -> str:
    """txid commits to canonical tx EXCLUDING signatures -> no malleability,
    and binds CHAIN_ID -> no cross-chain replay (Bitcoin flaw fixes)."""
    return h3(canonical({"chain": config.CHAIN_ID, "tx": tx_sans_sigs})).hex()


def block_hash_of(block_sans_hash: dict) -> str:
    return h3(canonical({"chain": config.CHAIN_ID, "block": block_sans_hash})).hex()


def merkle_root(leaf_hexes):
    """Bitcoin-style merkle root over hex leaf hashes (SHA3-256, not SHA256).

    Duplicate-last-node on odd levels, exactly like Bitcoin — so proofs are
    verifiable by any light client that knows the algorithm. Returns hex.
    """
    if not leaf_hexes:
        return ""
    level = [bytes.fromhex(h) if isinstance(h, str) else h
             for h in leaf_hexes]
    while len(level) > 1:
        if len(level) % 2:
            level.append(level[-1])
        level = [h3(level[i] + level[i + 1]) for i in range(0, len(level), 2)]
    return level[0].hex()


def merkle_proof(leaf_hexes, index):
    """Sibling hashes + path directions for leaf `index` (0-based).
    Returns list of {"hash": hex, "side": "left"|"right"} bottom-up."""
    level = [bytes.fromhex(h) if isinstance(h, str) else h
             for h in leaf_hexes]
    proof = []
    idx = index
    while len(level) > 1:
        if len(level) % 2:
            level.append(level[-1])
        sib = idx ^ 1
        proof.append({"hash": level[sib].hex(),
                      "side": "right" if sib > idx else "left"})
        level = [h3(level[i] + level[i + 1]) for i in range(0, len(level), 2)]
        idx //= 2
    return proof


# -------------------------------------------------------------------- keys
def keygen(sig=DEFAULT_SIG):
    """-> (address, pubkey_hex, secretkey_hex). Secret returned ONCE."""
    pk, sk = sig.keygen()
    return address_from_pubkey(pk), pk.hex(), sk.hex()


def keygen_seeded(sig, seed_hex: str):
    """Deterministic keygen from a 32-byte seed (FIPS 204 key_derive).

    Same (scheme, seed) -> same keys forever. This is the basis for
    mnemonic wallets: a 24-word BIP39-style phrase yields 256 bits of
    entropy; KDF+passphrase+sigset-path produce the 32-byte seed, so a
    user can regenerate the identical keypair on any device — and when
    the preferred sigset rotates, the same phrase derives keys under
    the new scheme at a distinct derivation path (old paths keep
    working, matching the sigset registry's append-only verify rule)."""
    if not isinstance(seed_hex, str) or len(seed_hex) != 64:
        raise ValueError("seed must be 64 hex chars (32 bytes)")
    try:
        seed = bytes.fromhex(seed_hex)
    except ValueError:
        raise ValueError("seed must be 64 hex chars (32 bytes)")
    pk, sk = sig.key_derive(seed)
    return address_from_pubkey(pk), pk.hex(), sk.hex()


def address_from_pubkey(pk: bytes) -> str:
    # 20-byte hash of the PQ pubkey, Base58Check, 'PQB' human prefix.
    digest = h3(pk)[:20]
    return config.ADDRESS_PREFIX + b58check_encode(digest)


def normalize_vault_addresses(node):
    """Recompute every stored 'address' from its sibling 'public_key'.

    An address is a pure function of the pubkey, so any stored copy can
    drift when the address FORMAT changes (checksum algorithm, prefix).
    genesis_vault.json keeps address fields for convenience; this makes
    every consumer self-healing instead of trusting the stored spelling.
    Recurses through nested dicts/lists (admins, writers, escrow and
    multisig member maps). Mutates and returns `node`."""
    if isinstance(node, dict):
        pk, addr = node.get("public_key"), node.get("address")
        if isinstance(pk, str) and isinstance(addr, str) and pk and addr:
            try:
                node["address"] = address_from_pubkey(bytes.fromhex(pk))
            except Exception:
                pass
        for v in node.values():
            normalize_vault_addresses(v)
    elif isinstance(node, list):
        for v in node:
            normalize_vault_addresses(v)
    return node


def is_address(addr: str) -> bool:
    if not isinstance(addr, str):
        return False
    for p in (config.ADDRESS_PREFIX, config.LEGACY_PREFIX):
        # loose length pre-filter only — the payload-length check below
        # is authoritative (leading-zero digests encode shorter)
        if addr.startswith(p) and len(p) + 10 < len(addr) <= len(p) + 64:
            payload = b58check_decode(addr[len(p):])
            # payload must be exactly the 20-byte address digest —
            # a shorter/longer payload would pass checksum+length
            # checks but could never be produced by address_from_pubkey
            if payload is not None and len(payload) == 20:
                return True
    return False


def canonical_address(addr: str):
    """-> canonical PQB-prefixed spelling of any valid address (PQB or
    legacy QBC alias), else None. The two prefixes decode to the same
    20-byte digest, but owner strings are stored VERBATIM — a QBC-
    spelled UTXO owner could never be spent (the signer check compares
    against address_from_pubkey, which always emits the PQB prefix),
    permanently burning the coins. Every owner-write boundary must
    store the canonical spelling."""
    if not isinstance(addr, str):
        return None
    for p in (config.ADDRESS_PREFIX, config.LEGACY_PREFIX):
        if addr.startswith(p) and len(p) + 10 < len(addr) <= len(p) + 64:
            payload = b58check_decode(addr[len(p):])
            if payload is not None and len(payload) == 20:
                return config.ADDRESS_PREFIX + b58check_encode(payload)
    return None


def address_from_pubkeys(pubkeys: list, threshold: int) -> str:
    """Deterministic M-of-N multisig address: hash of the sorted pubkey
    set + threshold, same PQB encoding as single-sig addresses. The
    script itself is registered in multisig_scripts; the address alone
    commits to (threshold, signer set) so it can't be malleated."""
    digest = h3(canonical({
        "t": int(threshold),
        "p": sorted(pk.hex() for pk in pubkeys),
    }))[:20]
    return config.ADDRESS_PREFIX + b58check_encode(digest)


def sign(sigset, sk_hex: str, msg: bytes) -> str:
    """Deterministic ML-DSA signature — hedged per FIPS 204, so the
    nonce-reuse flaw that breaks ECDSA is impossible by construction."""
    return sigset.sign(bytes.fromhex(sk_hex), msg, deterministic=True).hex()


def verify(sigset, pk_hex: str, msg: bytes, sig_hex: str) -> bool:
    try:
        return bool(sigset.verify(bytes.fromhex(pk_hex), msg,
                                  bytes.fromhex(sig_hex)))
    except Exception:
        return False


# ------------------------------------------------- ML-KEM wallet encryption
def kem_keygen():
    return KEM.keygen()                       # (ek, dk) bytes


def kem_encaps(ek: bytes):
    ss, ct = KEM.encaps(ek)
    return ss, ct                             # ss 32B, ct 1088B


def kem_decaps(dk: bytes, ct: bytes) -> bytes:
    return KEM.decaps(dk, ct)


def _secret_xor_legacy(key: bytes, data: bytes) -> bytes:
    """Original 96-byte repeating stream — KEPT ONLY so blobs written
    before the counter-mode fix still decrypt. Never used for new data:
    a repeating keystream over >96-byte secrets (ML-DSA sk ~2-5KB)
    leaks XOR relations between plaintext blocks."""
    stream = h3(key + b"\x00") + h3(key + b"\x01") + h3(key + b"\x02")
    return bytes(a ^ b for a, b in zip(
        data, (stream * (len(data) // 96 + 1))[:len(data)]))


def _secret_xor(key: bytes, data: bytes) -> bytes:
    """Counter-mode SHA3 stream — unique keystream block per 32 bytes,
    no repetition regardless of secret length."""
    out = bytearray()
    ctr = 0
    while len(out) < len(data):
        out += h3(key + ctr.to_bytes(4, "big"))
        ctr += 1
    return bytes(a ^ b for a, b in zip(data, bytes(out[:len(data)])))


def encrypt_secret(pubkey_ek_hex: str, secret_hex: str) -> dict:
    """Encrypt a wallet secret key to a ML-KEM public key (PQ-safe at rest).
    v2 adds an HMAC-style tag: the XOR stream alone is malleable — a
    tampered blob would decrypt to silent garbage (potentially a subtly
    wrong key). The tag is keyed by the ML-KEM shared secret, so only the
    holder of the decapsulation key can produce a valid one.
    v3 stream is counter-mode (v2's repeating 96-byte keystream is
    retained read-only for old blobs via the kdf tag)."""
    ss, ct = kem_encaps(bytes.fromhex(pubkey_ek_hex))
    key = h3(ss + b"pqbit-wallet")            # 32B stream key
    data = bytes.fromhex(secret_hex)
    ct_data = _secret_xor(key, data)
    mac = h3(key + b"pqbit-mac-v2" + ct_data).hex()
    return {"kem_ct": ct.hex(), "blob": ct_data.hex(), "mac": mac,
            "kdf": "sha3-256/xor-stream-v3"}


def decrypt_secret(dk_hex: str, blob: dict) -> str:
    ss = kem_decaps(bytes.fromhex(dk_hex), bytes.fromhex(blob["kem_ct"]))
    key = h3(ss + b"pqbit-wallet")
    data = bytes.fromhex(blob["blob"])
    stream = _secret_xor if str(blob.get("kdf", "")).endswith("v3") \
        else _secret_xor_legacy
    plain = stream(key, data)
    if blob.get("mac"):
        expect = h3(key + b"pqbit-mac-v2" + data).hex()
        if not hmac.compare_digest(expect, str(blob["mac"])):
            raise ValueError("wallet blob failed integrity check")
    return plain.hex()
