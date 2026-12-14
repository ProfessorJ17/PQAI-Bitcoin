"""PQ-Bitcoin HTTP API — Flask blueprint.

Auth: Firebase ID token on user routes; admin claim/role on /admin/*.
Ledger: chain object from app.config['pqb_chain']; db from app.config['pqb_db'].
"""
import hashlib
import hmac
import json
import os
import secrets
import time
from decimal import Decimal

from flask import Blueprint, current_app, g, jsonify, request

from . import (admin, admin_send, auth, btc_rails, config, crypto, redeem,
               stripe_pay)

bp = Blueprint("pqbit", __name__, url_prefix="/api/pqbit")

# CORS handled at the app level in pqbit_app.py


def _chain():
    return current_app.config["pqb_chain"]


def _db():
    return current_app.config["pqb_db"]


def _event(kind, ref=None, amount=None):
    _db().execute(
        "INSERT INTO events(kind,ref,amount,ts) VALUES(?,?,?,?)",
        (kind, ref, amount, int(time.time())))


def _user_addr(db, uid):
    """uid -> wallet address. 'pqk:' sessions ARE the address (key-only
    login); Firebase uids resolve via the user_addr setting. Always
    returns the canonical PQB spelling — QBC aliases would otherwise
    mismatch listing/funding/balance lookups downstream."""
    if uid and uid.startswith("pqk:"):
        addr = uid[4:]
    else:
        addr = db.get_setting(f"user_addr:{uid}")
    return crypto.canonical_address(addr) or addr


def _follower_forward(path: str, payload: dict, epoch=None,
                      all_eligible=False):
    """Relay writes to the authoritative writer(s) so they aren't
    stranded in a replica's mempool/shares. Mesh mode: default target =
    the designated writer for `epoch` (next unsettled epoch for txs,
    current epoch for shares); all_eligible=True gossips to EVERY
    writer-eligible peer — used for shares so whichever node wins the
    epoch lease already holds the full share set. Legacy mode:
    followers -> PEERS."""
    targets = []
    if config.MESH:
        try:
            from .mesh import mesh
            if all_eligible:
                targets = mesh.eligible_peer_urls()
            else:
                if epoch is None:
                    epoch = int(_db().get_meta("epoch_cursor")) + 1
                w = mesh.writer_url(epoch)
                if w and w != mesh.self_url:
                    targets = [w]
        except Exception:
            pass
    elif config.ROLE == "follower" and config.PEERS:
        targets = list(config.PEERS)
    if not targets:
        return None
    import threading

    def _fwd():
        import requests
        headers = {}
        if config.NODE_TOKEN:
            headers["X-Node-Token"] = config.NODE_TOKEN
        for p in targets:
            try:
                r = requests.post(p + path, json=payload, timeout=5,
                                  headers=headers or None)
                if r.ok:
                    return
            except Exception:
                continue
    threading.Thread(target=_fwd, daemon=True).start()
    return None


def _coin(base_units) -> dict:
    """12-decimal-safe money display: raw int + Decimal string. Never float."""
    d = (Decimal(int(base_units)) / Decimal(config.COIN)).quantize(
        Decimal("0.000000000001"))
    return {"raw": int(base_units), "coin": format(d.normalize(), "f")}


# ------------------------------------------------- in-memory rate limiter
# Per-IP sliding window — protects the 3s epoch loop and tx mempool from spam.
_RATE = {}
_RATE_LOCK = __import__("threading").Lock()


def _direct_peer_trusted() -> bool:
    """True when the TCP peer is a local reverse proxy (cloudflared) or
    an explicitly configured trusted proxy — only then are
    CF-Connecting-IP / XFF headers meaningful. A direct client can forge
    them, which would defeat every IP-keyed limit (rate limits, per-IP
    miner cap). NOTE: do NOT blanket-trust private IPs — any host on the
    LAN could then spoof headers; list extra proxies in
    PQBIT_TRUSTED_PROXIES (comma-separated IPs) if a LAN proxy exists."""
    ra = request.remote_addr or ""
    if ra in ("127.0.0.1", "::1"):
        return True
    for p in os.environ.get("PQBIT_TRUSTED_PROXIES", "").split(","):
        if p.strip() and ra == p.strip():
            return True
    return False


def _client_ip() -> str:
    """Real client IP for rate limiting / audit.

    CF-Connecting-IP is set authoritatively by Cloudflare — but ONLY
    trust it when the direct peer is a local proxy; a direct client can
    forge it.  X-Forwarded-For fallback takes the RIGHTMOST entry:
    proxies append, clients can prepend arbitrary spoofed values.
    """
    if _direct_peer_trusted():
        cf = (request.headers.get("CF-Connecting-IP") or "").strip()
        if cf:
            return cf
        xff = request.headers.get("X-Forwarded-For") or ""
        if xff:
            return xff.split(",")[-1].strip() or "?"
    return request.remote_addr or "?"


def _rate_limit(key: str, max_hits: int, window_s: int = 60):
    now = time.time()
    with _RATE_LOCK:
        hits = [t for t in _RATE.get(key, []) if now - t < window_s]
        if len(hits) >= max_hits:
            _RATE[key] = hits
            return False
        hits.append(now)
        _RATE[key] = hits
        # opportunistic cleanup
        if len(_RATE) > 10_000:
            for k in [k for k, v in _RATE.items()
                      if not v or now - v[-1] > window_s]:
                _RATE.pop(k, None)
        return True


# ------------------------------------------------------------ public
def _pub(fn):
    return auth.optional_token(fn)


@bp.get("/health")
def health():
    """Deep health: not just 'HTTP alive' but 'chain actually settling'.

    External monitors (UptimeRobot/Healthchecks.io) should watch
    `settlement_lag_epochs` — a node can serve HTTP forever while its
    epoch scheduler is dead. ok stays true for read-availability; the
    lag fields tell the truth about liveness."""
    db = _db()
    try:
        tip_h = int(db.get_meta("tip_height"))
        cursor = int(db.get_meta("epoch_cursor"))
        current = _chain().current_epoch()
        # settlement should be within ~2 epochs of wall-clock time
        lag = max(0, current - 1 - cursor)
        return jsonify({
            "ok": True, "service": "pqbit", "ts": int(time.time()),
            "role": config.ROLE,
            "height": tip_h,
            "epoch": current,
            "epoch_cursor": cursor,
            "settlement_lag_epochs": lag,
            "settling": lag <= 2,
        })
    except Exception as e:
        return jsonify({"ok": False, "service": "pqbit",
                        "error": str(e), "ts": int(time.time())}), 500


@bp.get("/chain/stats")
def chain_stats():
    return jsonify({"ok": True, **_chain().stats()})


@bp.get("/chain/tip")
def chain_tip():
    t = _chain().tip()
    return jsonify({"ok": True, "block": t})


@bp.get("/chain/blocks")
def chain_blocks():
    """Newest-first block directory for explorers. Enriched with coinbase
    summary (epoch pot, miner count, PQB reward) and tx count parsed from
    the stored payload; supports offset pagination."""
    try:
        limit = min(max(int(request.args.get("limit", 25)), 1), 100)
        offset = min(max(int(request.args.get("offset", 0)), 0), 10_000_000)
    except (TypeError, ValueError):
        limit, offset = 25, 0
    total = _db().query_one("SELECT COUNT(*) c FROM blocks")["c"]
    rows = _db().query(
        "SELECT height,hash,prev_hash,epoch_index,timestamp,coinbase_json,"
        "data_json FROM blocks ORDER BY height DESC LIMIT ? OFFSET ?",
        (limit, offset))
    out = []
    for r in rows:
        b = {"height": r["height"], "hash": r["hash"],
             "prev_hash": r["prev_hash"], "epoch_index": r["epoch_index"],
             "timestamp": r["timestamp"]}
        try:
            cb = json.loads(r["coinbase_json"] or "{}")
            meta = cb.get("meta") or {}
            b["epoch"] = cb.get("epoch", r["epoch_index"])
            eminers = meta.get("epoch_miners") or []
            b["epoch_shares"] = sum(int(m.get("share_count", 0) or 0)
                                    for m in eminers
                                    if isinstance(m, dict))
            em = cb.get("epoch_miners")
            try:
                b["epoch_miners"] = len(em) if isinstance(em, list) \
                    else int(em or 0)
            except (TypeError, ValueError):
                b["epoch_miners"] = 0
            b["epoch_pot"] = cb.get("epoch_pot")
            b["miner"] = cb.get("miner")
            pqb = sum(int(p.get("amount", 0)) for p in
                      (cb.get("payouts") or [])
                      if p.get("asset", "PQB") == "PQB")
            b["reward"] = pqb
        except Exception:
            pass
        try:
            data = json.loads(r["data_json"])
            b["txs"] = len(data.get("txs") or [])
            prod = data.get("producer") or {}
            b["sigset"] = prod.get("sigset") or prod.get("scheme") or ""
        except Exception:
            b["txs"] = 0
        out.append(b)
    return jsonify({"ok": True, "blocks": out, "total": total,
                    "limit": limit, "offset": offset})


