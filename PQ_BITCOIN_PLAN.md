# PQ-Bitcoin (PQB) — Master Plan

**Goal:** A real, ownable cryptocurrency — Bitcoin/BitGold/Ethereum-inspired — with a
Proof-of-Participation consensus, Firebase auth only, its own P2P ledger, Stripe fiat rails,
Rhodium Tokens, BTC payment/conversion rails, and admin controls.

**Working dir:** `C:\BitCoin` (QuantaChain backend = chain engine)
**UI:** `C:\BitCoin\newbitcoin` (QCoin SPA + green `QCOIN\` theme)
**Status:** Live — Phases 1–6 + 8 shipped and running on mainnet
(height >130, real payouts, Stripe + BTC rails wired). Phase 7 partial:
primary/follower replication + SPV proofs live (`pqbit/p2p.py`); true
multi-writer PoP consensus remains future work.

---

## 1. What We're Building

| Piece | Decision |
|---|---|
| Name / ticker | PQ-Bitcoin / **PQB** (legacy QBTC addresses kept for compat) |
| Auth | **Firebase Auth only** (email/password + Google). No other user DB for identity |
| Ledger | **Own chain** — append-only blocks, UTXO set, own DB. NOT Firestore |
| Consensus | **PoP — Proof of Participation** (see §3) |
| P2P | libp2p sidecar (patterns from `C:\PQ-P2P\Q\backend`) — Phase 2+ |
| Money in | **Stripe** (cards) + **BTC on-chain** (single treasury address) |
| Tokens | **Rhodium Tokens** — $5 each via Stripe, ledger-denominated |
| Emission | Bitcoin-style halving schedule (configurable, see §4) |
| Supply | 111,000,000 PQB max (matches existing `MAX_QCOIN_SUPPLY`) |
| Go-live gate | 10,000 trades on testnet/paper mode → then publish |

---

## 2. Architecture

```
┌─────────────────────────────────────────────────────────┐
│  CLIENTS                                                  │
│  • Web SPA (newbitcoin UI + QCOIN green skin)            │
│  • Miner (QCoinMiner.exe / web worker mining.js)         │
│  • Future: user-run nodes (P2P)                          │
└──────────────┬──────────────────────────────────────────┘
               │ HTTPS / WSS
┌──────────────▼──────────────────────────────────────────┐
│  API LAYER  (Flask, gunicorn, eventlet)                   │
│  • Auth: Firebase ID-token verify (firebase-admin)       │
│  • REST: /api/chain, /wallet, /transaction, /mining,     │
│          /market, /rhodium, /btc, /admin                 │
│  • Stripe webhooks (/api/stripe/webhook)                 │
│  • BTC watcher (/api/btc/*)                              │
└──────┬───────────────┬───────────────┬──────────────────┘
       │               │               │
┌──────▼─────┐  ┌──────▼──────┐  ┌─────▼────────┐
│ LEDGER DB  │  │ FIREBASE    │  │ STRIPE API   │
│ (own:      │  │ Auth + a    │  │ Checkout +   │
│  SQLite →  │  │ little      │  │ webhooks +   │
│  Postgres) │  │ settings    │  │ BTC treasury │
└──────┬─────┘  └─────────────┘  └──────────────┘
       │
┌──────▼──────────────────────────────────────────────────┐
│  CHAIN ENGINE (btc.py evolved → pqb_chain.py)            │
│  • 3-second PoP epochs → blocks                          │
│  • UTXO set, mempool, difficulty/emission schedule       │
│  • Genesis allocation (premine wallets)                  │
│  • PoW-lite share validation for participation proof       │
└──────┬──────────────────────────────────────────────────┘
       │ gossip (Phase 2)
┌──────▼──────────────────────────────────────────────────┐
│  P2P MESH (libp2p sidecar — reuse PQ-P2P patterns)       │
│  • block/tx propagation, peer discovery, optional full   │
│    nodes per user                                        │
└─────────────────────────────────────────────────────────┘
```

**Hosting:** existing GCP VM pattern (`qcoin.service`, nginx, gunicorn) — reuse
`C:\BitCoin` deploy scripts. Stripe + Firebase already have keys in `Desktop\keys.txt`
/ `firebase-adminsdk.json`.

---

## 3. Consensus — PoP (Proof of Participation)

**Rule (exactly as specified):** every **3 seconds** is one epoch. At epoch close,
the epoch reward is split **equally** among every unique miner who submitted ≥1 valid
share during that epoch. No hash race — verified participation + valid work = paid.

The participation window is exactly the 3-second epoch: a share only counts if
its `epoch` field equals the currently-open epoch and its hash meets the epoch
target. Idle sockets, heartbeats, and relayed messages earn nothing — the
proof is the work itself, which is what makes it cheap to audit and hard to
fake with proxies.

```
epoch N (t → t+3s):
  miners submit shares (nonce attempts vs epoch template)
  → valid share = hash meets epoch target (light PoW, anti-spam)
  → dedupe by miner address (1 vote per miner per epoch)
at t+3s:
  reward = emission(epoch)         # from §4 schedule
  payout  = reward / active_miners # equal split, min-dust rules
  → credit UTXO payouts, record in block N
```

- **Share validity:** SHA-256d over `epoch_height || miner_addr || nonce` must be
  below epoch target (target stored in block; adjustable by admin).
- **Nothing-at-stake guard:** a share is only counted if submitted inside the epoch
  window AND the miner's address exists in the ledger.
- **Empty epoch:** reward rolls into next epoch's pot (no burn).
- **Finality:** single block per epoch, instant — no reorgs in Phase 1; P2P
  finality rules come in Phase 6.

This matches the QBTC doc (`qbtc1.txt`): "every 3 seconds … equally distribute it
to active miners."

---

## 4. Emission Schedule

Bitcoin-style halvings on the 3-second epoch (epoch ≈ block):

| Era | Epochs | Block reward (PQB) |
|---|---|---|
| Genesis → 1st halving | 0 – 10,512,000 | 3,301 (≈ Bitcoin's 3.125 scaled) |
| …halving every 10,512,000 epochs (~1 year at 3s) | … | halves each era |
| Tail | supply cap | 111,000,000 PQB hard cap |

- Premine carve-out: genesis wallets get fixed allocations ON TOP of mined supply
  only if total stays under cap — implement as `genesis_supply` separate bucket,
  auditable in chain config.
- Every parameter (target, rewards, epoch length) lives in chain config →
  admin-editable via `/api/admin/params` (Phase 5).

---

## 5. Genesis & Admin

**Genesis wallets (from wallet export, recreate deterministically):**

| Wallet | Allocation | Notes |
|---|---|---|
| Qatoshi | 11,000 PQB | community/genesis marker |
| Creator | 653,110 PQB | deployer |
| Treasury | 2,000,000 PQB + 7,700 Rhodium | backs conversions, grants |
| Pool | 1,000,000 PQB | mining pool float |
| Premine reserve | remainder to cap | per whitepaper |

Genesis block = block 0, timestamped, contains allocations as coinbase-style UTXOs.

**Admin model:**
- `users` doc in Firebase gets `role: "admin"` — checked server-side via Admin SDK.
- `POOL_ADMIN_UID` env var (pattern already in `btc.py`) gates pool/payout params.
- Admin endpoints (all behind `require_admin` decorator):
  - `/api/admin/params` — epoch target, rewards, halving interval
  - `/api/admin/genesis` — view/audit genesis allocations
  - `/api/admin/payouts` — manual pool payout, freeze address
  - `/api/admin/metrics` — trade count (10k gate), supply, active miners
- Audit log collection for every admin action.

---

## 6. Rhodium Tokens & Stripe

- **Rhodium (RHD)** — ledger-native token (not ERC-20): `rhodium_balances`
  collection pattern already exists in `btc.py`.
- **$5 each** via Stripe Checkout (`price_data` dynamic or fixed Price ID).
- Flow: `POST /api/rhodium/checkout` → Stripe Checkout →
  `POST /api/stripe/webhook` (signature-verified) → credit RHD to user ledger.
- RHD uses: fee discounts, miner boosts, governance weight, PQB conversion
  (1 RHD ↔ X PQB at oracle, admin-set rate band).
- Coins sold directly: `POST /api/market/treasury/create-checkout` already stubbed —
  wire to Stripe for PQB packs (e.g. $10 = X PQB at spot ± spread).

---

## 7. BTC Payment Rails ("BTC pay server")

- **One BTC treasury address** to start (user's single BTC account —
  generate once, store in env/Firestore, never in code).
- **Watcher:** poll mempool.space/esplora API (Phase 1) → detect payments to
  treasury with user-memo/amount-match or payment-id in OP_RETURN → credit PQB.
  Phase 2: own BTC node insight or BTCPay Server (there's already a
  `BTCPayServer Vault` install on this machine — evaluate reuse).
- **Live conversions BTC ↔ PQB:** price oracle = median of 2–3 public APIs
  (CoinGecko/Binance) cached 30s; spread configurable by admin.
- **Display:** market page shows BTC/PQB rate, treasury balance, live tx feed.

---

## 8. P2P Layer (Phase 6, best-practice order)

1. Phase 1–5: single authoritative node (API server) — chain is correct first.
2. Add libp2p sidecar (Python `bridge.py` pattern from `C:\PQ-P2P\Q\backend` or
   Node sidecar): gossip `block`, `tx`, `peer` messages.
3. Light clients verify PoP shares + UTXO proofs; full nodes store chain.
4. "Every user a node" = opt-in toggle in settings; default = API client.

---

## 9. Build Phases

| Phase | Deliverable | Files |
|---|---|---|
| **0. Scaffold** | Rename brand, PQB ticker, config split | `pqbitcoin.conf`, env template |
| **1. Ledger core** | 3s epoch chain, UTXO, genesis, SQLite persistence | `pqb/chain.py`, `pqb/utxo.py`, `pqb/db.py` |
| **2. PoP consensus** | share submit/validate, epoch settlement job, equal split | `pqb/pop.py`, `/api/mining/*` rewrite |
| **3. Auth+wallets** | Firebase verify middleware, wallet per user, QBC addresses | `pqb/auth.py`, `/api/wallet/*` |
| **4. Economy** | emission/halving, Rhodium token, Stripe checkout+webhook | `pqb/rhodium.py`, `pqb/stripe.py` |
| **5. BTC rails** | treasury addr, watcher, conversion oracle, market page data | `pqb/btc.py`, `/api/btc/*` |
| **6. Admin** | admin role, params, audit log, admin UI tab | `pqb/admin.py`, `admin.html` |
| **7. P2P** | ✅ replication layer: snapshot+block sync, follower role, SPV txproof — multi-writer consensus pending | `pqbit/p2p.py`, `Chain.import_block`, `deploy/` |
| **8. Polish/package** | ✅ PQBMiner.exe built, SPA served same-origin, explorer, repo cleaned | `pqbit_miner.py`, `explorer/`, `pqbit_app.py` SPA routes |
| **9. Launch gate** | testnet mode, metrics dashboard, 10k-trade counter → publish | `/api/admin/metrics` |

**Reused as-is:** Firebase Admin SDK (auth only), Stripe plumbing, miningWorker.js
share submission, QCOIN green theme, GCP VM.

**Built new (PQ-native):** ML-DSA/ML-KEM/SHA3 crypto (`pqbit/crypto.py`),
PQ wallet (`newbitcoin/wallet.js` + `pqcrypto.js`), PoP consensus
(`pqbit/chain.py`), P2P replication (`pqbit/p2p.py`), RHD redeem
(`pqbit/redeem.py`), BTC rails (`pqbit/btc_rails.py`), process watchdog
(`pqbit_watchdog.py`).

**Retired/replaced:** Firestore-as-ledger (keeps auth only), in-memory state in
`newbitcoin/main.py` (moved to own DB), stub endpoints (`p2p/create-checkout`,
`market/orders` placeholders get real impls).

---

## 10. Risks / Decisions Needed

- **Single-node trust (Phase 1–5):** acceptable for launch; document honestly as
  "federated" until P2P ships. Mitigate: publish chain state hash publicly.
- **PoP fairness:** equal split means whales can't out-mine — by design. Sybil
  miners splitting stake across addresses is the main attack → Phase 2 adds
  min-share-weight or identity cost if needed.
- **BTC treasury key:** generate on this machine, store in env/Secret Manager —
  never commit. Recommend a fresh vault address, small float to start.
- **Stripe:** need Stripe account + webhook secret (keys exist in `keys.txt` —
  verify they're live-mode and belong to this project before use).
- **Name collision:** "PQ-Bitcoin" vs existing PQ-* apps — keep all PQB code under
  `C:\BitCoin\pqbit\` namespace so nothing touches PQ-P2P/PQP projects.

---

## 11. Immediate Next Steps (Phase 0–1)

1. Create `C:\BitCoin\pqbit\` package: `chain.py`, `utxo.py`, `db.py`, `config.py`
2. Port `btc.py` blockchain core → PQB with epoch=3s blocks + PoP settlement
3. Genesis block writer producing the 4 premine allocations
4. SQLite schema: `blocks`, `utxos`, `epochs`, `shares`, `rhodium`, `admin_audit`
5. `/api/health` + `/api/chain/stats` smoke test locally
