"""BTC payment rails — one treasury address, live BTC<->PQB conversion.

Phase 1: Esplola/mempool.space API watching (no own node needed).
Phase 2: point BTC_API_BASE at own node / BTCPay Server.

PQB price is admin-set (param pqb_usd_price) until PQB lists anywhere;
BTC price comes from CoinGecko, cached ORACLE_CACHE_SECONDS.
"""
import os
import time

import requests

from . import admin, admin_send, config, crypto

_cache = {"ts": 0, "btc_usd": None}


def btc_usd() -> float:
    if time.time() - _cache["ts"] < config.ORACLE_CACHE_SECONDS \
            and _cache["btc_usd"]:
        return _cache["btc_usd"]
    try:
        r = requests.get(config.FIAT_ORACLE_URL, timeout=10)
        price = float(r.json()["bitcoin"]["usd"])
        _cache.update(ts=time.time(), btc_usd=price)
        return price
    except Exception:
        return _cache["btc_usd"] or 0.0


def pqb_usd(db) -> float:
    return float(admin.get_param(db, "pqb_usd_price")) or 1.0


def treasury_address(db) -> str:
    return db.get_setting("btc_treasury") or os.environ.get(
        "PQB_BTC_TREASURY", "")


def set_treasury(db, admin_uid, addr):
    db.set_setting("btc_treasury", addr)
    admin.audit(db, admin_uid, "btc_treasury_set", {"addr": addr})
    return {"ok": True}


def rate(db) -> dict:
    b = btc_usd()
    p = pqb_usd(db)
    return {"btc_usd": b, "pqb_usd": p,
            "pqb_per_btc": (b / p) if p else None,
            "btc_per_pqb": (p / b) if b else None,
            "treasury": treasury_address(db)}


def quote_btc_to_pqb(db, satoshis: int) -> dict:
    """Quote a BTC payment -> PQB credit (before confirmations)."""
    b = btc_usd()
    p = pqb_usd(db)
    if not b or not p:
        return {"ok": False, "error": "oracle unavailable"}
    usd = satoshis / 1e8 * b
    pqb_units = int(usd / p * config.COIN)
    return {"ok": True, "satoshis": satoshis, "usd": round(usd, 2),
            "pqb": pqb_units / config.COIN, "pqb_units": pqb_units}


def scan_deposits(db, chain):
    """Poll treasury for incoming txos; credit after N confirmations.
    Called by scheduler/api — idempotent via btc_deposits PK."""
    addr = treasury_address(db)
    if not addr:
        return {"ok": False, "error": "no treasury configured"}
    try:
        r = requests.get(f"{config.BTC_API_BASE}/address/{addr}",
                         timeout=15)
        data = r.json()
        funded = data.get("funded_txo_sum", 0)
        # fetch txs seen on the address
        txs = requests.get(f"{config.BTC_API_BASE}/address/{addr}/txs",
                           timeout=15).json()
    except Exception as e:
        return {"ok": False, "error": str(e)}

    credited = 0
    for tx in txs:
        txid = tx.get("txid")
        status = tx.get("status", {})
        confs = status.get("confirmed") and \
            (status.get("block_height") and
             _tip_height() - status["block_height"] + 1 or 0) or 0
        for vout in tx.get("vout", []):
            if vout.get("scriptpubkey_address") != addr:
                continue
            key = (txid, vout.get("n", 0))
            existing = db.query_one(
                "SELECT status FROM btc_deposits WHERE txid=? AND vout=?",
                key)
            if existing and existing["status"] == "credited":
                continue
            sat = vout.get("value", 0)
            # credit only after required confirmations
            if confs < _required_confs(db):
                db.execute(
                    "INSERT INTO btc_deposits(txid,vout,amount_sat,status,"
                    "ts) VALUES(?,?,?,'seen',?) "
                    "ON CONFLICT(txid,vout) DO NOTHING",
                    (txid, vout["n"], sat, int(time.time())))
                continue
            # resolve credit address: OP_RETURN memo or fall back to sender?
            # Phase-1 rule: deposit credits the PQB address encoded in
            # OP_RETURN 'pqbc:<address>'; else ignored (admin reviews).
            memo = _op_return_memo(tx)
            if not memo or not memo.startswith("pqbc:"):
                db.execute(
                    "INSERT INTO btc_deposits(txid,vout,amount_sat,status,"
                    "ts) VALUES(?,?,?,'ignored',?) "
                    "ON CONFLICT(txid,vout) DO UPDATE SET status='ignored'",
                    (txid, vout["n"], sat, int(time.time())))
                continue
            credit_addr = memo[5:]
            if not crypto.is_address(credit_addr):
                db.execute(
                    "INSERT INTO btc_deposits(txid,vout,amount_sat,status,"
                    "ts) VALUES(?,?,?,'ignored',?) "
                    "ON CONFLICT(txid,vout) DO UPDATE SET status='ignored'",
                    (txid, vout["n"], sat, int(time.time())))
                continue
            q = quote_btc_to_pqb(db, sat)
            if not q.get("ok"):
                continue
            # Real payout: signed on-chain tx from the payout vault —
            # never mints unbacked UTXOs.  Vault is admin-tunable via the
            # 'btc_payout_vault' param (default Treasury; set to 'Creator'
            # if that vault is the preferred source).
            payout = admin_send.send(db, chain, _payout_vault(db),
                                     credit_addr, q["pqb_units"], "PQB")
            if not payout.get("ok"):
                db.execute(
                    "INSERT INTO btc_deposits(txid,vout,amount_sat,status,"
                    "ts) VALUES(?,?,?,'payout_failed',?) "
                    "ON CONFLICT(txid,vout) DO UPDATE SET status='payout_failed'",
                    (txid, vout["n"], sat, int(time.time())))
                continue
            db.execute(
                "INSERT INTO btc_deposits(txid,vout,amount_sat,status,"
                "credit_addr,pqb_amount,ts) VALUES(?,?,?,'credited',?,?,?) "
                "ON CONFLICT(txid,vout) DO UPDATE SET status='credited'",
                (txid, vout["n"], sat, credit_addr, q["pqb_units"],
                 int(time.time())))
            db.execute(
                "INSERT INTO events(kind,ref,amount,ts) VALUES('btc_deposit',"
                "?,?,?)",
                (f"{txid}:{vout['n']}->pqbit:{payout.get('txid')}",
                 sat, int(time.time())))
            credited += 1
    return {"ok": True, "credited": credited, "treasury_sats": funded}


def _payout_vault(db) -> str:
    """Genesis vault wallet that funds BTC purchases (default Treasury)."""
    return admin.get_param(db, "btc_payout_vault") or "Treasury"


def _op_return_memo(tx) -> str:
    for vout in tx.get("vout", []):
        if vout.get("scriptpubkey_type") == "op_return":
            h = vout.get("scriptpubkey_asm", "")
            # OP_RETURN <hex> — decode trailing hex push
            parts = h.split()
            for p in parts:
                try:
                    raw = bytes.fromhex(p)
                    s = raw.decode("utf-8", "ignore")
                    if s.startswith("pqbc:"):
                        return s
                except Exception:
                    pass
    return ""


def _tip_height() -> int:
    try:
        r = requests.get(f"{config.BTC_API_BASE}/blocks/tip/height", timeout=10)
        return int(r.text)
    except Exception:
        return 0


def _required_confs(db) -> int:
    try:
        return int(admin.get_param(db, "btc_confirmations"))
    except Exception:
        return config.BTC_CONFIRMATIONS_REQUIRED
