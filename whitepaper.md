# PQAI-Bitcoin (PQB): A Pure Post-Quantum Cryptocurrency with Proof-of-Participation Consensus

**Version 1.0 — December 2026**

---

## Abstract

PQAI-Bitcoin (PQB) is a cryptocurrency protocol in which *every* security-
critical primitive is post-quantum by construction. Transaction authentication
uses ML-DSA (FIPS 204), key encapsulation uses ML-KEM-768 (FIPS 203), and all
hashing uses SHA3-256/SHA3-512 (FIPS 202). Unlike hybrid constructions that
retain classical attack surface, PQB contains **no classical public-key
cryptography, no ECDSA, no secp256k1, and no SHA-256 anywhere in the consensus
or wallet path**.

The protocol is additionally *crypto-agile*: every signature carries an
explicit algorithm identifier, verification is dispatched per-tag, and the set
of schemes accepted for historical data is append-only. Algorithm rotation is
a policy operation, not a fork — the chain survives both quantum cryptanalysis
and the algorithmic surprises that AI-assisted cryptanalysis may produce
("PQAI": post-quantum *and* AI-attack resilient).

Consensus is **Proof-of-Participation (PoP)**: three-second epochs in which
miners submit verifiable shares, and each epoch's reward divides equally among
unique participants. There is no hash race, no winner-take-all, no energy
arms race, and no 51% vector on emission.

This document specifies the cryptographic foundation, consensus mechanism,
ledger rules, tokenomics, payment rails, and security analysis of the PQB
network as implemented in the reference codebase.

---

## 1. Introduction

### 1.1 The problem

Bitcoin's security rests on the computational hardness of the elliptic-curve
discrete logarithm problem and SHA-256 preimage resistance. Both assumptions
fail against a cryptographically relevant quantum computer (CRQC): Shor's
algorithm solves ECDLP in polynomial time, and Grover's algorithm halves
SHA-256's effective security.

The standard industry response — *hybrid* signatures combining classical and
post-quantum schemes — preserves quantum resistance but retains all classical
vulnerabilities. A break of secp256k1 (via implementation bugs, side channels,
or future mathematics) still compromises every hybrid output. PQB rejects this
trade-off: **if a primitive is not post-quantum, it does not sign money.**

### 1.2 The second threat model: AI-assisted cryptanalysis

"PQAI" extends the threat model beyond quantum hardware:

- **AI-accelerated mathematical attacks** — lattice reduction, algebraic
  cryptanalysis, and automated theorem proving may collapse security margins
  faster than classical analysis ever did. Mitigation: conservative,
  NIST-standardized parameter sets only; no novel hardness assumptions.
- **AI-discovered implementation bugs** — canonical serialization, strict
  type/bounds checking, and deterministic encodings are treated as consensus
  requirements, not style choices.
- **Protocol-level automation** — crypto-agility ensures a compromised scheme
  can be retired for *new* activity while history remains verifiable.
- **Classical-curve erosion (2026 landscape).** Verified developments —
  NSA CNSA 2.0 guidance preferring P-384/P-521, vendor migration deadlines,
  and "harvest now, decrypt later" collection — have pushed the industry
  toward larger curves and PQ migration. Unconfirmed rumors of a classical
  complexity advance against 256-bit ECDLP (reported as roughly
  `2^(n/3)` instead of `2^(n/2)`) circulated alongside them; whether or not
  such an advance is ever published, PQB's position is identical: **the
  money path contains no elliptic curves, no finite fields, and no
  SHA-256**. ML-DSA rests on module-lattice problems, ML-KEM on the same
  family, and SHA3 on sponge hashing — an ECC break, classical or
  quantum, has no purchase on any of them.

### 1.3 Design goals

| Goal | Mechanism |
|---|---|
| Quantum resistance | ML-DSA / ML-KEM / SHA3 exclusively |
| Survival of PQ failure | Tagged algorithms, append-only verify set |
| Auditability | Deterministic signatures, canonical bytes, public chain |
| Low-energy consensus | PoP equal-split, no hash race |
| Sovereign custody | Client-held keys; ledger verifies, never custodies |
| Fair launch economics | Fixed cap, flat emission, published premine |

### 1.3a Transport PQ vs. ledger PQ — why "post-quantum ready" is not one thing

A public example makes the distinction concrete. X Money (X Corp., 2025)
announced browser connections "post-quantum ready": TLS 1.3 only,
`X25519MLKEM-768` hybrid key exchange, and P-384 certificates aligned
with interim NSA CNSA 2.0 guidance. That is real, competent work — and
it is also *hybrid and transport-scoped*. The layers break down as:

| Layer | X Money (announced) | PQB |
|---|---|---|
| Session confidentiality (recorded traffic) | ML-KEM-768 hybrid — genuine PQ protection against harvest-now-decrypt-later | TLS 1.3 today; hybrid PQ key exchange is a drop-in upgrade, not a redesign |
| Session/server authentication | P-384 ECDSA certificates — **classical**; P-384 is the NSA's interim pick precisely because it is *not* PQ | N/A at transport; the asset layer below needs no certificates at all |
| Money-layer authentication | Out of scope — custodial account balances, not self-sovereign signatures | **ML-DSA on every transaction, every address, every UTXO spend** |
| Money-layer confidentiality | Custodial — the operator sees everything | ML-KEM-768 key encapsulation for payment payloads |
| Ledger integrity | Private, opaque | Public, independently auditable (§4.6 `/p2p/verify`) |

Three honest conclusions follow:

1. **Hybrid key exchange is correct engineering, not a flaw.** NIST
   itself recommends hybrid (classical + PQ) during the migration
   window because a pure-PQ handshake has no conservative fallback.
   X Money's choice is defensible *for transport*. The mistake would be
   calling it "the money is post-quantum."
2. **Certificates are the tell.** "PQ certificates" in the wild are
   almost always hybrid or classical-signed — P-384 remains an
   elliptic curve, and elliptic curves are exactly what Shor's
   algorithm breaks. A PQ-authenticated session protecting a
   classical-authenticated ledger would be a locked door on a glass
   room.
3. **PQB is PQ at the layer that matters most.** The thing a quantum
   computer can actually *forge* is a signature — spend someone else's
   coins, mint an address, rewrite a payment. PQB's forgery surface is
   ML-DSA (module lattices, FIPS 204) end to end: there is no
   secp256k1, no ECDSA, no RSA anywhere in the money path — not as a
   fallback, not "for now," not hybrid. Hybrid survives in PQB only
   where hybrid belongs: optionally bolting PQ key exchange onto TLS
   transport, which protects metadata and is orthogonal to asset
   security.

So the accurate one-liner is not "X Money is fake PQ" — it is:
**transport-hybrid PQ protects your session; ledger-native PQ protects
your money. PQB is the second kind, and it is the kind that had to be
built from genesis rather than bolted on.**

### 1.4 Design lineage — what Satoshi got right, and what PQB completes

It is worth being precise about what the Bitcoin design anticipated,
because PQB's architecture is a direct descendant of it:

- **PoW was never the quantum-vulnerable part.** Satoshi's choice of
  SHA-256d descends from Adam Back's hashcash (2002). A quantum computer
  running Grover's algorithm (1996) reduces hash-preimage search
  quadratically — 256-bit security becomes ~128-bit — which is expensive
  but *not* broken. Bitcoin's proof-of-work therefore survives a
  cryptographically relevant quantum computer essentially intact, at
  half its nominal margin.
- **The vulnerable part was always the signature layer.** secp256k1 ECDSA
  falls to Shor's algorithm in polynomial time. The quantum threat to
  Bitcoin was recognized early in its own community — Hal Finney raised
  it publicly on the bitcoin-development list in 2011 — but ECDSA could
  not be swapped without a contentious hard fork, and fifteen years
  later the migration remains unfinished.
- **PQB completes the arc.** Instead of retrofitting quantum resistance
  onto a 2009 ledger, PQB starts there: ML-DSA signatures, ML-KEM
  encapsulation, SHA3 hashing, and — via §3 — a signature registry that
  lets *future* schemes be added without invalidating history. Where
  Bitcoin must someday choose between a risky in-place migration and
  staying exposed, PQB's crypto-agility makes algorithm retirement a
  routine parameter update.

This is not a claim that Satoshi "predicted" PQC — he could not have,
fifteen years before NIST's first PQC standards. It is a claim that his
hash-based work function was the quantum-safe half of the design, and
PQB is the signature-safe completion of the same idea.

---

## 2. Cryptographic Foundation

### 2.1 Digital signatures — ML-DSA (FIPS 204)

All transactions are authenticated with **ML-DSA**, the NIST-standardized
module-lattice digital signature algorithm (the standardized form of the
CRYSTALS-Dilithium family).

PQB implements three parameter sets:

| Sigset | NIST level | Classical-equivalent security | Use |
|---|---|---|---|
| `ML-DSA-44` | 2 | ~128-bit | lightweight user keys |
| `ML-DSA-65` | 3 | ~192-bit | **default** for transactions |
| `ML-DSA-87` | 5 | ~256-bit | genesis/vault/admin keys |

Properties exploited by the protocol:

- **Deterministic signing** — the signing algorithm is deterministic by
  specification; nonce reuse (the class of bug that destroyed classical
  ECDSA deployments) is impossible *by construction*, not by careful
  implementation.
- **Context separation** — every signed message is a canonical-JSON encoding
  that binds `chain_id`, so signatures cannot be replayed across networks or
  repurposed for other protocols.
