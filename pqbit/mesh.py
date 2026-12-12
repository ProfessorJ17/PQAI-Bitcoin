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
import ipaddress
import json
import os
import secrets
import socket
import time
from urllib.parse import urlparse

import requests

from . import config, crypto


def _ip_blocked(ip) -> bool:
    """Addresses no peer URL may resolve to. RFC1918/ULA stay allowed —
    LAN mesh is a legitimate deployment; loopback, link-local (incl. the
    169.254.169.254 cloud-metadata endpoint), multicast, unspecified and
    reserved space are not."""
    return (ip.is_loopback or ip.is_link_local or ip.is_multicast
            or ip.is_unspecified or ip.is_reserved)


_url_verdicts = {}   # url -> (checked_ts, allowed)
_URL_VERDICT_TTL = 300.0


def _resolve(host: str):
    try:
        return [ipaddress.ip_address(ai[4][0])
                for ai in socket.getaddrinfo(host, None)]
    except Exception:
        return []


def peer_url_allowed(url: str) -> bool:
    """SSRF guard for peer URLs. Gossiped URLs are attacker-controlled:
    without this a peer could point the sync loop at loopback, link-local
    metadata endpoints, or internal services. Verdicts are cached briefly
    so the per-tick refresh doesn't re-resolve DNS for every peer."""
    u = str(url or "").strip()
    if not u.startswith(("http://", "https://")):
        return False
    now = time.time()
    hit = _url_verdicts.get(u)
    if hit and now - hit[0] < _URL_VERDICT_TTL:
        return hit[1]
    ok = False
    try:
        p = urlparse(u)
        host = p.hostname
        if host and p.scheme in ("http", "https"):
            try:
                ip = ipaddress.ip_address(host)
                ok = not _ip_blocked(ip)
            except ValueError:
                host_l = host.lower()
                if host_l != "localhost":
                    ips = _resolve(host_l)
                    ok = bool(ips) and all(
                        not _ip_blocked(ip) for ip in ips)
    except Exception:
        ok = False
    _url_verdicts[u] = (now, ok)
    if len(_url_verdicts) > 4096:
        _url_verdicts.clear()
    return ok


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
        # current chain epoch, set by callers that know it (sync loop,
        # /p2p/state) — used to bound writer-proof freshness
        self._epoch_hint = 0

    # ---------------------------------------------------------- peers
    def all_urls(self):
        return list(self.peers.keys())

    def learn(self, urls):
        """Merge gossiped peer URLs (bounded)."""
        for u in urls or []:
            u = str(u).strip().rstrip("/")
            # scheme + SSRF allowlist — gossiped URLs are
            # attacker-controlled; without this a peer could point the
            # sync loop at file://, gopher://, loopback, link-local
            # metadata endpoints, or internal-network addresses
            if not peer_url_allowed(u):
                continue
            if not u or u == self.self_url or len(self.peers) >= \
                    config.MESH_MAX_PEERS:
                continue
            if u not in self.peers:
                self.peers[u] = {"state": None, "seen": 0.0, "fail": 0}

    @property
    def self_url(self):
        return getattr(self, "_self_url", "")

    def set_self_url(self, url):
        self._self_url = url.rstrip("/") if url else ""

    def note_epoch(self, epoch):
        """Chain epoch hint for writer-proof freshness checks."""
        try:
            self._epoch_hint = int(epoch)
        except (TypeError, ValueError):
            pass

    # -------------------------------------------------------- refresh
    def refresh(self, timeout=4):
        """Ping every known peer's /p2p/state; merge gossiped peer lists.
        Called once per sync tick — cheap (one GET per peer)."""
        now = time.time()
        self._last_refresh = now
        self._refresh_count += 1
        alive_now = set()
        for url, rec in list(self.peers.items()):
            # re-check at fetch time: a hostname vetted at learn() can
            # re-resolve to a blocked address later (DNS rebinding), and
            # config seeds are covered by the same cached verdict
            if not peer_url_allowed(url):
                rec["fail"] += 1
                continue
            try:
                st = requests.get(url + "/api/pqbit/p2p/state",
                                  timeout=timeout).json()
                if st.get("ok"):
                    rec["state"] = st
                    rec["seen"] = now
                    rec["fail"] = 0
                    nid = st.get("node_id")
                    # node_id is peer-controlled — accept only sane
                    # strings; a non-str value would crash min() in
                    # writer_id() and stall the whole sync loop
                    if isinstance(nid, str) and 0 < len(nid) <= 100:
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
    def _authorized_pubs(self):
        return {p.lower() for p in config.WRITER_PUBKEYS}

    def _self_writer_keys(self):
        """Authorized writer pubkeys THIS node holds secrets for."""
        auth = self._authorized_pubs()
        if not auth:
            return set()
        try:
            from . import admin_send
            return {str(w.get("public_key", "")).lower()
                    for w in admin_send.writer_keys()
                    if str(w.get("public_key", "")).lower() in auth}
        except Exception:
            return set()

    def _peer_writer_keys(self, rec):
        st = rec.get("state") or {}
        pks = st.get("writer_keys")
        if not isinstance(pks, list):
            return set()
        return {str(p).lower() for p in pks} & self._authorized_pubs()

    def _proof_ok(self, proof, nid):
        """writer_proof = ML-DSA sig over canonical({'node','e'}) —
        proves the advertiser actually holds an authorized writer key
        (advertising a pubkey alone proves nothing). Freshness: the
        embedded epoch must be near our epoch hint."""
        if not isinstance(proof, dict):
            return False
        try:
            e = int(proof.get("e"))
        except (TypeError, ValueError):
            return False
        hint = self._epoch_hint
        # epochs are ~3s — allow generous skew (30s) so NTP-drifted
        # peers aren't locked out; alive() already bounds state age
        if hint and abs(e - hint) > 10:
            return False
        pk = str(proof.get("pubkey", "")).lower()
        if pk not in self._authorized_pubs():
            return False
        cls = crypto.sigset_cls(proof.get("sigset"))
        if cls is None:
            return False
        msg = crypto.canonical({"node": nid, "e": e})
        try:
            return crypto.verify(cls, proof.get("pubkey"), msg,
                                 proof.get("sig") or "")
        except Exception:
            return False

    def _eligible_rec(self, rec):
        """Peer may produce blocks: advertises >=1 authorized writer pubkey
        AND proves possession with a fresh signature. When no writer set
        is configured (dev mode), producer auth is off — everyone eligible."""
        if not self._authorized_pubs():
            return True
        st = rec.get("state") or {}
        if not self._peer_writer_keys(rec):
            return False
        return self._proof_ok(st.get("writer_proof"),
                              st.get("node_id"))

    def eligible_peer_urls(self):
        """Alive peers allowed to win the writer lease — share-relay
        targets so the designated writer always has the full share set."""
        return [url for url, rec in self.peers.items()
                if rec.get("state") and self.alive(rec)
                and self._eligible_rec(rec)]

    def _candidates(self, epoch):
        """(score, node_id, url) for eligible self + alive peers.
        Score = SHA3(canonical({'e':epoch,'n':node_id})) — depends ONLY
        on the epoch index and node_id, both position-independent, so
        every node computes the identical winner for epoch e no matter
        where it is in the chain. (A peer-tip seed would make the winner
        depend on local sync height — different nodes would disagree.)"""
        out = []
        if self._self_writer_keys() or not self._authorized_pubs():
            nid = NODE_ID
            out.append((crypto.h3(crypto.canonical(
                {"e": epoch, "n": nid})), nid, self.self_url))
        for url, rec in self.peers.items():
            if not (rec.get("state") and self.alive(rec)
                    and self._eligible_rec(rec)):
                continue
            nid = rec["state"].get("node_id") \
                or rec["state"].get("nodeId")
            if isinstance(nid, str) and nid:
                out.append((crypto.h3(crypto.canonical(
                    {"e": epoch, "n": nid})), nid, url))
        return out

    def writer_for_epoch(self, epoch: int):
        """Deterministic per-epoch writer: argmin score over eligible
        alive candidates. All honest nodes with the same view compute
        the same winner; divergent liveness views cause at worst a
        small fork that canonical ordering resolves."""
        cands = self._candidates(epoch)
        if not cands:
            return ""
        return min(cands, key=lambda c: c[0])[1]

    def writer_id(self, epoch=None):
        """Writer for `epoch` (defaults to epoch hint — display only)."""
        return self.writer_for_epoch(epoch if epoch is not None
                                     else self._epoch_hint)

    def is_writer(self, epoch=None):
        return bool(self.writer_for_epoch(
            epoch if epoch is not None else self._epoch_hint)) \
            and self.writer_for_epoch(
                epoch if epoch is not None else self._epoch_hint) \
            == NODE_ID

    def writer_url(self, epoch=None):
        wid = self.writer_for_epoch(epoch if epoch is not None
                                    else self._epoch_hint)
        if wid == NODE_ID:
            return self.self_url
        for _s, nid, url in self._candidates(
                epoch if epoch is not None else self._epoch_hint):
            if nid == wid:
                return url
        return ""

    # --------------------------------------------------- best-chain pick
    def _tip_key(self, st):
        """Canonical ordering for tips: height, epoch shares, hash.
        Matches chain.canonical_better — keep in sync.
        Peer-controlled values: a malformed height ("abc") must not
        crash the sync loop — treat it as the worst possible tip."""
        try:
            return (int(st.get("height", -1)),
                    int(st.get("tip_shares") or 0),
                    str(st.get("tip_hash") or ""))
        except (TypeError, ValueError):
            return (-1, 0, "")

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
