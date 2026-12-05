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
    # someone else's burn
    mine = _user_addresses(db, uid)
    for inp in tx.get("inputs", []):
        ut = db.query_one(
            "SELECT owner,asset FROM utxos WHERE txid=? AND vout=?",
            (inp["txid"], inp["vout"]))
        if not ut:
            return {"ok": False, "error": "input utxo not found"}
        if ut["asset"] == config.ASSET_RHD and ut["owner"] not in mine:
            return {"ok": False, "error": "burn tx spends another user's RHD"}

    qty = Decimal(rhd_burned) / Decimal(config.COIN)      # whole+frac RHD
    usd = float(qty * Decimal(str(stripe_pay.rhd_price_usd())))
    cents = int(round(usd * 100))
    if cents <= 0:
        return {"ok": False, "error": "redeemed amount too small"}

    admin.audit(db, uid, "rhd_burn_seen",
                {"txid": txid, "rhd_base": rhd_burned, "usd": usd})

    if config.RHD_ONCHAIN_REDEEM:
        # --- Option B: Treasury pays PQB worth $usd at spot ---
        reserve_need = usd * config.RHD_RESERVE_MULTIPLE
        if _treasury_pqb_usd(db, chain) < reserve_need:
            admin.audit(db, "system", "rhd_redeem_blocked_reserve",
                        {"txid": txid, "need_usd": reserve_need})
            return {"ok": False,
                    "error": "treasury reserve below required multiple; "
                             "redemption paused (try credit mode)"}
        pqb_units = int((Decimal(str(usd))
                          / Decimal(str(stripe_pay.pqb_usd_price())))
                         * Decimal(config.COIN))
        to_addr = db.get_setting(f"user_addr:{uid}")
        if not to_addr:
            return {"ok": False, "error": "no registered PQB address"}
        res = admin_send.send(db, chain, "Treasury", to_addr,
                              pqb_units, config.ASSET_PQB)
        if not res.get("ok"):
            return {"ok": False,
                    "error": f"treasury payout failed: {res.get('error')}"}
        mode = "onchain"
        payout = {"txid": res.get("txid"), "pqb": pqb_units}
    else:
        # --- Option A (default): USD credit toward next PQB purchase ---
        key = CREDIT_KEY.format(uid=uid)
        db.set_setting(key, str(credit_cents(db, uid) + cents))
        mode = "credit"
        payout = {"credit_cents": cents}

    db.execute(
        "INSERT INTO events(kind,ref,amount,ts) VALUES('rhd_redeem',?,?,?)",
        (txid, cents, int(time.time())))
    admin.audit(db, uid, "rhd_redeem", {"txid": txid, "usd": usd,
                                        "mode": mode})
    return {"ok": True, "mode": mode, "usd": usd,
            "rhd_burned": str(qty), **payout}
