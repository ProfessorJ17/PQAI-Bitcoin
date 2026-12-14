"""PQ-Bitcoin app factory — run with:  python pqbit_app.py

Firebase = auth only. Ledger = own SQLite chain (data/pqbit_chain.db).
PoP consensus scheduler runs inside Chain.
"""
import json
import os
import sys
import threading
import time

from flask import Flask, jsonify, request

# .env MUST load before any pqbit.* import: pqbit.config snapshots
# os.environ at module import time, so loading it later (inside
# create_app) silently ignores ROLE/PEERS/NODE_TOKEN/WRITER_* settings.
from pqbit import envload as _envload  # noqa: E402  (no pqbit deps)
_envload.load_env(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "pqbit", ".env"))

from pqbit import btc_rails, compat, config, p2p, stripe_pay  # noqa: E402
from pqbit.api import bp as pqbit_bp
from pqbit.compat import bp as pqbit_compat_bp
from pqbit.chain import Chain
from pqbit.db import DB

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FIREBASE_KEY = os.path.join(BASE_DIR,
    "mainframe-e3b13-firebase-adminsdk-fbsvc-f49d24aa6b.json")
# Fallbacks for other projects (qcoin-mainnet / qbitcoin91) if mainframe
# credentials are ever rotated — auth tokens are project-bound so the
# Admin SDK MUST match the web app's firebaseConfig projectId.
FIREBASE_FALLBACKS = [
    os.path.join(BASE_DIR,
        "qbitcoin91-firebase-adminsdk-fbsvc-43bd383d51.json"),
    os.path.join(BASE_DIR,
        "qcoin-mainnet-firebase-adminsdk-fbsvc-05bc8c6e51.json"),
]
PQBIT_ENV = os.path.join(BASE_DIR, "pqbit", ".env")


def _acquire_db_lock(db_path):
    """Per-database singleton lock — a second instance on the same DB
    refuses to start instead of racing SQLite (this actually happened:
    two dev servers bound :5000 via SO_REUSEADDR and split writes).
    Lock is held for the process lifetime; released automatically on exit.
    """
    lock_path = db_path + ".lock"
    os.makedirs(os.path.dirname(lock_path), exist_ok=True)
    fh = open(lock_path, "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit(f"[pqbit] another instance holds {lock_path} — "
                 "refusing to start a duplicate node")
    return fh


class _LazyFirestore:
    """Proxy that defers firestore.client() until first use."""
    def __init__(self, mod):
        self._mod = mod
        self._client = None

    def _get(self):
        if self._client is None:
            self._client = self._mod.client()
        return self._client

    def collection(self, *a, **kw):
        return self._get().collection(*a, **kw)

    def __getattr__(self, name):
        return getattr(self._get(), name)