@bp.get("/chain/headers")
def chain_headers():
    """SPV headers for light clients: hash-chained block headers with
    producer signatures and tx_root commitments. `since` is the last
    height the client has verified; `consensus` carries the writer key
    set so clients can authenticate producer signatures offline."""
    try:
        since = int(request.args.get("since", 0))
        count = min(max(int(request.args.get("count", 144)), 1), 500)
    except (TypeError, ValueError):
        since, count = 0, 144
    c = _chain()
    return jsonify({"ok": True,
                    "headers": c.headers_since(since, count),
                    "tip_height": int(_db().get_meta("tip_height")),
                    "consensus": {
                        "chain_id": config.CHAIN_ID,
                        "writer_pubkeys": sorted(config.WRITER_PUBKEYS),
                        "writer_sigset": config.WRITER_SIGSET,
                        "writer_threshold": config.WRITER_THRESHOLD,
                        "writer_sig_from": config.WRITER_SIG_FROM}})


@bp.get("/chain/block/<int:height>")
def chain_block(height):
    """Full block payload — needed by light clients to recompute the
    block hash and bind header fields (tx_root, coinbase) to it."""
    b = _chain().block_at(height)
    if b is None:
        return jsonify({"ok": False, "error": "not found"}), 404
    return jsonify({"ok": True, "block": b})


@bp.get("/tx/proof")
def tx_proof():
    """Merkle inclusion proof for a confirmed txid (SPV light clients)."""
    txid = str(request.args.get("txid", "")).strip().lower()
    if not txid or len(txid) != 64:
        return jsonify({"ok": False, "error": "txid required"}), 400
    p = _chain().tx_proof(txid)
    if p is None:
        return jsonify({"ok": False, "error": "tx not found"}), 404
    return jsonify({"ok": True, **p})


@bp.get("/epochs/current")
def epoch_current():
    c = _chain()
    e = c.current_epoch()
    s, en = c.epoch_window(e)
    miners = _db().query(
        "SELECT miner,share_count FROM epoch_shares WHERE epoch_index=?",
        (e,))
    # Miners seen within the last ~30s (10 epochs x 3s) — matches the
    # portal's 30s refresh so a miner doesn't flicker out between polls.
    recent = _db().query(
        "SELECT miner, SUM(share_count) AS shares FROM epoch_shares "
        "WHERE epoch_index BETWEEN ? AND ? GROUP BY miner",
        (max(0, e - 9), e))
    return jsonify({"ok": True, "epoch": e, "window": [s, en],
                    "active_miners": miners,
                    "recent_miners": [r["miner"] for r in recent],
                    "recent_shares": {r["miner"]: r["shares"] or 0
                                      for r in recent},
                    "recent_share_total": sum(r["shares"] or 0 for r in recent),
                    "target_bits": admin.get_int_param(_db(), "share_target_bits")
                    or config.SHARE_TARGET_BITS,
                    "seconds_left": max(0, en - int(time.time()))})


@bp.get("/market/rate")
def market_rate():
    return jsonify({"ok": True, **btc_rails.rate(_db())})


# ------------------------------------------------------------ wallets
@bp.post("/wallet/new")
@auth.verify_token
def wallet_new():
    """Generate a PQ wallet. Secret key returned ONCE; client must store it
    (optionally ML-KEM-encrypted via /wallet/kem).

    Scheme selection: explicit `sigset` in body wins; otherwise the admin
    `preferred_sigset` param; otherwise ML-DSA-65. Clients should read
    /crypto/capabilities at wallet creation and store the chosen sigset
    with the key — the tag travels with every signature, so old wallets
    keep working across scheme rotations."""
    if not _rate_limit(f"walletnew:{g.uid}", 30, 60):
        return jsonify({"ok": False, "error": "rate limited"}), 429
    body = request.get_json(force=True, silent=True) or {}
    wanted = body.get("sigset") or admin.get_param(
        _db(), "preferred_sigset") or "ML-DSA-65"
    cls = crypto.sigset_cls(wanted)
    if cls is None:
        return jsonify({"ok": False,
                        "error": f"unknown sigset (choices: "
                                 f"{sorted(crypto.SIGSETS)})"}), 400
    seed_hex = body.get("seed_hex")
    try:
        if seed_hex:
            addr, pk, sk = crypto.keygen_seeded(cls, seed_hex)
        else:
            addr, pk, sk = crypto.keygen(cls)
    except ValueError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    return jsonify({"ok": True, "address": addr, "sigset": wanted,
                    "public_key": pk, "secret_key": sk,
                    "warning": "store secret_key securely — shown once"})


@bp.post("/wallet/kem_key")
@auth.verify_token
def wallet_kem_key():
    """ML-KEM-768 encapsulation keypair for encrypting wallet secrets."""
    ek, dk = crypto.kem_keygen()
    return jsonify({"ok": True, "encapsulation_key": ek.hex(),
                    "decapsulation_key": dk.hex()})


@bp.get("/crypto/capabilities")
def crypto_capabilities():
    """Algorithm negotiation — the crypto-agility contract.

    Every signature on-chain carries a `sigset` tag and the chain dispatches
    verification per-tag. `verify_all` lists every scheme that remains valid
    for historical data — this set only ever GROWS. `preferred_sigset` is
    the hot-swap lever: it steers NEW keys/txs and can be rotated by admin
    once a new primitive ships, passes self-tests, and clients report
    readiness. Old signatures keep verifying forever — no bricking."""
    preferred = admin.get_param(_db(), "preferred_sigset") or "ML-DSA-65"
    if preferred not in crypto.SIGSETS:
        preferred = "ML-DSA-65"
    return jsonify({"ok": True,
                    "chain_id": config.CHAIN_ID,
                    "chain_name": config.CHAIN_NAME,
                    "ticker": config.TICKER,
                    "address_prefix": config.ADDRESS_PREFIX,
                    "legacy_prefix": config.LEGACY_PREFIX,
                    "hash": "sha3-256",
                    "hash_alt": ["sha3-512"],
                    "verify_all": sorted(crypto.SIGSETS.keys()),
                    "sigsets": {name: {"role": e["role"],
                                       "security_bits": e["security_bits"],
                                       "status": e["status"]}
                                for name, e in crypto.SIGSETS.items()},
                    "preferred_sigset": preferred,
                    "vault_sigset": "ML-DSA-87",
                    "kem": {"preferred": "ML-KEM-768",
                            "verify_all": sorted(crypto.KEMSETS.keys()),
                            "algorithms": {n: {"role": e["role"],
                                               "security_bits":
                                               e["security_bits"]}
                                           for n, e in
                                           crypto.KEMSETS.items()}},
                    "policy": {
                        "verify_never_deprecated": True,
                        "rotation_via": "admin param preferred_sigset",
                        "notes": "add new primitives to crypto.SIGSETS "
                                 "via software release only — no auto-"
                                 "detection; clients adopt the "
                                 "admin-preferred scheme for new keys"},
                    "coin": config.COIN,
                    "min_tx_fee": admin.get_int_param(_db(), "min_tx_fee")
                    or config.MIN_TX_FEE,
                    "fee_per_output": admin.get_int_param(
                        _db(), "fee_per_output") or config.FEE_PER_OUTPUT})


@bp.post("/wallet/sign")
@auth.verify_token
def wallet_sign():
    """Sign arbitrary bytes with a client-held ML-DSA secret key.

    Browsers have no PQ primitives, so signing is server-assisted: the
    caller sends {secret_key, sigset, message_hex}; we return the FIPS 204
    deterministic signature. The key transits TLS only for this call —
    the chain still verifies everything, so a malicious/compromised signer
    can only produce invalid txs, never forge valid ones."""
    ip = _client_ip()
    if not _rate_limit(f"sign:{ip}:{g.uid}", 60, 60):
        return jsonify({"ok": False, "error": "rate limited"}), 429
    body = request.get_json(force=True)
    sk_hex = body.get("secret_key", "")
    msg_hex = body.get("message_hex", "")
    sigset_name = body.get("sigset", "ML-DSA-65")
    sigset = crypto.sigset_cls(sigset_name)
    if sigset is None:
        return jsonify({"ok": False,
                        "error": f"unknown sigset (choices: "
                                 f"{sorted(crypto.SIGSETS)})"}), 400
    try:
        sk = bytes.fromhex(sk_hex)
        msg = bytes.fromhex(msg_hex)
    except Exception:
        return jsonify({"ok": False, "error": "bad hex"}), 400
    if not sk or not msg or len(msg) > 1_000_000:
        return jsonify({"ok": False, "error": "empty/oversized input"}), 400
    try:
        sig = crypto.sign(sigset, sk_hex, msg)
    except Exception:
        return jsonify({"ok": False,
                        "error": "signing failed (key/scheme mismatch?)"}), 400
    return jsonify({"ok": True, "sigset": sigset_name, "signature": sig})


