"""Genesis-vault spending — the ONLY way admin/system moves premine funds.

Every spend is a real signed transaction through the normal mempool:
inputs must exist as unspent UTXOs owned by the vault address, outputs
balance exactly, fees follow consensus rules. No silent minting anywhere.
"""
import json
import os
import threading
import time

from . import admin, config, crypto


def vault_wallet(name: str):
    path = config.VAULT_PATH
    if not os.path.exists(path):
        return None
    try:
        return crypto.normalize_vault_addresses(
            json.load(open(path))).get(name)
    except Exception:
        return None


def load_vault() -> dict:
    try:
        if os.path.exists(config.VAULT_PATH):
            return crypto.normalize_vault_addresses(
                json.load(open(config.VAULT_PATH)))
    except Exception:
        pass
    return {}


def save_vault(vault: dict):
    tmp = config.VAULT_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(vault, f, indent=2)
    os.replace(tmp, config.VAULT_PATH)


def writer_keys() -> list:
    """Local block-writer signing keys: every entry under vault['writers']
    plus the 'Node' wallet as a fallback when no writers map exists.
    Callers MUST still filter against config.WRITER_PUBKEYS — holding a
    key is not authorization; the env-configured set is consensus."""
    vault = load_vault()
    writers = vault.get("writers")
    if isinstance(writers, dict) and writers:
        return [w for w in writers.values()
                if isinstance(w, dict) and w.get("secret_key")
                and w.get("public_key")]
    node = vault.get("Node")
    return [node] if isinstance(node, dict) and node.get("secret_key") \
        and node.get("public_key") else []


def add_writer_key(name: str, wallet: dict):
    """Store an extra block-writer key under vault['writers'][name].
    The key only becomes usable once its pubkey is added to
    PQBIT_WRITER_PUBKEYS on every node (consensus config, restart)."""
    vault = load_vault()
    writers = vault.setdefault("writers", {})
    if name in writers:
        return {"ok": False, "error": f"writer '{name}' exists"}
    writers[name] = {
        "address": wallet.get("address"),
        "public_key": wallet["public_key"],
        "secret_key": wallet["secret_key"],
        "sigset": wallet.get("sigset", "ML-DSA-87"),
        "role": "Writer",
    }
    save_vault(vault)
    return {"ok": True, "name": name,
            "public_key": wallet["public_key"]}


def remove_writer_key(name: str):
    vault = load_vault()
    writers = vault.get("writers") or {}
    if name not in writers:
        return {"ok": False, "error": f"writer '{name}' not found"}
    del writers[name]
    save_vault(vault)
    return {"ok": True}


def ensure_node_wallet() -> dict:
    """The 'Node' vault wallet signs every produced block (writer auth).
    Created once on first run; its pubkey goes into PQBIT_WRITER_PUBKEY
    so followers can reject forged-chain blocks."""
    w = vault_wallet("Node")
    if w:
        return w
    from . import hd
    mn = hd.generate_mnemonic(24)
    w = hd.wallet_from_mnemonic(mn, account=0, sig=crypto.VAULT_SIG)
    # don't persist the mnemonic — secret_key alone signs; the phrase is
    # redundant secret material at rest (nothing reads it back)
    w.pop("mnemonic", None)
    w.pop("passphrase", None)
    w["role"] = "Node"
    try:
        vault = {}
        if os.path.exists(config.VAULT_PATH):
            vault = crypto.normalize_vault_addresses(
                json.load(open(config.VAULT_PATH)))
        vault["Node"] = w
        tmp = config.VAULT_PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump(vault, f, indent=2)
        os.replace(tmp, config.VAULT_PATH)
    except Exception:
        return w
    return w