def create_app(db_path=None):
    app = Flask(__name__)
    _envload.load_env(PQBIT_ENV)      # secrets stay in pqbit/.env (gitignored)
    # cap request bodies — biggest legit payload is a max-size tx
    # (128 in/64 out with multisig cosigners, ~3MB); 4MB is headroom
    app.config["MAX_CONTENT_LENGTH"] = 4 * 1024 * 1024

    # ---- Firebase Admin (auth + admin lookups only) ----
    try:
        import firebase_admin
        from firebase_admin import auth as fb_auth, credentials, firestore
        key = FIREBASE_KEY if os.path.exists(FIREBASE_KEY) else None
        if key is None:
            for k in FIREBASE_FALLBACKS:
                if os.path.exists(k):
                    key = k
                    break
        if key is not None:
            cred = credentials.Certificate(key)
        else:
            cred = credentials.ApplicationDefault()
        firebase_admin.initialize_app(cred)
        app.config["firebase_auth"] = fb_auth
        # firestore.client() can block for minutes on cold grpc channel
        # setup — only admin lookups use it, so resolve it lazily.
        app.config["firestore"] = _LazyFirestore(firestore)
        app.logger.info("Firebase Admin initialized (%s)", key)
    except Exception as e:
        app.config["firebase_auth"] = None
        app.config["firestore"] = None
        app.logger.warning("Firebase Admin unavailable: %s", e)

    # ---- Ledger ----
    db_path = db_path or config.DB_PATH
    is_follower = config.ROLE == "follower"
    # Mesh mode: EVERY node runs the sync loop (best-chain pull from any
    # peer) and the scheduler (gated by the writer lease inside
    # Chain.settle_due — only the lowest live node_id actually settles).
    mesh_mode = config.MESH
    run_sync = is_follower or mesh_mode
    # Empty DB + known peers -> join the existing chain via snapshot.
    # Mesh mode: ANY node bootstraps this way (a fresh mesh node must
    # never self-genesis a competing chain); legacy mode: followers only.
    if (is_follower and not mesh_mode) or mesh_mode:
        _follower_bootstrap(db_path)
    app.config["pqb_db_lock"] = _acquire_db_lock(db_path)
    db = DB(db_path)
    chain = Chain(db.path,
                  start_scheduler=(not is_follower) or mesh_mode)
    app.config["pqb_db"] = db
    app.config["pqb_chain"] = chain
    stripe_pay.bind(db)
    # writer-auth key: 'Node' vault wallet signs every produced block so
    # followers can reject forged-chain blocks (see config.WRITER_PUBKEY)
    try:
        from pqbit import admin_send as _as
        _node = _as.ensure_node_wallet()
        app.logger.info("Node signer: %s", _node["address"])
    except Exception as e:
        app.logger.warning("Node signer unavailable: %s", e)
    if mesh_mode:
        from pqbit.mesh import mesh
        if not config.WRITER_PUBKEYS:
            app.logger.warning(
                "PQBIT_MESH=1 but PQBIT_WRITER_PUBKEYS is empty — no node "
                "can win the writer lease or produce blocks. Set the "
                "authorized writer pubkey set before going multi-node.")
        mesh.set_self_url(os.environ.get(
            "PQBIT_PUBLIC_URL",
            f"http://localhost:{os.environ.get('PQBIT_PORT', '5000')}"))
        # epoch fallback for writer-proof freshness before the first
        # note_epoch (sync loop / /p2p/state) lands
        mesh.set_epoch_source(lambda: chain.current_epoch())
    if run_sync:
        threading.Thread(target=_sync_loop,
                         args=(app, chain, db), daemon=True).start()

    # ---- BTC deposit scanner + marketplace escrow matcher (every 30s) ----
    from pqbit import marketplace as _mkt_sync
    _btc_fail_ts = [0.0]
    def _btc_loop():
        while True:
            try:
                btc_rails.scan_deposits(db, chain)
            except Exception as e:
                # silent failure = deposits stop crediting invisibly;
                # log throttled to one line per 5 min
                if time.time() - _btc_fail_ts[0] > 300:
                    _btc_fail_ts[0] = time.time()
                    app.logger.warning("btc scan failed: %s", e)
            try:
                _mkt_sync.sync_escrow(db, chain)
            except Exception as e:
                if time.time() - _btc_fail_ts[0] > 300:
                    _btc_fail_ts[0] = time.time()
                    app.logger.warning("escrow sync failed: %s", e)
            try:
                # keep the treasury book permanently listed ($5/1k PQB,
                # $5/RHD — Stripe or BTC payable); self-skips when a SKU
                # is already covered or the vault lacks inventory
                _mkt_sync.ensure_official_listings(db, chain)
            except Exception as e:
                if time.time() - _btc_fail_ts[0] > 300:
                    _btc_fail_ts[0] = time.time()
                    app.logger.warning("official listings failed: %s", e)
            time.sleep(30)
    threading.Thread(target=_btc_loop, daemon=True).start()

    app.register_blueprint(pqbit_bp)
    app.register_blueprint(pqbit_compat_bp)
    app.register_blueprint(p2p.bp)

    # ---- CORS Configuration ----
    # Consolidate into flask-cors to avoid duplicate headers which cause Cloudflare 530 errors.
    try:
        from flask_cors import CORS

        # Support dynamic origins via environment variable for production/Cloudflare
        extra_origins = [o.strip() for o in os.environ.get("PQBIT_CORS_ORIGINS", "").split(",") if o.strip()]

        # flask-cors does not accept a callable for `origins` — build a
        # single regex covering every allowed origin instead.
        import re as _re
        patterns = [
            r"https://professorj17\.github\.io(:\d+)?",
            r"http://localhost(:\d+)?",
            r"http://127\.0\.0\.1(:\d+)?",
        ]
        patterns += [_re.escape(o) for o in extra_origins]
        origin_regex = _re.compile("^(" + "|".join(patterns) + ")$")

        CORS(app, resources={r"/*": {
            "origins": origin_regex,
            "methods": ["GET", "POST", "PUT", "DELETE", "OPTIONS"],
            "allow_headers": ["Authorization", "Content-Type", "X-Node-Token"],
            "supports_credentials": False,
            "max_age": 600
        }})
    except ImportError:
        pass

    @app.after_request
    def _security_headers(resp):
        """Baseline hardening headers on every response."""
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        # API returns JSON only — deny all framing/resource loads there.
        # HTML routes keep a permissive policy (portal is a single-file
        # app with inline scripts; CSP would need unsafe-inline anyway).
        if request.path.startswith("/api/"):
            resp.headers["Content-Security-Policy"] = \
                "default-src 'none'; frame-ancestors 'none'"
        return resp

    @app.route("/health")
    def health():
        return jsonify({"ok": True, "service": "pqbit"})

    # ---- Portal: single-file app (portal.html) is the primary UI.
    PORTAL = os.path.join(BASE_DIR, "portal.html")

    @app.route("/")
    @app.route("/portal")
    @app.route("/portal.html")
    @app.route("/PQB.html")
    def portal():
        from flask import send_from_directory
        fname = "PQB.html" if request.path.endswith("PQB.html") else "portal.html"
        return send_from_directory(BASE_DIR, fname)

    # ---- Legacy SPA: newbitcoin/ stays available under /app
    SPA_DIR = os.path.join(BASE_DIR, "newbitcoin")
    SPA_FILES = {
        "", "index.html", "app.js", "wallet.js", "mining.js",
        "miningWorker.js", "pqcrypto.js", "marketplace.js",
        "styles.css",
    }

    @app.route("/app")
    @app.route("/app/")
    @app.route("/app/<path:fname>")
    def spa(fname=""):
        from flask import send_from_directory
        if fname in SPA_FILES:
            return send_from_directory(SPA_DIR, fname or "index.html")
        if fname.startswith("assets/") and ".." not in fname:
            return send_from_directory(SPA_DIR, fname)
        return send_from_directory(SPA_DIR, "index.html")

    @app.route("/explorer")
    @app.route("/explorer/")
    @app.route("/explorer/index.html")
    def explorer():
        from flask import send_from_directory
        return send_from_directory(
            os.path.join(BASE_DIR, "explorer"), "index.html")

    @app.route("/mldsa.mjs")
    def mldsa_js():
        """Vendored ML-DSA WASM module for client-side signing —
        served so portal.html works identically on Flask and GH Pages."""
        from flask import send_from_directory
        return send_from_directory(BASE_DIR, "mldsa.mjs",
                                   mimetype="text/javascript")

    @app.route("/PQBMiner.exe")
    def miner_exe():
        from flask import send_from_directory
        return send_from_directory(os.path.join(BASE_DIR, "dist"),
                                   "PQBMiner.exe")

    @app.route("/assets/<path:fname>")
    def site_assets(fname):
        """GH-Pages-style /assets/* (mldsa.mjs etc.) so /explorer/ works
        identically when served by Flask."""
        from flask import send_from_directory
        if ".." in fname:
            return jsonify({"error": "bad path"}), 400
        return send_from_directory(
            os.path.join(BASE_DIR, "newbitcoin", "assets"), fname)

    @app.route("/newbitcoin/assets/<path:fname>")
    def brand_assets(fname):
        """Brand assets (logo svg etc.) referenced by portal/explorer
        favicons — GH Pages serves these statically, Flask must too."""
        from flask import send_from_directory
        if ".." in fname:
            return jsonify({"error": "bad path"}), 400
        return send_from_directory(
            os.path.join(BASE_DIR, "newbitcoin", "assets"), fname)

    return app