- **Large but bounded signatures** — ML-DSA signatures are kilobytes, not
  bytes; the protocol accepts this cost explicitly and enforces hard size
  bounds (`MAX_SIG_HEX`, `MAX_PUBKEY_HEX`) on admission.

### 2.2 Key encapsulation — ML-KEM-768 (FIPS 203)

Wallet secret backup uses **ML-KEM-768** (the standardized CRYSTALS-Kyber
family). The decapsulation key never leaves the client; the encapsulation key
may be published for encrypting secrets at rest. Symmetric AES-GCM is used for
local vault encryption — acceptable because AES-256 retains ~128-bit security
under Grover, far beyond feasible attack.

### 2.3 Hashing — SHA3-256 / SHA3-512 (FIPS 202)

All protocol hashing — block hashes, transaction IDs, address derivation,
share proofs, checksums — uses SHA3. SHA-256 appears nowhere in the security
path. SHA3's capacity/Sponge construction provides clean quantum security
margins under the standard model.

### 2.4 Address format

```
address = "PQB" ‖ Base58Check( SHA3-256(public_key)[0:20] )
```

The `PQB` human-readable prefix distinguishes PQB addresses from legacy `Q`
addresses issued by earlier test networks. The Base58Check checksum uses
double-SHA-256 *solely* for typo detection — it protects no funds and commits
to nothing beyond the already-SHA3-derived payload.

### 2.5 Canonical serialization

Consensus correctness across heterogeneous clients requires bit-identical
encodings. PQB specifies:

- **Canonical JSON**: recursively sorted object keys, `((',', ':'))`
  separators, no whitespace, integers only where required — implemented
  byte-for-byte identically in Python (`pqbit/crypto.py`) and browser
  JavaScript (`newbitcoin/pqcrypto.js`, pure-JS Keccak-f1600). Verified:
  identical `txid` outputs on both stacks.
- **Amounts as decimal strings**: base units are transmitted as canonical
  base-10 strings (`"2000000000000000000"`), never JSON numbers. Twelve
  decimal places produce values far beyond IEEE-754 safe integers; strings +
  `BigInt`/`int` arithmetic eliminate silent rounding. Admission enforces
  `^(0|[1-9][0-9]*)$` — leading zeros, signs, decimals, and scientific
  notation are rejected so `"0100"` and `"100"` can never produce divergent
  hashes for equal values.
- **txid excludes signatures**: the transaction ID commits to
  `{chain_id, tx-minus-sigs}`; signatures are validated against it but are
  not part of it. This eliminates transaction malleability.

---

## 3. Crypto-Agility Architecture ("PQAI")

The protocol assumes cryptographic primitives have finite lifetimes. The
mechanism:

1. **Tagged algorithms.** Every signature object carries `sigset` naming its
   scheme (`ML-DSA-44|65|87`, extensible). Verification dispatches per-tag;
   there is no implicit "current" algorithm in historical data.
2. **Append-only verify set.** `crypto.SIGSETS` is the registry; the chain
   accepts any registered tag *forever*. Unknown tags are rejected outright —
   never silently downgraded to a default (this closes an algorithm-confusion
   vector found in audit).
3. **Policy-driven preference.** `GET /api/pqbit/crypto/capabilities`
   advertises `verify_all` (everything that must keep working) and
   `preferred_sigset` (what new keys/transactions use). Rotation is an admin
   parameter change — audited, reversible, and non-forking.
4. **No consensus auto-switch.** Validation rules never change unilaterally
   on a live chain; epoch-gated activation would be required for any future
   rule change, preserving determinism across nodes.

When a new FIPS primitive ships — a higher ML-DSA parameter set, SLH-DSA for
conservative hash-based fallback, or a hybrid if the ecosystem demands one —
it is added to the registry, advertised via capabilities, adopted by new
wallets automatically, and historical signatures continue to verify. The
chain cannot be bricked by cryptographic obsolescence.

---

## 4. Consensus: Proof-of-Participation (PoP)

### 4.1 Epochs

Time is divided into **3-second epochs** (`EPOCH_SECONDS`). Each epoch is a
potential block window. There is no leader election and no fork choice by
hashpower.

### 4.2 Shares

A miner submits a share:

```
h = SHA3-256( canonical({ c: chain_id, e: epoch, m: miner_address, n: nonce }) )
valid ⟺ h < share_target(epoch)
```

`share_target` is an admin-tunable difficulty parameter (default 20 bits,
~1M hash trials per valid share on average). Shares are ~100 bytes; the
scheme is deliberately *work-light* — participation, not hashrate, is the
scarce contribution.

### 4.3 Settlement

At epoch close, the epoch pot is:

```
pot = emission(epoch) + carried_pot + accrued_fees
```

