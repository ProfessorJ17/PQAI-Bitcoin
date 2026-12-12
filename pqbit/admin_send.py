"""Genesis-vault spending — the ONLY way admin/system moves premine funds.

Every spend is a real signed transaction through the normal mempool:
inputs must exist as unspent UTXOs owned by the vault address, outputs
balance exactly, fees follow consensus rules. No silent minting anywhere.
"""
import json
import os

from . import admin, config, crypto


def vault_wallet(name: str):
    path = config.VAULT_PATH
    if not os.path.exists(path):
        return None
    try:
        return json.load(open(path)).get(name)
    except Exception:
        return None


def load_vault() -> dict:
    try:
        if os.path.exists(config.VAULT_PATH):
            return json.load(open(config.VAULT_PATH))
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
    w["role"] = "Node"
    try:
        vault = {}
        if os.path.exists(config.VAULT_PATH):
            vault = json.load(open(config.VAULT_PATH))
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
    sname = w.get("sigset", "ML-DSA-87")
    cls = crypto.sigset_cls(sname)
    if cls is None:
        return {"ok": False, "error": f"unknown sigset {sname!r}"}
    sigs = []
    for i in range(len(sel)):
        msg = crypto.canonical({"tx": sans, "i": i})
        sigs.append({"sigset": sname, "pubkey": w["public_key"],
                     "sig": crypto.sign(cls, w["secret_key"], msg)})
    tx["signatures"] = sigs
    return chain.accept_tx(tx)