# ------------------------------------------------------------- P2P follower
def _follower_bootstrap(db_path):
    """Empty follower DB -> download the authoritative snapshot once.

    After bootstrap, incremental /p2p/blocks sync keeps it current; if a
    block fails validation (peer lied or fork), the follower re-pulls the
    snapshot on next restart — cheap at current chain size.
    """
    import sqlite3
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    has_blocks = False
    if os.path.exists(db_path):
        try:
            c = sqlite3.connect(db_path)
            has_blocks = c.execute(
                "SELECT COUNT(*) FROM blocks").fetchone()[0] > 0
            c.close()
        except Exception:
            has_blocks = False
    if has_blocks or not config.PEERS:
        return
    import requests
    pin = os.environ.get("PQBIT_GENESIS_HASH", "").strip().lower()
    for peer in config.PEERS:
        try:
            r = requests.get(peer + "/api/pqbit/p2p/snapshot",
                             headers={"X-Node-Token": config.NODE_TOKEN},
                             timeout=60)
            if r.ok and len(r.content) > 1000:
                # A snapshot is a raw DB — a malicious/compromised peer
                # could serve a self-consistent FORK. When a genesis pin
                # is configured, verify block 0 before trusting ANY of it.
                if pin:
                    try:
                        import sqlite3 as _sq
                        tmp = db_path + ".verify"
                        with open(tmp, "wb") as f:
                            f.write(r.content)
                        vc = _sq.connect(tmp)
                        ghash = vc.execute(
                            "SELECT hash FROM blocks WHERE height=0"
                        ).fetchone()
                        vc.close()
                        os.remove(tmp)
                        if not ghash or str(ghash[0]).lower() != pin:
                            print(f"[p2p] snapshot from {peer} failed "
                                  "genesis pin check — rejected")
                            continue
                    except Exception as e:
                        print(f"[p2p] snapshot verify error: {e}")
                        continue
                with open(db_path, "wb") as f:
                    f.write(r.content)
                print(f"[p2p] follower bootstrapped from {peer} "
                      f"({len(r.content)} bytes)")
                return
        except Exception as e:
            print(f"[p2p] snapshot from {peer} failed: {e}")
    print("[p2p] WARNING: no snapshot obtained — follower starts empty "
          "and will only sync blocks produced after bootstrap")


