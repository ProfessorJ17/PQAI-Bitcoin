"""PQ-Bitcoin miner client — submits PoP shares to the API.

Usage:
    python -m pqbit.miner --api http://localhost:5000 --miner PQB... --threads 4

Each thread grinds nonces for SHA3-256(chain|epoch|miner|nonce) < target.
Shares are tiny (~100 bytes) — participation is the contribution, not a
hash race: a valid share inside the epoch window is the entire proof.
"""
import argparse
import hashlib
import itertools
import json
import sys
import threading
import time
import urllib.request

from . import config, crypto


def _post(api, path, payload):
    req = urllib.request.Request(
        api + path, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())


def _get(api, path):
    with urllib.request.urlopen(api + path, timeout=10) as r:
        return json.loads(r.read())


def worker(api, miner, tid, stats, stop):
    nonce = tid * 10_000_000
    target = None
    pre = None
    while not stop.is_set():
        try:
            st = _get(api, "/api/pqbit/epochs/current")
            epoch = st["epoch"]
            # precompute target locally once per epoch change
            key = (epoch,)
            if pre is None or pre[0] != key:
                bits = st.get("target_bits") or config.SHARE_TARGET_BITS
                target = 1 << (256 - bits)
                pre = (key, target, epoch)
            _, tgt, ep = pre
            while not stop.is_set():
                nonce += 1
                h = int.from_bytes(crypto.h3(crypto.canonical(
                    {"c": config.CHAIN_ID, "e": ep, "m": miner,
                     "n": nonce})), "big")
                if h < tgt:
                    r = _post(api, "/api/pqbit/mining/share",
                              {"miner": miner, "nonce": nonce})
                    stats["submitted"] += 1
                    if r.get("ok"):
                        stats["valid"] += 1
                    break  # one valid share per epoch is enough for payout
                if nonce % 200_000 == 0:
                    # epoch may have rolled — refresh
                    cur = _get(api, "/api/pqbit/epochs/current")["epoch"]
                    if cur != ep:
                        break
        except Exception:
            time.sleep(2)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", "--pool", dest="api",
                    default="http://localhost:5000")
    ap.add_argument("--miner", required=True, help="PQB miner address")
    ap.add_argument("--threads", type=int, default=2)
    a = ap.parse_args()
    if not crypto.is_address(a.miner):
        sys.exit("invalid PQB address")
    stats = {"submitted": 0, "valid": 0}
    stop = threading.Event()
    threads = [threading.Thread(target=worker,
                                args=(a.api, a.miner, i, stats, stop),
                                daemon=True) for i in range(a.threads)]
    for t in threads:
        t.start()
    print(f"[pqbit-miner] mining as {a.miner} -> {a.api}")
    try:
        while True:
            time.sleep(10)
            print(f"[pqbit-miner] shares submitted={stats['submitted']} "
                  f"valid={stats['valid']}", flush=True)
    except KeyboardInterrupt:
        stop.set()


if __name__ == "__main__":
    main()
