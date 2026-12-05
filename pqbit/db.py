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
    ts INTEGER NOT NULL,
    PRIMARY KEY (txid, vout)
);

CREATE TABLE IF NOT EXISTS webhook_processed (
    event_id TEXT PRIMARY KEY,          -- Stripe session id; claim-before-credit
    kind TEXT,
    ts INTEGER NOT NULL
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
