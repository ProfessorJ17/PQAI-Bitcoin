"""Sign an admin API request with PQB admin keys -> admin_sigs payload.

Usage (run wherever the admin secret lives — node vault or env seed):

    python -m pqbit.admin_sign --name alice \
        --method POST --path /api/pqbit/admin/freeze \
        --body '{"address":"PQB...","frozen":true}'

Prints a JSON object to merge into the request body:
    {"admin_nonce": "...", "admin_sigs": [{sigset,pubkey,sig}, ...]}

Repeat --name for each signer needed to reach PQBIT_ADMIN_THRESHOLD.
The signature covers canonical({m,p,b}) where b is the body WITHOUT
admin_sigs but WITH admin_nonce — so generate the nonce FIRST, then
sign. This tool does both in one step.
"""
import argparse
import json
import os
import secrets
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from pqbit import admin_send, crypto, envload  # noqa: E402
# admin seeds live in pqbit/.env — load it so --env-seed keys resolve
# without the caller having to source the file first
envload.load_env(os.path.join(BASE, "pqbit", ".env"))


def _sk_for(entry: dict) -> str:
    sk = entry.get("secret_key")
    if sk:
        return sk
    env = entry.get("seed_env")
    seed = os.environ.get(env, "").strip().lower() if env else ""
    if len(seed) != 64:
        raise ValueError(f"admin seed {env} missing or invalid")
    _a, pk, sk2 = crypto.keygen_seeded(
        crypto.sigset_cls(entry.get("sigset")), seed)
    if pk != entry.get("public_key"):
        raise ValueError(f"admin seed {env} does not match pubkey")
    return sk2


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", action="append", required=True,
                    help="admin key name in vault['admins'] (repeatable)")
    ap.add_argument("--method", required=True)
    ap.add_argument("--path", required=True)
    ap.add_argument("--body", default="{}",
                    help="JSON body WITHOUT admin_sigs/admin_nonce")
    a = ap.parse_args()

    body = json.loads(a.body)
    if not isinstance(body, dict):
        sys.exit("--body must be a JSON object")
    if "admin_sigs" in body or "admin_nonce" in body:
        sys.exit("do not include admin_sigs/admin_nonce in --body")

    nonce = secrets.token_hex(16)
    signed_body = dict(body)
    signed_body["admin_nonce"] = nonce
    msg = crypto.canonical({"m": a.method.upper(), "p": a.path,
                            "b": signed_body})

    vault = admin_send.load_vault()
    admins = vault.get("admins") or {}
    sigs = []
    for name in a.name:
        entry = admins.get(name)
        if not isinstance(entry, dict):
            sys.exit(f"no admin key '{name}' in vault['admins']")
        cls = crypto.sigset_cls(entry.get("sigset"))
        if cls is None:
            sys.exit(f"bad sigset on admin '{name}'")
        sk = _sk_for(entry)
        sigs.append({"sigset": entry.get("sigset"),
                     "pubkey": entry["public_key"],
                     "sig": crypto.sign(cls, sk, msg)})

    out = dict(body)
    out["admin_nonce"] = nonce
    out["admin_sigs"] = sigs
    print(json.dumps(out))


if __name__ == "__main__":
    main()