@bp.post("/wallet/register")
@auth.verify_token
def wallet_register():
    """Bind address -> firebase uid. Requires a proof-of-ownership
    signature over 'pqbit-register:<address>' so nobody can front-run
    and squat someone else's address (which would block their Stripe
    credits and wallet binding)."""
    if not _rate_limit(f"wreg:{g.uid}", 30, 60):
        return jsonify({"ok": False, "error": "rate limited"}), 429
    body = request.get_json(force=True)
    addr, pk = body.get("address"), body.get("public_key")
    if not addr or not pk:
        return jsonify({"ok": False, "error": "address+public_key required"}), 400
    if not crypto.is_address(addr):
        return jsonify({"ok": False, "error": "bad address"}), 400
    try:
        pk_bytes = bytes.fromhex(pk)
    except Exception:
        return jsonify({"ok": False, "error": "bad pubkey hex"}), 400
    # the pubkey must actually derive the claimed address
    if crypto.address_from_pubkey(pk_bytes) != addr:
        return jsonify({"ok": False,
                        "error": "pubkey does not match address"}), 400
    # proof of ownership: ML-DSA sig over the register challenge
    sigset = crypto.sigset_cls(body.get("sigset", "ML-DSA-65"))
    sig_hex = body.get("signature", "")
    if sigset is None or not sig_hex:
        return jsonify({"ok": False,
                        "error": "signature proof required"}), 400
    msg = f"pqbit-register:{addr}".encode()
    if not crypto.verify(sigset, pk, msg, sig_hex):
        return jsonify({"ok": False, "error": "bad ownership proof"}), 400
    db = _db()
    if db.get_setting(f"addr_owner:{addr}") not in (None, g.uid):
        return jsonify({"ok": False, "error": "address already registered"}), 409
    db.set_setting(f"addr_owner:{addr}", g.uid)
    db.set_setting(f"user_addr:{g.uid}", addr)
    db.set_setting(f"user_pub:{addr}", pk)
    _event("wallet_register", addr)
    return jsonify({"ok": True, "address": addr})


@bp.get("/wallet/me")
@auth.verify_token
def wallet_me():
    db = _db()
    addr = _user_addr(db, g.uid)
    if not addr:
        return jsonify({"ok": True, "address": None})
    c = _chain()
    asset = request.args.get("asset", "PQB")
    if asset not in ("PQB", "RHD"):
        return jsonify({"ok": False, "error": "bad asset"}), 400
    # amounts as STRINGS: 12-decimal base units exceed JS safe-int;
    # clients parse with BigInt and send them back verbatim
    return jsonify({"ok": True, "address": addr,
                    "balances": {
                        "PQB": _coin(c.balance(addr, "PQB")),
                        "RHD": _coin(c.balance(addr, "RHD"))},
                    "utxos": [{**u, "amount": str(u["amount"])}
                              for u in c.utxos_of(addr, asset)]})


@bp.get("/wallet/<address>/balance")
def wallet_balance(address):
    if not crypto.is_address(address):
        return jsonify({"ok": False, "error": "bad address"}), 400
    asset = request.args.get("asset", "PQB")
    if asset not in ("PQB", "RHD"):
        return jsonify({"ok": False, "error": "bad asset"}), 400
    c = _chain()
    return jsonify({"ok": True, "address": address,
                    "PQB": _coin(c.balance(address, "PQB")),
                    "RHD": _coin(c.balance(address, "RHD")),
                    "utxos": [{**u, "amount": str(u["amount"])}
                              for u in c.utxos_of(address, asset)]})


# ------------------------------------------------------------ txs
@bp.post("/tx/send")
@auth.verify_token
def tx_send():
    ip = _client_ip()
    if not _rate_limit(f"tx:{ip}:{g.uid}", 30, 60):
        return jsonify({"ok": False, "error": "rate limited"}), 429
    tx = request.get_json(force=True)
    res = _chain().accept_tx(tx)
    if res.get("ok"):
        _event("tx", res["txid"], res.get("fee"))
        _follower_forward("/api/pqbit/p2p/tx", {"tx": tx})
    return jsonify(res), (200 if res.get("ok") else 400)


_RICHLIST_CACHE = {"ts": 0.0, "data": None}


@bp.get("/richlist")
def richlist():
    """Top addresses by unspent balance. Aggregated in Python — SQLite
    SUM(int64) would overflow (issued supply exceeds int64 by design).
    15s cache: each call scans the full UTXO set (~14k rows)."""
    try:
        limit = min(max(int(request.args.get("limit", 25)), 1), 100)
        asset = str(request.args.get("asset", "PQB")).upper()
    except (TypeError, ValueError):
        limit, asset = 25, "PQB"
    if asset not in ("PQB", "RHD"):
        return jsonify({"ok": False, "error": "asset must be PQB or RHD"}), 400
    now = time.time()
    if (_RICHLIST_CACHE["data"] and _RICHLIST_CACHE["data"]["asset"] == asset
            and now - _RICHLIST_CACHE["ts"] < 15):
        cached = _RICHLIST_CACHE["data"]
        return jsonify({"ok": True, "asset": asset,
                        "addresses": cached["addresses"][:limit],
                        "total_addresses": cached["total_addresses"],
                        "total_utxos": cached["total_utxos"]})
    agg = {}
    n_utxos = 0
    for r in _db().query(
            "SELECT owner,amount FROM utxos WHERE spent=0 AND asset=?",
            (asset,)):
        n_utxos += 1
        agg[r["owner"]] = agg.get(r["owner"], 0) + int(r["amount"])
    top = sorted(agg.items(), key=lambda kv: -kv[1])[:100]
    _RICHLIST_CACHE["ts"] = now
    _RICHLIST_CACHE["data"] = {
        "asset": asset,
        "addresses": [{"owner": o, "balance": b} for o, b in top],
        "total_addresses": len(agg),
        "total_utxos": n_utxos}
    return jsonify({"ok": True, "asset": asset,
                    "addresses": _RICHLIST_CACHE["data"]["addresses"][:limit],
                    "total_addresses": len(agg),
                    "total_utxos": n_utxos})


@bp.get("/address/<address>")
def address_detail(address):
    """Explorer address view: balances, unspent outputs, multisig
    registration, and bounded confirmed-tx history."""
    if not crypto.is_address(address):
        return jsonify({"ok": False, "error": "bad address"}), 400
    addr = crypto.canonical_address(address) or address
    db, chain = _db(), _chain()
    ms = db.query_one(
        "SELECT address,threshold,pubkeys FROM multisig_scripts "
        "WHERE address=?", (addr,))
    utxos = []
    for asset in ("PQB", "RHD"):
        for u in chain.utxos_of(addr, asset):
            utxos.append({"txid": u["txid"], "vout": u["vout"],
                          "amount": u["amount"], "asset": asset,
                          "height": u["height"]})
    utxos.sort(key=lambda u: -u["height"])
    utxo_total = len(utxos)
    utxos = utxos[:500]
    # History: outputs paying this address (bounded scan) plus confirmed
    # spends of its UTXOs (spent_by -> spending txid).
    txids = set()
    for r in db.query("SELECT txid,data_json FROM txs "
                      "ORDER BY height DESC LIMIT 500"):
        try:
            d = json.loads(r["data_json"])
        except Exception:
            continue
        for o in d.get("outputs") or []:
            if o.get("owner") == addr:
                txids.add(r["txid"])
                break
    spent_rows = db.query(
        "SELECT DISTINCT spent_by AS txid FROM utxos "
        "WHERE owner=? AND spent=1 AND spent_by IN "
        "(SELECT txid FROM txs)", (addr,))
    for r in spent_rows:
        txids.add(r["txid"])
    # SQLite caps bound variables (~999) — keep the IN() list well under
    txids = set(list(txids)[:400])
    hist = []
    if txids:
        q = ",".join("?" for _ in txids)
        for r in db.query(
                f"SELECT txid,height,timestamp,data_json FROM txs "
                f"WHERE txid IN ({q}) ORDER BY height DESC LIMIT 200",
                tuple(txids)):
            try:
                d = json.loads(r["data_json"])
            except Exception:
                continue
            sent = sum(int(o.get("amount", 0)) for o in
                       (d.get("outputs") or [])
                       if o.get("owner") != addr)
            recv = sum(int(o.get("amount", 0)) for o in
                       (d.get("outputs") or [])
                       if o.get("owner") == addr)
            hist.append({"txid": r["txid"], "height": r["height"],
                         "timestamp": r["timestamp"],
                         "received": recv, "sent": sent,
                         "assets": sorted({o.get("asset", "PQB")
                                           for o in
                                           (d.get("outputs") or [])})})
    return jsonify({"ok": True, "address": addr,
                    "balances": {"PQB": chain.balance(addr, "PQB"),
                                 "RHD": chain.balance(addr, "RHD")},
                    "multisig": ({"threshold": ms["threshold"],
                                  "pubkeys": json.loads(ms["pubkeys"])}
                                 if ms else None),
                    "utxos": utxos, "utxo_total": utxo_total,
                    "history": hist[:200], "history_total": len(hist)})


