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
        # fallback epoch source (chain.current_epoch) so proof freshness
        # is bounded even before the first note_epoch call
        self._epoch_source = None
        # url -> fingerprint -> (ts, proven_pks): ML-DSA verification is
        # the expensive part of lease computation; peer state only
        # changes on refresh, so identical proof sets reuse the verdict
        self._proof_cache = {}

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

    def set_epoch_source(self, fn):
        """fn() -> current chain epoch, consulted when _epoch_hint is 0
        (pre-bootstrap) so proof freshness is never unbounded."""
        self._epoch_source = fn

    def _cur_epoch(self):
        if self._epoch_hint:
            return self._epoch_hint
        try:
            return int(self._epoch_source()) if self._epoch_source \
                else 0
        except Exception:
            return 0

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
                # bounded read: gossiped peers are semi-trusted — an
                # unbounded .json() lets a malicious peer OOM the node
                # with a giant state body every tick
                with requests.get(url + "/api/pqbit/p2p/state",
                                  timeout=timeout, stream=True) as r:
                    chunks, total = [], 0
                    for chunk in r.iter_content(65536):
                        total += len(chunk)
                        if total > 2_000_000:
                            raise ValueError("state response too large")
                        chunks.append(chunk)
                    st = json.loads(b"".join(chunks))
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

    def _required_proofs(self):
        """Distinct writer-key proofs a node must show to be lease-
        eligible: it must be able to produce a VALID block, which under
        WRITER_THRESHOLD>1 takes that many signatures. Capped at the
        authorized set size — threshold>n_pubs is unmeetable anyway."""
        auth = self._authorized_pubs()
        if not auth:
            return 0
        try:
            need = int(getattr(config, "WRITER_THRESHOLD", 1) or 1)
        except Exception:
            need = 1
        return max(1, min(need, len(auth)))

    def _proof_ok(self, proof, nid, url):
        """writer_proof(s) = ML-DSA sig over canonical({'node','e','pk',
        'u'}) — proves the advertiser actually holds THAT writer key
        (advertising a pubkey alone proves nothing). 'u' binds the proof
        to the endpoint URL we fetched it from: without it, proofs are
        bearer tokens and any observer could replay a victim's proofs
        under their own node_id/url to clone its lease identity.
        Freshness: the embedded epoch must be near the current epoch.
        -> pubkey hex or None."""
        if not isinstance(proof, dict):
            return None
        try:
            e = int(proof.get("e"))
        except (TypeError, ValueError):
            return None
        hint = self._cur_epoch()
        # epochs are ~3s — allow generous skew (30s) so NTP-drifted
        # peers aren't locked out; alive() already bounds state age
        if hint and abs(e - hint) > 10:
            return None
        pk = str(proof.get("pubkey", "")).lower()
        if pk not in self._authorized_pubs():
            return None
        cls = crypto.sigset_cls(proof.get("sigset"))
        if cls is None:
            return None
        try:
            if crypto.verify(cls, proof.get("pubkey"),
                             crypto.canonical({"node": nid, "e": e,
                                               "pk": pk, "u": url}),
                             proof.get("sig") or ""):
                return pk
        except Exception:
            pass
        return None

    def _proof_fingerprint(self, st):
        """Cheap identity of the proof-bearing fields — identical state
        reuses the cached verification verdict instead of re-running
        ML-DSA verifies on every lease computation."""
        try:
            return crypto.h3(crypto.canonical({
                "nid": st.get("node_id"),
                "wk": st.get("writer_keys"),
                "wp": st.get("writer_proofs")
                if st.get("writer_proofs") is not None
                else st.get("writer_proof"),
            })).hex()
        except Exception:
            return None

    def _valid_proof_pks(self, url, st):
        """Set of authorized pubkeys this peer proved possession of.
        Verdicts cached per (url, state fingerprint) for 5s — long
        enough to collapse the per-call/per-tx recomputation, short
        enough that a rotated key set is re-verified within seconds."""
        nid = st.get("node_id")
        proofs = st.get("writer_proofs")
        if proofs is None:
            p = st.get("writer_proof")          # legacy singular
            proofs = [p] if isinstance(p, dict) else []
        elif not isinstance(proofs, list):
            proofs = []
        fp = self._proof_fingerprint(st)
        now = time.time()
        if fp is not None:
            hit = self._proof_cache.get((url, fp))
            if hit and now - hit[0] < 5.0:
                return set(hit[1])
        out = set()
        for p in proofs[:8]:                    # bound verify cost
            pk = self._proof_ok(p, nid, url)
            if pk:
                out.add(pk)
        if fp is not None:
            if len(self._proof_cache) > 4096:
                self._proof_cache.clear()
            self._proof_cache[(url, fp)] = (now, frozenset(out))
        return out

    def _eligible_rec(self, url, rec, proven_out=None):
        """Peer may produce blocks: advertises >=1 authorized writer pubkey
        AND proves possession of >=_required_proofs() DISTINCT keys —
        enough to satisfy WRITER_THRESHOLD, otherwise it could win the
        lease yet emit blocks every node rejects (chain stall).
        When no writer set is configured (dev mode), producer auth is
        off — everyone eligible. `proven_out`, if given, collects the
        proven authorized pubkeys (used for lease identity)."""
        auth = self._authorized_pubs()
        if not auth:
            return True
        st = rec.get("state") or {}
        advertised = self._peer_writer_keys(rec)
        if not advertised:
            return False
        proven = self._valid_proof_pks(url, st) & advertised
        if proven_out is not None:
            proven_out.update(proven)
        return len(proven) >= self._required_proofs()

    def eligible_peer_urls(self):
        """Alive peers allowed to win the writer lease — share-relay
        targets so the designated writer always has the full share set."""
        return [url for url, rec in list(self.peers.items())
                if rec.get("state") and self.alive(rec)
                and self._eligible_rec(url, rec)]

    def _candidates(self, epoch):
        """(score, node_id, url) for eligible self + alive peers.
        Score = SHA3(canonical({'e':epoch,'k':key_id})) where key_id is
        derived from the candidate's PROVEN authorized writer keys —
        NOT the operator-chosen node_id. An operator running many nodes
        holding the same keys gets ONE lease identity (identical score
        -> a single argmin winner), so node_id grinding cannot multiply
        lease wins; with distinct per-operator keys, rotation is
        ungameable. (No writer auth configured = dev mode: fall back to
        node_id scoring, where grinding is meaningless anyway.)"""
        out = []
        auth = self._authorized_pubs()

        def _score(nid, keyset):
            if auth:
                kid = crypto.h3(crypto.canonical(
                    {"k": sorted(keyset)})).hex()
                return crypto.h3(crypto.canonical(
                    {"e": epoch, "k": kid}))
            return crypto.h3(crypto.canonical({"e": epoch, "n": nid}))

        # self is a candidate only if it could actually produce a valid
        # block: enough LOCAL writer secrets to meet WRITER_THRESHOLD
        # (same bar peers must prove via writer_proofs)
        self_keys = self._self_writer_keys()
        if (not auth or len(self_keys) >= self._required_proofs()):
            nid = NODE_ID
            out.append((_score(nid, self_keys), nid, self.self_url))
        # snapshot: learn() mutates self.peers from the sync thread
        # while request threads compute leases — a live dict would
        # raise "changed size during iteration" mid-lease
        for url, rec in list(self.peers.items()):
            if not (rec.get("state") and self.alive(rec)):
                continue
            prov = set()
            if not self._eligible_rec(url, rec, prov):
                continue
            nid = rec["state"].get("node_id") \
                or rec["state"].get("nodeId")
            if isinstance(nid, str) and nid:
                out.append((_score(nid, prov), nid, url))
        return out

    def _writer_candidate(self, epoch):
        """The winning (score, node_id, url) tuple, or None."""
        cands = self._candidates(epoch)
        return min(cands) if cands else None

    def writer_for_epoch(self, epoch: int):
        """Deterministic per-epoch writer: argmin score over eligible
        alive candidates. All honest nodes with the same view compute
        the same winner; divergent liveness views cause at worst a
        small fork that canonical ordering resolves."""
        # full-tuple min: key-derived identities make score TIES
        # expected (same keyset -> same score), and key=c[0] alone
        # would resolve them by iteration order — self is always
        # appended first, so every node would pick ITSELF and the mesh
        # would fork every epoch. (score, node_id, url) is identical
        # on every node, so the tiebreak is deterministic.
        c = self._writer_candidate(epoch)
        return c[1] if c else ""

    def writer_id(self, epoch=None):
        """Writer for `epoch` (defaults to current epoch — display only)."""
        return self.writer_for_epoch(
            epoch if epoch is not None else self._cur_epoch())

    def is_writer(self, epoch=None):
        ep = epoch if epoch is not None else self._cur_epoch()
        return bool(ep) and self.writer_for_epoch(ep) == NODE_ID

    def writer_url(self, epoch=None):
        ep = epoch if epoch is not None else self._cur_epoch()
        c = self._writer_candidate(ep)
        # c[2] is the candidate's url — self's entry already carries
        # self_url, so one lookup covers both cases
        return c[2] if c else ""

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
        """Peer whose advertised tip is canonically best, or None.
        Only peers seen within MESH_ALIVE_SECONDS count — a dead peer's
        last-known tip would otherwise keep winning 'best' and every
        sync tick would waste timeouts pulling from a corpse."""
        best_url, best_key = None, None
        for url, rec in list(self.peers.items()):
            st = rec["state"]
            if not st or not st.get("ok") or not self.alive(rec):
                continue
            key = self._tip_key(st)
            if best_key is None or key > best_key:
                best_url, best_key = url, key
        return best_url, (best_key if best_url else None)


# process-wide instance — imported by p2p endpoints and the sync loop
mesh = Mesh()