- If ≥1 unique miner submitted a valid share **inside that epoch's window**,
  a block is produced and `pot` divides **equally** among those unique
  miners (integer division; remainder carries forward).
- If no shares arrived, `pot` rolls into the next epoch — rewards are never
  burned.

Emission is flat: **1 PQB per epoch** (~10.5M PQB/year) until the 1B supply
cap. Checkpoint epochs and epochs with pending transactions also produce
blocks to keep the ledger advancing.

The `issued` counter tracks *new* value entering circulation — premine +
emission + carried pot — and deliberately excludes recycled transaction
fees (they were already counted when first created). This keeps the
conservation invariant `issued == unspent UTXOs + pending payouts + fee
pool + in-flight mempool outputs` exact at every commit.

### 4.4 Why PoP

- **Deterministic participation window.** A share counts only if its `epoch`
  field equals the open epoch and its hash meets target. "Presence" —
  sockets, heartbeats, relayed messages — earns nothing; the proof is the
  work itself. This is auditable: replay the share set, recompute the split.
- **Sybil-neutral economics.** Payout is per *unique address*, not per
  share. Splitting stake across N addresses divides the same pot N ways —
  expected payout is invariant. Address-Sybil gains exactly zero, by
  construction.
- **No hash race.** Equal split removes winner-take-all, selfish-mining, and
  51% emission-capture vectors. There is nothing to "win" — only to join.
- **Zero energy arms race.** Shares are cheap proofs of liveness+work; the
  network does not burn electricity proportional to security the way PoW
  does, and does not require stake the way PoS does.
- **Quantum-safe throughout.** Share hashing is SHA3; miner identity in
  payouts is ML-DSA-signed transactions like everything else.
- **Empty-epoch collusion resistance.** If an epoch receives no valid
  shares, no block is produced and the pot carries forward automatically
  — miners cannot collude on empty windows to manufacture rewards or
  drain an empty epoch.

### 4.5 Known limitations (stated honestly)

- **Single-writer settlement.** One node holds the writer lease per
  epoch (§4.6). In mesh mode (`PQBIT_MESH=1`) that lease fails over
  automatically to the next-lowest live `NODE_ID` with deterministic
  fork choice and `reorg_to()` rollback; in star mode
  (`PQBIT_ROLE=primary/follower`) promotion is manual. Either way the
  *writer* is singular — competing concurrent writers (Bitcoin-style
  mining competition) remain future work. Follower/replica nodes pull
  sealed blocks, re-verify every transaction signature and UTXO rule
  independently, and apply the hash-committed settlement state verbatim
  — a malicious or buggy peer can waste bandwidth but cannot forge
  ledger state. Blocks carry `tx_root` (SHA3 merkle root) enabling
  SPV-style inclusion proofs via `/p2p/txproof`.
- **Share-replay within window.** A captured valid share can be resubmitted
  by anyone within the same epoch — harmless, since payout is per-address
  and the resubmitter gains nothing they didn't already earn.

### 4.6 Network topology — mesh with writer lease

The reference network runs as a **verifiable mesh**. Two operating modes
share the same replication layer:

- **Star mode** (`PQBIT_ROLE=primary|follower`, default): one
  authoritative writer plus verified read replicas — hot standby with
  manual promotion.
- **Mesh mode** (`PQBIT_MESH=1`): peer gossip, any-node sync, and
  **automatic writer failover** — the production resilience profile.

**Mesh mode details:**

- **Identity.** Each node has a stable `NODE_ID` (`PQBIT_NODE_ID` env or
  generated once into `data/node_id`). IDs are local-only — they never
  enter the ledger.
- **Peer discovery.** Nodes are seeded with `PQBIT_PEERS` URLs and learn
  additional peers through gossip: `/p2p/state` advertises the caller's
  known peer set, and each node merges peer lists (bounded by
  `PQBIT_MESH_MAX_PEERS`). The overlay self-organizes without a central
  directory.
- **Writer lease (with hysteresis).** Exactly one node settles each
  epoch: the lowest `NODE_ID` among nodes observed alive within
  `PQBIT_MESH_ALIVE` seconds (default 15). A node that has completed no
  peer refresh yet never writes — a rebooting node cannot fork the
  chain during its discovery window. To prevent lease flap on flaky
  links or clock skew, the incumbent keeps the lease until a
  lower-id challenger has been *continuously* alive for two consecutive
  refresh rounds; transient liveness flicker cannot trigger reorg
  churn. When the writer dies, the next-lowest live ID takes over
  automatically and resumes settlement from the replicated
  `epoch_cursor`; when it returns it reclaims the lease and the interim
  writer demotes to replication. No manual promotion step exists.