@bp.get("/tx/<txid>")
def tx_get(txid):
    row = _db().query_one("SELECT * FROM txs WHERE txid=?", (txid,))
    if not row:
        return jsonify({"ok": False, "error": "not found"}), 404
    out = dict(row)
    try:
        raw = json.loads(out.get("data_json") or "{}")
    except Exception:
        raw = {}
    # annotate each output with its current UTXO spend state so the UI
    # can render UNSPENT/SPENT badges without extra lookups
    spent = {r["vout"]: r for r in _db().query(
        "SELECT vout,spent,spent_by FROM utxos WHERE txid=?", (txid,))}
    for i, o in enumerate(raw.get("outputs") or []):
        st = spent.get(i)
        o["spent"] = bool(st and st["spent"])
        o["spent_by"] = st["spent_by"] if st else None
    out["tx"] = raw
    return jsonify({"ok": True, "tx": out})


@bp.get("/mempool")
def mempool():
    rows = _db().query("SELECT txid,ts FROM mempool ORDER BY ts DESC LIMIT 100")
    return jsonify({"ok": True, "txs": rows})


# ------------------------------------------------------------ mining (PoP)
# Per-IP distinct-miner cap per epoch — in-memory is fine (epochs are 3s;
# state older than ~3 epochs is irrelevant). Stops one machine farming
# the pot across many addresses; VPNs/NAT are accepted bypasses.
_SHARE_IP_MINERS = {}


def _relay_mac(miner: str, nonce: int) -> str:
    """HMAC proving a share arrived via a mesh peer (not a client
    forging '_relay' to dodge the per-IP miner cap)."""
    return hmac.new(config.MESH_SECRET.encode(),
                    crypto.canonical({"relay": 1, "m": miner,
                                      "n": int(nonce)}),
                    hashlib.sha3_256).hexdigest()


def _relay_mac_ok(miner: str, nonce: int, mac) -> bool:
    if not isinstance(mac, str):
        return False
    return hmac.compare_digest(_relay_mac(miner, nonce), mac)


def _sign_relay(miner: str, nonce: int):
    """-> relay MAC for forwarding, or None when no mesh secret."""
    if not config.MESH_SECRET:
        return None
    try:
        return _relay_mac(miner, nonce)
    except Exception:
        return None


@bp.post("/mining/share")
def mining_share():
    """Submit a PoP share. No auth needed to mine (payouts go to the
    miner address); rate-limit by share target difficulty."""
    ip = _client_ip()
    if not _rate_limit(f"share:{ip}", 240, 60):     # 4/s sustained per IP
        return jsonify({"ok": False, "error": "rate limited"}), 429
    body = request.get_json(force=True)
    miner, nonce = body.get("miner"), body.get("nonce")
    if miner is None or nonce is None:
        return jsonify({"ok": False, "error": "miner+nonce required"}), 400
    try:
        nonce = int(nonce)
    except Exception:
        return jsonify({"ok": False, "error": "nonce must be int"}), 400
    miner = str(miner)
    epoch = _chain().current_epoch()
    # '_relay' is client-controlled — a direct client could set it to
    # dodge the per-IP miner cap and sybil unlimited miner addresses.
    # In mesh mode a relay claim only counts with a valid HMAC under
    # PQBIT_MESH_SECRET (the shared mesh credential every node holds);
    # without it the share is treated as a direct submission — normal
    # cap applies and it is re-forwarded WITH a valid MAC.
    relay_claim = bool(body.get("_relay"))
    is_relay = False
    if relay_claim:
        if config.MESH:
            if config.MESH_SECRET:
                is_relay = _relay_mac_ok(miner, nonce,
                                         body.get("_relay_mac"))
        else:
            # legacy follower relay: the _relay flag alone is
            # client-forgeable, so it only counts when the caller also
            # presents the shared node token (sent by _follower_forward;
            # never exposed to API clients). Without it the share is a
            # direct submission — the per-IP miner cap applies.
            tok = config.NODE_TOKEN
            is_relay = bool(tok) and hmac.compare_digest(
                str(request.headers.get("X-Node-Token", "")), str(tok))
    for e in [k for k in _SHARE_IP_MINERS if k < epoch - 2]:
        _SHARE_IP_MINERS.pop(e, None)
    seen = _SHARE_IP_MINERS.setdefault(epoch, {}).setdefault(ip, set())
    # relayed shares arrive from mesh peers, not the miner — the per-IP
    # miner cap must not apply or a busy relay would drop valid shares
    if not is_relay and miner not in seen \
            and len(seen) >= config.MAX_MINERS_PER_IP_PER_EPOCH:
        return jsonify({"ok": False,
                        "error": "too many miner addresses from this IP"}), 429
    res = _chain().submit_share(miner, nonce)
    if res.get("ok"):
        seen.add(miner)
    # non-writer nodes don't settle — relay the share to every
    # writer-eligible peer so whichever node wins this epoch's lease
    # already holds the complete share set (epoch-derived rotation means
    # the winner varies; shares must not be stranded on a non-winner).
    # '_relay' marks forwarded shares so peers don't re-gossip them.
    if not is_relay and (config.MESH or config.ROLE == "follower"):
        payload = {"miner": miner, "nonce": nonce}
        if config.MESH:
            payload["_relay"] = True
            mac = _sign_relay(miner, nonce)
            if mac:
                payload["_relay_mac"] = mac
        _follower_forward("/api/pqbit/mining/share", payload,
                          epoch=epoch, all_eligible=config.MESH)
    return jsonify(res)


@bp.get("/mining/stats")
def mining_stats():
    c = _chain()
    e = c.current_epoch()
    miners = _db().query(
        "SELECT miner,share_count FROM epoch_shares WHERE epoch_index=?",
        (e,))
    recent = _db().query(
        "SELECT epoch_index,COUNT(DISTINCT miner) miners,"
        "SUM(share_count) shares FROM epoch_shares "
        "WHERE epoch_index>=? GROUP BY epoch_index ORDER BY epoch_index DESC "
        "LIMIT 20", (max(0, e - 500),))
    # Attach the epoch pot (PQB coins) from the settlement block's coinbase
    for r in recent:
        blk = _db().query_one(
            "SELECT coinbase_json FROM blocks WHERE epoch_index=?",
            (r["epoch_index"],))
        pot = None
        if blk:
            try:
                pot = json.loads(blk["coinbase_json"]).get("epoch_pot")
            except Exception:
                pot = None
        r["reward"] = (pot / config.COIN
                       if isinstance(pot, int) else None)
    pool_pending = _db().query_one(
        "SELECT COALESCE(SUM(amount),0) s FROM pending_payouts"
        " WHERE asset=?", (config.ASSET_PQB,))["s"]
    return jsonify({"ok": True, "epoch": e, "miners_now": miners,
                    "recent": recent,
                    "epoch_seconds": config.EPOCH_SECONDS,
                    "target_bits": admin.get_int_param(
                        _db(), "share_target_bits")
                    or config.SHARE_TARGET_BITS,
                    "pool_balance": pool_pending / config.COIN})


# ------------------------------------------------------------ multisig
@bp.post("/multisig/register")
@auth.verify_token
def multisig_register():
    """Register an M-of-N PQ multisig script.
    body: {threshold: int, pubkeys: [hex pubkey, ...]}
    Returns the deterministic script address — send PQB to it like any
    address; spends need `threshold` valid ML-DSA sigs (see tx cosigners).
    """
    if not _rate_limit(f"msigreg:{g.uid}", 20, 3600):
        return jsonify({"ok": False, "error": "rate limited"}), 429
    body = request.get_json(silent=True) or {}
    try:
        threshold = int(body.get("threshold"))
        pks = [str(p).strip().lower() for p in body.get("pubkeys", [])]
    except Exception:
        return jsonify({"ok": False, "error": "bad request"}), 400
    if not (2 <= len(pks) <= 15) or not (1 <= threshold <= len(pks)):
        return jsonify({"ok": False,
                        "error": "need 2-15 pubkeys and 1<=threshold<=n"}), 400
    try:
        pk_bytes = [bytes.fromhex(p) for p in pks]
    except ValueError:
        return jsonify({"ok": False, "error": "pubkeys must be hex"}), 400
    if any(not (100 < len(b) < 20000) for b in pk_bytes):
        return jsonify({"ok": False, "error": "implausible pubkey size"}), 400
    if len(set(pks)) != len(pks):
        return jsonify({"ok": False, "error": "duplicate pubkey"}), 400
    addr = crypto.address_from_pubkeys(pk_bytes, threshold)
    signer_addrs = sorted({crypto.address_from_pubkey(b) for b in pk_bytes})
    db = _db()
    existing = db.query_one(
        "SELECT * FROM multisig_scripts WHERE address=?", (addr,))
    if not existing:
        db.execute(
            "INSERT INTO multisig_scripts(address,threshold,pubkeys,"
            "signer_addrs,created_ts) VALUES(?,?,?,?,?)",
            (addr, threshold, json.dumps(pks),
             json.dumps(signer_addrs), int(time.time())))
    return jsonify({"ok": True, "address": addr, "threshold": threshold,
                    "signers": len(pks),
                    "signer_addresses": signer_addrs})