def send(db, chain, from_name: str, to: str, amount: int,
         asset: str = "PQB") -> dict:
    """Spend `amount` (base units) of `asset` from a genesis vault wallet
    to `to`. Returns accept_tx result."""
    w = vault_wallet(from_name)
    if not w:
        return {"ok": False, "error": f"no vault wallet '{from_name}'"}
    if not crypto.is_address(to):
        return {"ok": False, "error": "bad destination"}
    if amount <= 0:
        return {"ok": False, "error": "amount must be > 0"}
    if admin.is_frozen(db, to) or admin.is_frozen(db, w["address"]):
        return {"ok": False, "error": "frozen address"}
    # Fees are PQB-only (consensus: other assets must balance exactly).
    # Read the RUNTIME params — admins can tune min_tx_fee/fee_per_output,
    # and a vault send with a stale fee would be rejected by consensus.
    fee = (admin.get_int_param(db, "min_tx_fee")
           + admin.get_int_param(db, "fee_per_output") * 2) \
        if asset == config.ASSET_PQB else 0
    # Multi-input selection: escrow vaults hold many exact-amount deposit
    # UTXOs, so a single-UTXO spend can never cover amount+fee.  Greedy
    # largest-first keeps input count (and signature payload) minimal.
    target = amount + fee
    cands = sorted(chain.utxos_of(w["address"], asset),
                   key=lambda u: -u["amount"])
    sel, total = [], 0
    for u in cands:
        sel.append(u)
        total += u["amount"]
        if total >= target:
            break
    if total < target or len(sel) > config.MAX_TX_INPUTS:
        return {"ok": False, "error": "insufficient spendable balance"}
    change = total - amount - fee
    outputs = [{"owner": to, "amount": amount, "asset": asset}]
    # Change must fit SQLite INTEGER columns (DB_SAFE_MAX) — as vaults
    # accumulate UTXOs, unsplit change could exceed int64 and get the tx
    # rejected by consensus. Chunk it across extra outputs (bounded by
    # MAX_TX_OUTPUTS); leftover beyond that is an honest error, not a
    # silently-dropped balance.
    remaining = change
    while remaining > 0:
        if len(outputs) >= config.MAX_TX_OUTPUTS:
            return {"ok": False,
                    "error": "change too large for output bound"}
        chunk = min(remaining, config.DB_SAFE_MAX)
        outputs.append({"owner": w["address"], "amount": chunk,
                        "asset": asset})
        remaining -= chunk
    tx = {"version": 1, "chain": config.CHAIN_ID,
          "inputs": [{"txid": u["txid"], "vout": u["vout"]}
                     for u in sel],
          "outputs": outputs}
    sans = {k: v for k, v in tx.items() if k not in ("signatures", "txid")}
    # Multisig-aware signing: if this wallet's address is registered in
    # multisig_scripts (see register_vault_multisig), consensus requires
    # `threshold` distinct signer signatures per input — gather enough
    # resolvable member keys or fail honestly.
    ms = db.query_one(
        "SELECT * FROM multisig_scripts WHERE address=?",
        (w["address"],))
    signers = _script_signers(w, ms)
    need = int(ms["threshold"]) if ms is not None else 1
    if len(signers) < need:
        return {"ok": False,
                "error": f"multisig needs {need} keys, only "
                         f"{len(signers)} resolvable on this node "
                         "(check env seed / vault members)"}
    signers = signers[:need]
    for s in signers:
        if crypto.sigset_cls(s.get("sigset", "ML-DSA-87")) is None:
            return {"ok": False, "error": "bad member sigset"}
    sigs = []
    for i in range(len(sel)):
        msg = crypto.canonical({"tx": sans, "i": i})
        entries = []
        for s in signers:
            cls = crypto.sigset_cls(s.get("sigset", "ML-DSA-87"))
            entries.append({
                "sigset": s.get("sigset", "ML-DSA-87"),
                "pubkey": s["public_key"],
                "sig": crypto.sign(cls, s["_sk"], msg)})
        if len(entries) == 1:
            sigs.append(entries[0])
        else:
            sigs.append({"sigset": entries[0]["sigset"],
                         "pubkey": entries[0]["pubkey"],
                         "sig": entries[0]["sig"],
                         "cosigners": entries[1:]})
    tx["signatures"] = sigs
    return chain.accept_tx(tx)


