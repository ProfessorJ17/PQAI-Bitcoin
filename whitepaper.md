# ℚ PQB PostQuantumBitcoin — Whitepaper

**Version 2.0** — zero classical residue: every first-party primitive is now NIST post-quantum or symmetric-safe — session HMACs, mesh MACs, the Base58Check address checksum, and the backup KDF all moved to SHA3-256; the legacy sync-SHA-256 implementations were deleted from both web clients. Address format changed once (checksum only — payload digests unchanged) with an automatic client-side migration that re-keys stored wallets/vaults and re-registers multisig scripts. Prior: v1.9 BTC donation rail, device-vault UX hardening. v1.8 mesh writer-proof URL binding (lease-identity clone resistance), proof-verification caching, epoch-freshness fallback, and settlement fee-accounting corrections for evicted/deferred/reorg'd transactions. v1.7 reviewer-driven corrections: honest sybil-resistance wording (§3.1), key-derived writer-lease identity replacing grindable node_id ranking (§7.2), bounded oracle last-good fallback (§8.2), self-attributed audit claim. v1.6 institutional-grade block explorer (paginated directories, drill-downs, conservation audit, SPV verifier), read-API enrichment (`/richlist`, `/address`, spent-annotated txs), settlement-atomicity and payment crash-recovery guarantees, light-client consensus pinning, and an explicit decentralization status section. The codebase has been self-audited — 30+ rounds of line-by-line review covering every file (AI-assisted; no external audit yet).

---

## Abstract

PQB (PostQuantumBitcoin) is a Proof-of-Participation cryptocurrency built entirely on NIST-standardized post-quantum cryptography. Every transaction signature uses ML-DSA (FIPS 204), every key exchange uses ML-KEM-768 (FIPS 203), and every hash uses SHA3-256 (FIPS 202). No elliptic curve or classical primitive exists anywhere in the consensus or money path. The protocol is crypto-agile by design: a `sigset` tag on every signature enables future algorithm rotation without a chain fork or history invalidation.

---

## 1. Motivation

### 1.1 The quantum threat to existing cryptocurrencies

Shor's algorithm breaks elliptic-curve discrete logarithm (ECDLP) in polynomial time on a sufficiently large quantum computer. Bitcoin, Ethereum, and all ECDSA/secp256k1-based systems are vulnerable to a "harvest-now-decrypt-later" attack: an adversary collects public keys today and forges signatures once a cryptographically-relevant quantum computer exists.

Hal Finney raised this risk on the bitcoin-dev mailing list in 2011. As of 2026 the migration is still incomplete in all major chains.

### 1.2 Why hybrids are insufficient — and where most "post-quantum" projects fail

Most "post-quantum" cryptocurrency proposals are ECDSA + a PQ scheme in parallel. If the classical component breaks, the hybrid provides no protection — the attacker forges the classical leg and the PQ component is irrelevant. PQB uses **no classical cryptography in the money path** — not even as a fallback.

The failure is never "they used the wrong primitive." It is always the same shape: a classical primitive survives *somewhere* — in the signature scheme, the hash layer, the session tokens, or the custody path — and that residue is the attack surface. The instances are concrete:

| Failure mode | Mechanism | Where it hides |
|---|---|---|
| **Signature hybrid** | Every input requires a classical leg *and* a PQ leg; forging the classical leg satisfies the check | Dual-signature inputs pairing lattice sigs with ECDSA — the shape every hybrid proposal to date uses |
| **PQ signatures, classical hash layer** | Signatures are PQ but address derivation, checksums, or commitment hashes still run SHA-256d/SHA-256 | Bitcoin's own HASH160+SHA256d encoding; any chain that inherits its address or merkle format |
| **Classical MACs in the auth path** | Ledger is PQ but session tokens, API auth, or relay proofs use HMAC-SHA256 | Bearer-token sessions protecting an otherwise-PQ API |
| **Server-side custody** | "PQ chain" where keys are generated or held by the operator | Hosted-wallet designs where the PQ signature is produced server-side |
| **Un-upgradable crypto** | Primitive or address format is consensus-hardcoded | Any chain whose sig scheme change requires a contentious fork — or never happens |
| **Classical multisig** | Threshold signatures built on secp256k1 | Every pre-PQ multisig/vault design |

The map, in one line: **each row is a place classical crypto can hide → §2.5 is the inventory showing none exist in PQB → `/crypto/capabilities` and `/p2p/verify` let a stranger check the claim without trusting this document.**

### 1.3 Layer comparison

| Layer | Bitcoin | PQB |
|---|---|---|
| Transaction signatures | ECDSA / secp256k1 ❌ | ML-DSA-65 (FIPS 204) ✓ |
| Key encapsulation | None / ECDH ❌ | ML-KEM-768 (FIPS 203) ✓ |
| Hashing | SHA-256d | SHA3-256 (FIPS 202) ✓ |
| Address commitment | HASH160(ECDSA pubkey) | SHA3-256(ML-DSA pubkey) |
| Crypto-agility | None (requires fork) | sigset tag, hot-swap by admin |

### 1.4 PQAI — AI-assisted attack resilience

"PQAI" denotes a **design posture, not an AI component**: no model participates in consensus, validation, signing, or the money path — anyone auditing the code will find none. PQB is designed against AI-assisted cryptanalysis:

- Conservative NIST-standardized primitives only — no novel math
- Strict canonical encodings (byte-identical Python↔JS serialization)
- Hard bounds on all transaction fields (inputs, outputs, sig/pubkey size)
- Deterministic ML-DSA (nonce reuse structurally impossible)
- txids exclude signatures (no transaction malleability)
- chain_id bound into every signature (no cross-chain replay)

---

## 2. Cryptographic Primitives

### 2.1 ML-DSA (Module-Lattice Digital Signature Algorithm) — FIPS 204

PQB uses **ML-DSA-65** as the default signing scheme (NIST Category 3 — ≈192-bit post-quantum security). ML-DSA-44 (Category 2) and ML-DSA-87 (Category 5) are registered in the `SIGSETS` registry for crypto-agility; vault/genesis keys use ML-DSA-87.

Key sizes (ML-DSA-65):
- Public key: 1952 bytes
- Secret key: 4000 bytes  
- Signature: 3309 bytes

Security basis: Module Learning With Errors (MLWE) hardness. No known quantum speedup beyond Grover (halves effective security — still 128 bits post-quantum for ML-DSA-65).

### 2.2 ML-KEM-768 (Module-Lattice Key Encapsulation Mechanism) — FIPS 203

Used for wallet backup encryption and future encrypted P2P channels. ML-KEM-768 provides 128-bit quantum security.

### 2.3 SHA3-256 (Keccak) — FIPS 202

All hashing: block hashes, transaction IDs, address derivation (incl. the Base58Check checksum — double-SHA3-256), PoP share preimages. SHA3 is resistant to length-extension attacks (unlike SHA-256) and provides 128-bit quantum collision resistance (Grover applies to preimage only).

### 2.4 Crypto-agility

Every signature on-chain carries a `sigset` tag (e.g. `"ML-DSA-65"`). The `/crypto/capabilities` endpoint exposes:

- `verify_all`: every scheme ever valid for historical data (set only grows)
- `preferred_sigset`: what new keys and transactions use (admin-rotatable)

When a new primitive ships and passes self-tests, the admin rotates `preferred_sigset`. Old wallets keep working forever — history never invalidates.

There is **no automatic detection or adoption at the consensus layer**: the `SIGSETS`/`KEMSETS` registries change only via a software release (staging), and promotion to `preferred` is always a human-gated, M-of-N admin action (§11.3). "Automatic" applies only to *clients*, which pick up the admin-preferred scheme for newly generated keys — a buggy third-party primitive can never enter the money path without a reviewed release plus quorum sign-off.

### 2.5 Zero classical residue — the complete primitive inventory

"Post-quantum" claims are cheap; this is the auditable list of **every** cryptographic decision in first-party code, and what backs it:

| Location | Primitive | Quantum status |
|---|---|---|
| Transaction signatures (all inputs, all assets) | ML-DSA-44/65/87 (FIPS 204) | PQ — no classical signature type exists in `SIGSETS` |
| Wallet backup encryption | ML-KEM-768 (FIPS 203) | PQ KEM |
| Block hash, txid, merkle root, PoP share preimages | SHA3-256 (FIPS 202) | PQ hash |
| Address payload (`SHA3-256(pubkey)[:20]`, multisig `SHA3-256(canonical{t,p})[:20]`) | SHA3-256 | PQ hash |
| **Address checksum** (Base58Check tail) | **double-SHA3-256[:4]** | PQ hash — migrated from double-SHA256 in v2.0 |
| Session tokens (`PQK1.*`) — secret derivation + signature | HMAC-**SHA3-256** | PQ MAC (Grover-safe even if it were SHA-2, but it isn't) |
| Mesh share-relay authentication | HMAC-SHA3-256 over canonical payload | PQ MAC |
| At-rest device vault / wallet encryption | AES-256-GCM + PBKDF2 | Symmetric — Grover reduces AES-256 to ~128-bit, still beyond reach; **no public-key component to break** |
| HD wallet derivation | PBKDF2 → SHA3-256 DRBG → ML-DSA seed | Symmetric KDF + PQ primitive |
| Admin authorization | Firebase identity + ≥2 distinct **ML-DSA** signatures + single-use nonce | PQ threshold auth |
| Genesis/vault/admin keys | ML-DSA-87 (Category 5) | Highest NIST security category |

**Documented exceptions — outside the money path by design:**

- **BTC payment rails** (purchase treasury `bc1q…`, donation watcher): Bitcoin's own addresses are ECDSA/secp256k1 — inherent to accepting BTC, disclosed in §8.2. They custody *fiat on-ramps only*; no PQB ledger state depends on them.
- **Firebase / Stripe / TLS**: identity and payment plumbing. They cannot forge, alter, or censor ledger transactions — the ledger verifies ML-DSA signatures itself.
- **WebCrypto PBKDF2 (SHA-256/SHA-512)**: the browser crypto API exposes no SHA-3; these are symmetric key-stretching functions for local at-rest encryption, where Grover's quadratic speedup still leaves ~128-bit+ security.

A grep for `secp256k1`, `ECDSA`, `RSA`, `Ed25519`, or `Curve25519` across first-party Python, JavaScript, and HTML returns **zero hits** — the only classical primitives left in the repository are inside vendored third-party libraries that are never invoked, and the documented BTC-rail exception.

**How a stranger checks this without trusting the document:**

- **The registries are the boundary.** Every signable/encapsulatable primitive enters through `SIGSETS`/`KEMSETS` in `pqbit/crypto.py` — four entries total, all NIST PQ. A classical scheme cannot be invoked without appearing in those registries, which change only via reviewed release (§2.4).
- **Where residue would surface.** If any classical primitive remained, it would have to live in one of: the checksum (`crypto._checksum` — now double-SHA3-256), session/mesh MACs (`auth.py`, `api.py` — HMAC-SHA3-256), address derivation (`crypto.address_from_pubkey`/`address_from_pubkeys`), or the JS mirrors (`portal.html`, `newbitcoin/pqcrypto.js`). All are listed above and all are SHA3.
- **Live endpoints.** `GET /crypto/capabilities` publishes the live `SIGSETS`/`KEMSETS` registries and `preferred_sigset`; `GET /p2p/verify` recomputes every block hash, prev-hash linkage, and supply conservation from genesis to tip. If someone believes they have found classical residue, these settle it in under a minute.

---

## 3. Consensus — Proof-of-Participation (PoP)

### 3.1 Design goals

- **Deterministic auditability** — anyone can verify who earned what in any epoch
- **Sybil bounding** — `MAX_EPOCH_MINERS` caps distinct miner identities admitted per epoch and per-IP share limits rate-limit identity farming; equal split means each *admitted* identity earns an equal share — a rate limit on identity creation, not proof of uniqueness
- **Zero energy waste** — no hash races; a share is one ML-DSA sign + one SHA3 hash (microseconds)
- **No 51%/selfish-mining vector on emission** — the equal split removes the incentive to withhold blocks

### 3.2 Epoch mechanics

1. Each **3-second window** is an epoch with a fixed index
2. During the window, miners submit **shares**: `SHA3-256(chain_id ‖ epoch_index ‖ miner_address ‖ nonce) < 2^(256 - target_bits)`
3. The node validates and records `(epoch_index, miner_address, share_count)` in `epoch_shares`
4. At epoch close, the **pot** = `epoch_emission + carry + fee_pool` is split **equally** among all unique miners with ≥1 valid share in that epoch. The entire settlement — payouts, `issued`, `carry`/`fee_pool` reset, and `epoch_cursor` advance — commits in **one SQLite transaction**, so a crash can neither strand fees nor re-settle an epoch into a double payout
5. If no miner submitted a share (empty epoch), the pot **carries forward** to the next epoch — never burns; after the supply cap, a configurable `tail_emission_per_epoch` preserves mining incentives

**Sybil & spam bounds.** Each epoch admits at most `MAX_EPOCH_MINERS` distinct miners and each client IP at most `MAX_MINERS_PER_IP_PER_EPOCH` addresses per epoch (in-memory sliding window, ~3-epoch TTL). Since the split is equal-per-miner, these caps bound UTXO/liability bloat without touching legitimate participation. Shares are rate-limited per IP (sustained ~4/s) because share validation is a single SHA3-256 — cheap, but not free at scale.

**Catch-up.** Runs of consecutive share-less epochs are fast-forwarded in a single commit (pure carry arithmetic — emission is constant within a halving epoch), so a node offline for months reconciles in seconds rather than hours. Checkpoint epochs always emit a block even when empty so replicas receive settlement state.

### 3.3 Block production

A new block is produced at epoch settlement when the `epoch_cursor` advances. Blocks contain:

- Coinbase transaction (epoch payouts)
- Up to `MEMPOOL_TX_PER_BLOCK` (500) confirmed transactions
- Epoch metadata (epoch index, active miners, share counts)
- State commitment in `coinbase.meta` (issued supply, pending payouts, fee pool)

### 3.4 Payout batching

Equal-split rewards accumulate in `pending_payouts` and only become UTXOs at:
- `PAYOUT_THRESHOLD` = 0.001 PQB, or
- `PAYOUT_BATCH_EPOCHS` = 1,440 epochs (~72 minutes) elapsed

This prevents millions of dust UTXOs when many miners share each epoch.

### 3.5 Browser mining

The portal includes a built-in browser miner. While the Mining tab is open and the user is signed in, it grinds shares in the main thread using pure-JS SHA3-256 over the exact canonical preimage the chain verifies:

```
preimage = canonical_json({"c": chain_id, "e": epoch_index,
                           "m": miner_address, "n": nonce})
hash     = SHA3-256(preimage)
if hash < 2^(256 - target_bits):  POST /mining/share {miner, nonce}
```

Details:

- Epoch state is polled from `/epochs/current` and refreshed on each ~3s boundary; shares for a stale epoch are simply rejected
- One browser miner per profile is enforced with the **Web Locks API** (`ifAvailable`) — a second tab gets "already running" instead of double-dipping
- The epoch console re-renders silently every 30s — values update in place, no skeleton flash
- `/epochs/current` reports miners active over a trailing ~30s window (10 epochs) plus per-miner share totals, matching the UI cadence

### 3.6 Standalone miner — PQBMiner

`PQBMiner.exe` (PyInstaller build of `pqbit/miner.py`, source public) is a multithreaded CPU miner for users who want shares without a browser tab:

```
PQBMiner.exe --api https://pqb.caimeo-ai.online \
             --miner <your-PQB-address> --threads 4
```

It precomputes the canonical preimage prefix once per epoch (≈570k hashes/s per thread on commodity hardware) and submits valid shares to `/mining/share`. A machine-wide lock (`C:\ProgramData\pqbit_miner.lock`) prevents accidental double-mining. Download served from the node at `/PQBMiner.exe`.

---

## 4. Ledger Model

### 4.1 UTXO

PQB uses an Unspent Transaction Output model, identical in structure to Bitcoin's:

- Native double-spend protection
- Each output is `(txid, vout, owner, amount, asset)`
- Spent outputs are marked but retained for audit (unless `PRUNE_SPENT_UTXOS=True`)

### 4.2 Multi-asset

Two native assets:

| Asset | Ticker | Purpose |
|---|---|---|
| PostQuantumBitcoin | PQB | Main currency, fee-bearing |
| Rhodium Token | RHD | $5 membership voucher, redeemable for PQB |

RHD transactions are fee-exempt (they must balance exactly, so no PQB is needed for RHD-only burns).

### 4.3 Amounts

- 1 PQB = 10¹² base units (12 decimal places)
- Amounts are stored as INTEGER in SQLite and transmitted as decimal strings on the wire
- JavaScript uses `BigInt` for all amount arithmetic; the chain validates canonical form only
- Maximum single UTXO: ~9.2×10¹⁸ base units (SQLite INT64 ceiling — far above any realistic balance)

### 4.4 Transaction structure

```json
{
  "chain": "PQBITCOIN-MAINNET-1",
  "inputs": [{"txid": "...", "vout": 0}],
  "outputs": [{"owner": "PQB...", "amount": "1000000000000", "asset": "PQB"}],
  "signatures": [{"sigset": "ML-DSA-65", "sig": "...", "pubkey": "..."}]
}
```

txid = SHA3-256(canonical JSON without signatures). Signatures are excluded from the txid to prevent malleability.

### 4.5 Multisig vaults (M-of-N)

Any user can register an M-of-N script on-chain via `POST /multisig/register {threshold, pubkeys[]}` (2–15 pubkeys, `1 ≤ threshold ≤ N`, deduplicated, size-bounded). The script derives a deterministic address; funds sent there are ordinary UTXOs.

Spending requires `threshold` **distinct** valid signatures from the registered signer set, delivered as the primary `signature` plus `cosigners[]` on each input. The chain counts unique signer addresses — one key's signature can never count twice. Cosigner fields on non-multisig inputs are rejected outright, so the feature cannot be abused to bypass single-sig ownership.

The portal implements vault creation and cooperative signing fully client-side: each member is an independent ML-DSA keypair from a random 32-byte seed held in the same encrypted local store as regular wallets. Member seeds can be exported for offline/air-gapped signing.

### 4.6 HD wallets (BIP39)

`pqbit/hd.py` implements hierarchical deterministic wallets: BIP39 mnemonic → PBKDF2-HMAC-SHA512 (2048 rounds) → seed → SHA3-256 DRBG → ML-DSA keypairs. The DRBG is serialized under a lock and reseeded from `os.urandom(48)` on every derivation batch, so a compromised or forked process cannot desynchronize the stream. The 24-word wizard in the portal derives addresses entirely client-side; only public keys leave the device.

### 4.7 Canonical serialization

Canonical JSON (identical Python↔JS):
- Keys sorted lexicographically
- No whitespace
- Strings JSON-escaped
- Numbers as integers or floats (no exponential notation)

The same function (`canonicalize()` in both Python and JS) produces byte-identical output, so txids computed client-side match the chain.

---

## 5. Tokenomics

### 5.1 Supply

| Parameter | Value |
|---|---|
| Hard cap | 1,000,000,000 PQB |
| Emission | 1 PQB per 3-second epoch |
| Annual emission | ~10,512,000 PQB (~10.5M) |
| Years to cap (emission only) | ~95 years |
| Premine | 3,664,110 PQB (0.37%) |

### 5.2 Premine allocation

| Wallet | PQB | Purpose |
|---|---|---|
| Qatoshi | 11,000 | Founding developer reward |
| Creator | 653,110 | Development fund |
| Treasury | 2,000,000 | Stripe payouts, RHD redemption reserve |
| Pool | 1,000,000 | Mining pool liquidity |

### 5.3 Launch price

**$0.005 / PQB** — the price Bitcoin first sold for in the 2010 Laszlo Hanyecz pizza transaction (10,000 BTC for 2 pizzas, ~$0.005/BTC). PQB honors the origin story.

### 5.4 Rhodium (RHD)

- 7,700 RHD seeded to Treasury at genesis
- Each RHD is redeemable for $5 USD of PQB at spot price
- Redemption: burn RHD to provably-unspendable burn address → submit burn txid to `/rhd/redeem`
- Two modes: `RHD_ONCHAIN_REDEEM=False` (default) = $5 credit toward next Stripe PQB checkout; `True` = Treasury sends PQB directly (gated by 2× reserve check)

---

## 6. P2P Marketplace

### 6.1 Design

Users can sell PQB or RHD to each other at prices they set. The platform takes a 3.301% tax on each completed sale; sellers keep 96.699%.

### 6.2 Price discovery — bonding curve

The portal displays a **suggested market price** using a volume-weighted bonding curve:

```
suggested_price(t) = oracle_floor × (1 + k × vol_30d)^α × decay(t)

where:
  oracle_floor  = admin-set pqb_usd_price (never go below this)
  k             = 0.0002 (sensitivity per USD of 30-day volume)
  α             = 0.45 (sub-linear curve exponent)
  decay(t)      = 0.5 ^ (hours_since_last_trade / 168)  [7-day half-life]
```

This is an **advisory reference price only** — sellers set their own price. It is not a registered price feed. PQB is a closed-platform utility token.

### 6.3 Settlement — on-chain multisig escrow (v1.3)

Funded listings lock the seller's coins in a **2-of-2 ML-DSA multisig vault** (members `EscrowA` + `EscrowB`, both keys required to spend — a single compromised key can never move escrowed funds). The vault script is registered in `multisig_scripts`, so every spend is a consensus-validated M-of-N cosigner transaction:

```
seller funds listing → deposit tx → escrow vault UTXO
  → buyer pays via Stripe → webhook fires
  → vault spends escrowed coins → buyer's wallet (asset)
  → 3.301% tax + 96.699% seller net recorded off-chain (USD side)
cancel / expiry → vault refunds the seller's exact coins
```

Deposits made before the multisig upgrade (legacy single-key `Escrow` vault) still settle correctly — each listing resolves the vault that actually holds its funding UTXO. Treasury never fronts marketplace assets; escrowed coins move directly vault → buyer.

### 6.4 Tax flow

```
buyer pays gross USD via Stripe
  → Stripe webhook confirms payment
  → 3.301% recorded as Treasury revenue (marketplace_tax event)
  → 96.699% recorded as seller payout obligation (marketplace_seller_net event)
  → escrow vault sends the asset to the buyer's wallet (on-chain)
```

---

## 7. Node Architecture

### 7.1 Roles

| Role | Env | Behavior |
|---|---|---|
| Primary | `PQBIT_ROLE=primary` | Settles epochs, produces blocks, full API |
| Follower | `PQBIT_ROLE=follower` | Syncs from primary, read-only API |
| Mesh node | `PQBIT_MESH=1` | Writer-lease failover, peer gossip, any-node sync |

### 7.2 Mesh failover — epoch-derived writer lease

In mesh mode, exactly one node holds the **writer lease** per epoch. The writer for epoch `e` is the `argmin` over eligible alive nodes of `SHA3-256(canonical({"e": e, "k": key_id}))`, where `key_id = SHA3-256(canonical({"k": sorted(proven authorized writer pubkeys)}))` — derived from **proven key material, not the operator-chosen `node_id`**. An operator running many nodes holding the same keys collapses to a single lease identity (identical score → one argmin winner), so `node_id` grinding cannot multiply lease wins; with distinct per-operator keys the ranking is ungameable. (Candidates proving identical key sets tie and resolve by `node_id` — harmless, since identical keys imply the same trust domain.) The score depends only on shared chain state, so every honest node computes the same winner regardless of peer-table ordering. The lease **rotates every epoch** (~3s); there is no persistent holder to capture.

Eligibility is not claimed — it is **proven**. A node enters the candidate set only if it (a) advertises authorized writer pubkeys in `/p2p/state` and (b) attaches a fresh ML-DSA proof-of-possession per key (signature over `{"node", "e", "pk", "u"}`, where `u` is the node's canonical mesh URL). Binding the proof to the endpoint URL matters: an unbound proof is a bearer token, and any observer could replay a victim's proofs under its own `node_id`/URL to clone its lease identity and contest epochs it cannot produce. With `u` bound, a clone's replayed proofs fail verification at the clone's URL — the victim's signatures only verify when fetched from the victim's canonical endpoint. Because `WRITER_THRESHOLD` may require multiple signatures per block, a candidate must prove enough *distinct* keys to satisfy the threshold — a node that cannot produce a valid block can never win the lease and stall the chain. Liveness views may legitimately diverge; any resulting fork resolves by the deterministic canon ordering (height → epoch shares → block hash).

Mining shares are gossiped to **every** writer-eligible peer (HMAC-authenticated under `PQBIT_MESH_SECRET`), so whichever node wins an epoch already holds the complete share set — the rotation cannot strand work on a non-winner. When the writer goes down, the next eligible argmin takes over automatically; returning nodes demote themselves and re-sync.

### 7.3 Conservation audit

`GET /api/pqbit/p2p/verify` recomputes: `issued == unspent UTXOs + pending payouts + fee pool + mempool outputs`. This is a live, public, permissionless conservation check — anyone can run it against any node.

> **Known historical drift:** the live chain currently reports `conservation_diff = 3,600` base units (0.000000000003 PQB — less than one-millionth of a cent). This is dust stranded by a settlement crash window that existed *before* the settlement-atomicity fix (v1.6 era): a restart between the carry/fee-pool reset and the payout commit left fee value counted nowhere. Post-fix code commits payouts + `issued` + carry + fee-pool + epoch cursor in a single transaction, so the diff cannot grow; it is a fixed historical artifact, not an active leak. Treat any *increase* in `conservation_diff` as a critical bug.

### 7.4 Decentralization status

The protocol is multi-writer capable today: mesh nodes discover each other by gossip, shares relay between all writer-eligible peers, and the epoch-derived lease (§7.2) rotates block production every ~3 seconds across any set of nodes holding authorized writer keys. The current public deployment is a single primary node — decentralization is therefore a *deployment* property, not yet a *network* property.

The path to a decentralized network requires no protocol changes for *liveness*: additional operators run `pqbit_node.py` in mesh mode and the lease rotates production automatically (see `deploy/OPERATOR_ONBOARDING.md`). Honest caveat — and an important precision: PoP equal-split removes the hash-race incentive but does not replicate Bitcoin's economic finality, **and the writer M-of-N threshold does not yet distribute forgery-resistance across operators** — `_sign_block` signs only with keys held locally, so every producing node must hold ≥`WRITER_THRESHOLD` secrets itself; a threshold>1 config therefore requires key duplication, while threshold=1 makes any single authorized key sufficient to forge. Genuine distributed block production needs a cosigning step (lease winner aggregates peer signatures before sealing) — until then, multi-operator deployment buys uptime and failover, not trust distribution. Writer-key custody remains the critical centralization point.

---

## 8. Payment Rails

### 8.1 Stripe

RHD vouchers ($5) and PQB top-ups are sold via Stripe Checkout. Webhook events are verified by HMAC-SHA256 signature and deduplicated by Stripe session ID before any ledger credit. PQB payouts spend real Treasury UTXOs — no minting from thin air.

### 8.2 BTC rails

Two deposit modes credit PQB at the `pqb_usd_price / btc_usd` oracle rate after `BTC_CONFIRMATIONS_REQUIRED` (2) confirmations:

- **Memo mode** — send BTC to the Treasury address with `OP_RETURN: pqbc:<your-PQB-address>`
- **Intent mode (memo-less)** — `POST /btc/intent {satoshis}` registers an exact-satoshis match bound to the caller's registered wallet. To prevent amount-sniping (an observer front-running a same-amount deposit), the matcher nudges each incoming output by a random +1..997-satoshi dust offset; only the registered exact amount matches. Intents expire after 1 hour.

Prices: BTC/USD is a **median of six independent oracles** (CoinGecko, mempool.space, Kraken, CoinCap, Blockchain.info, CoinPaprika) with 8% outlier rejection and last-good fallback (cached 30s, **max staleness 24h** — beyond that the feed reports unavailable rather than pricing deposits at a stale rate) — no single compromised or buggy feed can move the conversion rate. PQB/USD is the marketplace VWAP hard-floored at the admin oracle. Deposit scanning is reorg-aware — credits roll back if the funding transaction is reorganized out.

### 8.3 BTC donations

A **separate** BTC address (`btc_donation` setting / `PQB_BTC_DONATION` env, set via M-of-N `POST /admin/btc_donation`) accepts voluntary donations funding upgrades and operations. The address is required to differ from the purchase treasury — donations and purchases are different books and never commingle. Every confirmed output to the donation address is recorded in `btc_deposits` with terminal status `donated`: no PQB payout, no intent matching, reorg-watched like deposits. Public totals are exposed at `GET /btc/donation` and surfaced in the portal's "Support the Network" card. Purchase-BTC treasury funds remain unspendable by design; donation funds are the ops float.

---

## 9. Security Properties

| Property | Mechanism |
|---|---|
| Quantum-resistant signatures | ML-DSA-65 (FIPS 204) |
| Quantum-resistant KEM | ML-KEM-768 (FIPS 203) |
| No transaction malleability | txid excludes signatures; canonical amount strings reject alternate serializations |
| No cross-chain replay | chain_id in every signature preimage |
| No nonce reuse | ML-DSA is deterministic |
| No double-spend | UTXO model; validation + optimistic spend-marking + mempool insert in one locked transaction; re-validated at block production |
| Supply conservation | Enforced at every block + publicly auditable (`/p2p/verify`, `Chain.verify_integrity`) |
| No single point of auth failure | Ledger verifies everything; users can authenticate with **PQB key sessions** (`PQK1.*` HMAC tokens from ML-DSA challenge/response) — Firebase is optional plumbing, not a dependency of the money path |
| Admin key compromise | Sensitive admin mutations require Firebase admin identity **plus** ≥`PQBIT_ADMIN_THRESHOLD` (default 2) distinct ML-DSA signatures over the request and a single-use nonce — one phished session or one leaked key is insufficient |
| Vault-key compromise | Treasury/Pool/Creator/Qatoshi can be registered as **2-of-2 on-chain multisig**; the second member's secret is env-seeded and never touches `genesis_vault.json`, so a vault-file leak alone cannot move funds |
| Public accountability | The admin audit log is publicly readable at `GET /audit` — every privileged change is timestamped and attributable |
| Idempotent payments | Stripe session-ID deduplication in `webhook_processed` |
| Forged-chain resistance | Writer-set ML-DSA signatures on blocks above `WRITER_SIG_FROM` (M-of-N threshold); settlement economics bounded and hash-committed |
| Genesis pinning | `PQBIT_GENESIS_HASH` / local genesis hash prevents a malicious first peer from injecting a fake premine |
| Peer-fetch SSRF guard | `peer_url_allowed` rejects loopback, link-local, and cloud-metadata endpoints |
| Header-spoof resistance | Forwarding headers trusted only from loopback or `PQBIT_TRUSTED_PROXIES` — LAN clients cannot forge client IPs to evade rate limits |
| Freeze capability | Admin freeze set blocks spends and receipts for sanctioned addresses |
| DoS bounds | Per-IP/UID rate limits, tx input/output/byte caps, mempool cap, epoch miner caps, payout batching |
| Settlement atomicity | Payouts + supply counters + epoch cursor commit in one transaction — crash-safe by construction |
| Payment crash-recovery | Stripe mints, marketplace settlement, BTC payouts and voucher refunds claim-then-verify-on-chain before retry — no double-pay window |
| Canonical addresses | Legacy `QBC`/`PQB` aliases resolve to one spelling at every ledger boundary — alias outputs cannot become unspendable |
| Light-client integrity | Explorer SPV verification pins the writer consensus object (`LC_CONSENSUS_PIN`) — a hostile API node cannot bypass producer-signature checks |
| Escrow custody | Marketplace deposits sit in a 2-of-2 ML-DSA multisig — no single key (or buggy path) can move escrowed funds |
| Light-client verification | Headers + merkle proofs let clients verify chain linkage, producer ML-DSA signatures, and tx inclusion without trusting the node |

---

## 10. Roadmap

| Phase | Feature |
|---|---|
| ✅ v1.0 | Chain, PoP consensus, ML-DSA wallets, Stripe, portal |
| ✅ v1.1 | Mesh nodes, 24-word mnemonic wallets, BTC rails, P2P marketplace |
| ✅ v1.2 | WASM client-side ML-DSA signing for seed wallets (`mldsa.mjs`); legacy expanded-key wallets remain server-assisted |
| ✅ v1.3 | On-chain ML-DSA escrow: 2-of-2 multisig vault (EscrowA+EscrowB) locks listing deposits; settlement spends vault → buyer, cancel refunds seller; legacy vault deposits still settle |
| ✅ v1.4 | SPV light clients: `/chain/headers` + `/tx/proof` merkle inclusion proofs; explorer "Light Client" tab verifies header linkage, ML-DSA producer signatures, and tx_root inclusion entirely in-browser (SHA3-256 + ML-DSA WASM) |
| ✅ v1.5 | Decentralization hardening: epoch-derived writer lease with proof-of-possession eligibility; key-only login (`PQK1.*` sessions, Firebase optional); admin M-of-N authorization; Treasury/Pool vault multisig; median-of-N BTC oracle; public admin audit log |
| ✅ v1.6 | Institutional explorer: KPI strip with live epoch countdown, paginated Blocks/Transactions/Epochs & PoP/Rich List/Conservation/Light-Client tabs, hash-routed drill-downs (block, tx flow with UTXO spend states, address), one-click copy, conservation pill; read API gained `/richlist`, `/address/<addr>`, enriched `/chain/blocks`, and spent-annotated `/tx/<txid>`; Flask now serves `/explorer/` identically to GitHub Pages |
| ✅ v1.7 | External-review corrections: §3.1 sybil claim replaced with accurate bounding description (miner cap + per-IP limits); writer-lease ranking now derives identity from proven writer keys instead of grindable `node_id`; BTC oracle last-good fallback capped at 24h staleness; audit claim self-attributed |
| ✅ v1.8 | Mesh hardening: writer proofs now bind the canonical endpoint URL (`u` in the signed payload) — replayed proofs can't clone a node's lease identity; proof verification cached per state fingerprint; epoch freshness bounded by a live chain-epoch fallback before first `note_epoch`; settlement fee accounting corrected for evicted/deferred/reorg'd txs (`fee_pool` decremented by exactly confirmed+evicted fees; reorg restores rolled-back tx fees) |
| ✅ v1.9 | BTC donation rail (separate spendable address, `donated` accounting, public totals + portal card); device-vault UX — "remember this device" non-extractable IndexedDB CryptoKey, honest locked-key labels, wallet+vault balance totals, 30s balance polling, funded-vault removal guard; fresh-chain bootstrap fix (`PQB_USD_PRICE` fallback) |
| ✅ v2.0 | **Zero classical residue** — session HMACs, mesh MACs, address checksum, and backup KDF all moved to SHA3-256; sync-SHA-256 deleted from both web clients; one-time address-format migration with automatic client-side self-heal (re-key + multisig re-registration); §1.2 failure-mode analysis and §2.5 complete primitive inventory added |

---

## 11. Operations

### 11.1 Node supervision

`pqbit_watchdog.py` supervises the Flask node and miner processes: singleton lock, PID files in `data/`, crash-loop guard (3 fast failures stops respawn), cached miner command. `pqbit_node.py --watch` wraps it; `deploy/windows/start_pqb.bat` launches it at login on Windows.

### 11.2 Backup & recovery

`pqbit_backup.py` produces: (1) a consistent SQLite online backup of the chain DB, (2) an AES-256-GCM-encrypted zip of secrets (`.env`, `genesis_vault.json`, admin SDK JSON — the backup key itself is excluded), optionally uploaded to S3/R2. Rotation keeps the last 48 (`PQBIT_BACKUP_KEEP`).

### 11.3 Admin surface

All admin routes require a Firebase `admin` custom claim or `role` (Firestore fallback) — `make_admin.py` grants/revokes via unforgeable custom claims. Sensitive mutations (params, freeze, BTC treasury, BTC donation address, vault sends, payouts, vault-multisig registration, writer-key generation) **additionally** require `require_admin_mofn`: ≥`PQBIT_ADMIN_THRESHOLD` (default 2) distinct ML-DSA signatures from pubkeys registered in `genesis_vault.json["admins"]` over `canonical({method, path, body})`, plus a single-use `admin_nonce`. Admin keys are created with `make_admin_keys.py` (prefer `--env-seed` so secrets stay off disk) and requests are signed with `admin_sign.py`. Genesis vault wallets (Treasury, Pool, Creator, Qatoshi) can be converted to 2-of-2 on-chain multisig spends via `/admin/vault_multisig` — member B's secret is env-seeded (`PQBIT_<WALLET>_B_SEED`). Read-only admin routes (params, metrics, audit, writers list) remain single-identity. Every mutation lands in `admin_audit`, publicly readable at `GET /audit`.

### 11.4 Deployment

Production runs on a Windows node exposed via **Cloudflare Tunnel** (`cloudflared` service, locally-managed config `~/.cloudflared/pqb-config.yml`) — no inbound ports. The portal/explorer ship to GitHub Pages (and the node itself serves `/explorer/` + `/assets/*` identically); CI byte-compiles all Python and syntax-checks all JS on every push. A hardened Linux path exists (`deploy/pqbit.service` systemd unit + `deploy/nginx-pqb.conf` + `deploy/setup_vm.sh`).

---

## 12. Three structural properties

Three claims, ordered by the cost of checking them — the first takes a stranger thirty seconds, and once they've verified one claim themselves the other two read differently. Everything else in Appendix C is a consequence of these.

### 12.1 Zero classical residue — verified, not asserted

Every signature, hash, MAC, KEM, and address checksum in the money path is NIST post-quantum or symmetric-safe — and there is **no classical fallback leg**. The dominant "post-quantum chain" design runs a classical scheme in parallel "just in case"; that leg *is* the attack surface, so it provides negative safety. PQB removed it everywhere, including the sync-SHA-256 implementations in both web clients (§2.5 has the complete inventory and the endpoints to check it).

### 12.2 Crypto-agility without forks

Every signature carries a `sigset` tag; `verify_all` is append-only; `preferred_sigset` rotates by admin M-of-N (§2.4). When the PQ landscape shifts — a parameter update, a NIST alternate, a hash transition — the network adopts it as a software release plus quorum sign-off. History never invalidates, wallets never break, and no user funds depend on any single primitive remaining unbroken forever. This is the property that determines whether "post-quantum" survives contact with the next decade, and it is the migration every other chain would need a contentious fork to attempt.

### 12.3 Client-side post-quantum custody

ML-DSA keys are generated, stored, and used entirely in browser WASM — seeds never leave the device. The vault passphrase derives an AES-256-GCM key via PBKDF2, imported into WebCrypto with **`extractable: false`**, and persisted to IndexedDB as a structured clone — which preserves the non-extractable flag per the WebCrypto spec. What that enforces, precisely: `subtle.exportKey`/`wrapKey`/`structuredClone`-to-disk all reject the key, so key *bytes* cannot be read out by script, devtools, or extension — only *used* in place for decrypt. What it does not prevent, stated honestly: a same-origin script can still invoke the key while the page is open (any web wallet shares this), and an attacker with full control of the browser profile is outside the model. The v2.0 address migration re-keys stored records and re-registers multisig scripts automatically, so format upgrades cannot orphan user funds.

**On longevity:** not a separate claim — it is what §12.2 buys. Rotation is a quorum operation, so the protocol does not bet the ledger on any single primitive staying unbroken; that is the honest version of future-proofing.

---

## Appendix A — API Reference

See [README.md](./README.md#api-endpoints-base-apipqbit) for the full endpoint table.

## Appendix B — Running a node

See [deploy/README.md](./deploy/README.md) for the GCP VM runbook.

---

## Appendix C — Structural comparison

The remaining production properties, stated as checkable facts rather than claims. "Typical PQ proposal" describes the common pattern, not any specific project.

| Property | PQB (live) | Typical PQ proposal |
|---|---|---|
| Multisig | M-of-N ML-DSA vaults, deterministic addresses, on-chain registry; escrow is 2-of-2 | Rare or absent; where present, often classical-curve threshold schemes |
| Session auth | `PQK1.*` HMAC-SHA3-256 challenge–response over ML-DSA — no identity-provider dependency | API keys or JWTs; identity-provider dependent |
| Admin authorization | Firebase identity **+** ≥2 distinct ML-DSA signatures **+** single-use nonce; public audit log | Single-key admin, or multisig on a classical curve |
| Settlement | Payouts + supply + epoch cursor in one SQLite transaction; claim-then-verify payment paths | Best-effort bookkeeping with crash windows |
| Marketplace escrow | Funds locked in 2-of-2 ML-DSA multisig until settlement | Custodial, or ECDSA multisig |
| Light clients | In-browser SPV: header linkage, producer ML-DSA sigs, merkle inclusion — no trusted node | Trust-the-node APIs |
| Upgrade posture | Crypto rotation via quorum (§12.2); address-format migration self-heals client records | Hard fork required, or format frozen forever |
| Claims discipline | §1.4 PQAI posture; public self-audit history; documented exceptions | "Quantum-proof" marketing without an inventory |

---

*PQB is a closed-platform utility token. This document is technical documentation, not investment advice. PQB is not a registered security. The bonding-curve price is an advisory reference only.*
