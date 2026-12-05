"""Firebase Auth — identity ONLY. The ledger never trusts Firestore for
state; it only verifies ID tokens and reads the admin role."""
import functools

from flask import current_app, g, jsonify, request


def _fb():
    return current_app.config.get("firebase_auth")


def verify_token(fn):
    """Flask decorator: require a valid Firebase ID token -> g.uid."""
    @functools.wraps(fn)
    def wrapper(*a, **kw):
        auth = _fb()
        if auth is None:
            return jsonify({"ok": False, "error": "auth not configured"}), 503
        hdr = request.headers.get("Authorization", "")
        if not hdr.startswith("Bearer "):
            return jsonify({"ok": False, "error": "missing token"}), 401
        try:
            decoded = auth.verify_id_token(hdr[7:])
            g.uid = decoded["uid"]
            g.user_email = decoded.get("email")
        except Exception as e:
            return jsonify({"ok": False, "error": f"bad token: {e}"}), 401
        return fn(*a, **kw)
    return wrapper


def optional_token(fn):
    @functools.wraps(fn)
    def wrapper(*a, **kw):
        g.uid = None
        hdr = request.headers.get("Authorization", "")
        auth = _fb()
        if auth and hdr.startswith("Bearer "):
            try:
                d = auth.verify_id_token(hdr[7:])
                g.uid = d["uid"]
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
