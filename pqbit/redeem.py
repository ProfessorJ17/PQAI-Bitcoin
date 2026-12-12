"""RHD redemption — "$5 of PQB, anytime" voucher mechanics.

Flow (trust-minimized, no server-side keys for users):
  1. User sends RHD to the burn address via a normal signed tx
     (/tx/send). Burn address key is generated once and DISCARDED —
     provably unspendable, so received RHD is verifiably destroyed.
     (Pure-RHD txs pay no fee; include a small PQB input for the fee.)
  2. User calls POST /rhd/redeem {txid}. Server verifies the CONFIRMED
     tx actually paid RHD to the burn address from the caller's wallets,
     then settles:
       - RHD_ONCHAIN_REDEEM=True  -> Treasury sends PQB worth $5/RHD
         at the current pqb_usd_price (reserve-checked)
       - False (default)          -> USD credit stored, auto-applied
         as a discount on the next PQB Stripe checkout
"""
import json
import time
from decimal import Decimal

from . import admin, admin_send, config, crypto, stripe_pay

BURN_KEY = "rhd_burn_addr"
CREDIT_KEY = "rhd_credit:{uid}"          # cents


def burn_address(db) -> str:
    """Provably-unspendable address: keypair generated once, secret
    discarded. Stored in settings so it survives restarts."""
    addr = db.get_setting(BURN_KEY)
    if not addr:
        addr, _, _ = crypto.keygen(crypto.VAULT_SIG)
        db.set_setting(BURN_KEY, addr)
    return addr


def _user_addresses(db, uid: str):
    """All addresses bound to this uid (primary + any registered)."""
    out = set()
    primary = db.get_setting(f"user_addr:{uid}")
    if primary:
        out.add(primary)
    for r in db.query("SELECT key,value FROM settings WHERE key LIKE 'addr_owner:%'"):
        if r["value"] == uid:
            out.add(r["key"].split(":", 1)[1])
    return out


def credit_cents(db, uid: str) -> int:
    try:
        return int(db.get_setting(CREDIT_KEY.format(uid=uid), "0"))
    except Exception:
        return 0


def set_credit_cents(db, uid: str, cents: int):
    db.set_setting(CREDIT_KEY.format(uid=uid), str(int(cents)))


def add_credit_cents(db, uid: str, cents: int):
    """Atomic credit increment — plain read-modify-write could lose a
    concurrent redeem's cents (under-credit). CAST keeps it numeric even
    if a legacy row stored a non-int."""
    if cents <= 0:
        return
    db.execute(
        "INSERT INTO settings(key,value) VALUES(?,?) "
        "ON CONFLICT(key) DO UPDATE SET "
        "value=CAST(settings.value AS INTEGER)+excluded.value",
        (CREDIT_KEY.format(uid=uid), str(int(cents))))


def try_spend_credit(db, uid: str, cents: int) -> bool:
    """Atomically deduct `cents` of voucher credit. Returns False if the
    balance changed underneath us (concurrent spend) — caller retries.
    Fixes the double-spend race where two checkouts could both read the
    same credit and both succeed."""
    if cents <= 0:
        return True
    key = CREDIT_KEY.format(uid=uid)
    for _ in range(3):
        cur = credit_cents(db, uid)
        if cur < cents:
            return False
        cur2 = db.execute(
            "UPDATE settings SET value=? WHERE key=? AND value=?",
            (str(cur - cents), key, str(cur)))
        if cur2.rowcount == 1:
            return True
    return False


def restore_credit_cents(db, uid: str, cents: int):
    """Refund credit after a failed/abandoned spend (e.g. Stripe session
    expired before payment completed)."""
    if cents > 0:
        add_credit_cents(db, uid, cents)


def _input_owner_asset(db, inp: dict):
    """(owner, asset) for a tx input's prevout — UTXO row first, then the
    confirmed prev tx's outputs (survives spent-UTXO pruning)."""
    ut = db.query_one(
        "SELECT owner,asset FROM utxos WHERE txid=? AND vout=?",
        (inp.get("txid"), inp.get("vout")))
    if ut:
        return ut["owner"], ut["asset"]
    prev = db.query_one("SELECT data_json FROM txs WHERE txid=?",
                        (inp.get("txid"),))
    if prev:
        try:
            ptx = json.loads(prev["data_json"])
            vout = int(inp.get("vout"))
            outs = ptx.get("outputs") or []
            if 0 <= vout < len(outs):
                o = outs[vout]
                return o.get("owner"), o.get("asset", config.ASSET_PQB)
        except Exception:
            pass
    return None, None


def _treasury_pqb_usd(db, chain) -> float:
    """USD value of Treasury's spendable PQB at the admin-set price."""
    w = admin_send.vault_wallet("Treasury")
    if not w:
        return 0.0
    coins = Decimal(chain.balance(w["address"], config.ASSET_PQB)) \
        / Decimal(config.COIN)
    return float(coins * Decimal(str(stripe_pay.pqb_usd_price())))