- **Fork choice.** Competing tips order canonically by
  `(height, epoch shares, block hash)` — identical on every node given
  the same blocks. Same-height conflicts trigger `Chain.reorg_to()`:
  rollback to the common ancestor (restoring the hash-committed
  settlement meta of that block) and replay the winning chain;
  rolled-back transactions return to the mempool. Forks are therefore
  *resolved*, never permanent — under partitions two writers may
  transiently exist, and the deterministic rule converges the mesh on
  one chain once connectivity heals.
- **Replication verification.** Every node — writer or not — pulls
  blocks via `GET /api/pqbit/p2p/blocks?after=N` and applies them
  through `Chain.import_block()`, which independently re-verifies:
  - sequential height and `prev_hash` linkage,
  - the block hash recomputed over the canonical payload,
  - every transaction's signatures (per-tag sigset dispatch), signer↔owner
    binding, UTXO existence/spend state, and per-asset conservation,
  - then applies `coinbase.meta` — the settlement snapshot (issued, carry,
    fee pool, epoch cursor, pending payouts, consensus-parameter overrides,
    freeze set) that the producer commits *inside the block hash*. A peer
    cannot alter economics in transit; the hash binds them.

Blocks are version 2 and carry `tx_root`, a SHA3-256 merkle root over the
block's transaction ids, enabling SPV-style inclusion proofs
(`/p2p/txproof/<txid>`) and headers-only sync (`/p2p/headers`) for light
clients. Any mesh node with an empty database bootstraps from
`/p2p/snapshot` — a token-gated (`PQBIT_NODE_TOKEN`) consistent SQLite
backup — then syncs incrementally; a fresh node joins the existing chain
rather than self-genesis. Mempool state gossips via `/p2p/mempool`; user
transactions and mining shares submitted to a non-writer are relayed to
the current lease holder, so any node can serve clients.

**Failure model.** Mesh mode tolerates writer loss automatically: the
lease passes to the next-lowest live node ID within one liveness window
(≈15 s), settlement resumes from the replicated cursor, and the mesh
converges on one canonical chain via deterministic fork choice. Node
losses of any other kind — follower, API, miner — have zero ledger
impact. Star mode remains available as manual hot standby
(`PQBIT_ROLE` promotion). Multi-writer *competition* (several nodes
settling the same epochs concurrently, as in Bitcoin-style mining) is
intentionally absent: PoP equal-split makes concurrent writers wasteful,
so the lease serializes writing while the mesh provides the redundancy.

**Process safety.** Each node holds a per-database file lock — a second
instance on the same DB refuses to start. `pqbit_watchdog.py` supervises
the node (and optional miner), writes PID files, restarts crashes with
backoff, and stops the process tree cleanly.

**Public auditability.** Every node exposes `GET /api/pqbit/p2p/verify`,
and `python pqbit_node.py --verify` audits a local database read-only.
The audit recomputes all block hashes, checks prev-hash linkage from
genesis to tip, verifies epoch-cursor consistency, and checks supply
conservation: `issued == Σ unspent PQB UTXOs + pending payouts + fee
pool + in-flight mempool outputs`. A node that has been tampered with —
or that carries corrupted state — fails with the exact check named.
Payout liabilities are removed from `pending_payouts` inside the same
commit that creates their UTXOs, so settlement can never silently burn
issued supply; settlement errors are logged, not swallowed.

**Backups.** `pqbit_backup.py` produces a consistent SQLite snapshot
(online backup API — safe while the node runs) plus an AES-256-GCM
encrypted bundle of `.env`, `genesis_vault.json`, `node_id`, and the
backup key, rotated to a bounded count. A scheduled task runs it
hourly; true offsite protection requires copying the `.enc` bundle and
key material to a separate failure domain.

### 4.7 Energy & efficiency

PoP replaces proof-of-work's hash race with participation shares: a
share is one ML-DSA signature plus a hash check — microseconds of CPU,
not ASICs and not electricity markets. The consequence is that a PQB
node's consensus cost is dominated by ordinary server draw, not mining:

- **Work per epoch** (§4.2): one signature generation per share per
  epoch window (default 3 s), verifiable by any node in microseconds.
  There is no nonce search, no difficulty retarget, no heat.
- **Realistic draw.** A single always-on node + miner on commodity
  hardware is on the order of tens of watts — call it 25–100 W
  depending on host idle draw. At 50 W that is ~440 kWh/year.
- **Household-equivalent.** The U.S. Energy Information
  Administration puts average residential electricity use near
  10,700–10,800 kWh/year. At the 50 W assumption, 95 years of continuous
  PQB operation consumes roughly 42 MWh ≈ **about 4 years of one
  average U.S. household's electricity** (range ~2–8 years across the
  25–100 W band). The reference deployment's actual draw is lower
  still whenever the host is otherwise idle.
