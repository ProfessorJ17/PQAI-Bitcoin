"""Create PQB admin authorization keys (vault['admins']).

Admin keys are NOT Firebase claims — they are ML-DSA keypairs whose
pubkeys live in genesis_vault.json['admins']. Sensitive admin API calls
(params, freeze, vault sends, writer keys) require >=PQBIT_ADMIN_THRESHOLD
(default 2) DISTINCT signatures over the request in `admin_sigs`.

Generate (run on the node, once per admin keyholder):
    python -m pqbit.make_admin_keys --name alice
    python -m pqbit.make_admin_keys --name bob --env-seed

--env-seed derives the key from PQBIT_ADMIN_<NAME>_SEED (64-hex) so the
secret NEVER touches the vault file — recommended for real separation.
Without it the secret_key is stored in genesis_vault.json (same-file
compromise risk — fine for a single-operator setup).

Then distribute each pubkey to the node operator; threshold is enforced
by PQBIT_ADMIN_THRESHOLD on the server (default 2).
"""
import argparse
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from pqbit import admin_send, config, crypto, envload  # noqa: E402

# --env-seed reads PQBIT_ADMIN_<NAME>_SEED from the environment; load the
# node's pqbit/.env so the CLI works without manual sourcing
envload.load_env(os.path.join(BASE, "pqbit", ".env"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--env-seed", action="store_true",
                    help="derive from PQBIT_ADMIN_<NAME>_SEED env var")
    ap.add_argument("--sigset", default="ML-DSA-87")
    a = ap.parse_args()
    name = a.name.strip()
    if not name or len(name) > 40:
        sys.exit("bad name")
    cls = crypto.sigset_cls(a.sigset)
    if cls is None:
        sys.exit("unknown sigset")

    env = f"PQBIT_ADMIN_{name.upper()}_SEED"
    if a.env_seed:
        seed = os.environ.get(env, "").strip().lower()
        if len(seed) != 64:
            sys.exit(f"set {env} to 64 hex chars (32-byte seed) first")
        _ad, pk, _sk = crypto.keygen_seeded(cls, seed)
        entry = {"public_key": pk, "sigset": a.sigset,
                 "role": "Admin", "name": name, "seed_env": env}
    else:
        addr, pk, sk = crypto.keygen(cls)
        entry = {"address": addr, "public_key": pk,
                 "secret_key": sk, "sigset": a.sigset,
                 "role": "Admin", "name": name}

    vault = admin_send.load_vault()
    admins = vault.setdefault("admins", {})
    if name in admins:
        sys.exit(f"admin '{name}' already exists")
    admins[name] = entry
    admin_send.save_vault(vault)
    print(f"admin key '{name}' added -> pubkey {pk[:24]}…")
    print("server threshold: PQBIT_ADMIN_THRESHOLD (default 2)")
    print("Sign admin requests with pqbit.admin_sign or the portal "
          "admin tooling; pubkey alone authorizes nothing.")


if __name__ == "__main__":
    main()