def handle_redeem(db, chain, uid: str, txid: str) -> dict:
    """Verify a confirmed RHD burn tx and settle the $5/RHD voucher."""
    if not txid or len(txid) != 64:
        return {"ok": False, "error": "txid required (64 hex)"}

    # idempotent: one redemption per burn tx, ever
    if db.query_one(
            "SELECT id FROM events WHERE kind='rhd_redeem' AND ref=?",
            (txid,)):
        return {"ok": False, "error": "tx already redeemed"}

    row = db.query_one("SELECT data_json FROM txs WHERE txid=?", (txid,))
    if not row:
        return {"ok": False, "error": "tx not confirmed on chain"}
    try:
        tx = json.loads(row["data_json"])
    except Exception:
        return {"ok": False, "error": "corrupt tx record"}

    burn = burn_address(db)
    rhd_burned = 0
    for o in tx.get("outputs", []):
        if o.get("asset", config.ASSET_PQB) == config.ASSET_RHD \
                and o.get("owner") == burn:
            rhd_burned += int(o["amount"])
    if rhd_burned <= 0:
        return {"ok": False, "error": "tx does not burn RHD to burn address"}

    # every RHD input must belong to the caller — stops redeeming
    # someone else's burn. UTXO rows can be pruned (PRUNE_SPENT_UTXOS),
    # so fall back to the prev tx's recorded outputs for ownership.
    mine = _user_addresses(db, uid)
    for inp in tx.get("inputs", []):
        owner, asset = _input_owner_asset(db, inp)
        if owner is None:
            return {"ok": False, "error": "input utxo not found"}
        if asset == config.ASSET_RHD and owner not in mine:
            return {"ok": False, "error": "burn tx spends another user's RHD"}

    qty = Decimal(rhd_burned) / Decimal(config.COIN)      # whole+frac RHD
    usd = float(qty * Decimal(str(stripe_pay.rhd_price_usd())))
    cents = int(round(usd * 100))
    if cents <= 0:
        return {"ok": False, "error": "redeemed amount too small"}

    # atomic one-redemption-per-tx claim: the events-table check above is
    # racy (two concurrent redeems can both pass the SELECT), so the
    # settings PRIMARY KEY insert-or-ignore is the real mutex. Released
    # below if settlement fails so a legit retry can proceed.
    claim_key = f"redeem_claim:{txid}"
    claim = db.execute(
        "INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)",
        (claim_key, str(uid)))
    if claim.rowcount == 0:
        return {"ok": False, "error": "tx already redeemed"}

    def _release_claim():
        db.execute("DELETE FROM settings WHERE key=?", (claim_key,))

    admin.audit(db, uid, "rhd_burn_seen",
                {"txid": txid, "rhd_base": rhd_burned, "usd": usd})

    try:
        if config.RHD_ONCHAIN_REDEEM:
            # --- Option B: Treasury pays PQB worth $usd at spot ---
            reserve_need = usd * config.RHD_RESERVE_MULTIPLE
            if _treasury_pqb_usd(db, chain) < reserve_need:
                _release_claim()
                admin.audit(db, "system", "rhd_redeem_blocked_reserve",
                            {"txid": txid, "need_usd": reserve_need})
                return {"ok": False,
                        "error": "treasury reserve below required "
                                 "multiple; redemption paused "
                                 "(try credit mode)"}
            pqb_units = int((Decimal(str(usd))
                              / Decimal(str(stripe_pay.pqb_usd_price())))
                             * Decimal(config.COIN))
            to_addr = db.get_setting(f"user_addr:{uid}")
            if not to_addr:
                _release_claim()
                return {"ok": False, "error": "no registered PQB address"}
            res = admin_send.send(db, chain, "Treasury", to_addr,
                                  pqb_units, config.ASSET_PQB)
            if not res.get("ok"):
                _release_claim()
                return {"ok": False,
                        "error": f"treasury payout failed: "
                                 f"{res.get('error')}"}
            mode = "onchain"
            payout = {"txid": res.get("txid"), "pqb": pqb_units}
        else:
            # --- Option A (default): USD credit toward next purchase ---
            add_credit_cents(db, uid, cents)
            mode = "credit"
            payout = {"credit_cents": cents}
    except Exception as e:
        # an unexpected failure must NOT strand the claim — that would
        # permanently block this txid from ever redeeming
        _release_claim()
        admin.audit(db, "system", "rhd_redeem_error",
                    {"txid": txid, "err": str(e)[:500]})
        return {"ok": False, "error": f"redemption error: {e}"}

    db.execute(
        "INSERT INTO events(kind,ref,amount,ts) VALUES('rhd_redeem',?,?,?)",
        (txid, cents, int(time.time())))
    admin.audit(db, uid, "rhd_redeem", {"txid": txid, "usd": usd,
                                        "mode": mode})
    return {"ok": True, "mode": mode, "usd": usd,
            "rhd_burned": str(qty), **payout}