def _resolve_fork(chain, app, src, fork_height):
    """Peer's chain beat ours at fork_height. Walk back up to 64 blocks
    to find the common ancestor, reorg to it, then replay the peer's
    blocks forward. Returns True when our tip reaches fork_height on
    the peer's chain."""
    import requests
    for depth in range(0, 64):
        target = fork_height - 1 - depth
        if target < 0:
            break
        rr = chain.reorg_to(target)
        if not rr.get("ok"):
            app.logger.warning("[mesh] reorg to %s failed: %s",
                               target, rr.get("error"))
            return False
        try:
            r = requests.get(
                src + "/api/pqbit/p2p/blocks"
                f"?after={target}&limit=500", timeout=30).json()
        except Exception as e:
            app.logger.warning("[mesh] fork refetch failed: %s", e)
            return False
        applied = True
        for b2 in r.get("blocks", []):
            res = chain.import_block(b2)
            if not res.get("ok"):
                applied = False
                break
        if applied and int(chain.db.get_meta("tip_height")) >= fork_height:
            app.logger.info("[mesh] fork resolved at depth %s "
                            "(ancestor h=%s)", depth, target)
            return True
        # partial apply or still-shorter chain — walk deeper next pass
    app.logger.warning("[mesh] fork at h=%s unresolved after 64 tries",
                       fork_height)
    return False