@bp.get("/multisig/<address>")
def multisig_info(address):
    row = _db().query_one(
        "SELECT * FROM multisig_scripts WHERE address=?", (address,))
    if not row:
        return jsonify({"ok": False, "error": "not a registered multisig"}), 404
    return jsonify({"ok": True, "address": row["address"],
                    "threshold": row["threshold"],
                    "pubkeys": json.loads(row["pubkeys"]),
                    "signer_addresses": json.loads(row["signer_addrs"])})


# ------------------------------------------------------------ economy
@bp.post("/rhodium/checkout")
@auth.verify_token
def rhd_checkout():
    # IP+uid: uid-only keys are farmable (Firebase signup is open) —
    # each new account would mint fresh Stripe checkout sessions
    if not _rate_limit(f"rhdco:{_client_ip()}:{g.uid}", 10, 60):
        return jsonify({"ok": False, "error": "rate limited"}), 429
    body = request.get_json(silent=True) or {}
    try:
        qty = int(body.get("quantity", 1))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "bad quantity"}), 400
    res = stripe_pay.create_rhd_checkout(g.uid, g.user_email or "", qty)
    return jsonify(res), (200 if res.get("ok") else 400)


@bp.post("/pqb/checkout")
@auth.verify_token
def pqb_checkout():
    if not _rate_limit(f"pqbco:{_client_ip()}:{g.uid}", 10, 60):
        return jsonify({"ok": False, "error": "rate limited"}), 429
    body = request.get_json(silent=True) or {}
    try:
        usd = float(body.get("usd", 0))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "bad usd amount"}), 400
    if not (0.01 <= usd <= 100_000):
        return jsonify({"ok": False,
                        "error": "usd must be 0.01..100000"}), 400
    db = _db()
    # RHD voucher credit: auto-applied as a discount. Deducted ATOMICALLY
    # (CAS on the stored balance) so concurrent checkouts can't both
    # spend the same credit, and restored if the Stripe session fails
    # or expires unpaid. Credit lives under redeem.CREDIT_KEY — a
    # previous bug wrote "credit:{uid}" while reads used "rhd_credit:",
    # which made voucher credit reusable forever.
    credit = redeem.credit_cents(db, g.uid)
    usd_cents = int(round(usd * 100))
    if credit >= 100 and credit >= usd_cents:
        # fully covered — pay PQB directly from Treasury, no Stripe needed
        pqb_units = int((usd / stripe_pay.pqb_sale_price()) * config.COIN)
        # same ceiling as create_pqb_checkout: the minted amount must fit
        # a SQLite INTEGER UTXO — beyond it the send fails honestly but
        # with a confusing error; reject with the real limit instead
        if pqb_units > config.DB_SAFE_MAX:
            return jsonify({"ok": False,
                            "error": f"amount too large — max "
                                     f"{config.DB_SAFE_MAX // config.COIN:,} "
                                     f"PQB per purchase"}), 400
        addr = _user_addr(db, g.uid)
        if not addr:
            return jsonify({"ok": False,
                            "error": "register a wallet first"}), 400
        if not redeem.try_spend_credit(db, g.uid, usd_cents):
            return jsonify({"ok": False,
                            "error": "credit balance changed — retry"}), 409
        res = admin_send.send(db, _chain(), "Treasury", addr, pqb_units,
                              config.ASSET_PQB)
        if not res.get("ok"):
            redeem.restore_credit_cents(db, g.uid, usd_cents)
            return jsonify({"ok": False,
                            "error": f"treasury payout failed: "
                                     f"{res.get('error')}"}), 502
        db.execute("INSERT INTO events(kind,ref,amount,ts)"
                   " VALUES('credit_spend',?,?,?)",
                   (res.get("txid"), pqb_units, int(time.time())))
        return jsonify({"ok": True, "paid_by": "credit",
                        "pqb": pqb_units / config.COIN,
                        "credit_left": (credit - usd_cents) / 100})
    use_credit = min(credit, usd_cents - 100) if usd_cents > 100 else 0
    if use_credit > 0 and not redeem.try_spend_credit(db, g.uid,
                                                    use_credit):
        return jsonify({"ok": False,
                        "error": "credit balance changed — retry"}), 409
    res = stripe_pay.create_pqb_checkout(g.uid, g.user_email or "", usd,
                                         credit_cents=use_credit)
    if use_credit > 0:
        if res.get("ok"):
            db.execute("INSERT INTO events(kind,ref,amount,ts)"
                       " VALUES('credit_spend',?,?,?)",
                       (res.get("session"), use_credit, int(time.time())))
        else:
            # session never created — don't strand the user's credit
            redeem.restore_credit_cents(db, g.uid, use_credit)
    return jsonify(res), (200 if res.get("ok") else 400)


@bp.get("/rhd/info")
@auth.optional_token
def rhd_info():
    """Burn address + redemption mode + caller's credit balance."""
    db = _db()
    uid = getattr(g, "uid", None)
    return jsonify({
        "ok": True,
        "burn_address": redeem.burn_address(db),
        "onchain_redeem": config.RHD_ONCHAIN_REDEEM,
        "rhd_price_usd": stripe_pay.rhd_price_usd(),
        "pqb_usd_price": stripe_pay.pqb_usd_price(),
        "credit_cents": redeem.credit_cents(db, uid) if uid else 0,
        "instructions": "send ALL your RHD to burn_address via /tx/send "
                        "(fee-exempt), wait for confirmation, then "
                        "POST /rhd/redeem {txid}"})


@bp.post("/rhd/redeem")
@auth.verify_token
def rhd_redeem():
    """Redeem a confirmed RHD burn tx for $5/RHD of PQB value."""
    if not _rate_limit(f"redeem:{g.uid}", 20, 60):
        return jsonify({"ok": False, "error": "rate limited"}), 429
    body = request.get_json(force=True)
    return jsonify(redeem.handle_redeem(
        _db(), _chain(), g.uid, body.get("txid", "")))


@bp.post("/stripe/webhook")
def stripe_webhook():
    payload = request.get_data()
    sig = request.headers.get("Stripe-Signature", "")
    res, code = stripe_pay.handle_webhook(payload, sig, _chain(), _db())
    return jsonify(res), code


# ──────────────────────────────────────────────────────────────────────
# P2P Marketplace — user-to-user PQB/RHD listings with 3.301 % tax
# ──────────────────────────────────────────────────────────────────────
# Tax flow:
#   buyer pays gross USD via Stripe
#   3.301 % → Treasury (platform revenue, funds PQB/Stripe operations)
#   96.699 % → seller net (recorded as payout obligation in events table)
#   buyer receives full asset amount on-chain from Treasury escrow
# ──────────────────────────────────────────────────────────────────────

from . import marketplace as _mkt


@bp.get("/market/listings")
def market_listings():
    """Public: list open (or filtered) P2P listings.
    ?asset=PQB|RHD  ?limit=50  ?offset=0  ?status=open
    """
    asset  = request.args.get("asset")
    status = request.args.get("status", "open")
    # public browse is for completed market states only — 'funding' /
    # 'reserved' listings expose seller addresses + amounts mid-flight
    if status not in ("open", "sold"):
        status = "open"
    try:
        limit  = min(int(request.args.get("limit",  50)), 200)
        offset = max(0, int(request.args.get("offset", 0)))
    except (TypeError, ValueError):
        limit, offset = 50, 0
    sort   = request.args.get("sort", "official")
    if sort not in ("official", "price", "newest"):
        sort = "official"
    rows = _mkt.get_listings(_db(), asset=asset, status=status,
                             limit=limit, offset=offset, sort=sort)
    return jsonify({"ok": True, "listings": rows, "sort": sort,
                    "tax_rate_pct": 3.301, "count": len(rows)})


@bp.get("/market/listing/<lid>")
def market_listing_get(lid):
    """Public: single listing detail."""
    row = _mkt.get_listing(_db(), lid)
    if not row:
        return jsonify({"ok": False, "error": "not found"}), 404
    return jsonify({"ok": True, "listing": row})


