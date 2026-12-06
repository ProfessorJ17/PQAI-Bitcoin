# ℚ — PQAI-Bitcoin (PQB)

**The post-quantum cryptocurrency. Pure PQ — no hybrid, no classical fallback in the money path.**

PQ-Bitcoin is a standalone cryptocurrency built from the ground up on
NIST-standardized post-quantum cryptography. Every signature, every key
exchange, every hash on the ledger is quantum-resistant — and the protocol is
crypto-agile by design, so it survives not just quantum computers but the next
cryptanalytic surprise ("PQAI": post-quantum *and* AI-assisted-attack resilient).

---

## Why pure PQ — and why "PQAI"

Most "post-quantum" projects are hybrids: classical ECDSA/secp256k1 *plus* a PQ
scheme, so they survive quantum but stay exposed to everything else. **PQB has
no classical cryptography anywhere in consensus, keys, or hashing.**

| Layer | Algorithm | Standard |
|---|---|---|
| Transaction signatures | **ML-DSA-44 / 65 / 87** | FIPS 204 |
| Key encapsulation (wallet backup) | **ML-KEM-768** | FIPS 203 |
| All hashing (blocks, txids, addresses, shares) | **SHA3-256 / SHA3-512** | FIPS 202 |
| Address encoding | Base58Check over SHA3-256 digest | — |

**PQAI** adds the second threat model on top of quantum:

- **AI-assisted cryptanalysis** — conservative, NIST-standardized primitives
  only; no homebrew math, no novel assumptions to get AI-audited into breaking.
- **AI-found implementation bugs** — strict canonical encodings (byte-identical
  JS↔Python tx serialization), amount strings validated by
  `^(0|[1-9][0-9]*)$`, hard input/output/sig-size bounds on every transaction.
- **Crypto-agility without lock-in** — every signature carries a `sigset`
  algorithm tag; `/crypto/capabilities` advertises `verify_all` (history never
  invalidates) vs `preferred_sigset` (what new keys use). A future primitive —
  SLH-DSA, a hybrid, whatever survives — drops into the registry and the
  network rotates **without a fork**.
- **Sovereign keys** — ML-DSA secret keys are client-held, AES-GCM at rest,
  shown once. The ledger verifies; it never custodies.

If post-quantum cryptography itself ever falls, tagged signatures mean history
stays valid and a new scheme activates by policy — the chain doesn't brick.

