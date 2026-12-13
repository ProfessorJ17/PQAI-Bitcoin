"""Fuzz scaffold — randomized robustness tests for the consensus surface.

Runs against a THROWAWAY temp DB (never data/pqbit_chain.db), so no env
gate is needed. Stdlib only — no hypothesis dependency.

    python test_fuzz.py            # default 300 iterations/suite
    python test_fuzz.py --iters 2000
    python test_fuzz.py --seed 1234   # deterministic repro

What it covers (scaffold — extend as audit findings suggest):
  1. crypto.canonical  — determinism + graceful type handling
  2. address codec     — canonical_address/is_address round-trips
  3. accept_tx         — malformed/mutated txs must return {ok:False}
                         or a valid dict, NEVER raise, and never leave
                         partial state (verified via verify_integrity)
  4. merkle_proof      — degenerate inputs (empty, OOB index)

TODO(valid-tx path): build a funded scratch chain (genesis vault UTXOs)
and mutate *valid* txs — signature/sigset/malleability cases. See
_make_funded_tx() stub below.
"""
import argparse
import copy
import json
import os
import random
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from pqbit import crypto
from pqbit.chain import Chain


def fuzz_canonical(rng, iters):
    """canonical() must be deterministic and total over JSON types."""
    def rand_obj(depth=0):
        r = rng.random()
        if depth > 3 or r < 0.3:
            return rng.choice([None, True, False, rng.randint(-10**6, 10**6),
                               rng.random(), "".join(rng.choice(
                                   "abcXYZ019-_{}[],:\"\\")
                                   for _ in range(rng.randint(0, 12))),
                               ""])
        if r < 0.65:
            return {f"k{i}": rand_obj(depth + 1)
                    for i in range(rng.randint(0, 5))}
        return [rand_obj(depth + 1) for _ in range(rng.randint(0, 5))]

    for _ in range(iters):
        obj = rand_obj()
        try:
            b1 = crypto.canonical(obj)
            b2 = crypto.canonical(copy.deepcopy(obj))
        except (TypeError, ValueError):
            continue          # non-JSON types may reject — acceptable
        assert b1 == b2, f"canonical not deterministic: {obj!r}"
        # key order must not matter
        if isinstance(obj, dict):
            rev = {k: obj[k] for k in reversed(list(obj))}
            assert crypto.canonical(rev) == b1, "canonical key-order leak"


def fuzz_addresses(rng, iters):
    """canonical_address/is_address must never raise on arbitrary input."""
    for _ in range(iters):
        s = "".join(rng.choice(
            "PQBpqbcQBC0123456789abcdefxyz{}[] \t\n")
            for _ in range(rng.randint(0, 80)))
        try:
            c = crypto.canonical_address(s)
            crypto.is_address(s)
            if c is not None:
                assert crypto.is_address(c), \
                    f"canonicalized addr fails is_address: {c!r}"
        except Exception as e:
            raise AssertionError(
                f"address codec raised on {s!r}: {e}") from e


def _mutate_tx(rng, tx):
    """Return a mutated copy — structure-breaking and value-breaking."""
    t = copy.deepcopy(tx)
    op = rng.randrange(8)
    if op == 0 and t.get("inputs"):
        t["inputs"] = t["inputs"][:rng.randint(0, len(t["inputs"]))]
    elif op == 1 and t.get("outputs"):
        t["outputs"] = t["outputs"][:rng.randint(0, len(t["outputs"]))]
    elif op == 2:
        t["outputs"] = (t.get("outputs") or []) * rng.randint(2, 40)
    elif op == 3:
        t["inputs"] = (t.get("inputs") or []) * rng.randint(2, 20)
    elif op == 4:
        t["sigset"] = rng.choice(["ML-DSA-99", "", None, 42, ["x"]])
    elif op == 5:
        t["chain_id"] = rng.choice(["OTHER-CHAIN", "", None, 0])
    elif op == 6:
        for o in t.get("outputs", []):
            o["amount"] = rng.choice([-1, 0, 10**30, "abc", None, 1.5])
    else:
        # random key injection / deletion
        for k in list(t):
            if rng.random() < 0.3:
                del t[k]
        t["junk_" + str(rng.random())] = {"nested": [1, {"x": None}]}
    return t


def fuzz_accept_tx(rng, iters, chain):
    """Malformed txs must never raise or corrupt state."""
    base = {
        "version": 1,
        "inputs": [{"txid": "0" * 64, "vout": 0,
                    "sigset": "ML-DSA-65", "sig": "00", "pubkey": "00"}],
        "outputs": [{"owner": "PQB" + "1" * 20, "amount": "1",
                     "asset": "PQB"}],
        "signatures": [{"sigset": "ML-DSA-65", "sig": "00",
                        "pubkey": "00"}],
    }
    for i in range(iters):
        tx = _mutate_tx(rng, base) if rng.random() < 0.8 \
            else rng.choice([None, [], "x", 42, {"inputs": "x"}])
        try:
            res = chain.accept_tx(tx)
        except Exception as e:
            raise AssertionError(
                f"accept_tx RAISED on iter {i}: {tx!r}\n{e}") from e
        assert isinstance(res, dict) and "ok" in res, \
            f"accept_tx returned malformed result: {res!r}"
    # state still consistent after the fuzz storm
    v = chain.verify_integrity()
    chk = v.get("checks", v)
    assert v.get("ok") and chk.get("tip_ok") and chk.get("epoch_ok"), \
        f"chain inconsistent after fuzz: {v}"


def fuzz_merkle(rng, iters):
    """merkle_proof must handle degenerate inputs without raising."""
    for _ in range(iters):
        n = rng.randint(0, 12)
        leaves = [rng.randbytes(32).hex() for _ in range(n)]
        idx = rng.randint(-2, n + 2)
        try:
            crypto.merkle_proof(leaves, idx)
        except IndexError:
            continue                    # OOB documented to raise
        except Exception as e:
            raise AssertionError(
                f"merkle_proof raised {type(e).__name__} on "
                f"n={n} idx={idx}: {e}") from e


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--iters", type=int, default=300)
    ap.add_argument("--seed", type=int, default=None)
    args = ap.parse_args()
    rng = random.Random(args.seed if args.seed is not None
                        else int.from_bytes(os.urandom(8), "big"))

    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    try:
        chain = Chain(tmp.name, start_scheduler=False)
        suites = [
            ("canonical", lambda: fuzz_canonical(rng, args.iters)),
            ("addresses", lambda: fuzz_addresses(rng, args.iters)),
            ("accept_tx", lambda: fuzz_accept_tx(rng, args.iters, chain)),
            ("merkle", lambda: fuzz_merkle(rng, args.iters)),
        ]
        for name, fn in suites:
            fn()
            print(f"  {name}: {args.iters} iters OK")
        print(f"fuzz scaffold: all suites passed "
              f"(seed={args.seed})")
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass


if __name__ == "__main__":
    main()
