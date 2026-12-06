# ℚ PQB PostQuantumBitcoin — Whitepaper

**Version 1.1 · December 2026**

---

## Abstract

PQB (PostQuantumBitcoin) is a Proof-of-Participation cryptocurrency built entirely on NIST-standardized post-quantum cryptography. Every transaction signature uses ML-DSA (FIPS 204), every key exchange uses ML-KEM-768 (FIPS 203), and every hash uses SHA3-256 (FIPS 202). No elliptic curve or classical primitive exists anywhere in the consensus or money path. The protocol is crypto-agile by design: a `sigset` tag on every signature enables future algorithm rotation without a chain fork or history invalidation.

---

## 1. Motivation

### 1.1 The quantum threat to existing cryptocurrencies

Shor's algorithm breaks elliptic-curve discrete logarithm (ECDLP) in polynomial time on a sufficiently large quantum computer. Bitcoin, Ethereum, and all ECDSA/secp256k1-based systems are vulnerable to a "harvest-now-decrypt-later" attack: an adversary collects public keys today and forges signatures once a cryptographically-relevant quantum computer exists.

Hal Finney raised this risk on the bitcoin-dev mailing list in 2011. As of 2026 the migration is still incomplete in all major chains.

### 1.2 Why hybrids are insufficient

Most "post-quantum" cryptocurrency proposals are ECDSA + a PQ scheme in parallel. If the classical component breaks, the hybrid provides no protection — the attacker forges the ECDSA component and the PQ component is irrelevant. PQB uses **no classical cryptography in the money path** — not even as a fallback.

### 1.3 Layer comparison

| Layer | Bitcoin | PQB |
|---|---|---|
| Transaction signatures | ECDSA / secp256k1 ❌ | ML-DSA-65 (FIPS 204) ✓ |
| Key encapsulation | None / ECDH ❌ | ML-KEM-768 (FIPS 203) ✓ |
| Hashing | SHA-256d | SHA3-256 (FIPS 202) ✓ |
| Address commitment | HASH160(ECDSA pubkey) | SHA3-256(ML-DSA pubkey) |
| Crypto-agility | None (requires fork) | sigset tag, hot-swap by admin |

### 1.4 PQAI — AI-assisted attack resilience

Beyond quantum, PQB is designed against AI-assisted cryptanalysis:

- Conservative NIST-standardized primitives only — no novel math
- Strict canonical encodings (byte-identical Python↔JS serialization)
- Hard bounds on all transaction fields (inputs, outputs, sig/pubkey size)
- Deterministic ML-DSA (nonce reuse structurally impossible)
- txids exclude signatures (no transaction malleability)
- chain_id bound into every signature (no cross-chain replay)

---

## 2. Cryptographic Primitives

### 2.1 ML-DSA (Module-Lattice Digital Signature Algorithm) — FIPS 204

PQB uses **ML-DSA-65** as the default signing scheme (128-bit quantum security, 128-bit classical security). ML-DSA-44 and ML-DSA-87 are registered in the `SIGSETS` registry for crypto-agility.

Key sizes (ML-DSA-65):
- Public key: 1952 bytes
- Secret key: 4000 bytes  
- Signature: 3309 bytes

Security basis: Module Learning With Errors (MLWE) hardness. No known quantum speedup beyond Grover (halves effective security — still 128 bits post-quantum for ML-DSA-65).

### 2.2 ML-KEM-768 (Module-Lattice Key Encapsulation Mechanism) — FIPS 203

Used for wallet backup encryption and future encrypted P2P channels. ML-KEM-768 provides 128-bit quantum security.

### 2.3 SHA3-256 (Keccak) — FIPS 202

All hashing: block hashes, transaction IDs, address derivation, PoP share preimages. SHA3 is resistant to length-extension attacks (unlike SHA-256) and provides 128-bit quantum collision resistance (Grover applies to preimage only).

### 2.4 Crypto-agility

Every signature on-chain carries a `sigset` tag (e.g. `"ML-DSA-65"`). The `/crypto/capabilities` endpoint exposes:

- `verify_all`: every scheme ever valid for historical data (set only grows)
- `preferred_sigset`: what new keys and transactions use (admin-rotatable)

When a new primitive ships and passes self-tests, the admin rotates `preferred_sigset`. Old wallets keep working forever — history never invalidates.

---

## 3. Consensus — Proof-of-Participation (PoP)

### 3.1 Design goals

- **Deterministic auditability** — anyone can verify who earned what in any epoch
- **Sybil resistance** — equal-split economics make 1,000 fake identities no better than 1
- **Zero energy waste** — no hash races; a share is one ML-DSA sign + one SHA3 hash (microseconds)
- **No 51%/selfish-mining vector on emission** — the equal split removes the incentive to withhold blocks

### 3.2 Epoch mechanics