**Transport PQ ≠ ledger PQ.** Fintech "post-quantum" announcements (e.g. X
Money's 2025 TLS 1.3 + `X25519MLKEM-768` + P-384 certs) are hybrid *transport*
protections — real work, but the certificates are still classical elliptic
curves and the money layer is custodial/out of scope. PQB's PQ coverage is at
the layer a quantum computer can actually forge: every transaction signature
is ML-DSA, payment payloads use ML-KEM, and no classical primitive exists in
the money path — not even as a fallback. Whitepaper §1.3a has the layer-by-layer
comparison.

---

## Consensus — Proof-of-Participation (PoP)

Not hash races. Not "presence" (which proxies and heartbeats can fake).

- Every **3 seconds** is an epoch.
- Miners submit tiny PoW-lite shares: `SHA3-256(chain_id ‖ epoch ‖ miner ‖ nonce) < target`.
- At epoch close, the pot — **1 PQB emission + accrued fees + carry** — splits
  **equally** among every unique miner who submitted ≥1 valid share *inside that
  epoch's window*. The window is the proof; idle sockets earn nothing.
- Unused pots roll forward, never burn. ~10.5M PQB/year until the 1B cap.

Why PoP: deterministic to audit, Sybil-resistant by equal-split economics, zero
energy waste, and no 51%/selfish-mining vector on emission.

**Efficiency, quantified.** A share is one ML-DSA sign + one hash — microseconds
of CPU. An always-on node + miner draws on the order of tens of watts; at ~50 W
a year of operation is ~440 kWh, so **~95 years of continuous PQB operation ≈
4 years of one average U.S. household's electricity** (EIA avg ~10,800 kWh/yr).
The Cambridge Bitcoin Electricity Consumption Index puts Bitcoin's network near
150 TWh/yr — PoP's consensus layer adds effectively zero energy beyond running
the software. Full math in whitepaper §4.7.

**Design lineage.** Satoshi's SHA-256d PoW was the quantum-*safe* half of the
Bitcoin design (Grover halves hash security, never breaks it); the ECDSA
signature layer was always the vulnerable part — Hal Finney flagged quantum
risk on the bitcoin list in 2011, and the migration is still unfinished.
PQB starts post-quantum: ML-DSA/ML-KEM/SHA3 from genesis plus a signature
registry so future algorithms retire cleanly. Whitepaper §1.4.

---

## Ledger design

- **UTXO model** — native double-spend protection, Bitcoin-style.
- **Mempool** — optimistic spend marking, **no RBF** (kills fee-sniping/pinning).
- **txid excludes signatures** — no transaction malleability.
- **chain_id bound into every signature** — no cross-chain replay.
- **ML-DSA is deterministic** — nonce reuse is impossible by construction.
- **Canonical JSON serialization** — identical bytes in Python and browser JS,
  verified byte-for-byte (same txid both sides).
- **Amounts are decimal strings on the wire** — 12-decimal base units exceed
  JS safe-integer; clients use `BigInt`, chain validates canonical form only.
- **Multi-asset UTXOs** — PQB (fee-bearing) and RHD (must balance exactly,
  fee-exempt pure-asset txs allowed so RHD burns work without PQB for fees).

---

## Tokenomics

| Item | Value |
|---|---|
| Max supply | **1,000,000,000 PQB** (hard cap, consensus-enforced) |
| Decimals | 12 (1 PQB = 10¹² base units) |
| Emission | 1 PQB / 3s epoch, flat (~95 years) |
| Premine | 3,664,110 PQB (0.37%) — Qatoshi / Creator / Treasury / Pool |
| Launch price | **$0.005/PQB** — "the price Bitcoin first sold for" (2010 pizza sale) |
| RHD | $5 membership voucher, fixed supply 7,700, redeemable for $5 of PQB |

**RHD redemption** (`pqbit/redeem.py`): burn RHD to a provably-unspendable
address → `/rhd/redeem` verifies the confirmed tx →
`RHD_ONCHAIN_REDEEM=False` credits **$5 USD** toward the next PQB checkout;
`True` pays PQB at spot from Treasury, gated by a 2× reserve check.

---

## Architecture

```
pqbit/                  # the chain — pure Python, Flask API
├── chain.py            # UTXO ledger, mempool, PoP epoch settlement
├── crypto.py           # ML-DSA/ML-KEM/SHA3 + SIGSETS/KEMSETS registry
├── api.py              # REST: wallets, txs, mining, Stripe, BTC, admin
├── compat.py           # legacy-shape endpoints backed by real chain data
├── redeem.py           # RHD burn → $5 credit / on-chain payout
├── stripe_pay.py       # Stripe checkout + webhook (idempotent crediting)
├── btc_rails.py        # BTC deposits → PQB via mempool.space, OP_RETURN memo
├── admin.py            # params, freeze, audit log
├── admin_send.py       # genesis-vault signed sends (Treasury payouts)
├── miner.py            # standalone PoP miner client
└── p2p.py              # node replication: blocks/state/mempool/snapshot/txproof

newbitcoin/             # the SPA (vanilla JS, no build step)
├── pqcrypto.js         # real SHA3-256/Keccak, base58check, canonical JSON —
│                       # byte-identical to the Python chain
├── wallet.js           # ML-DSA wallets, AES-GCM vault, signed txs
├── mining.js           # browser PoP share grinder
└── index.html          # UI shell

PQB.html                # single-file landing page (GitHub Pages)
explorer/               # block explorer SPA (GitHub Pages /explorer/)
deploy/                 # GCP VM setup: systemd unit, nginx, setup script
pqbit_app.py            # Flask factory — API + SPA + schedulers + BTC scanner
```

**Auth:** Firebase Auth verifies identity *only* — the ledger never trusts
Firestore for state. Admin = unforgeable Firebase custom claim.

**Crypto-agility:** `GET /api/pqbit/crypto/capabilities` returns `verify_all`
(every scheme that must keep working) and `preferred_sigset` (the hot-swap
lever, admin-rotatable). New primitives are added to `crypto.SIGSETS`; clients
adopt them automatically while history keeps verifying.

---

## Payments

- **Stripe** — RHD membership vouchers ($5) and PQB digital-credit top-ups,
  framed as stored-value digital goods. Webhook-verified crediting only;
  session-ID idempotency prevents double-payouts on retries. PQB payouts
  spend real Treasury UTXOs — no minting from thin air. Raw coin sales route
  through the trustless BTC rails instead.
- **BTC rails** — send BTC to the treasury address with an
  `OP_RETURN: pqbc:<your-PQB-address>` memo; credited after 2 confirmations at
  the `pqb_usd_price` oracle (BTC price from CoinGecko, cached).

---

## Network resilience — mesh nodes, automatic failover

PQB runs as a **verifiable mesh**, not a single point of failure.
Two modes, both built on the same replication layer:

| Mode | Env | Behavior |
|---|---|---|
| Star (default) | `PQBIT_ROLE=primary/follower` | one writer + verified replicas |
| **Mesh** | `PQBIT_MESH=1` | peer gossip, any-node sync, **automatic writer failover** |

**Mesh mode** (`PQBIT_MESH=1` + `PQBIT_PEERS` seeds):

- **Peer discovery:** every node gossips its peer list via `/p2p/state`;
  the pool self-organizes (bounded by `PQBIT_MESH_MAX_PEERS`). No central
  bootstrap beyond the seed list.
- **Writer lease (hysteresis):** exactly one node settles each epoch —
  the lowest `NODE_ID` among nodes seen alive within
  `PQBIT_MESH_ALIVE` seconds (default 15s). Node IDs are stable per node
  (`data/node_id` or `PQBIT_NODE_ID` env). The incumbent keeps the lease
  unless a lower-id challenger stays continuously alive for 2 refresh
  rounds, so flaky links/clock skew can't flap the writer and churn
  reorgs.
- **Automatic failover:** writer dies → next-lowest live node_id takes
  over within seconds, resumes settlement from the replicated
  `epoch_cursor` with zero manual steps. Writer returns → it reclaims the
  lease and the old writer demotes to replication automatically.
- **Fork choice:** competing tips order by `(height, epoch shares,
  block hash)` — deterministic on every node. Same-height conflicts
  trigger `reorg_to()`: rollback to the common ancestor and replay the
  winning chain; rolled-back txs return to mempool.
- **Writes:** txs/shares submitted to any node forward to the current
  lease holder, so clients can hit any mesh node.
- **Bootstrap:** an empty node downloads `/p2p/snapshot` from any peer
  instead of self-genesis — a fresh node can never fork the chain at
  genesis.

Star-mode roles still work: `PQBIT_ROLE=follower` + `PQBIT_PEERS` gives a
read-only hot standby that promotes manually (`PQBIT_ROLE=primary` +
restart) if the primary is lost permanently.

- **Sync:** `GET /api/pqbit/p2p/blocks?after=N` feeds full block payloads;
  `Chain.import_block()` re-verifies height/prev-hash/block-hash, every
  ML-DSA signature, UTXO ownership and conservation rules — a malicious
  peer can waste bandwidth but cannot forge state.
- **State replication:** each v2 block's `coinbase.meta` commits the full
  settlement state (issued, carry, fee pool, pending payouts, consensus
  param overrides, freeze set) inside the block hash — followers apply it
  verbatim, so economics can't drift or be rewritten in transit.
- **Bootstrap:** empty followers download `/p2p/snapshot` (token-gated
  SQLite backup via `PQBIT_NODE_TOKEN`) then sync incrementally.
- **Mempool + writes:** nodes gossip `/p2p/mempool` and forward user txs
  (`/p2p/tx`) and mining shares (`/mining/share`) to the current writer
  (mesh lease holder, or primaries in star mode), so any node can serve
  users.
- **SPV:** v2 blocks carry `tx_root` (SHA3 merkle root); `/p2p/headers`
  feeds light clients and `/p2p/txproof/<txid>` returns inclusion proofs.
- **Public self-verification:** `GET /api/pqbit/p2p/verify` (and
  `python pqbit_node.py --verify` on any node) recomputes every block
  hash, checks prev-hash linkage genesis→tip, epoch-cursor consistency,
  and **supply conservation** — `issued == unspent UTXOs + pending
  payouts + fee pool + in-flight mempool outputs`. Anyone can audit any
  node; `ok:false` names the exact failing check.
- **Promotion:** mesh mode needs none — the lease moves automatically.
  Star mode: set `PQBIT_ROLE=primary` on a follower and restart — it
  resumes settling from the last epoch with the complete ledger.

**Process safety:** `pqbit_app.py` takes a per-database lock — a second
instance on the same DB refuses to start (no more split-brain dev
servers). `pqbit_watchdog.py` supervises node + miner, writes PID files
to `data/`, auto-restarts crashes with backoff, and stops the whole tree
cleanly on Ctrl+C. Windows helpers: `deploy/windows/start_pqb.bat` /
`stop_pqb.bat` (PID-file based — never `taskkill /IM python.exe`).
`start_pqb.bat` loads an optional `pqbit_node.env` (`KEY=VALUE` lines,
gitignored) so `PQBIT_MESH`/`PQBIT_PEERS`/`PQBIT_NODE_ID`/`PQBIT_ROLE`
survive reboots.

**Backups:** `python pqbit_backup.py` writes a consistent SQLite snapshot
(safe while the node runs) plus an AES-256-GCM-encrypted bundle of
`.env`, `genesis_vault.json`, `node_id`, and the backup key into
`data/backups/` (keeps last 48). A `PQB-Backup` scheduled task runs it
hourly; `PQBIT_BACKUP_KEY` overrides the auto-generated `data/backup.key`.
For real protection copy the `.enc` bundle **and** the key to a
different machine/cloud — a same-disk key only stops casual exposure.

See `deploy/README.md` for the GCP VM runbook (systemd + nginx).

---

## Honest security notes

- **Server-assisted signing (v1):** browsers lack PQ primitives, so
  `/wallet/sign` produces ML-DSA signatures server-side over TLS. The chain
  verifies everything — a malicious signer can only make invalid txs. v2 =
  WASM ML-DSA for fully client-side keys.
- **2026 ECC threat landscape:** reports of weakened 256-bit elliptic
  curves (NSA curve guidance, harvest-now-decrypt-later pressure) are
  exactly the threat class PQB was built for — and PQB uses **no elliptic
  curves at all**. Its signatures are lattice-based (ML-DSA), key exchange
  is lattice-based (ML-KEM), hashing is SHA3. A classical break of
  secp256k1/P-256 — confirmed or rumored — cannot touch PQB's money path.
  If the *lattice* assumptions ever fail, the sigset registry rotates
  schemes without a fork.
- **Single-writer settlement:** one node holds the writer lease per epoch.
  Mesh mode (`PQBIT_MESH=1`) fails it over automatically — next-lowest live
  `NODE_ID` takes over in seconds with deterministic `(height, shares,
  hash)` fork choice and `reorg_to()` rollback; star mode
  (`PQBIT_ROLE=primary/follower`) promotes manually. Competing concurrent
  writers (Bitcoin-style mining competition) remain the next research
  phase — see `deploy/README.md` for node setup.
- **Firebase/Stripe are classical** — identity and payments plumbing only;
  they cannot forge ledger transactions. TLS will gain PQ key exchange
  (ML-KEM hybrids are already browser-standard) transparently.
- **Secrets** live in `pqbit/.env` + `data/genesis_vault.json` — both
  gitignored. Back them up offline; they control the premine and Stripe keys.

---

## Run it

```bash
python -m venv qcoin_venv && qcoin_venv/Scripts/pip install -r requirements.txt
# fill pqbit/.env (Stripe keys, BTC treasury, PQB_APP_URL)
python pqbit_app.py          # serves on :5000
python -m pqbit.miner --api http://localhost:5000 --miner PQB... --threads 4
```

Frontend: the Flask app serves the SPA same-origin — open
`http://localhost:5000/` (or the tunnel URL) and everything works with no
extra hosting. `newbitcoin/` can also be static-hosted (GitHub Pages);
`app.js` auto-detects `*.github.io` and points at the API tunnel.
Explorer: `explorer/index.html`, deployed to Pages at `/explorer/`.

Live deployment: `https://pqb.caimeo-ai.online` (Cloudflare named tunnel →
`:5000`) serves the SPA + API on one origin. `PQBMiner.exe` (PyInstaller
build of `pqbit_miner.py`) runs the same miner standalone:
`PQBMiner.exe --api https://pqb.caimeo-ai.online --miner PQB... --threads 4`.
