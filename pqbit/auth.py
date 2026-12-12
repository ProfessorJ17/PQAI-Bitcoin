"""Firebase Auth — identity ONLY. The ledger never trusts Firestore for
state; it only verifies ID tokens and reads the admin role."""
import base64
import functools
import hashlib
import hmac
import json
import os
import time

from flask import current_app, g, jsonify, request

from . import crypto


def _fb():
    return current_app.config.get("firebase_auth")


# ------------------------------------------------- PQB key-only sessions
# "Sign in with key": the wallet address IS the identity — no Firebase
# required. Challenge/response ML-DSA login issues a short-lived HMAC
# session token accepted everywhere a Firebase token is.
_SESSION_TTL = 7 * 24 * 3600
_secret_cache = [None]


def _session_secret() -> bytes:
    if _secret_cache[0]:
        return _secret_cache[0]
    env = os.environ.get("PQBIT_SESSION_SECRET", "").strip()
    if env:
        raw = env
    else:
        # stable server-side secret derived from the Node vault key —
        # never leaves the node, rotates only if the vault is rebuilt
        try:
            from . import admin_send
            node = admin_send.vault_wallet("Node") or {}
            raw = node.get("secret_key") or "pqbit-session-dev"
        except Exception:
            raw = "pqbit-session-dev"
    _secret_cache[0] = hashlib.sha256(
        b"pqbit-session:" + raw.encode()).digest()
    return _secret_cache[0]


def issue_session(address: str) -> str:
    payload = base64.urlsafe_b64encode(json.dumps(
        {"a": address, "e": int(time.time()) + _SESSION_TTL},
        separators=(",", ":")).encode()).decode().rstrip("=")
    sig = hmac.new(_session_secret(), payload.encode(),
                   hashlib.sha256).hexdigest()
    return f"PQK1.{payload}.{sig}"


def verify_session(token: str):
    """-> address or None."""
    try:
        _, payload, sig = token.split(".", 2)
        want = hmac.new(_session_secret(), payload.encode(),
                        hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, want):
            return None
        pad = "=" * (-len(payload) % 4)
        d = json.loads(base64.urlsafe_b64decode(payload + pad))
        if int(d.get("e", 0)) < time.time():
            return None
        addr = d.get("a", "")
        return addr if crypto.is_address(addr) else None
    except Exception:
        return None


def _try_pqb_token(hdr: str):
    """PQB session path. -> True if g.* was populated."""
    if not hdr.startswith("PQK1."):
        return False
    addr = verify_session(hdr)
    if addr is None:
        return False
    g.uid = "pqk:" + addr
    g.user_email = None
    g.pqb_address = addr
    g.auth_via = "pqbit"
    return True


def verify_token(fn):
    """Flask decorator: require a valid Firebase ID token -> g.uid."""
    @functools.wraps(fn)
    def wrapper(*a, **kw):
        hdr = request.headers.get("Authorization", "")
        if not hdr.startswith("Bearer "):
            return jsonify({"ok": False, "error": "missing token"}), 401
        if _try_pqb_token(hdr[7:]):
            return fn(*a, **kw)
        auth = _fb()
        if auth is None:
            return jsonify({"ok": False, "error": "auth not configured"}), 503
        try:
            decoded = auth.verify_id_token(hdr[7:])
            g.uid = decoded["uid"]
            g.user_email = decoded.get("email")
            g.auth_via = "firebase"
        except Exception:
            return jsonify({"ok": False, "error": "invalid token"}), 401
        return fn(*a, **kw)
    return wrapper


def optional_token(fn):
    @functools.wraps(fn)
    def wrapper(*a, **kw):
        g.uid = None
        g.pqb_address = None
        hdr = request.headers.get("Authorization", "")
        if hdr.startswith("Bearer ") and _try_pqb_token(hdr[7:]):
            return fn(*a, **kw)
        auth = _fb()
        if auth and hdr.startswith("Bearer "):
            try:
                d = auth.verify_id_token(hdr[7:])
                g.uid = d["uid"]
                g.auth_via = "firebase"
            except Exception:
                pass
        return fn(*a, **kw)
    return wrapper


def is_admin(uid: str) -> bool:
    """Admin = Firebase custom claim 'admin' OR Firestore users/{uid}.role."""
    if not uid:
        return False
    auth = _fb()
    try:
        user = auth.get_user(uid)
        if (user.custom_claims or {}).get("admin") is True \
                or (user.custom_claims or {}).get("role") == "admin":
            return True
    except Exception:
        pass
    fs = current_app.config.get("firestore")
    if fs is not None:
        try:
            doc = fs.collection("users").document(uid).get()
            if doc.exists and doc.to_dict().get("role") == "admin":
                return True
        except Exception:
            pass
    return False


def require_admin(fn):
    @functools.wraps(fn)
    def wrapper(*a, **kw):
        if not getattr(g, "uid", None):
            return jsonify({"ok": False, "error": "auth required"}), 401
        if not is_admin(g.uid):
            return jsonify({"ok": False, "error": "admin only"}), 403
        return fn(*a, **kw)
    return wrapper


def require_admin_mofn(fn):
    """Sensitive admin ops: Firebase admin identity AND M-of-N PQB
    admin-key signatures over the request, plus a single-use nonce so a
    captured signature set can't be replayed (e.g. re-firing an old
    admin_send)."""
    @functools.wraps(fn)
    def wrapper(*a, **kw):
        if not getattr(g, "uid", None):
            return jsonify({"ok": False, "error": "auth required"}), 401
        if not is_admin(g.uid):
            return jsonify({"ok": False, "error": "admin only"}), 403
        from . import admin as _admin
        body = request.get_json(silent=True)
        ok, err = _admin.verify_admin_sigs(
            request.method, request.path,
            body if isinstance(body, dict) else {})
        if not ok:
            return jsonify({"ok": False, "error": err}), 403
        nonce = body.get("admin_nonce") if isinstance(body, dict) else None
        if not nonce or not isinstance(nonce, str) or len(nonce) > 128:
            return jsonify({"ok": False,
                            "error": "admin_nonce required"}), 400
        db = current_app.config.get("pqb_db")
        if db is not None:
            nkey = "admin_nonce:" + crypto.h3(
                crypto.canonical({"u": g.uid, "n": nonce})).hex()
            if db.get_setting(nkey):
                return jsonify({"ok": False,
                                "error": "admin_nonce already used"}), 409
            db.set_setting(nkey, "1")
        return fn(*a, **kw)
    return wrapper
