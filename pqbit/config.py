"""PQ-Bitcoin chain configuration — every consensus/economy knob lives here
and is admin-overridable via the settings table (see admin.py)."""

# --- Identity ---
CHAIN_ID = "PQBITCOIN-MAINNET-1"          # replay-protection domain, change per network
CHAIN_NAME = "PQ-Bitcoin"
TICKER = "PQB"
ADDRESS_PREFIX = "PQB"                    # human-readable addr prefix: PQB1...
LEGACY_PREFIX = "QBC"                     # accept QBC* addresses as aliases

# --- Units ---
COIN = 1_000_000_000_000                  # 1 PQB = 1e12 base units (12 decimals —
                                        # 1 coin splits cleanly across 1e12 miners)
MAX_MONEY = 1_000_000_000 * COIN          # 1e21 base units total supply
# SQLite INTEGER is signed int64 (~9.22e18). Any single stored amount
# (UTXO, pending payout) above this overflows the column — and in
# _produce_block that exception would stall settlement forever. Keep a
# margin below the true int64 max; consensus treats this as the real
# per-output ceiling even though total supply is far larger.
DB_SAFE_MAX = 9_000_000_000_000_000_000

# --- PoP consensus (Proof of Participation) ---
EPOCH_SECONDS = 3                         # one epoch = one potential block window
# Every epoch: emission + carried pot is split EQUALLY among unique miners
# that submitted >=1 valid share inside that epoch's window.
SHARE_TARGET_BITS = 20                    # share PoW target ~2^20 hashes avg (tunable)
# Shares are SHA3-256(chain_id || epoch || miner || nonce) < target.
CHECKPOINT_EVERY_EPOCHS = 100             # ~5 min: produce a block even if idle
MEMPOOL_TX_PER_BLOCK = 500

# --- Emission ---
# Flat 1 PQB per epoch (~10.5M PQB/yr, ~95yr to cap). No halvings — inflation
# tapers naturally as supply grows. TAIL_EMISSION keeps a trickle alive
# after the cap so miners stay incentivized (fee market still primary).
GENESIS_REWARD = 1 * COIN
HALVING_INTERVAL_EPOCHS = 10**18          # effectively disabled (flat emission)
TAIL_EMISSION_PER_EPOCH = 0               # base units; admin-tunable post-cap

# --- Fair launch ---
# FAIR_LAUNCH=True -> genesis allocates NOTHING; every coin enters via
# block rewards only (the resilient-launch checklist). Flip BEFORE first
# chain init — genesis is written once and is immutable afterwards.
FAIR_LAUNCH = False

# --- Genesis premine (PQB base units) ---
GENESIS_ALLOCATIONS = {
    "Qatoshi":   11_000 * COIN,
    "Creator":  653_110 * COIN,
    "Treasury": 2_000_000 * COIN,
    "Pool":     1_000_000 * COIN,
    "Escrow":          0,                  # marketplace escrow vault (no premine)
}
GENESIS_RHD = {                            # Rhodium tokens seeded to Treasury
    "Treasury": 7_700 * COIN,
}

# --- Persistence ---
import os
DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
VAULT_PATH = os.path.join(DATA_DIR, "genesis_vault.json")  # LOCAL ONLY - never commit

# --- Payout batching (ledger-bloat fix) ---
# Equal-split rewards accumulate per miner and only become UTXOs when they
# reach PAYOUT_THRESHOLD or PAYOUT_BATCH_EPOCHS elapse. Prevents millions of
# dust UTXOs when many miners share each epoch.
PAYOUT_THRESHOLD = 1_000_000_000          # 0.001 PQB in base units
PAYOUT_BATCH_EPOCHS = 1_440               # flush all pending every ~72 min
# pending_payouts rows merge per (miner,asset) and accumulate until a
# flush. MAX_BLOCK_PAYOUTS caps BOTH coinbase payouts and the committed
# meta.pending_payouts list — if pending ever reached it, every block
# would fail import validation and the chain would stall permanently.
# Flush-all early at this count: worst case pending = (this-1) +
# MAX_EPOCH_MINERS new rows per epoch, which must stay < MAX_BLOCK_PAYOUTS.
PAYOUT_FLUSH_COUNT = 6_000

