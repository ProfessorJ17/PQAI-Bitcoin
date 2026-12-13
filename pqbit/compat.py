"""QCoin-API compatibility shim — serves the EXISTING newbitcoin SPA its
expected response shapes, but every byte comes from the real PQ-Bitcoin
chain (no demo data, no fake balances).

Mounted at /api/pqbit/compat/*. Endpoints the SPA calls:
  GET /wallets            -> [{address, balance}]           (PQB coins)
  GET /dashboard          -> {totalBalance, marketValue, blockHeight, ...}
  GET /transactions       -> [{type, amount, hash, timestamp}]
  GET /market/orders      -> []  (no P2P orderbook yet — honest empty)
  GET /chain/stats        -> {height, totalTx, supply, ...}
  GET /chain/blocks       -> [{height, hash, reward, txCount, timestamp}]
  GET /chain/transactions -> [{hash, type, amount, timestamp}]
  GET /mining/stats       -> {difficulty, activeMiners, poolBalance, ...}
"""
import json
import time
from decimal import Decimal

from flask import Blueprint, current_app, g, jsonify, request

from . import admin, auth, config

bp = Blueprint("pqbit_compat", __name__, url_prefix="/api/pqbit/compat")


def _chain():
    return current_app.config["pqb_chain"]


def _db():
    return current_app.config["pqb_db"]


def _user_addrs(uid):
    db = _db()
    # 'pqk:' key-only sessions: the uid embeds the address itself
    if uid and uid.startswith("pqk:"):
        return {uid[4:]}
    out = set()
    a = db.get_setting(f"user_addr:{uid}")
    if a:
        out.add(a)
    for r in db.query("SELECT key,value FROM settings WHERE key LIKE 'addr_owner:%'"):
        if r["value"] == uid:
            out.add(r["key"].split(":", 1)[1])
    # stored settings may carry legacy QBC spellings — canonicalize so
    # they match the canonical owner strings on UTXOs/txs
    from . import crypto as _c
    return {(_c.canonical_address(a) or a) for a in out}


def _amt(o):
    """Output/payout amounts are integer strings on the wire; coerce safely."""
    try:
        return int(o.get("amount") or 0)
    except (TypeError, ValueError):
        try:
            return int(Decimal(str(o.get("amount"))))
        except Exception:
            return 0


def _coin(base_units):
    return float((Decimal(int(base_units)) / Decimal(config.COIN))
                 .quantize(Decimal("0.000000000001")))


def _registered_addr(uid):
    if uid and uid.startswith("pqk:"):
        addr = uid[4:]
    else:
        addr = _db().get_setting(f"user_addr:{uid}")
    from . import crypto as _c
    return _c.canonical_address(addr) or addr


# ------------------------------------------------------------- wallets
@bp.get("/wallets")
@auth.verify_token
def wallets():
    """SPA expects a list; PQB model = one registered address per user.
    balance is spendable PQB in whole coins (float for display)."""
    c = _chain()
    addr = _registered_addr(g.uid)
    if not addr:
        return jsonify([])
    return jsonify([{
        "address": addr,
        "balance": _coin(c.balance(addr, config.ASSET_PQB)),
        "rhd": _coin(c.balance(addr, "RHD")),
        "label": "PQB Wallet",
    }])


# ------------------------------------------------------------ dashboard
@bp.get("/dashboard")
@auth.verify_token
def dashboard():
    c = _chain()
    addr = _registered_addr(g.uid)
    bal = _coin(c.balance(addr, config.ASSET_PQB)) if addr else 0.0
    stats = c.stats()
    return jsonify({
        "totalBalance": bal,
        "miningRewards": 0,
        "marketValue": round(bal * _pqb_usd(), 2),
        "blockHeight": stats["height"],
        "balanceHistory": [],
        "recentActivity": [],
    })


def _pqb_usd():
    try:
        from . import stripe_pay
        return float(stripe_pay.pqb_usd_price())
    except Exception:
        return 0.0


# ---------------------------------------------------------- transactions
@bp.get("/transactions")
@auth.verify_token
def transactions():
    """Recent confirmed txs that touch any of the user's addresses."""
    mine = _user_addrs(g.uid)
    if not mine:
        return jsonify([])
    rows = _db().query(
        "SELECT txid,data_json,height,timestamp FROM txs "
        "ORDER BY height DESC LIMIT 200")
    out = []
    for r in rows:
        try:
            tx = json.loads(r["data_json"])
        except Exception:
            continue
        ins = {(i["txid"], i["vout"]) for i in tx.get("inputs", [])}
        outs = tx.get("outputs", [])
        # resolve input owners
        owners_in = set()
        for itx, iv in ins:
            u = _db().query_one(
                "SELECT owner FROM utxos WHERE txid=? AND vout=?",
                (itx, iv))
            if u:
                owners_in.add(u["owner"])
        owners_out = {o.get("owner") for o in outs}
        if not (owners_in & mine) and not (owners_out & mine):
            continue
        # amount = net PQB this tx moved FOR THE USER: outputs they own
        # minus outputs they got back as change, or inputs they spent.
        # (Previously summed ALL inputs/outputs chain-wide, so a receive
        # showed ~0 because treasury inputs cancelled user outputs.)
        my_out = sum(_amt(o) for o in outs
                     if o.get("owner") in mine
                     and o.get("asset", "PQB") == "PQB")
        my_in = 0
        for itx, iv in ins:
            u = _db().query_one(
                "SELECT amount,asset,owner FROM utxos WHERE txid=? AND vout=?",
                (itx, iv))
            if u and u["asset"] == "PQB" and u["owner"] in mine:
                my_in += u["amount"]
        user_in = bool(owners_in & mine)
        user_out = bool(owners_out & mine)
        if user_in and not user_out:
            tx_type = "send"
        elif user_out and not user_in:
            tx_type = "receive"
        else:
            tx_type = "tx"
        net = abs(my_in - my_out)
        amt = net if net else (my_out or my_in)
        out.append({
            "type": tx_type,
            "amount": _coin(amt),
            "hash": r["txid"],
            "timestamp": r["timestamp"] * 1000,
            "height": r["height"],
        })
        if len(out) >= 50:
            break
    return jsonify(out)


