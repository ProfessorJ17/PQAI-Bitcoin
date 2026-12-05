"""PQ-Bitcoin app factory — run with:  python pqbit_app.py

Firebase = auth only. Ledger = own SQLite chain (data/pqbit_chain.db).
PoP consensus scheduler runs inside Chain.
"""
import os
import sys
import threading
import time

from flask import Flask, jsonify, request

from pqbit import btc_rails, compat, config, envload, p2p, stripe_pay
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


def create_app(db_path=None):
    app = Flask(__name__)
    envload.load_env(PQBIT_ENV)          # secrets stay in pqbit/.env (gitignored)
    # cap request bodies — biggest legit payload is a max-size tx
    # (64 in/64 out, ~10KB hex sigs each); 4MB is generous headroom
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
        app.config["firestore"] = firestore.client()
        app.logger.info("Firebase Admin initialized (%s)", key)
    except Exception as e:
        app.config["firebase_auth"] = None
        app.config["firestore"] = None
        app.logger.warning("Firebase Admin unavailable: %s", e)

    # ---- Ledger ----
    db_path = db_path or config.DB_PATH
    is_follower = config.ROLE == "follower"
    if is_follower:
        _follower_bootstrap(db_path)
    app.config["pqb_db_lock"] = _acquire_db_lock(db_path)
    db = DB(db_path)
    chain = Chain(db.path, start_scheduler=not is_follower)
    app.config["pqb_db"] = db
    app.config["pqb_chain"] = chain
    stripe_pay.bind(db)
    if is_follower:
        threading.Thread(target=_follower_sync_loop,
                         args=(app, chain, db), daemon=True).start()

    # ---- BTC deposit scanner (every 60s) ----
    def _btc_loop():
        while True:
            try:
                btc_rails.scan_deposits(db, chain)
            except Exception:
                pass
            time.sleep(60)
    threading.Thread(target=_btc_loop, daemon=True).start()

    app.register_blueprint(pqbit_bp)
    app.register_blueprint(pqbit_compat_bp)
    app.register_blueprint(p2p.bp)

    # ---- CORS: the SPA is static-hosted (GitHub Pages) while the API
    # lives on the tunnel domain — browsers require explicit permission.
    # Allowlist only; never '*', and only for this API's origins.
    _ALLOWED_ORIGINS = {
        "https://pqb.caimeo-ai.online",
        "https://professorj17.github.io",
        "http://localhost:5000", "http://127.0.0.1:5000",
        "http://localhost:5173", "http://127.0.0.1:5173",
    }

    @app.after_request
    def _cors(resp):
        origin = request.headers.get("Origin", "")
        if origin in _ALLOWED_ORIGINS:
            resp.headers["Access-Control-Allow-Origin"] = origin
            resp.headers["Vary"] = "Origin"
            resp.headers["Access-Control-Allow-Methods"] = \
                "GET,POST,OPTIONS"
            resp.headers["Access-Control-Allow-Headers"] = \
                "Authorization,Content-Type"
            resp.headers["Access-Control-Max-Age"] = "600"
        return resp

    @app.route("/health")
    def health():
        return jsonify({"ok": True, "service": "pqbit"})

    # ---- SPA: serve newbitcoin/ same-origin so the app works directly
    # on the tunnel/domain URL (GitHub Pages remains an alternate host).
    SPA_DIR = os.path.join(BASE_DIR, "newbitcoin")
    SPA_FILES = {
        "", "index.html", "app.js", "wallet.js", "mining.js",
        "miningWorker.js", "pqcrypto.js", "crypto.js", "marketplace.js",
        "styles.css",
    }

    @app.route("/")
    @app.route("/<path:fname>")
    def spa(fname=""):
        from flask import send_from_directory
        if fname in SPA_FILES:
            return send_from_directory(SPA_DIR, fname or "index.html")
        if fname.startswith("assets/") and ".." not in fname:
            return send_from_directory(SPA_DIR, fname)
        # unknown non-API path -> SPA shell (future client-side routes)
        return send_from_directory(SPA_DIR, "index.html")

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
    for peer in config.PEERS:
        try:
            r = requests.get(peer + "/api/pqbit/p2p/snapshot",
                             headers={"X-Node-Token": config.NODE_TOKEN},
                             timeout=60)
            if r.ok and len(r.content) > 1000:
                with open(db_path, "wb") as f:
                    f.write(r.content)
                print(f"[p2p] follower bootstrapped from {peer} "
                      f"({len(r.content)} bytes)")
                return
        except Exception as e:
            print(f"[p2p] snapshot from {peer} failed: {e}")
    print("[p2p] WARNING: no snapshot obtained — follower starts empty "
          "and will only sync blocks produced after bootstrap")


def _follower_sync_loop(app, chain, db):
    """Pull blocks + mempool from peers; longest-valid-chain wins."""
    import requests
    tick = 0
    while True:
        tick += 1
        try:
            # pick the peer with the highest advertised tip
            best_peer, best_h = None, -1
            states = []
            for p in config.PEERS:
                try:
                    st = requests.get(p + "/api/pqbit/p2p/state",
                                      timeout=5).json()
                    states.append((p, st))
                    if st.get("height", -1) > best_h:
                        best_h, best_peer = st["height"], p
                except Exception:
                    continue
            local_h = int(db.get_meta("tip_height"))
            if best_peer and best_h > local_h:
                r = requests.get(
                    best_peer + "/api/pqbit/p2p/blocks"
                    f"?after={local_h}&limit=500", timeout=30).json()
                for b in r.get("blocks", []):
                    res = chain.import_block(b)
                    if not res.get("ok"):
                        app.logger.warning(
                            "[p2p] import_block h=%s failed: %s — "
                            "will resync via snapshot on restart",
                            b.get("height"), res.get("error"))
                        break
            # mempool gossip every ~10 ticks (~20s): keep replica's
            # mempool view warm so /mempool and tx forwarding look right
            if tick % 10 == 0:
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
