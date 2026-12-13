"""Mesh writer-proof tests: url-binding (clone resistance), proof
cache, and epoch-hint fallback. Scratch objects only — no DB, no net.

    python test_mesh_proofs.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from pqbit import config, crypto
from pqbit.mesh import Mesh, NODE_ID


def _proof(nid, epoch, pk, sk, sigset, url):
    cls = crypto.sigset_cls(sigset)
    return {"e": epoch, "sigset": sigset, "pubkey": pk,
            "sig": crypto.sign(cls, sk, crypto.canonical(
                {"node": nid, "e": epoch, "pk": pk.lower(),
                 "u": url}))}


def _state(nid, epoch, keys, url):
    """keys = list of (pk, sk, sigset) the node claims+proves."""
    return {"ok": True, "node_id": nid, "epoch": epoch,
            "height": 1, "tip_hash": "aa", "tip_shares": 1,
            "writer_keys": sorted(k[0] for k in keys),
            "writer_proofs": [
                _proof(nid, epoch, pk, sk, sigset, url)
                for pk, sk, sigset in keys]}


def main():
    # two authorized writer keys; node V holds both (threshold met)
    sigset = "ML-DSA-65"
    _a1, pk1, sk1 = crypto.keygen()
    _a2, pk2, sk2 = crypto.keygen()
    pk1, pk2 = pk1.lower(), pk2.lower()
    old_auth = config.WRITER_PUBKEYS
    old_thresh = getattr(config, "WRITER_THRESHOLD", 1)
    config.WRITER_PUBKEYS = {pk1, pk2}
    config.WRITER_THRESHOLD = 2
    try:
        m = Mesh()
        m.set_self_url("https://node-a.example")
        m.set_epoch_source(lambda: 100)
        epoch = 100
        nid_v = "PQB-victim0001"
        nid_c = "PQB-clone000001"
        url_v = "https://victim.example"
        url_c = "https://clone.example"

        # ---- honest peer proves its keys at its own url
        st_v = _state(nid_v, epoch, [(pk1, sk1, sigset),
                                     (pk2, sk2, sigset)], url_v)
        m.peers[url_v] = {"state": st_v, "seen": time.time(),
                          "fail": 0}
        pks = m._valid_proof_pks(url_v, st_v)
        assert pks == {pk1, pk2}, f"honest proofs rejected: {pks}"

        # ---- THE CLONE: same node_id? no — clone picks victim's nid
        # and replays victim's proofs verbatim, but lives at url_c.
        # Its /state would advertise proofs signed for url_v — fetched
        # from url_c they must NOT verify.
        st_clone = _state(nid_v, epoch, [(pk1, sk1, sigset),
                                         (pk2, sk2, sigset)], url_v)
        m.peers[url_c] = {"state": st_clone, "seen": time.time(),
                          "fail": 0}
        pks_c = m._valid_proof_pks(url_c, st_clone)
        assert pks_c == set(), \
            f"CLONE SUCCEEDED — replayed proofs verified at {url_c}: {pks_c}"
        assert not m._eligible_rec(url_c,
                                   m.peers[url_c]), \
            "clone eligible for writer lease"

        # ---- a clone that RE-SIGNS for its own url still fails:
        # it doesn't hold the secrets, so it can't produce valid sigs
        # (covered by construction — keygen'd keys belong to 'victim')

        # ---- epoch freshness via source fallback: hint=0, source=100
        m._epoch_hint = 0
        assert m._cur_epoch() == 100
        stale = _state(nid_v, 50, [(pk1, sk1, sigset),
                                   (pk2, sk2, sigset)], url_v)
        pks_s = m._valid_proof_pks(url_v, stale)
        assert pks_s == set(), "stale-epoch proofs accepted"

        # ---- cache: second call hits cache (same fingerprint)
        t0 = time.time()
        for _ in range(20):
            m._valid_proof_pks(url_v, st_v)
        # can't observe cache directly; just ensure no crash + same result
        assert m._valid_proof_pks(url_v, st_v) == {pk1, pk2}

        # ---- writer_url returns candidate url (self or peer)
        # self holds NO writer keys here -> only victim eligible
        wu = m.writer_url(epoch)
        assert wu == url_v, f"writer_url={wu}, want {url_v}"
        wid = m.writer_for_epoch(epoch)
        assert wid == nid_v, wid

        print("mesh proof tests: all passed")
    finally:
        config.WRITER_PUBKEYS = old_auth
        config.WRITER_THRESHOLD = old_thresh


if __name__ == "__main__":
    main()