- **Versus proof-of-work.** The Cambridge Bitcoin Electricity
  Consumption Index puts the Bitcoin network in the ~150 TWh/year
  range — roughly nine orders of magnitude above a single PQB node.
  Even accounting for the fact that Bitcoin's figure covers an entire
  global network while PQB's covers one node, the per-participant
  asymmetry is the point: joining PQB costs a signature, not a power
  bill.

The honest caveat: these figures assume the node does no other work.
An exchange-grade deployment adds API, database, and TLS overhead like
any web service — still nowhere near PoW-scale energy, but the
household-equivalent shrinks accordingly. The structural claim that
survives scrutiny is narrower and stronger than a slogan: **PQB's
consensus layer adds effectively zero energy cost beyond running the
node software itself.**

---

## 5. Ledger Design

### 5.1 UTXO model

PQB uses a Bitcoin-style unspent-transaction-output set. Every coin is a
UTXO `{txid, vout, owner, amount, asset, height}`; spends are authorized by
ML-DSA signatures over canonical per-input messages
`canonical({tx: tx_sans_sigs, i: input_index})`.

### 5.2 Transaction admission (`accept_tx`)

A transaction is admitted to the mempool only if **all** hold:

1. Non-empty inputs and outputs; `len(inputs) ≤ 64`, `len(outputs) ≤ 64`.
2. `len(signatures) == len(inputs)`.
3. Computed `txid` matches any claimed `txid`; not already in `txs` or
   `mempool` (duplicate rejection).
4. Every input references an unspent UTXO whose owner is **not frozen**
   (admin freeze is consensus-enforced, not advisory).
5. Every signature verifies under its declared `sigset` against the pubkey
   that owns the input UTXO; `address_from_pubkey(pubkey) == utxo.owner`
   binds signer to owner. Unknown sigsets and oversized signature material
   are rejected.
6. Every output has a valid `PQB` address, a whitelisted asset
   (`PQB` or `RHD`), a non-frozen owner, and a canonical amount in range
   `(0, MAX_MONEY]`.
7. **Conservation per asset**: for each asset, `Σin ≥ Σout`; PQB surplus is
   the fee; non-PQB assets must balance *exactly*.
8. Fee ≥ `min_tx_fee` — **except** transactions touching zero PQB
   (pure-asset burns like RHD redemption), which cannot move money supply
   or pay fees and are admitted free.

Mempool spends are marked optimistically to prevent double-spend;
there is **no RBF**, eliminating fee-sniping and pinning attacks.

### 5.3 Settlement

Confirmed transactions consume inputs and create outputs atomically inside
the epoch block. The chain state is a single SQLite ledger
(`data/pqbit_chain.db`, WAL mode) in the reference implementation — the
state-transition rules are the consensus; storage is pluggable.

### 5.4 Precision

`COIN = 10^12` base units per PQB; `MAX_MONEY = 10^21` base units
(1B PQB × 10^12). All arithmetic is integer; floats appear nowhere in
consensus code.

---

## 6. Tokenomics

| Parameter | Value |
|---|---|
| Max supply | 1,000,000,000 PQB (hard cap) |
| Decimals | 12 |
| Emission | 1 PQB / 3s epoch, flat, ~95 years |
| Premine | 3,664,110 PQB (0.366%) across four genesis wallets |
| Launch price | $0.005/PQB — the first recorded BTC sale price (2010) |

### 6.1 Genesis allocation

| Wallet | PQB | RHD | Role |
|---|---|---|---|
| Qatoshi | 11,000 | — | genesis marker address |
| Creator | 653,110 | — | deployer/admin-controlled |
| Treasury | 2,000,000 | 7,700 | sales, conversions, payouts, redemption backing |
| Pool | 1,000,000 | — | mining float |

Each genesis wallet is generated from a **24-word BIP39 mnemonic** →
PBKDF2 seed → deterministic ML-DSA-87 keypair (FIPS 204 seeded keygen).
Recovery phrases live in `data/genesis_vault.json` (gitignored); the file is
the equivalent of a Bitcoin Core `wallet.dat` and must be backed up offline.

### 6.2 Admin-controlled parameters

Consensus-adjacent parameters live in a settings table (whitelist-only,
every change audit-logged): `share_target_bits`, `min_tx_fee`,
`fee_per_output`, `rhd_price_usd`, `pqb_usd_price`, `btc_confirmations`,
`epoch_seconds` (re-anchoring warning), `tail_emission_per_epoch`,
`payout_threshold`, `prune_keep_blocks`, `preferred_sigset`. Parameter
changes apply to *future* epochs only.

---

## 7. The RHD Voucher Asset

**RHD** is a fixed-supply ($5) membership voucher — 7,700 units, all in
Treasury at genesis, non-mintable thereafter. It is a separate UTXO asset
that must balance exactly in transactions.

### 7.1 Redemption mechanics (`redeem.py`)

