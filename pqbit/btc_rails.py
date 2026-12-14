"""BTC payment rails — one treasury address, live BTC<->PQB conversion.

Phase 1: Esplola/mempool.space API watching (no own node needed).
Phase 2: point BTC_API_BASE at own node / BTCPay Server.

PQB price floats with the marketplace VWAP (real P2P trades) once
volume exists, hard-floored at the admin param pqb_usd_price; BTC
price comes from a median-of-N oracle set (CoinGecko, mempool.space,
Kraken, CoinCap, Blockchain.info, CoinPaprika) with outlier rejection,
cached ORACLE_CACHE_SECONDS.
"""
import json
import os
import threading
import time

import requests

from . import admin, admin_send, config, crypto

_cache = {"ts": 0, "btc_usd": None, "sources": {}}
# scan_deposits runs from BOTH the scheduler loop and /btc/scan — without
# serialization two concurrent scans could match the SAME open intent to
# two different txos and pay out twice to one address. Single-process
# app, so a threading lock fully closes the window.
_SCAN_LOCK = threading.Lock()

# Fiat oracles: median-of-N with outlier rejection. A single compromised
# or buggy price source can no longer move the BTC conversion rate —
# sources must roughly agree or the median wins. All endpoints are free,
# keyless, and return BTC/USD.
def _btc_sources() -> dict:
    """{source_name: usd_price} from every reachable oracle.
    Fetched in parallel — sequential 8s timeouts could stall a request
    ~48s on a cold cache."""
    import threading
    out = {}
    lock = threading.Lock()
    def get(url, parse, timeout=6):
        try:
            r = requests.get(url, timeout=timeout)
            p = parse(r.json())
            if p and p > 0:
                with lock:
                    out[url.split("/")[2]] = float(p)
        except Exception:
            pass
    jobs = [
        ("https://api.coingecko.com/api/v3/simple/price"
         "?ids=bitcoin&vs_currencies=usd",
         lambda j: j["bitcoin"]["usd"]),
        ("https://mempool.space/api/v1/prices",
         lambda j: j.get("USD")),
        ("https://api.kraken.com/0/public/Ticker?pair=XBTUSD",
         lambda j: list(j["result"].values())[0]["c"][0]),
        ("https://api.coincap.io/v2/assets/bitcoin",
         lambda j: j["data"]["priceUsd"]),
        ("https://blockchain.info/ticker",
         lambda j: j["USD"]["last"]),
        ("https://api.coinpaprika.com/v1/tickers/btc-bitcoin",
         lambda j: j["quotes"]["USD"]["price"]),
    ]
    threads = [threading.Thread(target=get, args=(u, p), daemon=True)
               for u, p in jobs]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=7)
    return out


