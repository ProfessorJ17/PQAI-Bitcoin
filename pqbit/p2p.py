"""Node-to-node replication API (/api/pqbit/p2p/*).

Read endpoints are public — they only expose data already public via the
chain/explorer APIs. The snapshot endpoint is gated by PQBIT_NODE_TOKEN
(or localhost when no token is configured) since it ships the full DB.

Follower nodes pull blocks incrementally (/p2p/blocks?after=N) and apply
them through Chain.import_block, which re-verifies every signature and
UTXO rule — a malicious peer can waste bandwidth but cannot forge state.
"""
import json
import os
import sqlite3
import tempfile
import time

from flask import Blueprint, current_app, jsonify, request, send_file

from . import config, crypto
from .mesh import NODE_ID, mesh

bp = Blueprint("pqbit_p2p", __name__, url_prefix="/api/pqbit/p2p")


def _db():
    return current_app.config["pqb_db"]


def _chain():
    return current_app.config["pqb_chain"]


def _tip_block_info():
    """(shares, hash) of the tip block — feeds canonical peer ranking."""
    db = _db()
    tip_h = int(db.get_meta("tip_height"))
    row = db.query_one(
        "SELECT data_json,hash FROM blocks WHERE height=?", (tip_h,))
    if not row:
        return 0, ""
    try:
        d = json.loads(row["data_json"])
        return int(d.get("shares") or 0), row["hash"]
    except Exception:
        return 0, row["hash"]


def _client_ip() -> str:
    # same trust rule as api._client_ip: forwarding headers only count
    # from loopback or PQBIT_TRUSTED_PROXIES entries — never blanket-
    # trust private IPs (any LAN host could forge XFF/CF headers)
    ra = request.remote_addr or ""
    trusted = ra in ("127.0.0.1", "::1")
    if not trusted:
        trusted = ra in [p.strip() for p in
                         os.environ.get("PQBIT_TRUSTED_PROXIES", "")
                         .split(",") if p.strip()]
    if trusted:
        cf = (request.headers.get("CF-Connecting-IP") or "").strip()
        if cf:
            return cf
        xff = request.headers.get("X-Forwarded-For") or ""
        if xff:
            return xff.split(",")[-1].strip() or "?"
    return ra or "?"


def _node_ok():
    """Snapshot gate: shared node token, or localhost when unset.

    The localhost fallback must reject tunnel traffic: cloudflared runs
    on this host, so EVERY public request arrives with
    remote_addr == 127.0.0.1. CF-Connecting-IP / CF-Ray headers are the
    tell — direct local hits don't carry them."""
    tok = config.NODE_TOKEN
    if tok:
        import hmac
        return hmac.compare_digest(
            request.headers.get("X-Node-Token", ""), tok)
    if request.headers.get("CF-Connecting-IP") \
            or request.headers.get("CF-Ray"):
        return False
    return request.remote_addr in ("127.0.0.1", "::1")


@bp.get("/state")
def p2p_state():
    c = _chain()
    db = _db()
    tip = c.tip()
    shares, tip_hash = _tip_block_info()
    epoch = c.current_epoch()
    mesh.note_epoch(epoch)
    peer_urls = ([u for u in mesh.all_urls() if u != mesh.self_url]
                 if config.MESH else config.PEERS)
    # Writer-lease eligibility advertisement: which authorized writer
    # pubkeys this node holds + a fresh ML-DSA proof of possession.
    # Peers can't claim keys they don't hold — the lease only goes to
    # nodes that can actually produce valid blocks.
    writer_keys, writer_proofs = [], []
    if config.MESH:
        try:
            local = c._local_writer_keys()
            writer_keys = sorted({str(w.get("public_key", "")).lower()
                                  for w in local if w.get("public_key")})
            # one proof PER key, each binding its pubkey — peers count
            # distinct valid proofs to know this node can actually meet
            # WRITER_THRESHOLD (a node holding fewer secrets than the
            # threshold could win the lease yet produce invalid blocks)
            for w in local:
                cls = crypto.sigset_cls(w.get("sigset"))
                if cls is None or not w.get("secret_key"):
                    continue
                # 'u' binds the proof to our canonical mesh URL: peers
                # verify it against the URL they fetched us from, so a
                # node cannot replay these proofs under a different
                # endpoint to clone this node's lease identity
                writer_proofs.append({
                    "e": epoch,
                    "sigset": w.get("sigset"),
                    "pubkey": w["public_key"],
                    "sig": crypto.sign(cls, w["secret_key"],
                                       crypto.canonical(
                                           {"node": NODE_ID, "e": epoch,
                                            "pk": str(w["public_key"])
                                                  .lower(),
                                            "u": mesh.self_url}))})
        except Exception:
            pass
    return jsonify({
        "ok": True,
        "role": config.ROLE,
        "chain": config.CHAIN_NAME,
        "node_id": NODE_ID,
        "writer": mesh.writer_id(epoch) if config.MESH else NODE_ID,
        "writer_keys": writer_keys,
        "writer_proofs": writer_proofs,
        "height": int(db.get_meta("tip_height")),
        "tip_hash": tip["hash"] if tip else None,
        "tip_shares": shares,
        "epoch": c.current_epoch(),
        "epoch_cursor": int(db.get_meta("epoch_cursor")),
        "issued": int(db.get_meta("issued")),
        "carry": int(db.get_meta("carry")),
        "fee_pool": int(db.get_meta("fee_pool")),
        "mempool": db.query_one(
            "SELECT COUNT(*) c FROM mempool")["c"],
        "peers": {"urls": peer_urls},
    })