def _sync_loop(app, chain, db):
    """Pull blocks + mempool from peers; best canonical chain wins.

    Mesh mode: refresh liveness/gossip for ALL known peers each tick,
    sync from the canonically-best tip (height -> shares -> hash), and
    resolve same-height conflicts via reorg_to + re-import. Non-mesh
    follower mode keeps the original single-primary behavior."""
    import requests
    from pqbit.mesh import mesh
    tick = 0
    while True:
        tick += 1
        try:
            if config.MESH:
                mesh.refresh()
                mesh.note_epoch(chain.current_epoch())
                best_url, _key = mesh.best_peer()
                peer_list = [best_url] if best_url else []
                states = [(u, r["state"]) for u, r in mesh.peers.items()
                          if r["state"]]
            else:
                peer_list = []
                states = []
                best_peer, best_h = None, -1
                for p in config.PEERS:
                    try:
                        st = requests.get(
                            p + "/api/pqbit/p2p/state",
                            timeout=5).json()
                        states.append((p, st))
                        # peer-controlled height — coerce defensively so
                        # a malformed state can't kill the sync tick
                        h = int(st.get("height") or -1)
                        if h > best_h:
                            best_h, best_peer = h, p
                    except Exception:
                        continue
                peer_list = [best_peer] if best_peer else []
            local_h = int(db.get_meta("tip_height"))
            src = peer_list[0] if peer_list else None
            src_key = None
            if src:
                for u, st in states:
                    if u == src:
                        try:
                            src_key = (int(st.get("height") or -1),
                                       int(st.get("tip_shares") or 0),
                                       str(st.get("tip_hash") or ""))
                        except (TypeError, ValueError):
                            src_key = None
                        break
            pull = False
            if config.MESH and src_key is not None:
                # pull whenever the peer's tip is canonically BETTER —
                # covers both longer chains and same-height fork wins
                lrow = db.query_one(
                    "SELECT hash,data_json FROM blocks WHERE height=?",
                    (local_h,))
                lshares = 0
                if lrow:
                    try:
                        lshares = int(json.loads(
                            lrow["data_json"]).get("shares") or 0)
                    except Exception:
                        pass
                local_key = (local_h, lshares,
                             lrow["hash"] if lrow else "")
                pull = src_key > local_key
            elif src_key is not None:
                pull = src_key[0] > local_h
            if src and pull:
                after = local_h - 1 if config.MESH else local_h
                r = requests.get(
                    src + "/api/pqbit/p2p/blocks"
                    f"?after={after}&limit=500", timeout=30).json()
                for b in r.get("blocks", []):
                    res = chain.import_block(b)
                    if res.get("ok"):
                        continue
                    err = res.get("error", "")
                    if err in ("fork_conflict", "prev_hash mismatch") \
                            and config.MESH and src:
                        if _resolve_fork(chain, app, src,
                                         int(b.get("height", 0))):
                            continue
                    app.logger.warning(
                        "[p2p] import h=%s failed: %s — will retry",
                        b.get("height"), err)
                    break
            # mempool gossip every ~5 ticks (~10s)
            if tick % 5 == 0 and states:
                for p, _ in states:
                    try:
                        mp = requests.get(p + "/api/pqbit/p2p/mempool",
                                          timeout=5).json()
                        for e in mp.get("txs", []):
                            chain.accept_tx(e.get("tx"))
                    except Exception:
                        continue
                    break
        except Exception:
            pass
        time.sleep(config.SYNC_INTERVAL_SECONDS)


app = create_app()

if __name__ == "__main__":
    port = int(os.environ.get("PQBIT_PORT", "5000"))
    try:
        app.run(host="0.0.0.0", port=port, threaded=True)
    except KeyboardInterrupt:
        pass
    finally:
        # graceful shutdown: stop the epoch scheduler, close DB, release
        # the singleton lock (process exit would do it anyway — this just
        # makes WAL checkpoints and thread joins deterministic)
        try:
            app.config["pqb_chain"].stop()
        except Exception:
            pass
        try:
            app.config["pqb_db"].close()
        except Exception:
            pass