# ------------------------------------------------------------- market
@bp.get("/market/orders")
def market_orders():
    """No P2P orderbook yet — honest empty list, not fake orders."""
    return jsonify([])


@bp.get("/market/price")
def market_price():
    return jsonify({"price": _pqb_usd(), "currency": "USD",
                    "asset": "PQB"})


@bp.get("/market/stats")
def market_stats():
    c = _chain()
    s = c.stats()
    return jsonify({"price": _pqb_usd(), "height": s["height"],
                    "supply": _coin(s["issued"])})


@bp.post("/market/create-order")
@bp.post("/market/cancel-order")
@bp.post("/market/p2p/create-checkout")
@bp.post("/market/treasury/create-checkout")
def market_unavailable():
    """P2P orderbook isn't live — fail honestly instead of faking it."""
    return jsonify({"ok": False,
                    "error": "P2P marketplace not live yet — "
                             "use /pqb/checkout or /rhodium/checkout"}), 501


# --------------------------------------------------------------- chain
@bp.get("/chain/stats")
def chain_stats():
    s = _chain().stats()
    return jsonify({
        "height": s["height"],
        "totalTx": _db().query_one("SELECT COUNT(*) c FROM txs")["c"],
        "supply": _coin(s["issued"]),
        "premine": _coin(s["premine"]),
        "supplyCap": _coin(s["supply_cap"]),
        "epoch": s["epoch"],
        "epochActiveMiners": s["epoch_active_miners"],
        "mempool": s["mempool"],
        "consensus": s["consensus"],
        "ticker": s["ticker"],
        "chain": s["chain"],
    })


@bp.get("/chain/blocks")
def chain_blocks():
    try:
        limit = min(int(request.args.get("limit", 10)), 100)
    except (TypeError, ValueError):
        limit = 10
    rows = _db().query(
        "SELECT height,hash,data_json,timestamp FROM blocks "
        "ORDER BY height DESC LIMIT ?", (limit,))
    out = []
    for r in rows:
        try:
            b = json.loads(r["data_json"])
        except Exception:
            b = {}
        payouts = (b.get("coinbase") or {}).get("payouts") or []
        reward = sum(_amt(p) for p in payouts
                     if p.get("asset", "PQB") == "PQB")
        out.append({
            "height": r["height"],
            "hash": r["hash"],
            "reward": _coin(reward),
            "txCount": len(b.get("txs", [])) + (1 if payouts else 0),
            "timestamp": r["timestamp"] * 1000,
            "epoch": b.get("epoch_index"),
        })
    return jsonify(out)


@bp.get("/chain/transactions")
def chain_transactions():
    try:
        limit = min(int(request.args.get("limit", 10)), 100)
        offset = max(int(request.args.get("offset", 0)), 0)
    except (TypeError, ValueError):
        limit, offset = 10, 0
    rows = _db().query(
        "SELECT txid,data_json,height,timestamp FROM txs "
        "ORDER BY height DESC LIMIT ? OFFSET ?", (limit, offset))
    out = []
    for r in rows:
        try:
            tx = json.loads(r["data_json"])
        except Exception:
            tx = {}
        outs = tx.get("outputs", [])
        amt = sum(_amt(o) for o in outs
                  if o.get("asset", "PQB") == "PQB")
        out.append({
            "hash": r["txid"],
            "type": "tx",
            "amount": _coin(amt),
            "timestamp": r["timestamp"] * 1000,
            "height": r["height"],
        })
    return jsonify(out)


# -------------------------------------------------------------- mining
@bp.get("/mining/stats")
def mining_stats():
    c = _chain()
    db = _db()
    e = c.current_epoch()
    _, en = c.epoch_window(e)
    miners = db.query(
        "SELECT COUNT(DISTINCT miner) c FROM epoch_shares WHERE epoch_index=?",
        (e,))
    bits = admin.get_int_param(db, "share_target_bits") or 20
    pending = db.query_one(
        "SELECT COALESCE(SUM(amount),0) s FROM pending_payouts "
        "WHERE asset='PQB'")["s"]
    return jsonify({
        "difficulty": round(bits / 256, 4) if bits else 0,
        "activeMiners": miners[0]["c"] if miners else 0,
        "poolBalance": _coin(pending),
        "nextPayout": en,
        "epoch": e,
        "epochSeconds": config.EPOCH_SECONDS,
        "targetBits": bits,
    })