@bp.get("/blocks")
def p2p_blocks():
    """Full block payloads after `after` height — the sync feed."""
    try:
        after = int(request.args.get("after", -1))
        limit = min(int(request.args.get("limit", 100)), 500)
    except (TypeError, ValueError):
        after, limit = -1, 100
    rows = _db().query(
        "SELECT height,hash,prev_hash,epoch_index,data_json,timestamp "
        "FROM blocks WHERE height>? ORDER BY height LIMIT ?",
        (after, limit))
    out = []
    for r in rows:
        try:
            data = json.loads(r["data_json"])
        except Exception:
            data = None
        if data is not None:
            out.append(data)
    return jsonify({"ok": True, "blocks": out,
                    "count": len(out)})


@bp.get("/headers")
def p2p_headers():
    """Light-client headers: chain linkage + tx_root, no payloads."""
    try:
        after = int(request.args.get("after", -1))
        limit = min(int(request.args.get("limit", 500)), 2000)
    except (TypeError, ValueError):
        after, limit = -1, 500
    rows = _db().query(
        "SELECT height,hash,prev_hash,epoch_index,timestamp,data_json "
        "FROM blocks WHERE height>? ORDER BY height LIMIT ?",
        (after, limit))
    out = []
    for r in rows:
        try:
            d = json.loads(r["data_json"])
        except Exception:
            d = {}
        out.append({
            "height": r["height"], "hash": r["hash"],
            "prev_hash": r["prev_hash"],
            "epoch_index": r["epoch_index"],
            "timestamp": r["timestamp"],
            "tx_root": d.get("tx_root", ""),
            "version": d.get("version", 1),
            "reward": d.get("reward"),
            "payouts": d.get("payouts"),
        })
    return jsonify({"ok": True, "headers": out})


@bp.get("/mempool")
def p2p_mempool():
    rows = _db().query(
        "SELECT txid,data_json,ts FROM mempool ORDER BY ts DESC LIMIT 500")
    out = []
    for r in rows:
        try:
            out.append({"txid": r["txid"],
                        "tx": json.loads(r["data_json"]), "ts": r["ts"]})
        except Exception:
            pass
    return jsonify({"ok": True, "txs": out})


@bp.get("/txproof/<txid>")
def p2p_txproof(txid):
    """SPV inclusion proof: block header fields + merkle path."""
    row = _db().query_one(
        "SELECT height,data_json,timestamp FROM txs WHERE txid=?", (txid,))
    if not row:
        return jsonify({"ok": False, "error": "tx not found"}), 404
    blk = _db().query_one(
        "SELECT height,hash,prev_hash,epoch_index,data_json,timestamp "
        "FROM blocks WHERE height=?", (row["height"],))
    if not blk:
        return jsonify({"ok": False, "error": "block pruned"}), 404
    try:
        d = json.loads(blk["data_json"])
    except Exception:
        d = {}
    txs = d.get("txs") or []
    leaves = []
    index = None
    for i, e in enumerate(txs):
        tid = e.get("txid") if isinstance(e, dict) else None
        if tid == txid:
            index = i
        if tid:
            leaves.append(tid)
    if index is None:
        return jsonify({"ok": False, "error": "tx not in block"}), 404
    from . import crypto
    return jsonify({
        "ok": True,
        "txid": txid,
        "header": {
            "height": blk["height"], "hash": blk["hash"],
            "prev_hash": blk["prev_hash"],
            "epoch_index": blk["epoch_index"],
            "timestamp": blk["timestamp"],
            "tx_root": d.get("tx_root", ""),
            "version": d.get("version", 1),
        },
        "leaf_index": index,
        "proof": crypto.merkle_proof(leaves, index),
    })


