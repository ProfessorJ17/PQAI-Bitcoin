"""PQ-Bitcoin app factory — run with:  python pqbit_app.py

Firebase = auth only. Ledger = own SQLite chain (data/pqbit_chain.db).
PoP consensus scheduler runs inside Chain.
"""
import os
import threading
import time

from flask import Flask, jsonify, request

from pqbit import btc_rails, compat, config, envload, stripe_pay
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
    db = DB(db_path or config.DB_PATH)
    chain = Chain(db.path, start_scheduler=True)
    app.config["pqb_db"] = db
    app.config["pqb_chain"] = chain
    stripe_pay.bind(db)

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


app = create_app()

if __name__ == "__main__":
    port = int(os.environ.get("PQBIT_PORT", "5000"))
    app.run(host="0.0.0.0", port=port, threaded=True)