# ------------------------------------------------------------ escrow vault
# Escrow member key separation:
#   EscrowA — random keypair persisted in genesis_vault.json (always online)
#   EscrowB — online signer. When PQBIT_ESCROW_B_SEED (64-hex) is set the
#             keypair is DERIVED from the seed at signing time and only
#             the pubkey is stored — the secret never touches disk.
#             Without the env var it falls back to a vault key.
#   EscrowC — optional disaster-recovery signer (PQBIT_ESCROW_C_SEED).
#             Exists ONLY when seeded — never auto-created, so it can't
#             silently weaken the threshold.
# Threshold is always 2: settlement signs the first two RESOLVABLE
# members (A+B normally, A+C if B's seed is unavailable). A vault-file
# leak alone yields at most one online signer — spends still need a
# second key from outside the file.
ESCROW_SEED_ENVS = {
    "EscrowB": "PQBIT_ESCROW_B_SEED",
    "EscrowC": "PQBIT_ESCROW_C_SEED",
}
ESCROW_THRESHOLD = 2
_escrow_lock = threading.Lock()


def _escrow_seed(name: str):
    env = ESCROW_SEED_ENVS.get(name)
    if not env:
        return None
    seed = os.environ.get(env, "").strip().lower()
    if not seed:
        return None
    if len(seed) != 64:
        raise ValueError(f"{env} must be 64 hex chars (32-byte seed)")
    return seed


def _escrow_desired(mem):
    """Desired escrow_members map: seeded members derive deterministically
    from env (pubkey only — no secret persisted); unseeded members reuse
    existing vault entries or get fresh random keys on first run.
    EscrowC exists ONLY as an env-seeded key. Returns (dict, error)."""
    desired = {}
    for name in ("EscrowA", "EscrowB", "EscrowC"):
        env = ESCROW_SEED_ENVS.get(name)
        seed = _escrow_seed(name) if env else None
        cur = (mem or {}).get(name)
        if env and seed:
            _, pk, _sk = crypto.keygen_seeded(crypto.VAULT_SIG, seed)
            desired[name] = {
                "address": crypto.address_from_pubkey(bytes.fromhex(pk)),
                "public_key": pk, "sigset": "ML-DSA-87",
                "role": "Escrow", "name": name, "seed_env": env}
        elif name == "EscrowC":
            continue                     # DR key only via explicit seed
        elif isinstance(cur, dict) and cur.get("public_key") \
                and cur.get("secret_key"):
            # reuse only members that carry their own secret — a
            # seed_env member whose env var is now unset can't sign,
            # so it must NOT be reused (would brick the threshold)
            e = dict(cur)
            e["name"] = name
            desired[name] = e
        else:
            addr, pk, sk = crypto.keygen(crypto.VAULT_SIG)
            desired[name] = {"address": addr, "public_key": pk,
                             "secret_key": sk, "sigset": "ML-DSA-87",
                             "role": "Escrow", "name": name}
    return desired, None


def _escrow_members_valid(mem) -> bool:
    return isinstance(mem, dict) and len(mem) >= 2 and all(
        isinstance(v, dict) and v.get("public_key")
        and (v.get("secret_key") or v.get("seed_env"))
        for v in mem.values())


def _members_equivalent(a, b) -> bool:
    """Same member names with same pubkeys — secret storage may differ
    (e.g. secret_key stripped once a seed backs the member)."""
    if not isinstance(a, dict) or set(a) != set(b):
        return False
    return all(isinstance(a[n], dict) and isinstance(b[n], dict)
               and a[n].get("public_key") == b[n].get("public_key")
               for n in a)


def _multisig_addr(members) -> str:
    pks = [bytes.fromhex(m["public_key"]) for m in members.values()]
    return crypto.address_from_pubkeys(pks, ESCROW_THRESHOLD)


def _strip_seeded_secrets(vault, mem):
    """Once a member is env-seeded its vault copy must not keep a
    secret_key — same pubkey/address, purely a storage-location fix."""
    dirty = False
    for m in mem.values():
        if isinstance(m, dict) and m.get("seed_env") \
                and m.get("secret_key"):
            del m["secret_key"]
            dirty = True
    if dirty:
        vault["escrow_members"] = mem
        save_vault(vault)


