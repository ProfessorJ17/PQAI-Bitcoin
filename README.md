# ℚ PQB — PostQuantumBitcoin

**Post-quantum money. Pure PQ — no classical fallback anywhere in the money path.**

> Live portal: **[professorj17.github.io/PQAI-Bitcoin](https://professorj17.github.io/PQAI-Bitcoin/)**  
> API + node: **[pqb.caimeo-ai.online](https://pqb.caimeo-ai.online/api/pqbit/health)**  
> Whitepaper: **[/blob/main/whitepaper.md](https://github.com/ProfessorJ17/PQAI-Bitcoin/blob/main/whitepaper.md)**  
> Explorer: **[/explorer/](https://professorj17.github.io/PQAI-Bitcoin/explorer/)**  
> Miner: **[PQBMiner.exe](https://pqb.caimeo-ai.online/PQBMiner.exe)**

---

## What is PQB?

PQB (PostQuantumBitcoin) is a standalone cryptocurrency built on NIST-standardized post-quantum cryptography. Every signature, every key exchange, and every hash on the ledger uses a quantum-resistant primitive — and the protocol is crypto-agile, so algorithms can be rotated as the PQ landscape evolves.

| Layer | Algorithm | Standard |
|---|---|---|
| Transaction signatures | **ML-DSA-44 / 65 / 87** | FIPS 204 |
| Key encapsulation (wallet backup) | **ML-KEM-768** | FIPS 203 |
| All hashing — incl. address checksum | **SHA3-256 / SHA3-512** (double-SHA3-256 for Base58Check) | FIPS 202 |
| Session + mesh MACs | **HMAC-SHA3-256** | — |

**Zero classical residue — never a hybrid.** There is no ECDSA/RSA/secp256k1 leg running "in parallel just in case" — a hybrid's classical component is the attack surface, so PQB has none. A grep for classical primitives across first-party code returns zero hits. The only classical crypto anywhere is *outside* the money path by design: BTC rails (Bitcoin's own ECDSA addresses — an on-ramp, not ledger state), Firebase/Stripe/TLS plumbing, and symmetric at-rest encryption (AES-256-GCM — Grover-safe, no public-key component to break). Full primitive-by-primitive inventory: [whitepaper §2.5](whitepaper.md).

No elliptic curves. No RSA. No classical fallback — the money path doesn't depend on secp256k1 or P-256 at all. Honest caveat: ML-DSA/ML-KEM are newer primitives with less deployment history than ECDSA; that's the tradeoff for quantum resistance, and the `sigset` registry exists so the network can migrate if a weakness ever emerges — rotation is a quorum operation, not a fork.

---

## Consensus — Proof-of-Participation (PoP)

- Every **3 seconds** = one epoch (`config.EPOCH_SECONDS` — fixed at consensus level; changing it requires a coordinated upgrade, not a settings write)
- Miners submit SHA3 PoW shares: `SHA3-256(canonical({"c":chain_id,"e":epoch,"m":miner,"n":nonce})) < 2^(256 - target_bits)`
- `share_target_bits` is an admin param (default 20 ≈ 1 share per ~1M hashes)
- At epoch close the pot (emission + accrued fees + carry) splits **equally** among all miners who submitted ≥1 valid share
- Unused pots roll forward via `carry` — never burn; post-cap a configurable `tail_emission_per_epoch` keeps incentives alive
- Caps: `MAX_EPOCH_MINERS` per epoch, `MAX_MINERS_PER_IP_PER_EPOCH` per IP, mempool `MAX_MEMPOOL_TX`, `MEMPOOL_TX_PER_BLOCK` per block
- Empty share-less epochs are **fast-forwarded in bulk** (no per-epoch commits) — a node offline for months catches up in seconds
- Checkpoint epochs (`CHECKPOINT_EVERY_EPOCHS`) always produce a block so replicas stay in sync even when idle
- Payouts batch in `pending_payouts` → UTXOs at `PAYOUT_THRESHOLD` or every `PAYOUT_BATCH_EPOCHS` (~72 min) — anti-dust
- ~10.5 M PQB/year flat emission (halving schedule effectively disabled), 1B hard cap (~95 years)
- **Browser mining built-in** — the portal mines automatically while the Mining tab is open
- **Standalone miner** — `PQBMiner.exe` (PyInstaller build of `pqbit/miner.py`, multithreaded)

---

## Tokenomics

| Item | Value |
|---|---|
| Max supply | **1,000,000,000 PQB** |
| Decimals | 12 (1 PQB = 10¹² base units) |
| Emission | 1 PQB / 3s epoch, flat (halvings disabled) |
| Premine | 3,664,110 PQB (0.37%) — Qatoshi / Creator / Treasury / Pool |
| Launch price | **$0.005 / PQB** |
| RHD | $5 Rhodium voucher, redeemable for $5 of PQB |
| Platform tax | **3.301%** on P2P marketplace sales |

---

## Wallets

- **ML-DSA keys** generated via `/wallet/new`; addresses are `PQB` + Base58Check(SHA3-256(pubkey)[:20], checksum = double-SHA3-256[:4])
- **Two key modes:**
  - *Seed wallets* (24-word BIP39 mnemonic, `pqbit/hd.py`) — seed stays on device; signing happens **client-side in WASM** (`mldsa.mjs`, FIPS 204 ML-DSA)
  - *Legacy wallets* — expanded secret key stored AES-256-GCM encrypted (PBKDF2, 250k iterations) in `localStorage`; signing is server-assisted via `/wallet/sign` over TLS (chain still verifies everything — a hostile signer can only produce invalid txs)
- **ML-KEM-768** wraps wallet secrets for backup/encryption (`/wallet/kem_key`)
- **Multisig vaults** — M-of-N (2–15 pubkeys on-chain via API, 2–5 in the portal UI, threshold ≤ N) registered on-chain via `/multisig/register`; spends need `threshold` valid member sigs delivered as `cosigners[]` on each input. Fully client-side in the portal. Funded vaults can't be removed from the device UI (would orphan the balance).
- **Device vault** — all wallet + vault keys are stored as one AES-256-GCM envelope (`pqb_portal_vault`, PBKDF2-SHA512) unlocked by a device passphrase. Optional "remember this device" stores the AES key in IndexedDB as a **non-extractable CryptoKey** — JS can decrypt but can never read the raw key bytes; "Forget this device" revokes it.
- Address→UID binding requires a **proof-of-ownership signature** (`pqbit-register:<address>`) — no squatting

---

## P2P Marketplace

Users can sell PQB or RHD to each other directly in the portal:

- **Seller** posts a listing at any price (bonding-curve suggested price shown as reference); asset is escrowed on-chain when funded
- **Buyer** pays via Stripe checkout; listing is atomically reserved (`UPDATE ... WHERE status='open'`) so no double-sale
- **Platform tax: 3.301%** → Treasury; **seller net: 96.699%**
- **On-chain escrow (v1.3):** funded listings lock coins in a **2-of-2 ML-DSA multisig vault** (EscrowA + EscrowB — both keys required to move funds). Settlement spends vault → buyer on Stripe webhook; cancel refunds seller. Pre-upgrade deposits in the legacy single-key vault still settle correctly.
- Bonding curve: `oracle × (1 + 0.0002×vol_30d)^0.45 × 0.5^(hours/168)` — advisory only, never below oracle floor
- RHD voucher credit auto-applies at checkout (CAS spend, restored if Stripe session fails)

---

## Payment Rails

- **Stripe** — RHD vouchers ($5), PQB top-ups, marketplace purchases. Webhook is HMAC-SHA256 verified and deduplicated by session ID before any credit.
- **BTC deposits** — send BTC to the treasury address:
  - *Memo mode:* `OP_RETURN pqbc:<your-PQB-address>`
  - *Intent mode (memo-less):* `POST /btc/intent {satoshis}` registers an exact-amount match for your wallet; deposits get a random +1..997 sat dust offset so amounts can't be sniped
  - Credited after `BTC_CONFIRMATIONS_REQUIRED` (2) confirmations at the oracle rate — BTC/USD is a **median of 6 sources** (CoinGecko, mempool.space, Kraken, CoinCap, Blockchain.info, CoinPaprika) with 8% outlier rejection and last-good fallback, so no single compromised feed can move the rate
- **BTC donations** — a *separate* BTC address (`btc_donation` setting / `PQB_BTC_DONATION` env, admin-set via `POST /admin/btc_donation`; must differ from the purchase treasury). The donation scanner records every confirmed output as `donated` — no PQB payout, reorg-watched. Public totals at `GET /btc/donation`; shown in the portal's "Support the Network" card.

---

## Portal Features

| Tab | What it does |
|---|---|
| 📊 Dashboard | Node health, chain stats, recent blocks & txs, crypto suite |
| 👛 Wallet | PQB+RHD balances, UTXOs, send (PQB/RHD), 24-word mnemonic wizard, multisig vaults, RHD burn→redeem |
| ⛏️ Mining | Live epoch console (30s silent refresh), browser miner, PQBMiner.exe download |
| 🏪 Marketplace | Buy from Treasury, P2P listings board, create/cancel listings, sales stats |
| 💸 Transactions | Personal ledger, chain txs, TX inspector |
| 🔎 Explorer | Full block explorer — KPI strip, paginated Blocks/Transactions/Epochs/Rich List, conservation audit, SPV light client, drill-downs for blocks/txs/addresses |

**Login:** two options — **"Sign in with Google"** (Firebase; the portal never auto-logs you in on cold load) or **"Sign in with PQB key"** (challenge/response ML-DSA over a server nonce → 7-day `PQK1.*` session token — no Firebase, no email; the wallet address *is* the identity). Firebase Local persistence restores sessions only after a prior explicit sign-in.

---

## Architecture

```
pqbit/
├── chain.py          # UTXO ledger, mempool, PoP settlement, block import/reorg, audit
├── crypto.py         # ML-DSA/ML-KEM/SHA3 + SIGSETS/KEMSETS agility registries
├── db.py             # SQLite layer (WAL, per-DB singleton lock)
├── config.py         # All consensus knobs + env config
├── api.py            # REST: wallets, txs, mining, Stripe, BTC, marketplace, admin
├── auth.py           # Firebase + PQK1 key-session verify, admin claim/role, admin M-of-N
├── marketplace.py    # P2P listings, escrow CAS, bonding curve, 3.301% tax
├── compat.py         # legacy-shape endpoints backed by real chain data
├── redeem.py         # RHD burn → credit / on-chain payout (CAS + burn verify)
├── stripe_pay.py     # Stripe checkout + webhook (rhd / pqb / marketplace_buy)
├── btc_rails.py      # BTC deposits → PQB (memo + intent matching), BTC donation watcher, median-of-N oracle
├── admin.py          # params whitelist, freeze set, metrics, audit log, admin M-of-N
├── admin_send.py     # genesis-vault signed sends (Treasury payouts, writers), vault multisig
├── hd.py             # BIP39 → PBKDF2 → ML-DSA HD derivation (DRBG-serialized)
├── mesh.py           # peer gossip, epoch-derived writer lease (proof-of-possession), SSRF-guarded sync
├── p2p.py            # block/state/mempool replication + snapshot bootstrap
├── miner.py          # standalone multithreaded PoP miner (PQBMiner.exe)
├── envload.py        # dependency-free .env loader
├── make_admin.py     # CLI: grant/revoke admin via Firebase custom claims
├── make_admin_keys.py# CLI: generate PQB admin authorization keys (vault['admins'])
└── admin_sign.py     # CLI: sign admin API requests with admin keys -> admin_sigs

portal.html           # single-file portal SPA (GitHub Pages index)
newbitcoin/           # legacy SPA (app/wallet/marketplace/mining + pqcrypto.js, mldsa.mjs)
explorer/             # institutional block explorer — tabs, pagination, drill-downs, SPV verifier
pqbit_app.py          # Flask factory — API + SPA + CORS + schedulers
pqbit_node.py         # node CLI (--follower/--peer/--verify/--watch)
pqbit_watchdog.py     # process supervisor: crash-loop guard, PID files
pqbit_backup.py       # SQLite online backup + AES-256-GCM secrets archive
pqbit_miner.py        # PyInstaller entry point for PQBMiner.exe
deploy/               # nginx conf, systemd unit, GCP setup script
deploy/windows/       # start_pqb.bat / stop_pqb.bat (watchdog + miner)
install-pqb-tunnel.bat# Cloudflare Tunnel service installer (Windows)
```

---

## API Endpoints (base: `/api/pqbit`)

### Public
| Method | Path | Description |
|---|---|---|
| GET | `/health` | Deep health: height, epoch, settlement lag |
| GET | `/chain/stats` | Height, epoch, supply, mempool, issued |
| GET | `/chain/tip` | Latest sealed block |
| GET | `/chain/blocks` | Paginated block directory (`?limit=&offset=`) — height, hash, epoch, pot, miners, shares, reward, tx count, sigset |
| GET | `/chain/headers` | SPV headers + writer consensus params (`?since=&count=`) |
| GET | `/chain/block/<height>` | Full block payload |
| GET | `/richlist` | Top addresses by unspent balance (`?asset=PQB\|RHD&limit=`), 15s cached |
| GET | `/address/<address>` | Balance, UTXO set, multisig registration, bounded tx history |
| GET | `/tx/<txid>` | Transaction detail (outputs annotated with spent/spent_by) |
| GET | `/tx/proof?txid=` | Merkle inclusion proof + block (SPV light clients) |
| GET | `/mempool` | Pending txids |
| GET | `/epochs/current` | Current epoch, active + recent miners, share totals, target bits |
| GET | `/crypto/capabilities` | Sigset/KEM registry, chain ID, fee params — the agility contract |
| GET | `/market/rate` · `/btc/rate` | Oracle prices (PQB/BTC) |
| GET | `/market/listings` | Open/sold P2P listings (`?asset=&sort=&status=`) |
| GET | `/market/listing/<id>` | Single listing detail |
| GET | `/market/stats` | Platform volume, tax revenue, open count |
| GET | `/market/price` | Bonding-curve + VWAP market price |
| GET | `/btc/deposit` | Treasury address + memo format |
| GET | `/btc/donation` | Donation address + confirmed totals |
| GET | `/audit` | **Public** admin audit log (rate-limited, read-only) |
| GET | `/p2p/state` | Node ID, peers, writer lease, writer-key proofs |
| GET | `/p2p/verify` | Conservation audit across mesh |

### Auth challenge (no token required)
| Method | Path | Description |
|---|---|---|
| POST | `/auth/challenge` | Issue single-use ML-DSA login challenge `{address}` |
| POST | `/auth/login` | Verify signature → `PQK1.*` session token (7d) |
| POST | `/auth/sign-challenge` | Signing oracle for legacy wallets (rate-limited) |

### Authenticated (Bearer Firebase ID token **or** `PQK1.*` key-session token)
| Method | Path | Description |
|---|---|---|
| POST | `/wallet/new` | Generate ML-DSA wallet (`sigset`, optional `seed_hex`) |
| POST | `/wallet/kem_key` | ML-KEM-768 encapsulation keypair |
| POST | `/wallet/sign` | Server-assisted ML-DSA signing (legacy wallets) |
| POST | `/wallet/register` | Bind address→UID with ownership proof |
| GET | `/wallet/me` | Balances + UTXOs (`?asset=`) |
| GET | `/wallet/<addr>/balance` | Public balance/UTXO lookup |
| POST | `/tx/send` | Broadcast signed transaction |
| POST | `/multisig/register` | Register M-of-N vault script |
| GET | `/multisig/<addr>` | Vault info (threshold, signers) |
| POST | `/mining/share` | Submit PoP share `{miner, nonce}` |
| GET | `/mining/stats` | Epoch miners, recent settlements, pool pending |
| POST | `/rhodium/checkout` | Stripe checkout for RHD voucher |
| POST | `/pqb/checkout` | Stripe checkout for PQB (credit auto-applied) |
| GET | `/rhd/info` | Burn address, redeem mode, caller credit |
| POST | `/rhd/redeem` | Redeem RHD burn tx for PQB |
| POST | `/btc/quote` | BTC→PQB quote at oracle rate |
| POST | `/btc/intent` | Register memo-less deposit intent |
| GET | `/btc/intents` | Caller's intents + match status |
| POST | `/btc/scan` | Trigger deposit scan (rate-limited) |
| POST | `/market/list` | Create a P2P listing |
| POST | `/market/buy/<id>` | Reserve + Stripe checkout |
| DELETE | `/market/listing/<id>` | Cancel your listing |
| GET | `/market/my/listings` · `/market/my/purchases` | Your activity |

### Webhook
| Method | Path | Description |
|---|---|---|
| POST | `/stripe/webhook` | Stripe events — HMAC-SHA256 verified, session-ID deduped |

### Admin (`require_admin` + `require_admin_mofn`: Firebase `admin` claim/role **and** ≥`PQBIT_ADMIN_THRESHOLD` (default 2) distinct ML-DSA signatures from `vault['admins']` keys over the request, plus a single-use `admin_nonce`)
| Method | Path | Description |
|---|---|---|
| GET/POST | `/admin/params` | View/set whitelisted consensus params (`EDITABLE_PARAMS`) — POST is M-of-N |
| GET | `/admin/metrics` | Chain + node metrics |
| GET | `/admin/audit` | Admin action log (also public at `/audit`) |
| POST | `/admin/freeze` | Freeze/unfreeze an address — M-of-N |
| POST | `/admin/btc_treasury` | Set BTC deposit treasury address — M-of-N |
| POST | `/admin/btc_donation` | Set BTC donation address — M-of-N |
| POST | `/admin/send` | Signed send from a genesis wallet — M-of-N; vault wallets registered as multisig require both keys on-chain |
| POST | `/admin/payout` | Legacy alias of `/admin/send` — M-of-N |
| POST | `/admin/vault_multisig` | Convert Treasury/Pool/etc. to 2-of-2 spend in place — M-of-N |
| GET | `/admin/writers` | Writer-key status vs authorized set |
| POST | `/admin/writers/generate` | Generate + store a writer keypair — M-of-N |

Grant Firebase admin: `python -m pqbit.make_admin --email you@example.com`
Create PQB admin keys: `python -m pqbit.make_admin_keys --name <you>` (use `--env-seed` + `PQBIT_ADMIN_<NAME>_SEED` to keep secrets off disk); sign requests with `python -m pqbit.admin_sign --name <you> --method POST --path /api/pqbit/admin/... --body '{...}'` — it emits `admin_nonce`+`admin_sigs` to merge into the body.

Editable params (`EDITABLE_PARAMS`): `share_target_bits`, `min_tx_fee`, `fee_per_output`, `pqb_usd_price`, `rhd_price_usd`, `btc_confirmations`, `tail_emission_per_epoch`, `payout_threshold`, `prune_keep_blocks`, `official_reserve_pqb`, `official_reserve_rhd`, `preferred_sigset`.

---

## Run locally

```bash
python -m venv qcoin_venv
qcoin_venv/Scripts/pip install -r requirements.txt
# Edit pqbit/.env — STRIPE_SECRET_KEY, STRIPE_WEBHOOK_SECRET, PQB_APP_URL, FIREBASE_*
python pqbit_app.py          # API + portal on :5000
# Open http://localhost:5000 — portal auto-detects same-origin API
```

**Node roles / mesh:**
```bash
python pqbit_node.py --verify                 # audit local chain, exit
python pqbit_node.py --watch --miner PQB...   # run under watchdog
# follower:  PQBIT_ROLE=follower PQBIT_PEERS=https://pqb.caimeo-ai.online
# mesh:      PQBIT_MESH=1 PQBIT_PEERS=... PQBIT_NODE_ID=PQB-<unique>
#            PQBIT_MESH_SECRET=<shared>   # authenticates share/tx relay (required for mesh)
#            NOTE: mesh peers must run the same release — the relay MAC is
#            versioned ("relay":2) and a mixed-version mesh rejects relays
#            PQBIT_WRITER_PUBKEYS=<csv>    # authorized block-producer keys
#            PQBIT_WRITER_THRESHOLD=2     # distinct sigs per block
```
See `pqbit_node.env.example` for all knobs.

**Standalone miner:**
```
PQBMiner.exe --api https://pqb.caimeo-ai.online --miner <your-PQB-address> --threads 4
```

Or use the browser miner built into the portal — open the Mining tab and it runs automatically (one per browser via Web Locks).

**Ops:**
```bash
python pqbit_backup.py            # SQLite backup + encrypted secrets zip (KEEP=48)
```

---

## Production deployment (current)

The live network runs on a Windows node behind a **Cloudflare Tunnel** (no open ports):

- `cloudflared-pqb` Windows service (auto-start) runs `~/.cloudflared/pqb-config.yml` → `pqb.caimeo-ai.online` → `localhost:5000`
- `install-pqb-tunnel.bat` installs the service; token lives in gitignored `pqbit_tunnel_token.txt`
- `deploy/windows/start_pqb.bat` launches `pqbit_watchdog.py` (node + miner) at login; `stop_pqb.bat` stops via PID files
- Portal + explorer deploy to **GitHub Pages** via `.github/workflows/pages.yml`; CI runs `compileall` + `node --check`

GCP/Linux alternative: `bash deploy/setup_vm.sh` → systemd `pqbit.service` + `deploy/nginx-pqb.conf`. See `deploy/README.md`.

---

## Security notes

- **Crash-atomic settlement** — epoch settlement commits payouts + `issued` + `carry` + `fee_pool` + `epoch_cursor` in one SQLite transaction. A crash mid-settle can neither strand fees nor re-settle an epoch into a double payout (verified: `conservation_diff = 0`).
- **Crash-safe payments** — every money path (Stripe mints, marketplace settle, BTC deposits, expired-checkout refunds) claims work atomically, then **verifies the payout on-chain** before retrying — a crash between the chain commit and bookkeeping can never double-pay.
- **Canonical addresses** — `QBC`/`PQB` legacy aliases resolve to one canonical spelling at every UTXO/freeze/balance boundary, so an alias output can never become unspendable.
- **Light-client pin** — the explorer's SPV verifier hard-fails unless the node's asserted writer set matches a pinned `LC_CONSENSUS_PIN` hash — a malicious API node can't talk the verifier into skipping producer-signature checks.
- **Client-side signing for seed wallets** — mnemonic-derived keys sign in-browser via WASM ML-DSA; the seed never leaves the device. Legacy wallets use server-assisted `/wallet/sign` over TLS (documented v1 tradeoff; the chain verifies every signature regardless).
- **No classical crypto in the money path** — Firebase/Stripe/TLS are identity and payment plumbing only; they cannot forge ledger transactions. As of v2.0 this extends to *every* first-party primitive: session tokens (HMAC-SHA3-256), mesh relay MACs, the Base58Check address checksum (double-SHA3-256), and the backup KDF are all SHA3 — the last sync-SHA-256 implementations were deleted from both web clients.
- **Self-healing crypto upgrades** — the v2.0 address-format change shipped with `migrateAddresses()`: stored wallet/vault/member addresses are recomputed from pubkeys, local key records re-keyed, and multisig scripts re-registered automatically on load. Format changes propagate without orphaning funds.
- **Writer authentication** — blocks above `WRITER_SIG_FROM` require ML-DSA signature(s) from the authorized writer set (`PQBIT_WRITER_PUBKEYS`, `WRITER_THRESHOLD` M-of-N). Genesis hash is pinned (`PQBIT_GENESIS_HASH`) so a malicious first peer can't mint a fake premine.
- **Epoch-derived writer lease** — in mesh mode the epoch writer is `argmin SHA3(epoch‖key_id)` — key_id derived from proven writer keys, not the operator-chosen node_id — over nodes that advertise authorized writer keys **and** prove possession with fresh ML-DSA signatures bound to their canonical endpoint URL (replayed proofs can't clone a lease identity). Eligibility requires enough distinct proven keys to satisfy `WRITER_THRESHOLD`, so a lease winner can always produce valid blocks. Shares gossip to all eligible peers so the winner holds the full share set.
- **Admin M-of-N** — sensitive admin mutations need Firebase admin identity **plus** ≥`PQBIT_ADMIN_THRESHOLD` distinct ML-DSA signatures over the request and a single-use `admin_nonce`; a single phished Firebase session or one leaked key can't freeze addresses or move vault funds.
- **Vault multisig** — Treasury/Pool/Creator/Qatoshi can be converted to 2-of-2 spends in place (`/admin/vault_multisig`); member B's secret is env-seeded (`PQBIT_<WALLET>_B_SEED`) so it never sits in `genesis_vault.json` — a vault-file leak alone can't move funds.
- **Key-only sessions** — `PQK1.*` HMAC tokens (7-day TTL) issued by ML-DSA challenge/response; the session secret derives from the vault Node key or `PQBIT_SESSION_SECRET` and **fails closed** when neither exists.
- **Mesh relay auth** — share/tx forwarding between nodes carries an HMAC under `PQBIT_MESH_SECRET`, so clients can't forge `_relay` to dodge per-IP miner caps.
- **Mesh SSRF guard** — `peer_url_allowed` blocks loopback/link-local/metadata endpoints on outbound peer fetches.
- **Proxy trust** — `CF-Connecting-IP`/`X-Forwarded-For` honored only from loopback or `PQBIT_TRUSTED_PROXIES` entries; never blanket-trusts private IPs (LAN clients can't forge headers to evade rate limits).
- **Rate limits** — in-memory per-IP/per-UID sliding windows on shares, txs, sign, register, checkouts, redeems, BTC scans.
- **Freeze set** — admin can freeze addresses; frozen owners can't spend or receive (`is_frozen` checked on inputs AND outputs).
- **Secrets** live in `pqbit/.env`, `data/genesis_vault.json`, Firebase admin SDK JSON — all gitignored. Back up offline (`pqbit_backup.py` produces an AES-256-GCM archive).
- **Explorer read surface is bounded** — `/chain/blocks`, `/richlist`, `/address/<addr>`, `/tx/<txid>` are read-only, paginated (limit ≤100, offset capped), cached where expensive (richlist 15s), and every dynamic value is client-escaped; the SPV verifier pins genesis + writer-set hashes so a hostile node can't feed it a fabricated chain.
- **CORS:** `professorj17.github.io` and `pqb.caimeo-ai.online` allowlisted with preflight OPTIONS.

---

## Decentralization — current state & path

**Today the network is functionally single-operator, by design of the current deployment:** one primary node (`pqb.caimeo-ai.online`) behind a Cloudflare Tunnel, one writer-key set, Stripe + Firebase as identity/payment plumbing. The *protocol* is already multi-writer capable — nothing in consensus requires a single node.

**What is already decentralized in code:**

- **Mesh mode** (`PQBIT_MESH=1`) — any number of nodes can join via `PQBIT_PEERS` seed gossip; peer discovery, share/tx relay (HMAC-authenticated), and state sync are all implemented and tested
- **Epoch-derived writer lease** — the block producer for each ~3s epoch is `argmin SHA3(epoch‖key_id)` (key-derived, grind-resistant) over nodes that *prove possession* of authorized writer keys (fresh ML-DSA sigs per key bound to the node's canonical URL, threshold-aware). The lease rotates every epoch — there is no persistent writer to capture, and a dead writer is replaced automatically on the next epoch
- **M-of-N writer keys** — `PQBIT_WRITER_PUBKEYS` + `WRITER_THRESHOLD` mean no single key compromise halts or forges the chain; blocks above `WRITER_SIG_FROM` need multiple distinct signatures
- **Permissionless verification** — `/p2p/verify`, `Chain.verify_integrity`, SPV light-client verification (explorer), and full block/tx validation are all runnable by anyone against any node

**The path to a genuinely decentralized network** (operator action, not code):

1. Stand up additional mesh nodes (`pqbit_node.env.example` documents every knob) on separate infrastructure — different operators ideally
2. Distribute writer keys across operators (`/admin/writers/generate` per node, raise `WRITER_THRESHOLD`)
3. Point `PQBIT_PEERS` seeds at each other; the lease rotation takes over automatically
4. Remaining trusted parties to reduce over time: Stripe (payments — replaceable with any processor), Firebase (optional — `PQK1` key sessions already work with zero Firebase), Cloudflare Tunnel (replaceable with any reverse proxy / direct ports)

**Honest assessment:** the *cryptography* is ahead of Bitcoin's (post-quantum signatures/KEM/hashing, crypto-agile rotation). The *consensus security model* is weaker than Bitcoin's — PoP equal-split removes the 51% hash-race incentive but a coalition controlling the writer keys + mesh could still halt block production; liveness, not emission integrity, is the tradeoff. Decentralization is a deployment property, and today it is one node.