1. The holder sends RHD to a **provably-unspendable burn address** — a
   keypair generated once with the secret discarded. Received RHD is
   verifiably destroyed.
2. `POST /rhd/redeem {txid}` verifies the *confirmed* transaction actually
   paid RHD to the burn address and that every RHD input belongs to the
   caller. Idempotent per txid; replay and third-party burns rejected.
3. Settlement mode (`RHD_ONCHAIN_REDEEM`):
   - **Credit mode (default)**: a USD credit (`qty × $5`) is stored and
     auto-applied as a discount on the next PQB checkout. Dollar-valued,
     self-adjusting to PQB price — the holder always receives $5 of value.
   - **On-chain mode**: Treasury pays `usd / pqb_usd_price` PQB immediately,
     gated by a reserve check — Treasury PQB value must exceed outstanding
     RHD liability × `RHD_RESERVE_MULTIPLE` (2.0). Fails closed.

Design rationale: dollar-denominated liability is self-correcting — as PQB
appreciates, the coin-cost of honoring vouchers *falls*, eliminating the
insolvency mode of fixed-rate redemption schemes.

---

## 8. Payment Rails

### 8.1 Stripe (fiat on-ramp)

- **RHD membership vouchers** and **PQB digital-credit top-ups** are sold
  via Stripe Checkout, framed as stored-value digital goods.
- Credit is delivered **only** via signature-verified
  `checkout.session.completed` webhooks — never by client redirect.
- **Idempotency**: session IDs are claimed in `webhook_processed` before
  crediting; Stripe retries cannot double-pay. Claims release on failure so
  legitimate retries reprocess.
- Payouts spend **real Treasury UTXOs** via ML-DSA-signed admin transactions
  — no minting from thin air; empty Treasury fails honestly.
- Amounts and prices are admin parameters (`rhd_price_usd`, `pqb_usd_price`);
  PQB checkout computes `price_data` dynamically so rate changes never
  require Stripe catalog edits.

### 8.2 BTC rails (crypto on-ramp)

- A single treasury Bitcoin address accepts deposits.
- Users attach `OP_RETURN: pqbc:<PQB-address>` memos; a scanner
  (mempool.space Esplora API) detects outputs after `btc_confirmations`
  (default 2) and credits `satoshis × BTCUSD / pqb_usd_price` PQB.
- Invalid/missing memos are marked `ignored` for admin review — no silent
  crediting to uncontrolled addresses.

---

## 9. Security Analysis

### 9.1 Threat model

| Threat | Mitigation |
|---|---|
| Quantum computer (Shor) | ML-DSA/ML-KEM/SHA3 only — no classical PKC in path |
| PQ algorithm break | Tagged sigsets; append-only verify; policy rotation without fork |
| AI-found implementation bugs | Canonical serialization, strict bounds, regex-validated amounts, byte-identical JS/Python verified |
| Signature forgery | FIPS 204 deterministic ML-DSA; per-input message binding; owner-pubkey binding |
| Replay | `chain_id` in every signed payload |
| Malleability | txid excludes signatures |
| Double-spend | UTXO model + optimistic mempool marking + no-RBF |
| Double-credit (Stripe retry) | `webhook_processed` claim-before-credit |
| Address squatting | Register requires ML-DSA proof-of-ownership over `pqbit-register:<addr>` |
| Fee evasion | min fee on all PQB txs; non-PQB txs exempt only because they can't move supply |
| Inflation | Treasury spends real UTXOs; supply cap enforced in consensus |
| Freeze evasion | Frozen owners rejected at consensus (inputs *and* outputs) |
| Resource exhaustion | 64 in/out cap, sig/pubkey size caps, 4MB request cap, per-IP rate limits |
| Key theft (client) | AES-GCM vault, passphrase-derived; server-assisted signing is rate-limited and cannot forge (chain verifies) |

### 9.2 Honest residual risks

- **Server-assisted signing (v1):** browsers lack PQ primitives; `/wallet/sign`
  signs server-side over TLS. The chain verifies everything, so a malicious
  signer can only produce *invalid* transactions — but the server does see
  transaction contents. v2 roadmap: WASM ML-DSA for fully client-side keys.
- **Single authoritative node (Phase 1):** liveness and ordering trust the
  operator until P2P ships. Mitigation: publish state root/hash.
- **Oracle dependency:** `pqb_usd_price` is admin-set; BTC price comes from
  CoinGecko with cache. Mispricing is a governance risk, bounded by admin
  audit log.
- **Premine trust:** 0.37% premine is disclosed and on-chain; Treasury
  solvency for RHD redemption is reserve-checked but ultimately relies on
  treasury management.
- **Firebase/Stripe are classical** — they authenticate users and move fiat;
  neither can forge ledger transactions. TLS key exchange will upgrade to
  PQ transparently as browsers adopt ML-KEM hybrids.

---

## 10. Implementation