def ensure_escrow_members(db=None) -> dict:
    """Build/refresh the escrow member set. Seeded members derive from
    env vars; rotation to a NEW multisig address is refused while the
    old address has any UTXO history, so in-flight deposits can never
    be stranded by a key change."""
    vault = load_vault()
    mem = vault.get("escrow_members")
    desired, err = _escrow_desired(mem)
    if err:
        raise ValueError(err)
    if _members_equivalent(mem, desired):
        _strip_seeded_secrets(vault, mem)
        return mem
    with _escrow_lock:
        vault = load_vault()
        mem = vault.get("escrow_members")
        desired, err = _escrow_desired(mem)
        if err:
            raise ValueError(err)
        if _members_equivalent(mem, desired):
            _strip_seeded_secrets(vault, mem)
            return mem
        old_addr = (_multisig_addr(mem)
                    if _escrow_members_valid(mem) else None)
        new_addr = _multisig_addr(desired)
        if old_addr and old_addr != new_addr and db is not None:
            n = db.query_one(
                "SELECT COUNT(*) c FROM utxos WHERE owner=?",
                (old_addr,))["c"]
            if n:
                # deposits exist at the old address — keep the old keys
                # so those funds remain spendable; new seed envs take
                # effect only after the vault drains
                return mem
        vault["escrow_members"] = desired
        save_vault(vault)
        return desired


def _resolve_member_sk(m: dict) -> str:
    """Secret key for one escrow member: stored key, or re-derived from
    its env seed (verified against the registered pubkey)."""
    sk = m.get("secret_key")
    if sk:
        return sk
    env = m.get("seed_env")
    seed = os.environ.get(env, "").strip().lower() if env else ""
    if len(seed) != 64:
        raise ValueError(f"escrow seed {env} missing or invalid")
    _a, pk, sk2 = crypto.keygen_seeded(crypto.VAULT_SIG, seed)
    if pk != m.get("public_key"):
        raise ValueError(f"escrow seed {env} does not match pubkey")
    return sk2


# ------------------------------------------------- vault-wallet multisig
# A genesis wallet (Treasury/Pool/...) can be converted into an M-of-N
# spend IN PLACE: multisig_scripts is keyed by the wallet's existing
# address, so every UTXO it already owns now requires `threshold`
# distinct signer signatures — no migration, no address change.
# Member A is the wallet's own key; member B lives under
# vault['multisig_members'] as a seed_env reference resolved by
# _resolve_member_sk — its secret is re-derived from an env var at spend
# time and NEVER touches the vault file, so a vault-file leak alone
# can't move the funds.

