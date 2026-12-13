# PQ-Bitcoin — Security Audit Scope

*Prepared for external auditors / audit contests. Repo: `github.com/ProfessorJ17/PQAI-Bitcoin` (private until engagement).*

## System summary

PQB is a single-asset post-quantum cryptocurrency: ML-DSA (FIPS 204)
transaction signatures, ML-KEM-768 (FIPS 203) wallet encryption, SHA3-256
hashing, SQLite UTXO ledger, 3-second Proof-of-Participation epochs
(equal-split miner payouts), Stripe/BTC payment rails, ML-DSA-secured
admin (M-of-N) and 2-of-2 vault multisig. ~68 files, Python 3.12 +
Flask + vanilla JS/WASM (`mldsa.mjs`).

Self-audit status: 30+ rounds of line-by-line review (AI-assisted) —
settlement atomicity, payment crash-recovery, canonicalization, and
mesh writer-lease issues found and fixed. **This document scopes what an
external audit should still verify independently.**

## Priority 1 — consensus & money path (highest risk)

| File | What to verify |
|---|---|
| `pqbit/chain.py` (~1900 lines) | `accept_tx`/`_validate_tx`: double-spend atomicity, fee math, output bounds; `_settle_one`/`settle_epoch`: payout correctness, carry/fee_pool conservation, crash atomicity; `import_block`/`reorg_to`: fork resolution, meta restore, frozen-address canonicalization; `verify_integrity` completeness |
| `pqbit/crypto.py` | Canonical JSON encoding (cross-language byte-identity with `newbitcoin/mldsa.mjs`), address codec, base58check, ML-DSA/ML-KEM wrappers, sigset dispatch (unknown tags must reject) |
| `pqbit/db.py` | Schema, migrations idempotency, WAL/locking, `DB_SAFE_MAX` enforcement |

## Priority 2 — value-bearing flows

| File | What to verify |
|---|---|
| `pqbit/admin_send.py` (~600 lines) | Vault sends, UTXO selection, change chunking, multisig cosigner gathering, escrow member key handling, fee params |
| `pqbit/redeem.py` | RHD burn→redeem: claim mutex, double-credit impossibility, ownership checks on pruned UTXOs |
| `pqbit/marketplace.py` | Escrow lifecycle, listing reserve CAS, settle/cancel races, stale-settle recovery, price math (Decimal) |
| `pqbit/btc_rails.py` | Deposit scan→credit: reorg awareness, intent matching, oracle staleness cap (new — `ORACLE_MAX_STALE_SECONDS`), payout crash recovery |
| `pqbit/stripe_pay.py` | Webhook HMAC + dedup, checkout credit paths, stale 'processing' reclaim |

## Priority 3 — access control & network

| File | What to verify |
|---|---|
| `pqbit/api.py` (~1450 lines) | `verify_token`/`require_admin`/`require_admin_mofn` coverage on all 81 routes; rate limits; `/mining/share` relay-MAC; `/wallet/sign` bounds |
| `pqbit/auth.py` | Firebase/PQK1 session verification, nonce single-use, pubkey→address binding |
| `pqbit/admin.py` | Param whitelist bounds, `sigset_choice` validation, freeze canonicalization, M-of-N verify |
| `pqbit/mesh.py` | Writer-lease `_candidates`/`writer_for_epoch`: key-derived identity, deterministic tiebreak, proof freshness, liveness divergence → fork resolution |
| `pqbit/p2p.py` | Unauthenticated `/tx` relay bounds, `/snapshot` gating, `/verify` cache |
| `pqbit/compat.py` | Compat shim auth + canonicalization + bounded queries |

## Priority 4 — client-side

| File | What to verify |
|---|---|
| `portal.html`, `explorer/index.html`, `newbitcoin/` | XSS (all `innerHTML` sinks), key handling (seed phrases, WASM ML-DSA), localStorage secret exposure, hash-router safety |
| `PQBMiner.spec`, `pqbit_miner.py`, `miner.py` | Share submission, key handling in bundled exe |

## Known-accepted risks (do NOT report as new findings)

- Single-operator deployment; mesh multi-writer code untested at scale (whitepaper §7.4)
- `conservation_diff = 3,600` base units — historical settlement dust, non-growing (§7.3 footnote)
- Trusted third parties: Stripe, Firebase, Cloudflare Tunnel
- No external audit yet — self-audit claims are labeled as such
- `requirements.txt` unpinned versions (standard, reviewed set)
- Mesh writer-proof replay: `/p2p/state` proofs are bearer tokens — a peer
  can clone another node's (node_id, keyset, score) identity and win the
  lease ~50% of epochs it contests. Impact is liveness-only: the clone
  cannot produce valid blocks (no writer secrets), so contested epochs
  simply carry forward. Requires running a mesh node; bounded by epoch
  rotation. Fix would need url/endpoint binding in the lease identity.
- `/p2p/state` and `mesh.writer_url()` re-verify all peer ML-DSA proofs on
  every call — O(peers × proofs) signature verifications per request.
  Fine at current scale (0–2 peers); cache per-epoch before mesh grows.
- `mesh._epoch_hint == 0` (pre-bootstrap) disables writer-proof freshness
  window — replayed proofs of any epoch accepted until first epoch known.

## Environment / reproduction

- `python pqbit_app.py` — node on :5000 (watchdog: `pqbit_watchdog.py`)
- Tests: `test_redeem.py`, `test_txt_string.py` (gated `PQBIT_ALLOW_LIVE_TESTS=1`, write to live DB — use scratch DBs instead), `test_fuzz.py` (scratch DB, safe)
- `.env` holds secrets (gitignored); `genesis_vault.json` holds vault keys (gitignored)
- Chain DB: `data/pqbit_chain.db` (WAL SQLite); `PRAGMA`/`sqlite3` CLI works for inspection

## Suggested audit methods

- **Economic:** invariant fuzzing on scratch chains (double-spend attempts, fee edge cases, epoch-boundary races, crash-at-each-commit-point)
- **Crypto:** canonical-encoding differential testing Python↔JS↔WASM; sigset confusion attempts; cross-chain replay (chain_id binding)
- **Access control:** route-by-route auth matrix; admin nonce reuse; M-of-N threshold edge cases
- **Mesh:** simulated multi-node fork scenarios, writer-lease grinding attempts, proof-replay across epochs