# --- State pruning (node-hardware resilience) ---
# Nodes only NEED the UTXO set + pending liabilities; full block/tx history
# is archival. PRUNE_KEEP_BLOCKS=0 disables; N keeps last N blocks.
PRUNE_KEEP_BLOCKS = 0                     # e.g. 525_600 (~5yr of checkpoints)
PRUNE_SPENT_UTXOS = False                 # also drop spent UTXO rows (audit loss)

# --- Fees ---
MIN_TX_FEE = 1_000                        # base units (1e-9 PQB); fee joins epoch pot
FEE_PER_OUTPUT = 100

# --- External rails ---
BTC_CONFIRMATIONS_REQUIRED = 2
BTC_API_BASE = "https://mempool.space/api"   # Esplora-compatible; swap for own node later
FIAT_ORACLE_URL = "https://api.coingecko.com/api/v3/simple/price?ids=bitcoin&vs_currencies=usd"
ORACLE_CACHE_SECONDS = 30
# Last-good BTC price may be served for at most this long when every
# source fails — beyond it btc_usd() returns 0 (rails quote unavailable)
# rather than converting deposits at a stale rate.
ORACLE_MAX_STALE_SECONDS = 24 * 3600
RHD_PRICE_USD = 5.00                        # Rhodium token price (Stripe)
PQB_USD_PRICE = 0.005                       # oracle floor for PQB sales/BTC
                                           # conversion — MUST exist: admin
                                           # param falls back here; without
                                           # it get_param returns None and
                                           # every price endpoint 500s

# --- RHD redemption ("$5 of PQB, anytime" voucher) ---
# User burns RHD to the provably-unspendable burn address, then redeems:
#   False (default): USD credit auto-applied on next PQB Stripe checkout
#   True:            Treasury sends PQB worth $5/RHD at spot pqb_usd_price,
#                    gated by the reserve check in redeem.py
RHD_ONCHAIN_REDEEM = False
RHD_RESERVE_MULTIPLE = 2.0      # Treasury PQB value >= RHD liability x this

# --- Official (admin) seller reserve ---
# Admin-claim marketplace sellers must ALWAYS keep this much of each asset
# in their own wallet — they can only list/sell the surplus above it, and
# settlement re-checks so a sale can never push them to/below the reserve.
# Regular sellers are unaffected. Units are whole coins (not base units).
OFFICIAL_RESERVE_PQB = 100_000
OFFICIAL_RESERVE_RHD = 1_000

# --- Node role / P2P resilience ---
# ROLE=primary  -> full node: settles epochs, produces blocks, serves API
# ROLE=follower -> replica node: never settles/produces; syncs blocks+state
#                  from PEERS and serves read APIs (hot standby / light host)
ROLE = os.environ.get("PQBIT_ROLE", "primary")
PEERS = [p.strip().rstrip("/") for p in
         os.environ.get("PQBIT_PEERS", "").split(",") if p.strip()]
# shared secret for node-to-node ops (snapshot download). Empty =
# snapshot endpoint only answers localhost.
NODE_TOKEN = os.environ.get("PQBIT_NODE_TOKEN", "")
# Genesis timestamp override — pin it so independently-booted nodes can
# share epoch numbering. (Genesis *keys* still come from the vault file;
# the vault IS the chain identity — share it or use snapshot/adoption.)
GENESIS_TS = int(os.environ.get("PQBIT_GENESIS_TS", "0") or 0)
DB_PATH = os.environ.get("PQBIT_DB_PATH",
    os.path.join(DATA_DIR, "pqbit_chain.db"))
SYNC_INTERVAL_SECONDS = float(os.environ.get("PQBIT_SYNC_INTERVAL", "2"))