_VERIFY_CACHE = {"ts": 0.0, "result": None}
_VERIFY_TTL = 60.0   # seconds — a full-chain audit is expensive; the chain
                     # only grows, so a 60s-stale "ok" is still meaningful


@bp.get("/verify")
def p2p_verify():
    """Public chain audit — anyone can check any node is honest.

    Recomputes every block hash, verifies prev-hash linkage genesis→tip,
    and checks supply conservation. Returns ok:false with the exact
    failing check if the node's state is corrupt or tampered.

    Cached: this endpoint is unauthenticated and a cold audit walks the
    entire chain — without the TTL an attacker could pin a core recomputing
    15k+ block hashes continuously (CPU DoS).
    """
    now = time.time()
    if _VERIFY_CACHE["result"] is None \
            or now - _VERIFY_CACHE["ts"] > _VERIFY_TTL:
        _VERIFY_CACHE["result"] = _chain().verify_integrity()
        _VERIFY_CACHE["ts"] = now
    return jsonify(_VERIFY_CACHE["result"])


@bp.get("/peers")
def p2p_peers():
    return jsonify({"ok": True, "role": config.ROLE,
                    "node_id": NODE_ID,
                    "mesh": config.MESH,
                    "writer": mesh.writer_id(
                        _chain().current_epoch()) if config.MESH
                    else NODE_ID,
                    "peers": ([u for u in mesh.all_urls()
                               if u != mesh.self_url]
                              if config.MESH else config.PEERS)})


@bp.get("/snapshot")
def p2p_snapshot():
    """Full SQLite snapshot for follower bootstrap. Token/localhost only."""
    if not _node_ok():
        return jsonify({"ok": False, "error": "forbidden"}), 403
    db = _db()
    # snapshot files are delete=False (must outlive the response) — sweep
    # stale ones so repeated bootstraps can't fill the temp disk
    try:
        td = tempfile.gettempdir()
        for f in os.listdir(td):
            if f.startswith("tmp") and f.endswith(".db"):
                p = os.path.join(td, f)
                try:
                    if time.time() - os.path.getmtime(p) > 600:
                        os.unlink(p)
                except OSError:
                    pass
    except OSError:
        pass
    tmp = tempfile.NamedTemporaryFile(
        suffix=".db", delete=False, dir=tempfile.gettempdir())
    tmp.close()
    try:
        src = sqlite3.connect(db.path)
        dst = sqlite3.connect(tmp.name)
        src.backup(dst)
        dst.close()
        src.close()
        return send_file(tmp.name, as_attachment=True,
                         download_name="pqbit_chain_snapshot.db",
                         mimetype="application/octet-stream")
    except Exception as e:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass
        return jsonify({"ok": False, "error": str(e)}), 500


_tx_hits: dict = {}


@bp.post("/tx")
def p2p_tx():
    """Peer-submitted tx — same admission rules as /tx/send."""
    # Rate-limit: this endpoint is unauthenticated (peers relay txs), and
    # consensus validation runs expensive ML-DSA signature checks, so an
    # open flood would be a CPU DoS. 60/min per IP is generous for real
    # relay traffic.
    ip = _client_ip()
    now = time.time()
    hits = [t for t in _tx_hits.get(ip, []) if now - t < 60]
    if len(hits) >= 60:
        return jsonify({"ok": False, "error": "rate limited"}), 429
    hits.append(now)
    _tx_hits[ip] = hits
    if len(_tx_hits) > 10000:
        _tx_hits.clear()
    data = request.get_json(silent=True) or {}
    tx = data.get("tx") or data
    r = _chain().accept_tx(tx)
    # non-writer nodes also forward to the current writer (best-effort)
    if r.get("ok") and (config.ROLE == "follower" or config.MESH):
        import threading
        def _fwd():
            import requests
            if config.MESH:
                try:
                    # mempool txs confirm in the NEXT unsettled epoch's
                    # block — forward to that epoch's designated writer
                    wepoch = int(_db().get_meta("epoch_cursor")) + 1
                    w = mesh.writer_url(wepoch)
                    targets = [w] if w and w != mesh.self_url else []
                except Exception:
                    targets = []
            else:
                targets = list(config.PEERS)
            for p in targets:
                try:
                    requests.post(p + "/api/pqbit/p2p/tx",
                                  json={"tx": tx}, timeout=5)
                    break
                except Exception:
                    continue
        threading.Thread(target=_fwd, daemon=True).start()
    return jsonify(r)