def register_vault_multisig(db, wallet_name: str, threshold: int = 2) -> dict:
    """Register `wallet_name`'s address as a threshold-2 multisig.
    Idempotent. REQUIRES env seed PQBIT_<WALLET>_B_SEED — member B's
    secret must stay off the vault file or a single file leak still
    yields both signatures."""
    w = vault_wallet(wallet_name)
    if not w or not w.get("address") or not w.get("public_key"):
        return {"ok": False, "error": f"no vault wallet '{wallet_name}'"}
    existing = db.query_one(
        "SELECT threshold FROM multisig_scripts WHERE address=?",
        (w["address"],))
    if existing:
        return {"ok": True, "already": True, "address": w["address"],
                "threshold": int(existing["threshold"])}
    if threshold != 2:
        # only two members are registered (wallet key + member B) —
        # threshold>2 would make every UTXO at this address
        # permanently unspendable; threshold<2 defeats the purpose
        return {"ok": False,
                "error": "vault multisig is 2-of-2 only "
                         "(add members before raising threshold)"}
    vault = load_vault()
    members_vault = vault.setdefault("multisig_members", {})
    member_name = f"{wallet_name}B"
    env = f"PQBIT_{wallet_name.upper()}_B_SEED"
    seed = os.environ.get(env, "").strip().lower()
    cur = members_vault.get(member_name)
    # Member B's secret MUST stay off the vault file: storing it beside
    # the wallet key would hand an attacker both signatures in one leak —
    # the exact scenario multisig exists to survive. Env seed (or a
    # previously registered seed_env member) is required.
    if not (seed and len(seed) == 64) and not (
            isinstance(cur, dict) and cur.get("seed_env")):
        return {"ok": False,
                "error": f"set {env} to a 64-hex seed first — member B "
                         "must live off the vault file for multisig to "
                         "mean anything"}
    if seed and len(seed) == 64:
        _a, pk, _sk = crypto.keygen_seeded(crypto.VAULT_SIG, seed)
        if isinstance(cur, dict) and cur.get("public_key") \
                and cur["public_key"] != pk:
            return {"ok": False,
                    "error": f"{env} changed — member pubkey mismatch; "
                             "refusing to rotate a live multisig member"}
        m = {"public_key": pk, "sigset": "ML-DSA-87",
             "role": "Multisig", "name": member_name, "seed_env": env}
    else:
        m = dict(cur)
        m["name"] = member_name
    members_vault[member_name] = m
    save_vault(vault)
    member_addr = crypto.address_from_pubkey(
        bytes.fromhex(m["public_key"]))
    # NOTE: threshold>2 needs more members — register additional
    # <wallet>C, <wallet>D... entries and raise threshold accordingly.
    db.execute(
        "INSERT INTO multisig_scripts"
        "(address,threshold,pubkeys,signer_addrs,created_ts)"
        " VALUES(?,?,?,?,?)",
        (w["address"], threshold,
         json.dumps([w["public_key"], m["public_key"]]),
         json.dumps(sorted({w["address"], member_addr})),
         int(time.time())))
    admin.audit(db, "system", "vault_multisig_register",
                {"wallet": wallet_name, "address": w["address"],
                 "threshold": threshold, "member": member_name})
    return {"ok": True, "address": w["address"], "threshold": threshold,
            "member": member_name,
            "member_off_disk": bool(seed and len(seed) == 64)}


def _script_signers(w: dict, ms) -> list:
    """Ordered signer dicts (with resolved '_sk') for a spend from vault
    wallet w. ms=None -> single-sig [w]. Multisig -> w plus vault
    multisig_members whose pubkey is in the script; unresolvable members
    (missing env seed) are skipped — caller checks the count."""
    if ms is None:
        return [dict(w, _sk=w.get("secret_key"))] \
            if w.get("secret_key") else []
    try:
        allowed_pks = {str(p).lower()
                       for p in json.loads(ms["pubkeys"])}
    except Exception:
        allowed_pks = set()
    signers = []
    if w.get("secret_key") \
            and str(w.get("public_key", "")).lower() in allowed_pks:
        signers.append(dict(w, _sk=w["secret_key"]))
    vault = load_vault()
    for m in (vault.get("multisig_members") or {}).values():
        if not isinstance(m, dict) \
                or str(m.get("public_key", "")).lower() not in allowed_pks:
            continue
        try:
            sk = _resolve_member_sk(m)
        except Exception:
            continue
        signers.append({"public_key": m["public_key"],
                        "sigset": m.get("sigset", "ML-DSA-87"),
                        "_sk": sk})
    # dedup by pubkey, stable order
    seen, out = set(), []
    for s in signers:
        pk = str(s.get("public_key", "")).lower()
        if pk and pk not in seen:
            seen.add(pk)
            out.append(s)
    return out