@bp.post("/market/list")
@auth.verify_token
def market_list():
    """Create a P2P listing.

    body: { asset: "PQB"|"RHD", amount: <coins float or base_units int>,
            price_usd: <float> }
    """
    body   = request.get_json(force=True, silent=True) or {}
    if not _rate_limit(f"mktlist:{g.uid}", 30, 3600):
        return jsonify({"ok": False, "error": "rate limited"}), 429
    asset  = str(body.get("asset", "PQB")).upper()
    try:
        import math as _math
        price_usd = float(body.get("price_usd", 0))
        if not _math.isfinite(price_usd):
            raise ValueError("non-finite")
        # Accept either human coins ("amount": 1.5) or base units
        # ("amount_units"). Decimal(str()) rejects NaN/Infinity payloads.
        if body.get("amount_units") is not None:
            amount_units = int(body["amount_units"])
        else:
            from decimal import Decimal, InvalidOperation
            amount_units = int(
                (Decimal(str(body.get("amount", 0))) *
                 Decimal(config.COIN)).to_integral_value())
    except (TypeError, ValueError, InvalidOperation, OverflowError):
        return jsonify({"ok": False, "error": "bad amount or price"}), 400

    addr = _user_addr(_db(), g.uid)
    if not addr:
        return jsonify({"ok": False,
                        "error": "register a wallet first"}), 400

    res = _mkt.create_listing(_db(), _chain(), g.uid, addr,
                              asset, amount_units, price_usd)
    return jsonify(res), (200 if res.get("ok") else 400)


@bp.delete("/market/listing/<lid>")
@auth.verify_token
def market_cancel(lid):
    """Cancel your own listing (funding = free, open = auto-refund)."""
    if not _rate_limit(f"mktcancel:{g.uid}", 60, 3600):
        return jsonify({"ok": False, "error": "rate limited"}), 429
    res = _mkt.cancel_listing(_db(), _chain(), g.uid, lid)
    return jsonify(res), (200 if res.get("ok") else 400)


@bp.post("/market/buy/<lid>")
@auth.verify_token
def market_buy(lid):
    """Initiate purchase of a listing.

    Returns a Stripe checkout URL (buyer pays gross, 3.301 % tax applied
    platform-side on webhook confirmation).
    body: { buyer_addr: "PQB..." }  — address to receive the coins
    """
    if not _rate_limit(f"mktbuy:{_client_ip()}:{g.uid}", 10, 60):
        return jsonify({"ok": False, "error": "rate limited"}), 429
    body       = request.get_json(force=True, silent=True) or {}
    buyer_addr = body.get("buyer_addr", "").strip()

    db = _db()

    # Allow buyer_addr fallback to registered wallet
    if not buyer_addr:
        buyer_addr = _user_addr(db, g.uid) or ""
    if not buyer_addr:
        return jsonify({"ok": False,
                        "error": "provide buyer_addr or register a wallet"}), 400
    if not crypto.is_address(buyer_addr):
        return jsonify({"ok": False, "error": "bad buyer address"}), 400

    listing = _mkt.get_listing(db, lid)
    if not listing:
        return jsonify({"ok": False, "error": "listing not found"}), 404
    # Only funded ('open') listings are buyable — 'funding' listings
    # haven't deposited to escrow yet.  get_listing returns any status,
    # so enforce here explicitly.
    if listing["status"] != "open":
        return jsonify({"ok": False,
                        "error": f"listing is {listing['status']} — unavailable"}), 409
    if listing["seller_uid"] == g.uid:
        return jsonify({"ok": False,
                        "error": "you cannot buy your own listing"}), 400

    # Create Stripe checkout for the full (gross) price
    res = stripe_pay.create_marketplace_checkout(
        buyer_uid   = g.uid,
        buyer_email = g.user_email or "",
        buyer_addr  = buyer_addr,
        listing_id  = lid,
        price_usd   = listing["price_usd"],
        asset       = listing["asset"],
        amount_coin = listing["amount_coin"],
    )
    if not res.get("ok"):
        return jsonify(res), 400

    # Reserve the listing so no other buyer can grab it
    reserve_res = _mkt.reserve_listing(
        db, lid, g.uid, buyer_addr, res["session"])
    if not reserve_res.get("ok"):
        # Race: someone else reserved it between our check and now — cancel
        # the just-created Stripe session and return the conflict error
        try:
            import stripe as _stripe
            _stripe.checkout.Session.expire(res["session"])
        except Exception:
            pass
        return jsonify(reserve_res), 409

    return jsonify({
        "ok":          True,
        "checkoutUrl": res["checkoutUrl"],
        "session":     res["session"],
        "listing_id":  lid,
        "gross_usd":   listing["price_usd"],
        "tax_usd":     listing["tax_usd"],
        "seller_net":  listing["seller_net_usd"],
        "tax_rate_pct": 3.301,
        "note": ("You pay the full price. 3.301 % goes to the platform; "
                 "96.699 % to the seller. Coins delivered on payment confirmation."),
    })


@bp.get("/market/my/listings")
@auth.verify_token
def market_my_listings():
    """All listings (any status) posted by the signed-in user."""
    rows = _mkt.get_my_listings(_db(), g.uid)
    return jsonify({"ok": True, "listings": rows})


@bp.get("/market/my/purchases")
@auth.verify_token
def market_my_purchases():
    """Completed purchases made by the signed-in user."""
    rows = _mkt.get_my_purchases(_db(), g.uid)
    return jsonify({"ok": True, "purchases": rows})


@bp.get("/market/stats")
def market_stats_public():
    """Public platform stats: open listings, total volume, tax revenue."""
    return jsonify({"ok": True, **_mkt.get_sales_stats(_db())})


@bp.get("/market/price")
def market_price_suggested():
    """Bonding-curve suggested price for PQB and RHD.
    Rises with 30-day volume, decays back toward oracle floor when stale.
    Advisory only — sellers set their own price.
    """
    asset  = request.args.get("asset", "PQB").upper()
    oracle = stripe_pay.pqb_usd_price()
    data   = _mkt.suggested_price(_db(), oracle, asset)
    # Live market price: windowed VWAP of recent sales, floored at the
    # oracle (starting) price. Advisory feed — consensus never reads it.
    data["market"] = _mkt.market_price(_db(), asset, oracle)
    return jsonify({"ok": True, "asset": asset, **data})


@bp.get("/btc/rate")
def btc_rate():
    return jsonify({"ok": True, **btc_rails.rate(_db())})


@bp.get("/btc/deposit")
def btc_deposit():
    return jsonify({"ok": True,
                    "treasury": btc_rails.treasury_address(_db()),
                    "memo_format": "pqbc:<your-PQB-address>",
                    "confirmations": config.BTC_CONFIRMATIONS_REQUIRED})


@bp.get("/btc/donation")
def btc_donation():
    """Public donation address + running totals — kept separate from
    the purchase treasury so the two books never commingle."""
    db = _db()
    totals = db.query_one(
        "SELECT COUNT(*) c, COALESCE(SUM(amount_sat),0) sats "
        "FROM btc_deposits WHERE status='donated'")
    flagged = db.query_one(
        "SELECT COUNT(*) c, COALESCE(SUM(amount_sat),0) sats "
        "FROM btc_deposits WHERE status='reorg_suspect' "
        "AND credit_addr IS NULL")
    return jsonify({"ok": True,
                    "donation_address": btc_rails.donation_address(db),
                    "count": totals["c"], "total_sats": totals["sats"],
                    "flagged": flagged["c"],
                    "confirmations": config.BTC_CONFIRMATIONS_REQUIRED})


@bp.post("/btc/quote")
def btc_quote():
    ip = _client_ip()
    if not _rate_limit(f"btcq:{ip}", 30, 60):
        return jsonify({"ok": False, "error": "rate limited"}), 429
    body = request.get_json(force=True)
    try:
        sat = int(body.get("satoshis", 0))
    except Exception:
        sat = 0
    if sat <= 0 or sat > 21_000_000 * 100_000_000:
        return jsonify({"ok": False, "error": "satoshis out of range"}), 400
    return jsonify(btc_rails.quote_btc_to_pqb(_db(), sat))


@bp.post("/btc/scan")
@auth.verify_token
def btc_scan():
    """Trigger a deposit scan (also runs on interval in app factory).
    Each call hits the external mempool API — cap per-user so one
    account can't amplify requests into an upstream IP ban."""
    if not _rate_limit(f"btcscan:{g.uid}", 6, 60):
        return jsonify({"ok": False, "error": "rate limited"}), 429
    return jsonify(btc_rails.scan_deposits(_db(), _chain()))


@bp.post("/btc/intent")
@auth.verify_token
def btc_intent():
    """Register a memo-less BTC deposit intent.
    body: {satoshis: <int>} — credits the caller's registered wallet
    when a treasury deposit of exactly that many sats confirms."""
    if not _rate_limit(f"btcintent:{g.uid}", 10, 3600):
        return jsonify({"ok": False, "error": "rate limited"}), 429
    body = request.get_json(force=True, silent=True) or {}
    try:
        sat = int(body.get("satoshis", 0))
    except Exception:
        sat = 0
    addr = _user_addr(_db(), g.uid)
    if not addr:
        return jsonify({"ok": False,
                        "error": "register a wallet first"}), 400
    res = btc_rails.create_intent(_db(), g.uid, addr, sat)
    return jsonify(res), (200 if res.get("ok") else 400)