def btc_usd() -> float:
    if time.time() - _cache["ts"] < config.ORACLE_CACHE_SECONDS \
            and _cache["btc_usd"]:
        return _cache["btc_usd"]
    srcs = _btc_sources()
    price = None
    if srcs:
        vals = sorted(srcs.values())
        med = vals[len(vals) // 2] if len(vals) % 2 \
            else (vals[len(vals) // 2 - 1] + vals[len(vals) // 2]) / 2
        # drop sources >8% from the median (likely wrong/stale), then
        # take the median of the survivors — needs no trusted leader
        good = [v for v in vals if abs(v - med) / med <= 0.08] or vals
        good.sort()
        price = good[len(good) // 2] if len(good) % 2 \
            else (good[len(good) // 2 - 1] + good[len(good) // 2]) / 2
    if price:
        _cache.update(ts=time.time(), btc_usd=price, sources=srcs)
        return price
    # serve last-good only up to ORACLE_MAX_STALE_SECONDS old — past
    # that, refuse to convert at a stale rate (mispriced deposits).
    if _cache["btc_usd"] \
            and time.time() - _cache["ts"] \
            < config.ORACLE_MAX_STALE_SECONDS:
        return _cache["btc_usd"]
    return 0.0


def pqb_usd_info(db):
    """(price, source) for BTC conversion: marketplace VWAP when real
    trades exist, else the admin oracle floor. The VWAP is hard-floored
    at the oracle so the BTC pair floats UP with real trading but can
    never price PQB below the configured floor — manipulation can only
    make depositors receive less PQB, never more (treasury-safe side)."""
    oracle = float(admin.get_param(db, "pqb_usd_price")) or 1.0
    try:
        from . import marketplace
        mp = marketplace.market_price(db, config.ASSET_PQB, oracle)
        px = float(mp.get("market_usd") or 0)
        if px > 0:
            return px, mp.get("source") or "oracle"
    except Exception:
        pass
    return oracle, "oracle"


def pqb_usd(db) -> float:
    return pqb_usd_info(db)[0]


def treasury_address(db) -> str:
    return db.get_setting("btc_treasury") or os.environ.get(
        "PQB_BTC_TREASURY", "")


def donation_address(db) -> str:
    """Separate spendable address for donations — deliberately NOT the
    purchase treasury, so 'purchase BTC is never spent' stays pure while
    donations can fund ops/upgrades."""
    return db.get_setting("btc_donation") or os.environ.get(
        "PQB_BTC_DONATION", "")


def _btc_addr_eq(a: str, b: str) -> bool:
    """BTC address equality: bech32 (bc1…) is case-insensitive per
    BIP173 (uniform case required, but upper/lowercase are equivalent);
    base58 (1…/3…) is case-sensitive."""
    if a[:2].lower() == "bc" and b[:2].lower() == "bc":
        return a.lower() == b.lower()
    return a == b


def set_donation(db, admin_uid, addr):
    addr = (addr or "").strip()
    # Normalize bech32 to lowercase — explorers/API return lowercase, so
    # an uppercase BC1… entry would otherwise never match on-chain.
    if addr[:2].lower() == "bc":
        addr = addr.lower()
    if addr and _btc_addr_eq(addr, treasury_address(db)):
        return {"ok": False,
                "error": "donation address must differ from the "
                         "purchase treasury"}
    if addr and not addr.startswith(("bc1", "1", "3")):
        return {"ok": False, "error": "not a Bitcoin address"}
    db.set_setting("btc_donation", addr)
    admin.audit(db, admin_uid, "btc_donation_set", {"addr": addr})
    return {"ok": True}


def set_treasury(db, admin_uid, addr):
    db.set_setting("btc_treasury", addr)
    admin.audit(db, admin_uid, "btc_treasury_set", {"addr": addr})
    return {"ok": True}


def rate(db) -> dict:
    b = btc_usd()
    p, src = pqb_usd_info(db)
    return {"btc_usd": b, "btc_sources": _cache.get("sources") or {},
            "pqb_usd": p, "pqb_usd_source": src,
            "pqb_per_btc": (b / p) if p else None,
            "btc_per_pqb": (p / b) if b else None,
            "treasury": treasury_address(db)}


def usd_to_satoshis(usd: float) -> int:
    """USD -> satoshis at the BTC oracle. Returns 0 when the oracle is
    unavailable (caller must refuse rather than guess a rate)."""
    b = btc_usd()
    if not b or usd <= 0:
        return 0
    return int(round(usd / b * 1e8))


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
    if not _SCAN_LOCK.acquire(blocking=False):
        return {"ok": True, "credited": 0, "skipped": "scan in progress"}
    try:
        return _scan_deposits_locked(db, chain)
    finally:
        _SCAN_LOCK.release()


def _scan_deposits_locked(db, chain):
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

    # a crash between claim and payout would strand a deposit in
    # 'processing' forever — recycle anything stale (>10 min) back to
    # 'payout_failed' so the claim below retries it next pass
    for stale in db.query(
            "SELECT txid,vout,credit_addr,pqb_amount,asset"
            " FROM btc_deposits"
            " WHERE status='processing' AND ts<?",
            (int(time.time()) - 600,)):
        if stale.get("credit_addr") and stale.get("pqb_amount"):
            landed_txid = _payout_landed(
                db, chain, stale["credit_addr"],
                int(stale["pqb_amount"]), int(stale.get("ts") or 0),
                asset=stale.get("asset") or "PQB")
            # a landed tx can only satisfy ONE deposit — without the
            # attribution check a same-batch repeat deposit (same addr,
            # same oracle-priced amount) would false-match the FIRST
            # deposit's payout and never get paid
            if landed_txid and not db.query_one(
                    "SELECT 1 x FROM btc_deposits WHERE payout_txid=?"
                    " AND (txid!=? OR vout!=?)",
                    (landed_txid, stale["txid"], stale["vout"])):
                db.execute(
                    "UPDATE btc_deposits SET status='credited',"
                    " payout_txid=? WHERE txid=? AND vout=?",
                    (landed_txid, stale["txid"], stale["vout"]))
                continue
        else:
            db.execute(
                "UPDATE btc_deposits SET status='needs_review'"
                " WHERE txid=? AND vout=? AND status='processing'",
                (stale["txid"], stale["vout"]))
            admin.audit(db, "system", "btc_deposit_needs_review",
                        {"txid": stale["txid"], "vout": stale["vout"]})
            continue
        db.execute(
            "UPDATE btc_deposits SET status='payout_failed'"
            " WHERE txid=? AND vout=? AND status='processing'",
            (stale["txid"], stale["vout"]))

    credited = 0
    req_confs = _required_confs(db)
    reorg_checked = set()
    # one tip-height fetch per scan — calling _tip_height() per tx would
    # hammer the Esplora API once per transaction (rate-limit/ban risk)
    tip_h = _tip_height()
    for tx in txs:
        txid = tx.get("txid")
        status = tx.get("status", {})
        confs = status.get("confirmed") and \
            (status.get("block_height") and
             max(0, tip_h - status["block_height"] + 1) or 0) or 0
        for vout in tx.get("vout", []):
            if vout.get("scriptpubkey_address") != addr:
                continue
            n = vout.get("n")
            if n is None:
                continue
            try:
                sat = int(vout.get("value") or 0)
            except Exception:
                continue
            if sat <= 0:
                continue
            key = (txid, n)
            existing = db.query_one(
                "SELECT status, credit_addr FROM btc_deposits "
                "WHERE txid=? AND vout=?", key)
            if existing and existing["status"] == "reorg_suspect":
                # Reconconfirmed after a reorg: the BTC is back and any
                # payout already made stays valid — restore the terminal
                # status. credit_addr distinguishes purchases ('credited')
                # from donations ('donated'). The claim guard above makes
                # re-processing impossible, so this is display-only repair.
                if tip_h > 0 and confs >= req_confs:
                    restore = "credited" if existing["credit_addr"] \
                        else "donated"
                    db.execute(
                        "UPDATE btc_deposits SET status=? "
                        "WHERE txid=? AND vout=? AND status='reorg_suspect'",
                        (restore, txid, vout["n"]))
                    admin.audit(db, "system", "btc_reorg_recovered",
                                {"txid": txid, "vout": vout["n"],
                                 "restored": restore})
                continue
            if existing and existing["status"] in ("credited", "donated"):
                # Reorg watch: if this tx's confirmations dropped below
                # the required count AFTER we paid out, the BTC may be
                # gone while the PQB is gone too — flag for admin review.
                # (confs only decrease via a reorg; tip height is
                # monotonic). tip_h==0 means the tip API failed this
                # scan — skip the check rather than mass-flag every
                # credited deposit as a false reorg.
                if tip_h > 0 and confs < req_confs \
                        and txid not in reorg_checked:
                    reorg_checked.add(txid)
                    db.execute(
                        "UPDATE btc_deposits SET status='reorg_suspect' "
                        "WHERE txid=? AND status IN ('credited','donated')",
                        (txid,))
                    admin.audit(db, "system", "btc_reorg_suspect",
                                {"txid": txid, "confs": confs,
                                 "required": req_confs})
                continue
            # credit only after required confirmations
            if confs < req_confs:
                db.execute(
                    "INSERT INTO btc_deposits(txid,vout,amount_sat,status,"
                    "ts) VALUES(?,?,?,'seen',?) "
                    "ON CONFLICT(txid,vout) DO NOTHING",
                    (txid, vout["n"], sat, int(time.time())))
                continue
            # resolve credit address: OP_RETURN 'pqbc:<addr>' memo wins;
            # otherwise match a single open deposit intent by exact
            # satoshi amount.  Ambiguous (0 or >1 open intents) -> the
            # deposit is marked 'ignored' for admin review.
            credit_addr = None
            intent_row = None
            memo = _op_return_memo(tx)
            if memo and memo.startswith("pqbc:") and \
                    crypto.is_address(memo[5:]):
                credit_addr = memo[5:]
            else:
                it = _match_intent(db, sat)
                if it:
                    credit_addr = it["pqb_addr"]
                    intent_row = it
            if not credit_addr:
                db.execute(
                    "INSERT INTO btc_deposits(txid,vout,amount_sat,status,"
                    "ts) VALUES(?,?,?,'ignored',?) "
                    "ON CONFLICT(txid,vout) DO UPDATE SET status='ignored'",
                    (txid, vout["n"], sat, int(time.time())))
                continue
            # claim the deposit atomically BEFORE paying out — two
            # concurrent scans must not both credit the same txo
            claimed = db.execute(
                "UPDATE btc_deposits SET status='processing', ts=?,"
                " credit_addr=? "
                "WHERE txid=? AND vout=? AND status IN "
                "('seen','ignored','payout_failed')",
                (int(time.time()), credit_addr, txid, vout["n"]))
            if claimed.rowcount == 0:
                claimed = db.execute(
                    "INSERT OR IGNORE INTO btc_deposits"
                    "(txid,vout,amount_sat,status,credit_addr,ts) "
                    "VALUES(?,?,?,'processing',?,?)",
                    (txid, vout["n"], sat, credit_addr,
                     int(time.time())))
            if claimed.rowcount == 0:
                continue                      # already claimed/credited
            kind = (intent_row or {}).get("kind") or "topup"
            payout_asset = "PQB"
            payout_txid = None
            if kind == "market":
                # BTC paid for a marketplace listing: settle the escrow
                # sale directly (escrow vault -> buyer, tax/seller-net
                # recorded identically to a Stripe-funded sale). The BTC
                # stays in the treasury as the payment — no PQB payout.
                ref_id = intent_row.get("ref_id")
                try:
                    from . import marketplace
                    sres = marketplace.settle_sale(
                        db, chain, ref_id,
                        session_id="btc:" + intent_row["id"])
                except Exception as e:
                    sres = {"ok": False, "error": str(e)}
                if not sres.get("ok"):
                    db.execute(
                        "UPDATE btc_deposits SET status='payout_failed' "
                        "WHERE txid=? AND vout=?", (txid, vout["n"]))
                    admin.audit(db, "system", "btc_market_settle_failed",
                                {"txid": txid, "vout": vout["n"],
                                 "listing": ref_id,
                                 "error": sres.get("error")})
                    continue
                payout_txid = sres.get("buyer_txid")
                payout_asset = sres.get("asset") or "PQB"
            else:
                if kind == "rhd":
                    # fixed-denomination voucher: qty * 1 RHD, priced in
                    # BTC when the intent was created — no oracle needed
                    # at settle time.
                    try:
                        units = int(intent_row.get("qty") or 0) * config.COIN
                    except (TypeError, ValueError):
                        units = 0
                    payout_asset = "RHD"
                    if units <= 0:
                        db.execute(
                            "UPDATE btc_deposits SET status='payout_failed'"
                            " WHERE txid=? AND vout=?", (txid, vout["n"]))
                        continue
                else:
                    q = quote_btc_to_pqb(db, sat)
                    if not q.get("ok"):
                        db.execute(
                            "UPDATE btc_deposits SET status='payout_failed' "
                            "WHERE txid=? AND vout=?", (txid, vout["n"]))
                        continue
                    units = q["pqb_units"]
                # Oversize guard: the credit lands in a SQLite INTEGER
                # UTXO — above DB_SAFE_MAX the send can never succeed and
                # 'payout_failed' would retry forever every scan. Park it
                # in a terminal 'too_large' state for manual handling
                # instead (the BTC is safely in the treasury; only the
                # credit fails).
                if units > config.DB_SAFE_MAX:
                    db.execute(
                        "UPDATE btc_deposits SET status='too_large' "
                        "WHERE txid=? AND vout=?", (txid, vout["n"]))
                    admin.audit(db, "system", "btc_deposit_too_large",
                                {"txid": txid, "vout": vout["n"],
                                 "sat": sat, "units": units})
                    continue
                # persist the intended payout BEFORE sending — the stale-
                # claim recovery uses (credit_addr, amount, asset) to
                # verify on chain whether a crashed send actually landed
                db.execute(
                    "UPDATE btc_deposits SET pqb_amount=?, asset=? "
                    "WHERE txid=? AND vout=?",
                    (units, payout_asset, txid, vout["n"]))
                # Real payout: signed on-chain tx from the payout vault —
                # never mints unbacked UTXOs.  Vault is admin-tunable via
                # the 'btc_payout_vault' param (default Treasury).
                payout = admin_send.send(db, chain, _payout_vault(db),
                                         credit_addr, units, payout_asset)
                if not payout.get("ok"):
                    db.execute(
                        "INSERT INTO btc_deposits(txid,vout,amount_sat,"
                        "status,ts) VALUES(?,?,?,'payout_failed',?) "
                        "ON CONFLICT(txid,vout) DO UPDATE SET "
                        "status='payout_failed'",
                        (txid, vout["n"], sat, int(time.time())))
                    continue
                payout_txid = payout.get("txid")
            db.execute(
                "UPDATE btc_deposits SET status='credited',"
                " credit_addr=?, pqb_amount=?, payout_txid=?, asset=?"
                " WHERE txid=? AND vout=?",
                (credit_addr,
                 units if kind != "market" else None,
                 payout_txid, payout_asset, txid, vout["n"]))
            db.execute(
                "INSERT INTO events(kind,ref,amount,ts) VALUES('btc_deposit',"
                "?,?,?)",
                (f"{txid}:{vout['n']}->{payout_asset}:"
                 f"{payout_txid or 'settled'}",
                 sat, int(time.time())))
            if intent_row:
                db.execute(
                    "UPDATE btc_intents SET status='matched',"
                    " matched_txid=?, matched_vout=? WHERE id=?",
                    (txid, vout["n"], intent_row["id"]))
            credited += 1
    donations = _scan_donations(db, req_confs, tip_h)
    return {"ok": True, "credited": credited, "treasury_sats": funded,
            "donations": donations}


def _scan_donations(db, req_confs, tip_h):
    """Watch the donation address — every confirmed output there is a
    donation by definition (no purchase matching, no PQB payout). Rows
    land in btc_deposits with terminal status 'donated' so dashboard
    totals can sum them separately from purchases."""
    addr = donation_address(db)
    if not addr:
        return {"ok": True, "address": "", "new": 0}
    try:
        txs = requests.get(
            f"{config.BTC_API_BASE}/address/{addr}/txs", timeout=15).json()
    except Exception as e:
        return {"ok": False, "error": str(e)}
    n = 0
    for tx in txs:
        txid = tx.get("txid")
        status = tx.get("status", {})
        confs = status.get("confirmed") and \
            (status.get("block_height") and
             max(0, tip_h - status["block_height"] + 1) or 0) or 0
        for vout in tx.get("vout", []):
            if vout.get("scriptpubkey_address") != addr:
                continue
            n_vout = vout.get("n")
            if n_vout is None:
                continue
            try:
                sat = int(vout.get("value") or 0)
            except Exception:
                continue
            if sat <= 0:
                continue
            existing = db.query_one(
                "SELECT status, credit_addr FROM btc_deposits "
                "WHERE txid=? AND vout=?", (txid, n_vout))
            if existing and existing["status"] == "reorg_suspect":
                if tip_h > 0 and confs >= req_confs:
                    db.execute(
                        "UPDATE btc_deposits SET status='donated' "
                        "WHERE txid=? AND vout=? AND status='reorg_suspect'",
                        (txid, n_vout))
                    admin.audit(db, "system", "btc_donation_recovered",
                                {"txid": txid, "vout": n_vout})
                continue
            if existing and existing["status"] == "donated":
                if tip_h > 0 and confs < req_confs:
                    db.execute(
                        "UPDATE btc_deposits SET status='reorg_suspect'"
                        " WHERE txid=? AND vout=? AND status='donated'",
                        (txid, n_vout))
                    admin.audit(db, "system", "btc_donation_reorg",
                                {"txid": txid, "vout": n_vout,
                                 "confs": confs})
                continue
            if confs < req_confs:
                continue
            cur = db.execute(
                "INSERT INTO btc_deposits(txid,vout,amount_sat,status,"
                "ts) VALUES(?,?,?,'donated',?) "
                "ON CONFLICT(txid,vout) DO NOTHING",
                (txid, n_vout, sat, int(time.time())))
            n += cur.rowcount
    return {"ok": True, "address": addr, "new": n}


def _payout_vault(db) -> str:
    """Genesis vault wallet that funds BTC purchases (default Treasury)."""
    return admin.get_param(db, "btc_payout_vault") or "Treasury"


def _input_owner(db, inp) -> str | None:
    """Owner address of a tx input's prevout. utxos rows can be pruned
    (PRUNE_SPENT_UTXOS) and inputs can reference unconfirmed mempool
    txs, so fall back to the prev tx's recorded outputs."""
    u = db.query_one(
        "SELECT owner FROM utxos WHERE txid=? AND vout=?",
        (inp.get("txid"), inp.get("vout")))
    if u:
        return u["owner"]
    for table in ("txs", "mempool"):
        r = db.query_one(f"SELECT data_json FROM {table} WHERE txid=?",
                         (inp.get("txid"),))
        if not r:
            continue
        try:
            ptx = json.loads(r["data_json"])
            vout = int(inp.get("vout"))
            outs = ptx.get("outputs") or []
            if 0 <= vout < len(outs):
                return outs[vout].get("owner")
        except Exception:
            pass
    return None


def _payout_landed(db, chain, credit_addr: str, pqb_units: int,
                   since_ts: int = 0, asset: str = "PQB") -> str:
    """-> txid of a vault-funded PQB payout of exactly `pqb_units` to
    `credit_addr` created at/after `since_ts`, else "". Used to dedupe
    crashed 'processing' deposit claims — matching on (all-vault
    inputs, precise amount, recipient, freshness) plus the caller's
    payout_txid attribution check makes false positives effectively
    impossible: `since_ts` excludes the customer's EARLIER identical
    payouts, which a repeat depositor would otherwise false-match."""
    w = admin_send.vault_wallet(_payout_vault(db)) or {}
    vault_addr = w.get("address")
    if not vault_addr:
        return ""
    # the payout tx is always created AFTER the claim — a small skew
    # allowance for clock differences, nothing more (a wide window
    # would let same-batch repeat deposits false-match)
    floor = (since_ts or 0) - 30
    candidates = []   # (txid, tx_dict, admitted_or_block_ts)
    for r in db.query("SELECT txid,data_json,ts FROM mempool"):
        try:
            candidates.append((r["txid"], json.loads(r["data_json"]),
                               int(r["ts"] or 0)))
        except Exception:
            pass
    for r in db.query(
            "SELECT txid,data_json,timestamp FROM txs"
            " ORDER BY timestamp DESC LIMIT 2000"):
        try:
            candidates.append((r["txid"], json.loads(r["data_json"]),
                               int(r["timestamp"] or 0)))
        except Exception:
            pass
    for txid, t, tts in candidates:
        if floor and tts and tts < floor:
            continue
        try:
            outs = t.get("outputs") or []
            hit = False
            for o in outs:
                try:
                    if o.get("owner") == credit_addr \
                            and o.get("asset", "PQB") == asset \
                            and int(o.get("amount") or 0) == pqb_units:
                        hit = True
                        break
                except (TypeError, ValueError):
                    continue
            if not hit:
                continue
            ins = t.get("inputs") or []
            if not ins:
                continue
            owners = {_input_owner(db, i) for i in ins}
            if owners and all(o == vault_addr for o in owners):
                return str(txid)
        except Exception:
            continue
    return ""


# ── Deposit intents (memo-less BTC purchases) ────────────────────────
INTENT_TTL_SECONDS = 3600          # intent lives 1 hour
INTENT_MAX_OPEN    = 5             # per-user cap on simultaneous intents


def _expire_intents(db):
    expired = db.query(
        "SELECT id,kind,ref_id FROM btc_intents"
        " WHERE status='open' AND expires_ts<?",
        (int(time.time()),))
    db.execute("UPDATE btc_intents SET status='expired'"
               " WHERE status='open' AND expires_ts<?",
               (int(time.time()),))
    # A lapsed marketplace intent must release its listing reservation —
    # otherwise the row sits 'reserved' forever with no payment coming.
    # release_reservation -> 'expired' keeps the same settle semantics as
    # an expired Stripe session (late payment can still complete it).
    for it in expired:
        if it["kind"] == "market" and it["ref_id"]:
            try:
                from . import marketplace
                marketplace.release_reservation(
                    db, it["ref_id"], "btc:" + it["id"])
            except Exception:
                pass


def create_intent(db, uid: str, addr: str, satoshis: int,
                  kind: str = "topup", ref_id: str = None,
                  qty: int = None) -> dict:
    """Register 'I'm about to send `satoshis` to the BTC treasury'.
    The scanner matches a confirmed deposit with the exact same vout
    value to `addr` — only when exactly ONE open intent matches.

    kind: 'topup' (PQB credit, default) | 'rhd' (qty vouchers -> RHD) |
          'market' (ref_id = listing id; settles the escrow sale)."""
    if kind not in ("topup", "rhd", "market"):
        return {"ok": False, "error": "bad intent kind"}
    if kind == "market" and not ref_id:
        return {"ok": False, "error": "market intent needs ref_id"}
    if kind == "rhd" and not (qty and qty > 0):
        return {"ok": False, "error": "rhd intent needs qty"}
    if not crypto.is_address(addr):
        return {"ok": False, "error": "bad PQB address"}
    if satoshis <= 0 or satoshis > 21_000_000 * 100_000_000:
        return {"ok": False, "error": "satoshis out of range"}
    _expire_intents(db)
    open_cnt = db.query_one(
        "SELECT COUNT(*) c FROM btc_intents WHERE uid=? AND status='open'",
        (uid,))
    if open_cnt and open_cnt["c"] >= INTENT_MAX_OPEN:
        return {"ok": False,
                "error": f"too many open intents (max {INTENT_MAX_OPEN})"}
    import secrets
    import uuid
    iid = uuid.uuid4().hex
    now = int(time.time())
    # Unique-amount matching: bare exact-amount intents are snipable —
    # anyone sending the same round sat value to the treasury would be
    # credited to THIS intent. Nudge the target by an unpredictable
    # 1-997 sat dust offset so collisions are cryptographically unlikely;
    # the user is told to send the adjusted amount (memo path unaffected).
    target = satoshis + secrets.randbelow(997) + 1
    db.execute(
        "INSERT INTO btc_intents(id,uid,pqb_addr,satoshis,status,kind,"
        "ref_id,qty,created_ts,expires_ts)"
        " VALUES(?,?,?,?,'open',?,?,?,?,?)",
        (iid, uid, addr, target, kind, ref_id, qty, now,
         now + INTENT_TTL_SECONDS))
    return {"ok": True, "id": iid, "satoshis": target,
            "requested_satoshis": satoshis,
            "expires_in": INTENT_TTL_SECONDS,
            "treasury": treasury_address(db)}


def list_my_intents(db, uid: str) -> list:
    _expire_intents(db)
    return [dict(r) for r in db.query(
        "SELECT id,pqb_addr,satoshis,status,matched_txid,matched_vout,"
        "created_ts,expires_ts FROM btc_intents"
        " WHERE uid=? ORDER BY created_ts DESC LIMIT 20", (uid,))]


def _match_intent(db, satoshis: int):
    """Return the single open intent for this exact amount, else None.
    Never guesses: 0 or >1 candidates -> None (deposit stays ignored)."""
    _expire_intents(db)
    rows = db.query(
        "SELECT * FROM btc_intents"
        " WHERE status='open' AND satoshis=? AND expires_ts>?"
        " ORDER BY created_ts LIMIT 2",
        (satoshis, int(time.time())))
    return rows[0] if len(rows) == 1 else None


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