def escrow_script(db=None) -> dict:
    """The marketplace escrow vault: threshold-2 multisig over the
    member keys (vault key + env-seeded key(s)). Returns
    {address, threshold, members}. When `db` is given the script is
    also registered in multisig_scripts so chain validation applies
    the cosigner rules to spends from this address."""
    mem = ensure_escrow_members(db)
    names = sorted(mem.keys())
    members = [mem[n] for n in names]
    threshold = ESCROW_THRESHOLD
    pks = [bytes.fromhex(m["public_key"]) for m in members]
    addr = crypto.address_from_pubkeys(pks, threshold)
    if db is not None:
        row = db.query_one(
            "SELECT address FROM multisig_scripts WHERE address=?",
            (addr,))
        if not row:
            signer_addrs = sorted(
                {crypto.address_from_pubkey(p) for p in pks})
            db.execute(
                "INSERT OR IGNORE INTO multisig_scripts"
                "(address,threshold,pubkeys,signer_addrs,created_ts)"
                " VALUES(?,?,?,?,?)",
                (addr, threshold,
                 json.dumps([m["public_key"] for m in members]),
                 json.dumps(signer_addrs), int(time.time())))
    return {"address": addr, "threshold": threshold,
            "members": members}


def send_multisig(db, chain, to: str, amount: int,
                  asset: str = "PQB") -> dict:
    """Spend `amount` of `asset` from the escrow multisig vault to `to`.

    Identical economics to send() (greedy UTXO selection, DB_SAFE_MAX
    change chunking, runtime fee params) but every input carries
    `threshold` distinct member signatures (primary + cosigners) —
    consensus counts authorized signers against multisig_scripts."""
    esc = escrow_script(db)
    addr = esc["address"]
    if not crypto.is_address(to):
        return {"ok": False, "error": "bad destination"}
    if amount <= 0:
        return {"ok": False, "error": "amount must be > 0"}
    if admin.is_frozen(db, to) or admin.is_frozen(db, addr):
        return {"ok": False, "error": "frozen address"}
    fee = (admin.get_int_param(db, "min_tx_fee")
           + admin.get_int_param(db, "fee_per_output") * 2) \
        if asset == config.ASSET_PQB else 0
    target = amount + fee
    cands = sorted(chain.utxos_of(addr, asset),
                   key=lambda u: -u["amount"])
    sel, total = [], 0
    for u in cands:
        sel.append(u)
        total += u["amount"]
        if total >= target:
            break
    if total < target or len(sel) > config.MAX_TX_INPUTS:
        return {"ok": False, "error": "insufficient spendable balance"}
    change = total - amount - fee
    outputs = [{"owner": to, "amount": amount, "asset": asset}]
    remaining = change
    while remaining > 0:
        if len(outputs) >= config.MAX_TX_OUTPUTS:
            return {"ok": False,
                    "error": "change too large for output bound"}
        chunk = min(remaining, config.DB_SAFE_MAX)
        outputs.append({"owner": addr, "amount": chunk, "asset": asset})
        remaining -= chunk
    tx = {"version": 1, "chain": config.CHAIN_ID,
          "inputs": [{"txid": u["txid"], "vout": u["vout"]}
                     for u in sel],
          "outputs": outputs}
    sans = {k: v for k, v in tx.items() if k not in ("signatures", "txid")}
    # Resolve up to `threshold` signers — seeded members derive their key
    # from env at this moment; an unavailable member is skipped so A+C
    # can still sign if B's seed is missing.
    signers = []
    for m in esc["members"]:
        cls = crypto.sigset_cls(m.get("sigset", "ML-DSA-87"))
        if cls is None:
            return {"ok": False, "error": "bad member sigset"}
        try:
            sk = _resolve_member_sk(m)
        except Exception:
            continue
        signers.append((m, cls, sk))
        if len(signers) >= esc["threshold"]:
            break
    if len(signers) < esc["threshold"]:
        return {"ok": False,
                "error": "insufficient escrow keys available "
                         "(need env seed or vault key)"}
    sigs = []
    for i in range(len(sel)):
        msg = crypto.canonical({"tx": sans, "i": i})
        entries = []
        for m, cls, sk in signers:
            entries.append({
                "sigset": m.get("sigset", "ML-DSA-87"),
                "pubkey": m["public_key"],
                "sig": crypto.sign(cls, sk, msg)})
        sigs.append({"sigset": entries[0]["sigset"],
                     "pubkey": entries[0]["pubkey"],
                     "sig": entries[0]["sig"],
                     "cosigners": entries[1:]})
    tx["signatures"] = sigs
    return chain.accept_tx(tx)