@bp.get("/btc/intents")
@auth.verify_token
def btc_intents():
    """The caller's recent BTC deposit intents + match status."""
    return jsonify({"ok": True,
                    "intents": btc_rails.list_my_intents(_db(), g.uid)})


@bp.post("/rhd/btc-intent")
@auth.verify_token
def rhd_btc_intent():
    """Buy RHD vouchers with BTC.
    body: {quantity: int} — creates a deposit intent priced in BTC at the
    live oracle; the scanner pays out RHD (not PQB) when the exact-sat
    treasury deposit confirms."""
    if not _rate_limit(f"rhdbtc:{g.uid}", 10, 3600):
        return jsonify({"ok": False, "error": "rate limited"}), 429
    body = request.get_json(force=True, silent=True) or {}
    try:
        qty = int(body.get("quantity", 1))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "bad quantity"}), 400
    if qty < 1 or qty > 100:
        return jsonify({"ok": False, "error": "quantity must be 1-100"}), 400
    usd = qty * stripe_pay.rhd_price_usd()
    sat = btc_rails.usd_to_satoshis(usd)
    if not sat:
        return jsonify({"ok": False,
                        "error": "BTC oracle unavailable — try again"}), 503
    addr = _user_addr(_db(), g.uid)
    if not addr:
        return jsonify({"ok": False,
                        "error": "register a wallet first"}), 400
    res = btc_rails.create_intent(_db(), g.uid, addr, sat,
                                  kind="rhd", qty=qty)
    if res.get("ok"):
        res["rhd"] = qty
        res["usd"] = round(usd, 2)
    return jsonify(res), (200 if res.get("ok") else 400)


@bp.post("/market/buy-btc/<lid>")
@auth.verify_token
def market_buy_btc(lid):
    """Buy a marketplace listing with BTC.
    Reserves the listing and creates a deposit intent for the exact BTC
    amount; when it confirms, the scanner settles the escrow sale
    (escrow vault -> buyer) exactly like a Stripe-funded purchase."""
    if not _rate_limit(f"mktbuybtc:{_client_ip()}:{g.uid}", 10, 60):
        return jsonify({"ok": False, "error": "rate limited"}), 429
    body = request.get_json(force=True, silent=True) or {}
    buyer_addr = (body.get("buyer_addr") or "").strip() \
        or _user_addr(_db(), g.uid) or ""
    if not buyer_addr:
        return jsonify({"ok": False,
                        "error": "provide buyer_addr or register a wallet"}), 400
    if not crypto.is_address(buyer_addr):
        return jsonify({"ok": False, "error": "bad buyer address"}), 400

    db = _db()
    listing = _mkt.get_listing(db, lid)
    if not listing:
        return jsonify({"ok": False, "error": "listing not found"}), 404
    if listing["status"] != "open":
        return jsonify({"ok": False,
                        "error": f"listing is {listing['status']} — unavailable"}), 409
    if listing["seller_uid"] == g.uid:
        return jsonify({"ok": False,
                        "error": "you cannot buy your own listing"}), 400

    sat = btc_rails.usd_to_satoshis(float(listing["price_usd"]))
    if not sat:
        return jsonify({"ok": False,
                        "error": "BTC oracle unavailable — try again"}), 503
    intent = btc_rails.create_intent(db, g.uid, buyer_addr, sat,
                                     kind="market", ref_id=lid)
    if not intent.get("ok"):
        return jsonify(intent), 400
    res = _mkt.reserve_listing(db, lid, g.uid, buyer_addr,
                               "btc:" + intent["id"])
    if not res.get("ok"):
        db.execute("UPDATE btc_intents SET status='cancelled' WHERE id=?",
                   (intent["id"],))
        return jsonify(res), 409
    return jsonify({"ok": True, "intent_id": intent["id"],
                    "satoshis": intent["satoshis"],
                    "treasury": intent["treasury"],
                    "expires_in": intent["expires_in"],
                    "listing_id": lid,
                    "price_usd": listing["price_usd"],
                    "asset": listing["asset"],
                    "amount_coin": listing.get("amount_coin")})


# ------------------------------------------------- key-only login
# "Sign in with key": prove ownership of a PQB address via ML-DSA
# challenge/response — no Firebase, no email. Issues a PQK1.* HMAC
# session token accepted by every @auth.verify_token route.
_AUTH_CHALLENGES = {}          # nonce -> (address, expiry_ts)
_AUTH_CHALLENGE_TTL = 300


@bp.post("/auth/challenge")
def auth_challenge():
    ip = _client_ip()
    if not _rate_limit(f"authchal:{ip}", 30, 60):
        return jsonify({"ok": False, "error": "rate limited"}), 429
    body = request.get_json(force=True, silent=True) or {}
    addr = str(body.get("address", ""))
    if not crypto.is_address(addr):
        return jsonify({"ok": False, "error": "bad address"}), 400
    now = time.time()
    for n in [k for k, v in _AUTH_CHALLENGES.items() if v[1] < now]:
        _AUTH_CHALLENGES.pop(n, None)
    # hard cap: expired-sweep alone can't bound memory if an attacker
    # floods challenges faster than the TTL drains them
    if len(_AUTH_CHALLENGES) >= 50000:
        return jsonify({"ok": False,
                        "error": "challenge store full"}), 503
    nonce = secrets.token_hex(24)
    _AUTH_CHALLENGES[nonce] = (addr, now + _AUTH_CHALLENGE_TTL)
    # canonical JSON string — clients sign its UTF-8 bytes exactly
    msg = crypto.canonical(
        {"pqbit_auth": 1, "a": addr, "n": nonce}).decode("utf-8")
    return jsonify({"ok": True, "nonce": nonce, "message": msg,
                    "expires_in": _AUTH_CHALLENGE_TTL})


@bp.post("/auth/login")
def auth_login():
    ip = _client_ip()
    if not _rate_limit(f"authlogin:{ip}", 20, 60):
        return jsonify({"ok": False, "error": "rate limited"}), 429
    body = request.get_json(force=True, silent=True) or {}
    addr = str(body.get("address", ""))
    nonce = str(body.get("nonce", ""))
    pk_hex = str(body.get("pubkey", ""))
    sigset = str(body.get("sigset", ""))
    sig_hex = str(body.get("sig", ""))
    if not crypto.is_address(addr) or not nonce:
        return jsonify({"ok": False, "error": "bad request"}), 400
    ch = _AUTH_CHALLENGES.pop(nonce, None)   # single-use
    if not ch or ch[1] < time.time() or ch[0] != addr:
        return jsonify({"ok": False,
                        "error": "challenge expired or unknown"}), 400
    # the pubkey must hash to the claimed address — otherwise a sig from
    # any key would "log in" as any address
    try:
        pk = bytes.fromhex(pk_hex)
    except Exception:
        return jsonify({"ok": False, "error": "bad pubkey"}), 400
    if crypto.address_from_pubkey(pk) != addr:
        return jsonify({"ok": False, "error": "pubkey mismatch"}), 400
    cls = crypto.sigset_cls(sigset)
    if cls is None:
        return jsonify({"ok": False, "error": "unknown sigset"}), 400
    msg = crypto.canonical(
        {"pqbit_auth": 1, "a": addr, "n": nonce})
    if not crypto.verify(cls, pk_hex, msg, sig_hex):
        return jsonify({"ok": False, "error": "bad signature"}), 401
    try:
        token = auth.issue_session(addr)
    except RuntimeError as e:
        return jsonify({"ok": False, "error": str(e)}), 503
    return jsonify({"ok": True, "token": token, "address": addr,
                    "kind": "pqbit"})


@bp.post("/auth/sign-challenge")
def auth_sign_challenge():
    """Signing oracle for legacy (expanded-secret) wallets that can't
    sign client-side. Same trust level as /wallet/sign — you must
    already hold the secret key to use it. Rate-limited."""
    ip = _client_ip()
    if not _rate_limit(f"authsign:{ip}", 30, 60):
        return jsonify({"ok": False, "error": "rate limited"}), 429
    body = request.get_json(force=True, silent=True) or {}
    sk = str(body.get("secret_key", ""))
    sigset = str(body.get("sigset", ""))
    msg_hex = str(body.get("message_hex", ""))
    cls = crypto.sigset_cls(sigset)
    try:
        msg = bytes.fromhex(msg_hex)
    except Exception:
        return jsonify({"ok": False, "error": "bad message_hex"}), 400
    if cls is None or not sk or not msg or len(msg) > 1_000_000:
        return jsonify({"ok": False, "error": "bad request"}), 400
    try:
        sig = crypto.sign(cls, sk, msg)
    except Exception as e:
        return jsonify({"ok": False, "error": f"sign failed: {e}"}), 400
    return jsonify({"ok": True, "signature": sig})