# --- Mesh mode (multi-writer failover) ---
# MESH=1 turns the star into a real mesh: every node gossips its peer
# list, syncs the best chain from ANY known peer, and exactly ONE node
# writes each epoch — argmin over writer-key-proven alive nodes of
# SHA3(epoch|node_id), so the lease rotates every epoch and can't be
# permanently ground. Primary death -> next eligible node takes over
# automatically; a returning node demotes itself and re-syncs. Forks
# (partitions) resolve deterministically: height, then epoch shares,
# then block hash.
MESH = os.environ.get("PQBIT_MESH", "") == "1"
NODE_ID = os.environ.get("PQBIT_NODE_ID", "")   # empty = generated, see mesh.py
# Shared mesh credential: authenticates peer-to-peer share/tx relay so
# clients can't forge '_relay' and dodge per-IP miner caps. Set the same
# value on every mesh node; empty = relays treated as direct submissions.
MESH_SECRET = os.environ.get("PQBIT_MESH_SECRET", "").strip()
MESH_ALIVE_SECONDS = float(os.environ.get("PQBIT_MESH_ALIVE", "15"))
MESH_MAX_PEERS = int(os.environ.get("PQBIT_MESH_MAX_PEERS", "64"))

# --- Writer authentication ---
# PoP shares are NOT proof-of-work: any peer can compute a structurally
# valid block, so without producer signatures a malicious mesh peer could
# feed followers a self-consistent forged chain (inflated payouts/meta).
# When WRITER_PUBKEY_HEX is set, every block at height >= WRITER_SIG_FROM
# must carry a valid ML-DSA signature over the block hash from the node
# wallet named "Node" in the genesis vault. Empty pubkey = enforcement
# off (single-node / dev mode — never enable mesh without this set).
WRITER_PUBKEY_HEX = os.environ.get(
    "PQBIT_WRITER_PUBKEY", "").strip().lower()
WRITER_SIGSET = os.environ.get("PQBIT_WRITER_SIGSET", "ML-DSA-87")
WRITER_SIG_FROM = int(os.environ.get("PQBIT_WRITER_SIG_FROM", "0") or 0)
# M-of-N writer threshold: PQBIT_WRITER_PUBKEYS is a comma-separated set
# of authorized writer pubkeys (defaults to {PQBIT_WRITER_PUBKEY});
# PQBIT_WRITER_THRESHOLD requires that many DISTINCT keys' signatures on
# every block >= WRITER_SIG_FROM. 1-of-1 = today's behavior; raising it
# (e.g. 2-of-3) is a consensus change — set the same env on ALL nodes.
# Keys live in genesis_vault.json under "writers" (or the "Node" wallet
# as a one-key fallback); only keys in the authorized set may sign.
WRITER_PUBKEYS = {p.strip().lower() for p in os.environ.get(
    "PQBIT_WRITER_PUBKEYS", "").split(",") if p.strip()}
if not WRITER_PUBKEYS and WRITER_PUBKEY_HEX:
    WRITER_PUBKEYS = {WRITER_PUBKEY_HEX}
try:
    WRITER_THRESHOLD = max(1, int(os.environ.get(
        "PQBIT_WRITER_THRESHOLD", "1") or 1))
except Exception:
    WRITER_THRESHOLD = 1

# --- Assets ---
ASSET_PQB = "PQB"
ASSET_RHD = "RHD"
VALID_ASSETS = (ASSET_PQB, ASSET_RHD)

# strict input bounds — caps mempool/CPU/DB growth from hostile txs
MAX_TX_INPUTS = 128             # raised from 64: vaults (Treasury/Escrow)
                               # accumulate many small UTXOs; 128 inputs
                               # still bounded by rate limits + sig-verify cost
MAX_TX_OUTPUTS = 64
MAX_TX_BYTES = 3_000_000        # whole serialized tx (Flask body cap is 4MB)
MAX_TX_SANS_BYTES = 524_288     # canonical payload excl. signatures —
                               # stops junk-key bloat of txid/mempool rows
MAX_SIG_HEX = 20_000        # ML-DSA-87 sig ~9.2k hex chars; headroom for growth
MAX_PUBKEY_HEX = 6_000      # ML-DSA-87 pk ~5.2k hex chars
MAX_COSIGNERS_PER_INPUT = 16   # multisig: extra signer slots per input
MAX_MINERS_PER_IP_PER_EPOCH = 3  # PoP share spam guard (per 3s epoch)
MAX_EPOCH_MINERS = 2_000       # distinct miners per epoch — beyond this a
                               # botnet could dilute pots into UTXO-bloat
MAX_MEMPOOL_TX = 10_000        # hard cap — txs confirm every settlement,
                               # so this only bounds hostile spam
MAX_BLOCK_PAYOUTS = 10_000     # sanity bound on coinbase payout entries
                               # (real miner counts are far smaller)
