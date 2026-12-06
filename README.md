# ℚ PQB — PostQuantumBitcoin

**Post-quantum money. Pure PQ — no classical fallback anywhere in the money path.**

> Live portal: **[professorj17.github.io/PQAI-Bitcoin](https://professorj17.github.io/PQAI-Bitcoin/)**  
> API + node: **[pqb.caimeo-ai.online](https://pqb.caimeo-ai.online/api/pqbit/health)**  
> Whitepaper: **[/blob/main/whitepaper.md](https://github.com/ProfessorJ17/PQAI-Bitcoin/blob/main/whitepaper.md)**  
> Explorer: **[/explorer/](https://professorj17.github.io/PQAI-Bitcoin/explorer/)**  
> Miner: **[PQBMiner.exe](https://pqb.caimeo-ai.online/PQBMiner.exe)**

---

## What is PQB?

PQB (PostQuantumBitcoin) is a standalone cryptocurrency built entirely on NIST-standardized post-quantum cryptography. Every signature, every key exchange, and every hash on the ledger is quantum-resistant — and the protocol is crypto-agile, so it survives both quantum computers and AI-assisted cryptanalysis.

| Layer | Algorithm | Standard |
|---|---|---|
| Transaction signatures | **ML-DSA-44 / 65 / 87** | FIPS 204 |
| Key encapsulation (wallet backup) | **ML-KEM-768** | FIPS 203 |
| All hashing | **SHA3-256 / SHA3-512** | FIPS 202 |
| Address encoding | Base58Check over SHA3-256 | — |

No elliptic curves. No RSA. No classical fallback. If secp256k1 or P-256 breaks tomorrow, PQB is unaffected.

---

## Consensus — Proof-of-Participation (PoP)

- Every **3 seconds** = one epoch
- Miners submit SHA3 PoW shares: `SHA3-256(chain_id ‖ epoch ‖ miner ‖ nonce) < target`
- At epoch close the pot (1 PQB emission + fees + carry) splits **equally** among all miners who submitted ≥1 valid share
- Unused pots roll forward — never burn
- ~10.5 M PQB/year flat emission, 1B hard cap (~95 years)
- **Browser mining built-in** — the portal mines automatically after sign-in via `requestIdleCallback`, no install needed

---

## Tokenomics

| Item | Value |
|---|---|
| Max supply | **1,000,000,000 PQB** |
| Decimals | 12 (1 PQB = 10¹² base units) |
| Emission | 1 PQB / 3s epoch flat |
| Premine | 3,664,110 PQB (0.37%) |
| Launch price | **$0.005 / PQB** |
| RHD | $5 Rhodium voucher, redeemable for $5 of PQB |

---

## P2P Marketplace

Users can sell PQB or RHD to each other directly in the portal:

- **Seller** posts a listing at any price (bonding-curve suggested price shown as reference)
- **Buyer** pays via Stripe checkout
- **Platform tax: 3.301%** goes to Treasury
- **Seller receives: 96.699%** net
- Bonding-curve pricing: `oracle × (1 + 0.0002×vol_30d)^0.45 × 0.5^(hours/168)` — rises with volume, decays when stale, never below oracle floor

---

## Portal Features

| Tab | What it does |
|---|---|
| 📊 Dashboard | Node health, chain stats, recent blocks & txs, crypto suite |
| 👛 Wallet | PQB+RHD balances, UTXOs, ML-DSA send, 24-word mnemonic wizard |
| ⛏️ Mining | Live epoch console, browser auto-miner, PQBMiner.exe download |
| 🏪 Marketplace | Buy from Treasury (Stripe), P2P listings board, sell your coins |
| 💸 Transactions | Personal ledger, chain txs, TX inspector drawer |
| 🔎 Explorer | Universal search, blocks table, P2P conservation verify |

**Login:** Click "Sign in with Google" — the portal never auto-logs you in on cold load. Firebase Local persistence means returning users are restored on page load only after a prior explicit sign-in.

---

## Architecture

```
pqbit/
├── chain.py          # UTXO ledger, mempool, PoP epoch settlement
├── crypto.py         # ML-DSA/ML-KEM/SHA3 + SIGSETS registry
├── api.py            # REST: wallets, txs, mining, Stripe, BTC, marketplace, admin
├── marketplace.py    # P2P listings engine, bonding-curve pricing, 3.301% tax
├── compat.py         # legacy-shape endpoints backed by real chain data
├── redeem.py         # RHD burn → $5 credit / on-chain payout
├── stripe_pay.py     # Stripe checkout + webhook (rhd / pqb / marketplace_buy)
├── btc_rails.py      # BTC deposits → PQB via mempool.space
├── admin.py          # params, freeze, audit log
├── admin_send.py     # genesis-vault signed sends (Treasury payouts)
├── p2p.py            # mesh replication: blocks/state/mempool/snapshot
└── mesh.py           # writer-lease failover, peer gossip

portal.html           # single-file portal SPA (GitHub Pages index)
explorer/             # block explorer (GitHub Pages /explorer/)
pqbit_app.py          # Flask factory — API + SPA + CORS + schedulers
pqbit_watchdog.py     # process supervisor with auto-restart
deploy/               # nginx config, systemd unit, GCP setup script
deploy/windows/       # start_pqb.bat / stop_pqb.bat
```

---

## API Endpoints (base: `/api/pqbit`)

### Public
| Method | Path | Description |
|---|---|---|
| GET | `/health` | Deep health: height, epoch, settlement lag |
| GET | `/chain/stats` | Height, epoch, supply, mempool |
| GET | `/chain/tip` | Latest sealed block |
| GET | `/chain/blocks` | Recent blocks (`?limit=N`) |
| GET | `/epochs/current` | Active epoch, miners, shares, seconds_left |
| GET | `/market/rate` | PQB/USD oracle price |
| GET | `/market/listings` | Open P2P listings (`?asset=PQB\|RHD`) |
| GET | `/market/listing/<id>` | Single listing detail |
| GET | `/market/stats` | Platform volume, tax revenue, open count |
| GET | `/market/price` | Bonding-curve suggested price |
| GET | `/p2p/state` | Node ID, peers, writer lease |
| GET | `/p2p/verify` | Conservation audit across mesh |

### Authenticated (Bearer Firebase ID token)
| Method | Path | Description |
|---|---|---|
| POST | `/wallet/new` | Generate ML-DSA wallet |
| POST | `/wallet/register` | Bind wallet to Firebase UID |
| GET | `/wallet/me` | Balances, UTXOs |
| POST | `/wallet/sign` | Server-assisted ML-DSA signing (v1) |
| POST | `/tx/send` | Broadcast signed transaction |
| POST | `/rhodium/checkout` | Stripe checkout for RHD voucher |
| POST | `/pqb/checkout` | Stripe checkout for PQB |
| POST | `/rhd/redeem` | Redeem RHD burn tx for PQB credit |
| POST | `/market/list` | Create a P2P listing |
| POST | `/market/buy/<id>` | Initiate purchase (→ Stripe checkout) |
| DELETE | `/market/listing/<id>` | Cancel your listing |
| GET | `/market/my/listings` | Your listings (all statuses) |
| GET | `/market/my/purchases` | Your completed purchases |
| POST | `/mining/share` | Submit PoP mining share |

---

## Run locally

```bash
python -m venv qcoin_venv
qcoin_venv/Scripts/pip install -r requirements.txt
# Edit pqbit/.env — add STRIPE_SECRET_KEY, STRIPE_WEBHOOK_SECRET, PQB_APP_URL
python pqbit_app.py          # API + portal on :5000
# Open http://localhost:5000 — portal auto-detects same-origin API
```

**Standalone miner:**
```
PQBMiner.exe --miner <your-PQB-address> --pool https://pqb.caimeo-ai.online
```

Or use the browser miner built into the portal — just sign in and it starts automatically.

---

## Security notes

- **Server-assisted signing (v1):** `/wallet/sign` produces ML-DSA signatures server-side over TLS. The chain verifies everything — a compromised signer can produce invalid txs only. WASM client-side signing is v2.
- **No classical crypto in the money path** — Firebase/Stripe/TLS are identity and payment plumbing only; they cannot forge ledger transactions.
- **Secrets** live in `pqbit/.env` and `data/genesis_vault.json` — both gitignored. Back up offline.
- **CORS:** `professorj17.github.io` and `pqb.caimeo-ai.online` are both allowlisted with preflight OPTIONS support.

---

## Deploy (GCP / any Linux VM)

```bash
bash deploy/setup_vm.sh          # installs deps, creates systemd unit
sudo systemctl enable --now pqbit
# nginx: deploy/nginx-pqb.conf → certbot for TLS
```

See `deploy/README.md` for the full runbook.