# ------------------------------------------------------------ admin
@bp.get("/admin/params")
@auth.verify_token
@auth.require_admin
def admin_params():
    db = _db()
    out = {}
    for k in admin.EDITABLE_PARAMS:
        v = db.get_setting(f"param:{k}")
        out[k] = v if v is not None else getattr(
            config, k.upper(), None)
    return jsonify({"ok": True, "params": out})


@bp.post("/admin/params")
@auth.verify_token
@auth.require_admin_mofn
def admin_set_param():
    body = request.get_json(force=True)
    res = admin.set_param(_db(), g.uid, body.get("key"), body.get("value"))
    return jsonify(res), (200 if res.get("ok") else 400)


@bp.get("/admin/metrics")
@auth.verify_token
@auth.require_admin
def admin_metrics():
    return jsonify({"ok": True, **admin.metrics(_db()),
                    **_chain().stats()})


@bp.get("/admin/audit")
@auth.verify_token
@auth.require_admin
def admin_audit():
    rows = _db().query(
        "SELECT * FROM admin_audit ORDER BY id DESC LIMIT 200")
    return jsonify({"ok": True, "audit": rows})


@bp.get("/audit")
def public_audit():
    """Public, read-only admin audit log — transparency is the point:
    anyone can verify what admins changed and when. No auth required;
    entries contain no secrets (params, addresses, txids only)."""
    if not _rate_limit(f"audit:{_client_ip()}", 60, 60):
        return jsonify({"ok": False, "error": "rate limited"}), 429
    rows = _db().query(
        "SELECT id,admin_uid,action,detail,ts FROM admin_audit "
        "ORDER BY id DESC LIMIT 200")
    return jsonify({"ok": True, "audit": rows})


@bp.post("/admin/freeze")
@auth.verify_token
@auth.require_admin_mofn
def admin_freeze():
    body = request.get_json(force=True)
    addr = body.get("address", "")
    if not crypto.is_address(addr):
        return jsonify({"ok": False, "error": "bad address"}), 400
    # strict bool: the string "false" must NOT freeze (bool("false")==True)
    frozen = body.get("frozen")
    if isinstance(frozen, str):
        frozen = frozen.strip().lower() in ("1", "true", "yes", "on")
    else:
        frozen = bool(frozen)
    return jsonify(admin.freeze_address(_db(), g.uid, addr, frozen))


@bp.post("/admin/btc_treasury")
@auth.verify_token
@auth.require_admin_mofn
def admin_btc_treasury():
    body = request.get_json(force=True)
    return jsonify(btc_rails.set_treasury(
        _db(), g.uid, body.get("address", "")))


@bp.post("/admin/btc_donation")
@auth.verify_token
@auth.require_admin_mofn
def admin_btc_donation():
    body = request.get_json(force=True)
    return jsonify(btc_rails.set_donation(
        _db(), g.uid, body.get("address", "")))


@bp.post("/admin/send")
@auth.verify_token
@auth.require_admin_mofn
def admin_send_route():
    """Move funds from a genesis wallet (Creator/Treasury/Pool/Qatoshi).
    body: {from: 'Treasury', to: 'PQB...', amount: <base units>, asset?}"""
    body = request.get_json(force=True)
    try:
        amount = int(body.get("amount", 0))
    except Exception:
        return jsonify({"ok": False, "error": "bad amount"}), 400
    res = admin_send.send(_db(), _chain(), body.get("from", "Treasury"),
                          body.get("to", ""), amount,
                          body.get("asset", "PQB"))
    if res.get("ok"):
        admin.audit(_db(), g.uid, "admin_send",
                    {"body": body, "txid": res.get("txid")})
        _event("admin_send", res.get("txid"), body.get("amount"))
    return jsonify(res), (200 if res.get("ok") else 400)


@bp.post("/admin/payout")
@auth.verify_token
@auth.require_admin_mofn
def admin_payout_route():
    """Legacy alias: pays out of the Treasury wallet via a real signed tx."""
    body = request.get_json(force=True)
    try:
        amount = int(body.get("amount", 0))
    except Exception:
        return jsonify({"ok": False, "error": "bad amount"}), 400
    # amount may be whole coins or raw — accept 'coin' field too
    if body.get("coin") is not None:
        from decimal import Decimal, InvalidOperation
        try:
            amount = int((Decimal(str(body["coin"]))
                          * Decimal(config.COIN)).to_integral_value())
        except (InvalidOperation, ValueError):
            return jsonify({"ok": False, "error": "bad coin amount"}), 400
    res = admin_send.send(_db(), _chain(), "Treasury", body.get("address", ""),
                          amount, body.get("asset", "PQB"))
    if res.get("ok"):
        admin.audit(_db(), g.uid, "manual_payout",
                    {"body": body, "txid": res.get("txid")})
    return jsonify(res), (200 if res.get("ok") else 400)


@bp.post("/admin/vault_multisig")
@auth.verify_token
@auth.require_admin_mofn
def admin_vault_multisig():
    """Convert a genesis vault wallet (Treasury/Pool/Creator/Qatoshi)
    into an M-of-N spend IN PLACE — consensus then requires `threshold`
    distinct signer keys on every spend from its address. Member B
    prefers env seed PQBIT_<WALLET>_B_SEED so its secret stays off disk."""
    body = request.get_json(force=True, silent=True) or {}
    name = str(body.get("wallet", "")).strip()
    if not name:
        return jsonify({"ok": False, "error": "wallet required"}), 400
    try:
        threshold = int(body.get("threshold", 2))
    except (TypeError, ValueError):
        threshold = 2
    res = admin_send.register_vault_multisig(_db(), name, threshold)
    if res.get("ok") and not res.get("already"):
        admin.audit(_db(), g.uid, "vault_multisig",
                    {"wallet": name, "threshold": res.get("threshold"),
                     "member": res.get("member")})
    return jsonify(res), (200 if res.get("ok") else 400)


# ------------------------------------------------------------ writer keys
@bp.get("/admin/writers")
@auth.verify_token
@auth.require_admin
def admin_writers_list():
    """Writer-set status: authorized pubkeys (consensus config) vs the
    keys THIS node actually holds. Secrets are never returned."""
    vault = admin_send.load_vault()
    local = []
    for name, w in (vault.get("writers") or {}).items():
        local.append({"name": name, "public_key": w.get("public_key"),
                      "sigset": w.get("sigset"),
                      "authorized": str(w.get("public_key", "")).lower()
                      in config.WRITER_PUBKEYS})
    node = vault.get("Node") or {}
    if node.get("public_key"):
        local.append({"name": "Node", "public_key": node["public_key"],
                      "sigset": node.get("sigset"),
                      "authorized": str(node["public_key"]).lower()
                      in config.WRITER_PUBKEYS})
    return jsonify({"ok": True,
                    "threshold": config.WRITER_THRESHOLD,
                    "sig_from_height": config.WRITER_SIG_FROM,
                    "authorized": sorted(config.WRITER_PUBKEYS),
                    "local_keys": local,
                    "note": "add pubkeys to PQBIT_WRITER_PUBKEYS + raise "
                            "PQBIT_WRITER_THRESHOLD on ALL nodes to "
                            "activate M-of-N"})


@bp.post("/admin/writers/generate")
@auth.verify_token
@auth.require_admin_mofn
def admin_writers_generate():
    """Generate a new block-writer keypair, store it in the vault's
    'writers' map. It can only sign once its pubkey is in the authorized
    set — generating alone changes nothing consensus-wise."""
    body = request.get_json(force=True, silent=True) or {}
    name = str(body.get("name", "")).strip()
    if not name or len(name) > 40 or not name.replace("_", "").isalnum():
        return jsonify({"ok": False,
                        "error": "name required (alnum/underscore, <=40)"}), 400
    sname = body.get("sigset", config.WRITER_SIGSET)
    cls = crypto.sigset_cls(sname)
    if cls is None:
        return jsonify({"ok": False, "error": "unknown sigset"}), 400
    try:
        # seeded derive — avoids the sigset's global DRBG entirely
        addr, pk_hex, sk_hex = crypto.keygen_seeded(
            cls, os.urandom(32).hex())
    except Exception as e:
        return jsonify({"ok": False, "error": f"keygen failed: {e}"}), 500
    res = admin_send.add_writer_key(name, {
        "address": addr, "public_key": pk_hex,
        "secret_key": sk_hex, "sigset": sname})
    if res.get("ok"):
        admin.audit(_db(), g.uid, "writer_key_add",
                    {"name": name, "pubkey": pk_hex[:16] + "…"})
    return jsonify(res), (200 if res.get("ok") else 400)
