"""Grant/revoke PQ-Bitcoin admin — uses Firebase CUSTOM CLAIMS (unforgeable;
clients can never set claims themselves, unlike Firestore fields which the
rules may allow users to write on their own doc).

Usage:
    python -m pqbit.make_admin --email you@example.com            # grant
    python -m pqbit.make_admin --email you@example.com --revoke   # revoke
    python -m pqbit.make_admin --uid <firebase-uid>               # grant by uid

Run from C:\\BitCoin with the qcoin_venv python.
"""
import argparse
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEY = os.path.join(BASE,
    "mainframe-e3b13-firebase-adminsdk-fbsvc-f49d24aa6b.json")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--email")
    ap.add_argument("--uid")
    ap.add_argument("--revoke", action="store_true")
    a = ap.parse_args()
    if not a.email and not a.uid:
        sys.exit("need --email or --uid")

    import firebase_admin
    from firebase_admin import auth, credentials
    if not firebase_admin._apps:
        firebase_admin.initialize_app(credentials.Certificate(KEY))

    if a.email:
        user = auth.get_user_by_email(a.email)
    else:
        user = auth.get_user(a.uid)
    claims = dict(user.custom_claims or {})
    if a.revoke:
        claims.pop("admin", None)
        claims.pop("role", None)
    else:
        claims["admin"] = True
        claims["role"] = "admin"
    auth.set_custom_user_claims(user.uid, claims)
    print(f"{'revoked' if a.revoke else 'granted'} admin -> "
          f"{user.email or user.uid} ({user.uid})")
    print("NOTE: user must sign out/in (or refresh token) for the "
          "claim to appear in new ID tokens.")


if __name__ == "__main__":
    main()
