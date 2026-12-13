"""SQLite persistence for the PQ-Bitcoin ledger.

Own DB — NOT Firestore (Firebase is auth-only per plan).
Append-only chain + UTXO set + PoP epoch state + assets + audit.

NOTE on amounts: 12-decimal base units mean total supply = 1e21, which
exceeds SQLite's signed int64 (9.2e18). Per-output/per-address amounts are
stored as INTEGER and stay far below the bound; aggregate 'issued' lives in
meta as TEXT. If a single UTXO ever approaches 9.2e18 base units (~9.2M PQB),
migrate amount columns to TEXT — flagged here so it isn't a surprise.
"""
import os
import sqlite3
import threading

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS blocks (
    height INTEGER PRIMARY KEY,
    hash TEXT NOT NULL UNIQUE,
    prev_hash TEXT NOT NULL,
    epoch_index INTEGER NOT NULL,
    coinbase_json TEXT NOT NULL,      -- payouts/miner set for the epoch
    data_json TEXT NOT NULL,          -- full canonical block payload
    timestamp INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_blocks_epoch ON blocks(epoch_index);

CREATE TABLE IF NOT EXISTS utxos (
    txid TEXT NOT NULL,
    vout INTEGER NOT NULL,
    owner TEXT NOT NULL,
    amount INTEGER NOT NULL,
    asset TEXT NOT NULL DEFAULT 'PQB',
    height INTEGER NOT NULL,
    spent INTEGER NOT NULL DEFAULT 0,
    spent_by TEXT,
    PRIMARY KEY (txid, vout)
);
CREATE INDEX IF NOT EXISTS idx_utxos_owner ON utxos(owner, spent, asset);

CREATE TABLE IF NOT EXISTS txs (
    txid TEXT PRIMARY KEY,
    data_json TEXT NOT NULL,
    height INTEGER NOT NULL,
    timestamp INTEGER NOT NULL
);

-- PoP: one row per (epoch, miner); first_seen/share_count track participation.
CREATE TABLE IF NOT EXISTS mempool (
    txid TEXT PRIMARY KEY,
    data_json TEXT NOT NULL,
    ts INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS epoch_shares (
    epoch_index INTEGER NOT NULL,
    miner TEXT NOT NULL,
    share_count INTEGER NOT NULL DEFAULT 0,
    first_nonce INTEGER,
    first_hash TEXT,
    PRIMARY KEY (epoch_index, miner)
);

-- Batched payouts: equal-split rewards accrue here and only become UTXOs
-- at PAYOUT_THRESHOLD or PAYOUT_BATCH_EPOCHS (anti-dust / anti-bloat).
CREATE TABLE IF NOT EXISTS pending_payouts (
    miner TEXT NOT NULL,
    asset TEXT NOT NULL DEFAULT 'PQB',
    amount INTEGER NOT NULL DEFAULT 0,
    last_epoch INTEGER NOT NULL,
    PRIMARY KEY (miner, asset)
);

-- Generic event log (trades counter, deposits, purchases)
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    ref TEXT,
    amount INTEGER,
    ts INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS rhodium_mints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    to_addr TEXT NOT NULL,
    amount INTEGER NOT NULL,
    ref TEXT,
    ts INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS btc_deposits (
    txid TEXT NOT NULL,
    vout INTEGER NOT NULL,
    amount_sat INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'seen',   -- seen|credited|ignored
    credit_addr TEXT,
    pqb_amount INTEGER,
    payout_txid TEXT,                      -- on-chain payout attribution
    asset TEXT NOT NULL DEFAULT 'PQB',     -- payout asset (PQB|RHD)
    ts INTEGER NOT NULL,
    PRIMARY KEY (txid, vout)
);

CREATE TABLE IF NOT EXISTS webhook_processed (
    event_id TEXT PRIMARY KEY,          -- Stripe session id; claim-before-credit
    kind TEXT,
    ts INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'done' -- 'processing' until credit lands;
                                       -- a crash mid-webhook leaves a stale
                                       -- claim a later retry can reclaim
);

CREATE TABLE IF NOT EXISTS admin_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    admin_uid TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT,
    ts INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- BTC deposit intents: user declares "I'm about to send X sats" so the
-- scanner can match a memo-less treasury deposit to their PQB address.
-- Matching is exact-satoshi + single-open-intent to stay unambiguous.
CREATE TABLE IF NOT EXISTS btc_intents (
    id          TEXT PRIMARY KEY,            -- uuid4 hex
    uid         TEXT NOT NULL,               -- Firebase UID
    pqb_addr    TEXT NOT NULL,               -- credit destination
    satoshis    INTEGER NOT NULL,            -- exact expected vout value
    status      TEXT NOT NULL DEFAULT 'open',-- open|matched|expired|cancelled
    kind        TEXT NOT NULL DEFAULT 'topup',-- topup|rhd|market
    ref_id      TEXT,                        -- market listing id when kind='market'
    qty         INTEGER,                     -- RHD voucher count when kind='rhd'
    matched_txid TEXT,
    matched_vout INTEGER,
    created_ts  INTEGER NOT NULL,
    expires_ts  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_btc_intents_open
    ON btc_intents(status, satoshis, expires_ts);

-- ── P2P Marketplace ──────────────────────────────────────────────────
-- A listing is an escrow commitment: seller locks coins on creation,
-- buyer pays USD via Stripe, we take 3.301% tax to Treasury, seller
-- gets 96.699% of face value as PQB (oracle price) or direct on-chain.
CREATE TABLE IF NOT EXISTS market_listings (
    id          TEXT PRIMARY KEY,            -- uuid4 hex, used in URLs
    seller_uid  TEXT NOT NULL,               -- Firebase UID
    seller_addr TEXT NOT NULL,               -- on-chain PQB/RHD address
    asset       TEXT NOT NULL,               -- 'PQB' or 'RHD'
    amount      INTEGER NOT NULL,            -- base units of asset
    price_usd   REAL NOT NULL,               -- total ask price in USD
    status      TEXT NOT NULL DEFAULT 'open',-- funding|open|reserved|expired|settling|sold|cancelled|settle_failed
    buyer_uid   TEXT,
    buyer_addr  TEXT,
    stripe_session TEXT,                     -- Stripe checkout session id
    escrow_txid  TEXT,                       -- funding deposit txid (v2 escrow)
    escrow_vout  INTEGER,                    -- funding deposit vout
    created_ts  INTEGER NOT NULL,
    updated_ts  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mkt_status  ON market_listings(status, created_ts DESC);
CREATE INDEX IF NOT EXISTS idx_mkt_seller  ON market_listings(seller_uid);

-- Completed sale record — immutable audit trail
CREATE TABLE IF NOT EXISTS market_sales (
    id              TEXT PRIMARY KEY,        -- same as listing id
    asset           TEXT NOT NULL,
    amount          INTEGER NOT NULL,        -- base units transferred to buyer
    price_usd       REAL NOT NULL,           -- gross buyer paid (USD)
    tax_usd         REAL NOT NULL,           -- 3.301% kept as Treasury revenue
    seller_net_usd  REAL NOT NULL,           -- 96.699% — what seller receives
    seller_uid      TEXT NOT NULL,
    seller_addr     TEXT NOT NULL,
    buyer_uid       TEXT NOT NULL,
    buyer_addr      TEXT NOT NULL,
    seller_txid     TEXT,                    -- on-chain: escrow→buyer
    tax_txid        TEXT,                    -- on-chain: escrow→Treasury (tax)
    stripe_session  TEXT,
    ts              INTEGER NOT NULL
);

-- M-of-N multisig scripts: address commits to (threshold, sorted pubkey
-- set); signer_addrs are the per-pubkey addresses allowed to sign.
CREATE TABLE IF NOT EXISTS multisig_scripts (
    address      TEXT PRIMARY KEY,
    threshold    INTEGER NOT NULL,
    pubkeys      TEXT NOT NULL,             -- JSON array of hex pubkeys
    signer_addrs TEXT NOT NULL,             -- JSON array of hex->addr
    created_ts   INTEGER NOT NULL
);
"""


class DB:
    """Thread-safe SQLite wrapper (check_same_thread=False + lock)."""

    def __init__(self, path=None):
        os.makedirs(os.path.dirname(path or config.DB_PATH), exist_ok=True)
        self.path = path or config.DB_PATH
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        # WAL + busy timeout: api/db/chain use separate connections to the
        # same file; without this, concurrent writers hit 'database is locked'
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        with self._lock:
            self.conn.executescript(SCHEMA)
            # lightweight column migrations for pre-existing DBs —
            # CREATE TABLE IF NOT EXISTS never alters old tables
            cols = {r[1] for r in self.conn.execute(
                "PRAGMA table_info(market_listings)")}
            for col, ddl in (("escrow_txid", "TEXT"),
                             ("escrow_vout", "INTEGER"),
                             ("settle_txid", "TEXT")):
                if col not in cols:
                    self.conn.execute(
                        f"ALTER TABLE market_listings ADD COLUMN {col} {ddl}")
            dep_cols = {r[1] for r in self.conn.execute(
                "PRAGMA table_info(btc_deposits)")}
            for col, ddl in (("payout_txid", "TEXT"),
                             ("asset", "TEXT NOT NULL DEFAULT 'PQB'")):
                if col not in dep_cols:
                    self.conn.execute(
                        f"ALTER TABLE btc_deposits ADD COLUMN {col} {ddl}")
            int_cols = {r[1] for r in self.conn.execute(
                "PRAGMA table_info(btc_intents)")}
            for col, ddl in (("kind", "TEXT NOT NULL DEFAULT 'topup'"),
                             ("ref_id", "TEXT"),
                             ("qty", "INTEGER")):
                if col not in int_cols:
                    self.conn.execute(
                        f"ALTER TABLE btc_intents ADD COLUMN {col} {ddl}")
            wp_cols = {r[1] for r in self.conn.execute(
                "PRAGMA table_info(webhook_processed)")}
            if "status" not in wp_cols:
                self.conn.execute(
                    "ALTER TABLE webhook_processed ADD COLUMN status "
                    "TEXT NOT NULL DEFAULT 'done'")
            self.conn.commit()

    # -- helpers ---------------------------------------------------------
    def get_meta(self, key, default=None):
        with self._lock:
            r = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return r["value"] if r else default

    def set_meta(self, key, value):
        with self._lock:
            self.conn.execute(
                "INSERT INTO meta(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)))
            self.conn.commit()

    def get_setting(self, key, default=None):
        with self._lock:
            r = self.conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return r["value"] if r else default

    def set_setting(self, key, value):
        with self._lock:
            self.conn.execute(
                "INSERT INTO settings(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)))
            self.conn.commit()

    def execute(self, sql, params=()):
        with self._lock:
            cur = self.conn.execute(sql, params)
            self.conn.commit()
            return cur

    def query(self, sql, params=()):
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def query_one(self, sql, params=()):
        with self._lock:
            r = self.conn.execute(sql, params).fetchone()
        return dict(r) if r else None

    def close(self):
        with self._lock:
            self.conn.close()