1. Each **3-second window** is an epoch with a fixed index
2. During the window, miners submit **shares**: `SHA3-256(chain_id ‖ epoch_index ‖ miner_address ‖ nonce) < 2^(256 - target_bits)`
3. The node validates and records `(epoch_index, miner_address, share_count)` in `epoch_shares`
4. At epoch close, the **pot** = `genesis_reward + accrued_fees + carry` is split **equally** among all unique miners with ≥1 valid share in that epoch
5. If no miner submitted a share (empty epoch), the pot **carries forward** to the next epoch — never burns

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

The portal includes a built-in browser miner using `requestIdleCallback`. After sign-in and wallet creation, the miner starts automatically:

```
loop:
  preimage = chain_id + "|" + epoch + "|" + address + "|" + nonce
  hash = SHA3-256(preimage)
  if leading_zero_bits(hash) >= target_bits:
    POST /mining/share {miner, epoch, nonce, hash}
  nonce++
```

A silent `AudioContext` tick every 20 seconds prevents the browser from throttling the tab.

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

### 4.5 Canonical serialization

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

### 6.3 Settlement

v1 (current): soft-escrow. Treasury fronts the asset to the buyer on Stripe payment confirmation. Seller's coins remain in their wallet; the payout obligation is recorded in the events log. Full on-chain ML-DSA escrow (seller signs escrow TX in browser) is tracked as v2.

### 6.4 Tax flow

```
buyer pays gross USD via Stripe
  → Stripe webhook confirms payment
  → 3.301% recorded as Treasury revenue (marketplace_tax event)
  → 96.699% recorded as seller payout obligation (marketplace_seller_net event)
  → Treasury sends full asset amount to buyer's wallet (on-chain)
```

---

## 7. Node Architecture

### 7.1 Roles

| Role | Env | Behavior |
|---|---|---|
| Primary | `PQBIT_ROLE=primary` | Settles epochs, produces blocks, full API |
| Follower | `PQBIT_ROLE=follower` | Syncs from primary, read-only API |
| Mesh node | `PQBIT_MESH=1` | Writer-lease failover, peer gossip, any-node sync |

### 7.2 Mesh failover

In mesh mode, exactly one node holds the **writer lease** per epoch: the node with the lowest `NODE_ID` among nodes seen alive within `PQBIT_MESH_ALIVE` seconds (default 15s). When the writer goes down, the next-lowest live node takes over automatically within seconds. Returning nodes demote themselves and re-sync.

### 7.3 Conservation audit

`GET /api/pqbit/p2p/verify` recomputes: `issued == unspent UTXOs + pending payouts + fee pool + mempool outputs`. This is a live, public, permissionless conservation check — anyone can run it against any node.

---

## 8. Payment Rails

### 8.1 Stripe

RHD vouchers ($5) and PQB top-ups are sold via Stripe Checkout. Webhook events are verified by HMAC-SHA256 signature and deduplicated by Stripe session ID before any ledger credit. PQB payouts spend real Treasury UTXOs — no minting from thin air.

### 8.2 BTC rails

Send BTC to the Treasury address with `OP_RETURN: pqbc:<your-PQB-address>`. Credited after 2 confirmations at the `pqb_usd_price / btc_usd` oracle rate. BTC price from CoinGecko (cached 30s).

---

## 9. Security Properties

| Property | Mechanism |
|---|---|
| Quantum-resistant signatures | ML-DSA-65 (FIPS 204) |
| Quantum-resistant KEM | ML-KEM-768 (FIPS 203) |
| No transaction malleability | txid excludes signatures |
| No cross-chain replay | chain_id in every signature preimage |
| No nonce reuse | ML-DSA is deterministic |
| No double-spend | UTXO model, spent-marking before broadcast |
| Supply conservation | Enforced at every block + auditable by anyone |
| No single point of auth failure | Firebase for identity only; ledger verifies everything |
| Idempotent payments | Stripe session-ID deduplication in `webhook_processed` |

---

## 10. Roadmap

| Phase | Feature |
|---|---|
| ✅ v1.0 | Chain, PoP consensus, ML-DSA wallets, Stripe, portal |
| ✅ v1.1 | Mesh nodes, 24-word mnemonic wallets, BTC rails, P2P marketplace |
| 🔄 v1.2 | WASM client-side ML-DSA signing (eliminate server-assisted signing) |
| 📋 v1.3 | On-chain ML-DSA escrow for marketplace (seller signs escrow TX in browser) |
| 📋 v1.4 | SPV light clients (merkle proof headers) |
| 📋 v2.0 | Competing concurrent writers (move beyond single writer lease) |

---

## Appendix A — API Reference

See [README.md](./README.md#api-endpoints-base-apipqbit) for the full endpoint table.

## Appendix B — Running a node

See [deploy/README.md](./deploy/README.md) for the GCP VM runbook.

---

*PQB is a closed-platform utility token. This document is technical documentation, not investment advice. PQB is not a registered security. The bonding-curve price is an advisory reference only.*
