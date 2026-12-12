"""Admin controls: audit log + parameter management.

Every admin mutation is recorded in admin_audit (who/what/when/detail).
Editable consensus params live in the settings table so the chain can be
tuned without redeploying — changes apply to FUTURE epochs only.
"""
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
    db.set_setting(f"frozen:{address}", "1" if frozen else "0")
    audit(db, admin_uid, "freeze" if frozen else "unfreeze",
          {"address": address})
    return {"ok": True}


def is_frozen(db, address: str) -> bool:
    return db.get_setting(f"frozen:{address}") == "1"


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
