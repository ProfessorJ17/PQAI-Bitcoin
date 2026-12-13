"""Admin controls: audit log + parameter management.

Every admin mutation is recorded in admin_audit (who/what/when/detail).
Editable consensus params live in the settings table so the chain can be
tuned without redeploying — changes apply to FUTURE epochs only.

Sensitive mutations additionally require M-of-N PQB admin-key signatures
(see verify_admin_sigs) — a single Firebase claim or a single leaked
credential is no longer sufficient to freeze addresses, move vault
funds, or retune consensus params.
"""
import os
import time

from . import config, crypto

# params an admin may tune (whitelist — never expose raw DB writes)
EDITABLE_PARAMS = {
    "share_target_bits": (8, 40, int),
    "min_tx_fee": (0, 1_000_000, int),
    "fee_per_output": (0, 100_000, int),
    "rhd_price_usd": (0.01, 1_000_000, float),
    "pqb_usd_price": (0.000001, 10_000_000, float),
    "btc_confirmations": (1, 100, int),
    # NOTE: epoch_seconds is deliberately NOT editable — every epoch
    # computation uses the config.EPOCH_SECONDS constant, so a runtime
    # param would be either a no-op or a consensus split. Changing epoch
    # length requires a coordinated chain upgrade, not a settings write.
    "tail_emission_per_epoch": (0, 100 * config.COIN, int),
    "payout_threshold": (0, 100 * config.COIN, int),
    "prune_keep_blocks": (0, 10_000_000, int),
    # official-seller reserve, in WHOLE coins — the amount an admin-claim
    # marketplace seller must keep in their own wallet (0 disables the rule)
    "official_reserve_pqb": (0, 100_000_000, int),
    "official_reserve_rhd": (0, 10_000_000, int),
    # which signature scheme NEW wallets/txs default to. Verification of
    # every historically-used scheme stays enabled forever — this only
    # steers new key generation, never invalidates old signatures.
    "preferred_sigset": (None, None, "sigset_choice"),
}


def audit(db, admin_uid: str, action: str, detail=None):
    db.execute(
        "INSERT INTO admin_audit(admin_uid,action,detail,ts) VALUES(?,?,?,?)",
        (admin_uid, action, str(detail)[:4000], int(time.time())))


def get_param(db, key: str, default=None):
    """Runtime param: settings table overrides config.py default."""
    v = db.get_setting(f"param:{key}")
    if v is None:
        return getattr(config, key.upper(), default)
    return v


def get_int_param(db, key: str) -> int:
    return int(get_param(db, key))


def set_param(db, admin_uid: str, key: str, value) -> dict:
    if key not in EDITABLE_PARAMS:
        return {"ok": False, "error": f"param '{key}' not editable"}
    lo, hi, typ = EDITABLE_PARAMS[key]
    if typ == "sigset_choice":
        v = str(value)
        if v not in crypto.SIGSETS:
            return {"ok": False,
                    "error": f"unknown sigset (choices: "
                             f"{sorted(crypto.SIGSETS)})"}
    else:
        try:
            v = typ(value)
        except Exception:
            return {"ok": False, "error": "bad value type"}
        if not (lo <= v <= hi):
            return {"ok": False, "error": f"out of range [{lo},{hi}]"}
    db.set_setting(f"param:{key}", str(v))
    audit(db, admin_uid, "param_set", {"key": key, "value": v})
    return {"ok": True, "key": key, "value": v}


def freeze_address(db, admin_uid: str, address: str, frozen: bool):
    # store the canonical spelling — is_frozen() canonicalizes lookups,
    # so a verbatim QBC alias would write a key nothing ever reads
    from . import crypto as _c
    address = _c.canonical_address(address) or address
    db.set_setting(f"frozen:{address}", "1" if frozen else "0")
    audit(db, admin_uid, "freeze" if frozen else "unfreeze",
          {"address": address})
    return {"ok": True}


def is_frozen(db, address: str) -> bool:
    # canonical spelling — freeze keys are stored canonical, so a QBC-
    # aliased lookup must not slip past a freeze
    from . import crypto as _c
    address = _c.canonical_address(address) or address
    return db.get_setting(f"frozen:{address}") == "1"


# ------------------------------------------------------- admin M-of-N
def admin_keys() -> list:
    """Authorized admin signing keys from genesis_vault['admins'].
    Entries may hold secret_key (vault file) or seed_env (off-disk,
    like escrow members) — verification only needs pubkeys."""
    try:
        from . import admin_send
        vault = admin_send.load_vault()
        admins = vault.get("admins")
        if isinstance(admins, dict) and admins:
            return [w for w in admins.values()
                    if isinstance(w, dict) and w.get("public_key")]
    except Exception:
        pass
    return []


def admin_threshold() -> int:
    try:
        return max(1, int(os.environ.get("PQBIT_ADMIN_THRESHOLD", "2")
                          or 2))
    except Exception:
        return 2


def verify_admin_sigs(method: str, path: str, body: dict,
                      threshold: int = None):
    """M-of-N admin authorization for a sensitive request.

    The JSON body must carry `admin_sigs`: a list of
    {sigset,pubkey,sig} — ML-DSA signatures over
    canonical({'m':method,'p':path,'b':body-minus-admin_sigs}).
    Returns (ok, error). Requires >=threshold DISTINCT authorized
    admin pubkeys (vault['admins']) — one key's sig counts once."""
    keys = admin_keys()
    if not keys:
        return False, "no admin keys configured"
    need = threshold or admin_threshold()
    if not isinstance(body, dict):
        return False, "admin_sigs require a JSON object body"
    sigs = body.get("admin_sigs")
    if not isinstance(sigs, list) or not sigs:
        return False, "missing admin_sigs"
    auth_pks = {str(k.get("public_key", "")).lower() for k in keys}
    payload = {k: v for k, v in body.items() if k != "admin_sigs"}
    msg = crypto.canonical({"m": method, "p": path, "b": payload})
    good = set()
    for s in sigs[:16]:                     # bound verify cost
        if not isinstance(s, dict):
            continue
        pk = str(s.get("pubkey", "")).lower()
        if pk not in auth_pks or pk in good:
            continue
        cls = crypto.sigset_cls(s.get("sigset"))
        if cls is None:
            continue
        try:
            if crypto.verify(cls, s.get("pubkey"), msg,
                             s.get("sig") or ""):
                good.add(pk)
        except Exception:
            continue
        if len(good) >= need:
            break
    if len(good) < need:
        return False, f"admin authorization {len(good)}/{need} " \
                      "valid signatures"
    return True, ""


def metrics(db):
    """Launch-gate + health metrics for the admin dashboard."""
    trades = db.query_one(
        "SELECT COUNT(*) c FROM events WHERE kind='trade'")["c"]
    deposits = db.query_one(
        "SELECT COUNT(*) c FROM events WHERE kind='btc_deposit'")["c"]
    rhd_sold = db.query_one(
        "SELECT COALESCE(SUM(amount),0) s FROM rhodium_mints")["s"]
    return {
        "trades": trades,
        "launch_gate_trades": 10_000,
        "launch_gate_reached": trades >= 10_000,
        "btc_deposits": deposits,
        "rhd_minted": rhd_sold,
        "audit_entries": db.query_one(
            "SELECT COUNT(*) c FROM admin_audit")["c"],
    }
