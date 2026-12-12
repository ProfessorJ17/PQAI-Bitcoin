"""Mesh layer: peer discovery, liveness, and the writer lease.

Topology: every node knows a set of peer base-URLs (seeds from
PQBIT_PEERS plus URLs gossiped by peers via /p2p/state). Each sync tick
every node pings all known peers' /p2p/state, records the response, and:

  - syncs blocks from the peer with the best canonical tip
  - computes the writer lease: lowest NODE_ID among nodes seen alive
    within MESH_ALIVE_SECONDS (self always counts as alive)

Exactly one writer per epoch under normal operation. A dead writer's
lease passes to the next-lowest alive node automatically; a returning
node sees it is not the lease holder and demotes to replication.

Partitions can produce two writers — fork choice in chain.py resolves
them deterministically (height -> epoch shares -> block hash).
"""
import json
import os
import secrets
import time

import requests

from . import config


def _load_node_id():
    if config.NODE_ID:
        return config.NODE_ID
    path = os.path.join(config.DATA_DIR, "node_id")
    try:
        with open(path) as f:
            nid = f.read().strip()
            if nid:
                return nid
    except OSError:
        pass
    nid = "PQB-" + secrets.token_hex(8)
    try:
        os.makedirs(config.DATA_DIR, exist_ok=True)
        with open(path, "w") as f:
            f.write(nid)
    except OSError:
        pass
    return nid


NODE_ID = _load_node_id()


class Mesh:
    """Process-wide peer pool + liveness table."""

    def __init__(self):
        # url -> {"state": dict|None, "seen": epoch_ts, "fail": int}
        self.peers = {}
        for p in config.PEERS:
            self.peers[p] = {"state": None, "seen": 0.0, "fail": 0}
        self._last_refresh = 0.0
        # lease stickiness: node_id -> consecutive refreshes seen alive.
        # The incumbent writer keeps the lease until a challenger has
        # been continuously alive for LEASE_CHALLENGE_REFRESHES rounds —
        # prevents flap/reorg churn on flaky links and clock skew.
        self._alive_streak = {}
        self._refresh_count = 0

    # ---------------------------------------------------------- peers
    def all_urls(self):
        return list(self.peers.keys())

    def learn(self, urls):
        """Merge gossiped peer URLs (bounded)."""
        for u in urls or []:
            u = str(u).strip().rstrip("/")
            # scheme allowlist — gossiped URLs are attacker-controlled;
            # without this a peer could point the sync loop at
            # file://, gopher://, or internal-network addresses (SSRF)
            if not u.startswith(("http://", "https://")):
                continue
            if not u or u == self.self_url or len(self.peers) >= \
                    config.MESH_MAX_PEERS:
                continue
            if u not in self.peers:
                self.peers[u] = {"state": None, "seen": 0.0, "fail": 0}

    def self_url(self):
        return getattr(self, "_self_url", "")

    def set_self_url(self, url):
        self._self_url = url.rstrip("/") if url else ""

    # -------------------------------------------------------- refresh
    def refresh(self, timeout=4):
        """Ping every known peer's /p2p/state; merge gossiped peer lists.
        Called once per sync tick — cheap (one GET per peer)."""
        now = time.time()
        self._last_refresh = now
        self._refresh_count += 1
        alive_now = set()
        for url, rec in list(self.peers.items()):
            try:
                st = requests.get(url + "/api/pqbit/p2p/state",
                                  timeout=timeout).json()
                if st.get("ok"):
                    rec["state"] = st
                    rec["seen"] = now
                    rec["fail"] = 0
                    nid = st.get("node_id")
                    if nid:
                        alive_now.add(nid)
                    # gossip: adopt peer lists (peers-of-peers)
                    self.learn((st.get("peers") or {}).get("urls")
                               if isinstance(st.get("peers"), dict)
                               else st.get("peer_urls"))
                else:
                    rec["fail"] += 1
            except Exception:
                rec["fail"] += 1
        # update per-node alive streaks (self always alive)
        alive_now.add(NODE_ID)
        for nid in list(self._alive_streak):
            if nid not in alive_now:
                del self._alive_streak[nid]
        for nid in alive_now:
            self._alive_streak[nid] = self._alive_streak.get(nid, 0) + 1

    def alive(self, rec):
        return (time.time() - rec["seen"]) <= config.MESH_ALIVE_SECONDS

    # ------------------------------------------------------ lease/elect
    def _candidates(self):
        """(node_id, url) for self + peers seen alive recently."""
        out = [(NODE_ID, self.self_url)]
        for url, rec in self.peers.items():
            if rec["state"] and self.alive(rec):
                nid = (rec["state"].get("node_id")
                       or rec["state"].get("nodeId"))
                if nid:
                    out.append((nid, url))
        return out

    # consecutive refreshes a challenger must be alive before it can
    # take the lease from an incumbent (~2 sync ticks by default)
    LEASE_CHALLENGE_REFRESHES = 2

    def writer_id(self):
        """Writer lease with hysteresis.

        Candidates = self + peers seen alive within MESH_ALIVE_SECONDS.
        The lowest-id candidate normally wins — BUT an incumbent writer
        keeps the lease until a lower-id challenger has been continuously
        alive for LEASE_CHALLENGE_REFRESHES refreshes. This prevents
        lease flap (and the reorg churn it causes) when liveness
        flickers on a flaky link."""
        cands = self._candidates()
        if not cands:
            return NODE_ID
        best = min(c[0] for c in cands)
        # incumbent = lowest-id candidate that has EVER been seen as
        # writer... simplest stable rule: if best == a node that was
        # writer recently, keep it unless challenged
        prev = getattr(self, "_last_writer", None)
        streak = self._alive_streak
        if prev and prev in {c[0] for c in cands}:
            # incumbent alive — does anyone with lower id qualify?
            challengers = [c[0] for c in cands
                           if c[0] < prev
                           and streak.get(c[0], 0)
                           >= self.LEASE_CHALLENGE_REFRESHES]
            if challengers:
                self._last_writer = min(challengers)
            else:
                self._last_writer = prev
            return self._last_writer
        self._last_writer = best
        return best

    def is_writer(self):
        return self.writer_id() == NODE_ID

    def writer_url(self):
        wid = self.writer_id()
        if wid == NODE_ID:
            return self.self_url
        for nid, url in self._candidates():
            if nid == wid:
                return url
        return ""

    # --------------------------------------------------- best-chain pick
    def _tip_key(self, st):
        """Canonical ordering for tips: height, epoch shares, hash.
        Matches chain.canonical_better — keep in sync."""
        return (int(st.get("height", -1)),
                int(st.get("tip_shares") or 0),
                str(st.get("tip_hash") or ""))

    def best_peer(self):
        """Peer whose advertised tip is canonically best, or None."""
        best_url, best_key = None, None
        for url, rec in self.peers.items():
            st = rec["state"]
            if not st or not st.get("ok"):
                continue
            key = self._tip_key(st)
            if best_key is None or key > best_key:
                best_url, best_key = url, key
        return best_url, (best_key if best_url else None)


# process-wide instance — imported by p2p endpoints and the sync loop
mesh = Mesh()
