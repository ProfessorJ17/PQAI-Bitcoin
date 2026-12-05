"""PQB node — one-command entry point.

    python pqbit_node.py                    # run a primary node
    python pqbit_node.py --follower --peer https://node.example.com
    python pqbit_node.py --verify           # audit local chain, exit
    python pqbit_node.py --watch            # run under the watchdog

Roles:
    primary  (default) — settles epochs, produces blocks, serves writes
    follower           — replicates + verifies, serves reads, forwards
                         txs/shares to peers. Bootstraps from snapshot.

Env overrides: PQBIT_ROLE, PQBIT_PEERS, PQBIT_NODE_TOKEN, PQBIT_DB_PATH,
PQBIT_PORT (see pqbit/config.py).
"""
import argparse
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)


def main():
    ap = argparse.ArgumentParser(description="PQAI-Bitcoin node")
    ap.add_argument("--follower", action="store_true",
                    help="run as replica node")
    ap.add_argument("--peer", action="append", default=[],
                    help="peer base URL (repeatable); implies follower")
    ap.add_argument("--primary", action="store_true",
                    help="force primary role (default)")
    ap.add_argument("--verify", action="store_true",
                    help="audit the local chain and exit")
    ap.add_argument("--watch", action="store_true",
                    help="run under pqbit_watchdog.py supervision")
    ap.add_argument("--miner", default="",
                    help="PQB address to mine for (with --watch)")
    a = ap.parse_args()

    if a.verify:
        # read-only audit — does NOT take the node lock, so it works
        # against a live running node (sqlite WAL allows concurrent reads)
        from pqbit import config
        from pqbit.chain import Chain
        from pqbit.db import DB
        db = DB(config.DB_PATH)
        chain = Chain(db.path, start_scheduler=False)
        r = chain.verify_integrity()
        db.close()
        import json
        print(json.dumps(r, indent=2))
        sys.exit(0 if r.get("ok") else 1)

    if a.watch:
        import subprocess
        cmd = [sys.executable, os.path.join(BASE, "pqbit_watchdog.py")]
        if a.miner:
            cmd += ["--miner", a.miner]
        sys.exit(subprocess.call(cmd, cwd=BASE))

    # role resolution: explicit flags > env > default primary
    if a.peer or a.follower:
        os.environ["PQBIT_ROLE"] = "follower"
        if a.peer:
            os.environ["PQBIT_PEERS"] = ",".join(a.peer)
    elif a.primary:
        os.environ["PQBIT_ROLE"] = "primary"

    from pqbit_app import app  # create_app() already ran at import
    port = int(os.environ.get("PQBIT_PORT", "5000"))
    role = os.environ.get("PQBIT_ROLE", "primary")
    print(f"[pqbit-node] role={role} port={port} "
          f"peers={os.environ.get('PQBIT_PEERS', '-')}", flush=True)
    try:
        app.run(host="0.0.0.0", port=port, threaded=True)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            app.config["pqb_chain"].stop()
        except Exception:
            pass
        try:
            app.config["pqb_db"].close()
        except Exception:
            pass


if __name__ == "__main__":
    main()