Reference implementation: Python 3.12 + Flask (`pqbit/`), vanilla-JS SPA
(`newbitcoin/`), SQLite ledger.

Key modules:

- `pqbit/crypto.py` — primitives + `SIGSETS`/`KEMSETS` registries
- `pqbit/chain.py` — UTXO engine, mempool, PoP settlement
- `pqbit/api.py` — REST surface (wallets, txs, mining, payments, admin)
- `pqbit/compat.py` — legacy response shapes over real chain data
- `pqbit/redeem.py` — RHD voucher engine
- `pqbit/stripe_pay.py`, `pqbit/btc_rails.py` — payment rails
- `pqbit/admin.py`, `pqbit/admin_send.py` — governance + vault sends
- `pqbit/p2p.py` — node replication API (blocks, state, mempool, snapshot,
  headers, txproof) + follower sync in `pqbit_app.py`
- `pqbit_watchdog.py` — process supervisor (singleton children, PID files,
  crash backoff, clean tree shutdown)
- `newbitcoin/pqcrypto.js` — browser SHA3-256/Keccak, canonical JSON, txids
- `newbitcoin/wallet.js` — ML-DSA wallets, AES-GCM vault, signed txs
- `newbitcoin/mining.js` — browser PoP share grinder
- `pqbit/miner.py` — standalone miner client (`pqbit_miner.py` → `PQBMiner.exe`)
- `explorer/` — block explorer SPA (stats, blocks, txs, address lookup)

Deployment: `pqbit_app.py` (port 5000) serves the REST API and SPA
same-origin, plus the `/api/pqbit/p2p/*` replication surface. Primary and
follower roles are configured via `PQBIT_ROLE`/`PQBIT_PEERS`/
`PQBIT_NODE_TOKEN`; `deploy/` ships systemd + nginx + setup scripts for a
24/7 VM node. The SPA/explorer are additionally static-hosted on GitHub
Pages with a CORS allowlist to the API origin, so read paths remain
reachable even if the API origin is down (writes need the API).

---

## 11. Roadmap

1. **Competing-writer PoP** — the mesh writer lease (§4.6) already gives
   automatic failover and deterministic fork resolution; the remaining
   step is allowing several nodes to settle *competing* chains
   concurrently, resolved by cumulative participation weight.
2. **WASM ML-DSA** — fully client-side key generation and signing; remove
   server-assisted signing.
3. **SLH-DSA / additional sigsets** — conservative hash-based fallback in
   the registry; hybrid option if ecosystem requires.
4. **Decentralized oracle** — median-of-sources `pqb_usd_price`.
5. **Second asset classes** — additional UTXO assets via the existing
   multi-asset machinery.
6. **Hybrid PQ transport** — adopt `X25519MLKEM-768` hybrid key exchange
   at the TLS/edge layer (the same construction fintechs now ship for
   browser sessions). Purely additive: protects transport metadata
   against harvest-now-decrypt-later without touching ledger state or
   consensus. Non-blocking for release — the money path is already pure
   PQ (§1.3a).

---

## 12. Compliance Notes

PQB is a network asset, not a security: no dividends, no governance rights,
no profit promises. RHD is a prepaid services voucher redeemable for $5 of
PQB credit at spot. Payment processing uses standard digital-goods framing;
raw coin sales route through trustless BTC rails. This document is technical
specification, not legal or financial advice.

---

## References

1. NIST FIPS 204 — Module-Lattice-Based Digital Signature Standard (ML-DSA), 2024.
2. NIST FIPS 203 — Module-Lattice-Based Key-Encapsulation Mechanism (ML-KEM), 2024.
3. NIST FIPS 202 — SHA-3 Standard: Permutation-Based Hash and Extendable-Output Functions, 2015.
4. NIST IR 8413 — Status Report on the Third Round of the NIST Post-Quantum Cryptography Standardization Process, 2022.
5. Bernstein, D. J., et al. — CRYSTALS-Dilithium / CRYSTALS-Kyber specifications.
6. Nakamoto, S. — Bitcoin: A Peer-to-Peer Electronic Cash System, 2008.
7. Shor, P. W. — Algorithms for quantum computation, 1994.
8. Grover, L. K. — A fast quantum mechanical algorithm for database search, 1996.
9. Back, A. — Hashcash — A Denial of Service Counter-Measure, 2002.
10. Finney, H. — bitcoin-development list discussion of quantum-computing risk to ECDSA, 2011.
11. U.S. Energy Information Administration — Residential Energy Consumption Survey (average household electricity use, ~10,800 kWh/yr).
12. Cambridge Centre for Alternative Finance — Cambridge Bitcoin Electricity Consumption Index (~150 TWh/yr network estimate).

---

*PQAI-Bitcoin — pure post-quantum money, participation consensus, sovereign keys.*
