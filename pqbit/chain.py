"""PQ-Bitcoin chain engine — PoP (Proof of Participation) consensus.

Every EPOCH_SECONDS (3s) is an epoch. At epoch settlement:
  pot = emission(epoch) + carried_pot + accrued_fees
  if >=1 unique miner submitted a valid share in that epoch's window,
  or it's a checkpoint epoch, or txs are pending:
      produce block; pot split EQUALLY among that epoch's miners
  else:
      pot rolls into the next epoch's pot (never burned)

Bitcoin flaws fixed here:
  - no hash race -> no 51%/selfish-mining vector on emission
  - epoch index is canonical (wall clock only schedules settlement)
  - txid excludes signatures -> no malleability
  - chain_id in every signature -> no replay
  - UTXO model -> native double-spend protection
  - deterministic ML-DSA sigs -> no nonce reuse, ever
"""
import json
import threading
import time

from . import admin, config, crypto
from .db import DB

ASSET_PQB = config.ASSET_PQB

# canonical base-unit string: no leading zeros, no sign, no decimals,
# no exponent, no whitespace — "0" or [1-9][0-9]* only
import re as _re
_AMOUNT_RE = _re.compile(r"^(0|[1-9][0-9]*)$")


class Chain:
    def __init__(self, db_path=None, start_scheduler=True):
        self.db = DB(db_path)
        self._lock = threading.RLock()
        self._init_meta()
        if start_scheduler:
            self._sched_stop = threading.Event()
            self._sched = threading.Thread(target=self._scheduler, daemon=True)
            self._sched.start()

    # ------------------------------------------------------------ meta/init
    def _init_meta(self):
        if self.db.get_meta("genesis_ts") is None:
            self.db.set_meta("genesis_ts", str(int(time.time())))
        for k, v in (("tip_height", "0"), ("epoch_cursor", "0"),
                     ("carry", "0"), ("fee_pool", "0"),
                     ("issued", "0"), ("premine_issued", "0")):
            if self.db.get_meta(k) is None:
                self.db.set_meta(k, v)
        self._ensure_genesis()

    # ------------------------------------------------------------- genesis
    def _ensure_genesis(self):
        """Block 0 + premine allocations + seeded Rhodium. Idempotent."""
        if self.db.get_meta("genesis_done") == "1":
            return
        with self._lock:
            if self.db.get_meta("genesis_done") == "1":
                return
            ts = int(self.db.get_meta("genesis_ts"))
            alloc_utxos = []
            # BIP39 mnemonic -> deterministic ML-DSA keys. Each genesis
            # wallet gets a 24-word recovery phrase (Bitcoin-style backup)
            # that reproduces its PQ keys forever.
            import os
            from . import hd
            vault = {}
            if os.path.exists(config.VAULT_PATH):
                try:
                    vault = json.load(open(config.VAULT_PATH))
                except Exception:
                    vault = {}
            # FAIR_LAUNCH: every coin enters via block rewards only —
            # genesis allocates zero (wallets still created so the named
            # accounts exist and can receive mining payouts).
            z = 0 if config.FAIR_LAUNCH else 1
            for name in config.GENESIS_ALLOCATIONS:
                if "mnemonic" not in vault.get(name, {}):
                    vault[name] = hd.wallet_from_mnemonic(
                        hd.generate_mnemonic(24), "", 0, crypto.VAULT_SIG)
                vault[name]["role"] = name
                amount = config.GENESIS_ALLOCATIONS[name] * z
                if amount:
                    alloc_utxos.append({"owner": vault[name]["address"],
                                        "amount": amount,
                                        "asset": ASSET_PQB})
            for name, amount in config.GENESIS_RHD.items():
                amount *= z
                if amount:
                    alloc_utxos.append({"owner": vault[name]["address"],
                                        "amount": amount,
                                        "asset": config.ASSET_RHD})
            coinbase = {"miner": "GENESIS", "payouts": alloc_utxos,
                        "note": "PQ-Bitcoin genesis — premine allocations"}
            block = {
                "height": 0, "epoch_index": -1, "prev_hash": "0" * 64,
                "timestamp": ts, "coinbase": coinbase,
                "txs": [], "shares": 0, "miners": 0,
                "reward": sum(a["amount"] for a in alloc_utxos
                              if a["asset"] == ASSET_PQB),
                "version": 1,
            }
            block["hash"] = crypto.block_hash_of(block)
            with self.db._lock:
                self.db.conn.execute(
                    "INSERT INTO blocks(height,hash,prev_hash,epoch_index,"
                    "coinbase_json,data_json,timestamp) VALUES(0,?,?,?,?,?,?)",
                    (block["hash"], block["prev_hash"], -1,
                     json.dumps(coinbase), json.dumps(block), ts))
                for i, u in enumerate(alloc_utxos):
                    self.db.conn.execute(
                        "INSERT INTO utxos(txid,vout,owner,amount,asset,height)"
                        " VALUES(?,?,?,?,?,0)",
                        ("GENESIS", i, u["owner"], u["amount"], u["asset"]))
                self.db.conn.commit()
            total = sum(u["amount"] for u in alloc_utxos
                        if u["asset"] == ASSET_PQB)
            self.db.set_meta("premine_issued", str(total))
            self.db.set_meta("issued", str(total))
            self.db.set_meta("genesis_done", "1")
            # vault holds premine secret keys — local file, NEVER commit
            import os
            os.makedirs(config.DATA_DIR, exist_ok=True)
            with open(config.VAULT_PATH, "w") as f:
                json.dump(vault, f, indent=2)
            try:
                os.chmod(config.VAULT_PATH, 0o600)
            except OSError:
                pass

    # ------------------------------------------------------------ epochs
    def _genesis_ts(self):
        return int(self.db.get_meta("genesis_ts"))

    def epoch_window(self, epoch_index: int):
        t0 = self._genesis_ts()
        s = t0 + epoch_index * config.EPOCH_SECONDS
        return s, s + config.EPOCH_SECONDS

    def current_epoch(self) -> int:
        return max(0, (int(time.time()) - self._genesis_ts())
                   // config.EPOCH_SECONDS)

    def _reward_for_epoch(self, epoch_index: int) -> int:
        issued = int(self.db.get_meta("issued"))
        if issued >= config.MAX_MONEY:
            # post-cap: optional tail emission keeps miners incentivized;
            # tx fees remain the primary security budget
            return admin.get_int_param(self.db, "tail_emission_per_epoch")
        r = config.GENESIS_REWARD
        halvings = epoch_index // config.HALVING_INTERVAL_EPOCHS
        if halvings < 60:
            r >>= halvings
        # never mint past the cap
        return min(r, config.MAX_MONEY - issued)

    # ------------------------------------------------------------ shares
    def _share_preimage(self, epoch_index, miner, nonce):
        return crypto.canonical({
            "c": config.CHAIN_ID, "e": epoch_index,
            "m": miner, "n": nonce})

    def _share_hash(self, epoch_index, miner, nonce) -> int:
        return int.from_bytes(crypto.h3(self._share_preimage(
            epoch_index, miner, nonce)), "big")

    def _share_target(self) -> int:
        bits = admin.get_int_param(self.db, "share_target_bits") \
            or config.SHARE_TARGET_BITS
        return 1 << (256 - bits)

    def submit_share(self, miner: str, nonce: int) -> dict:
        """Validate a PoP share for the CURRENT open epoch."""
        if not crypto.is_address(miner):
            return {"ok": False, "error": "invalid miner address"}
        epoch = self.current_epoch()
        h = self._share_hash(epoch, miner, nonce)
        valid = h < self._share_target()
        if valid:
            with self.db._lock:
                self.db.conn.execute(
                    "INSERT INTO epoch_shares(epoch_index,miner,share_count,"
                    "first_nonce,first_hash) VALUES(?,?,1,?,?) "
                    "ON CONFLICT(epoch_index,miner) DO UPDATE SET "
                    "share_count=share_count+1",
                    (epoch, miner, nonce, hex(h)))
                self.db.conn.commit()
        return {"ok": valid, "epoch": epoch,
                "hash": hex(h),
                "target_bits": admin.get_int_param(self.db, "share_target_bits")
                or config.SHARE_TARGET_BITS}

    # ------------------------------------------------------------ txs
    def _tx_sans_sigs(self, tx: dict) -> dict:
        return {k: v for k, v in tx.items()
                if k not in ("signatures", "txid")}

    def accept_tx(self, tx: dict) -> dict:
        """Validate + enter mempool. Returns {ok, txid?, error?}."""
        try:
            ins = tx.get("inputs") or []
            outs = tx.get("outputs") or []
            sigs = tx.get("signatures") or []
            if not ins or not outs:
                return {"ok": False, "error": "empty tx"}
            if len(ins) > config.MAX_TX_INPUTS \
                    or len(outs) > config.MAX_TX_OUTPUTS:
                return {"ok": False, "error": "tx exceeds input/output bounds"}
            if len(sigs) != len(ins):
                return {"ok": False, "error": "signature count mismatch"}
            sans = self._tx_sans_sigs(tx)
            txid = crypto.txid_of(sans)
            if tx.get("txid") and tx["txid"] != txid:
                return {"ok": False, "error": "txid mismatch"}
            if self.db.query_one("SELECT txid FROM txs WHERE txid=?", (txid,)):
                return {"ok": False, "error": "duplicate txid"}
            if self.db.query_one("SELECT txid FROM mempool WHERE txid=?", (txid,)):
                return {"ok": False, "error": "already in mempool"}

            total_in = {}
            in_assets = set()
            for i, (inp, sig) in enumerate(zip(ins, sigs)):
                ut = self.db.query_one(
                    "SELECT * FROM utxos WHERE txid=? AND vout=? AND spent=0",
                    (inp["txid"], inp["vout"]))
                if not ut:
                    return {"ok": False, "error": f"input {i} missing/spent"}
                if admin.is_frozen(self.db, ut["owner"]):
                    return {"ok": False,
                            "error": f"input {i} owner is frozen"}
                in_assets.add(ut["asset"])
                # signature must verify against the pubkey that owns the UTXO;
                # sigset tag lets vault (ML-DSA-87) and user (ML-DSA-65/44)
                # keys coexist — PQ param agility without hard forks
                msg = crypto.canonical({"tx": sans, "i": i})
                # sigset tag selects the verification scheme. Unknown tags
                # are REJECTED — never silently downgraded to a default,
                # or a bogus tag could disguise which scheme was used.
                sigset_name = sig.get("sigset", "ML-DSA-65")
                sigset = crypto.sigset_cls(sigset_name)
                if sigset is None:
                    return {"ok": False,
                            "error": f"unknown sigset {sigset_name!r}"}
                if len(sig.get("sig", "")) > config.MAX_SIG_HEX \
                        or len(sig.get("pubkey", "")) > config.MAX_PUBKEY_HEX:
                    return {"ok": False, "error": "oversized signature material"}
                if not crypto.verify(sigset,
                                     sig.get("pubkey", ""), msg,
                                     sig.get("sig", "")):
                    return {"ok": False, "error": f"bad signature on input {i}"}
                # bind signer to owner: pubkey hash must map to owner address
                if crypto.address_from_pubkey(
                        bytes.fromhex(sig["pubkey"])) != ut["owner"]:
                    return {"ok": False, "error": f"signer != owner on input {i}"}
                key = (ut["asset"], ut["owner"])
                total_in[key] = total_in.get(key, 0) + ut["amount"]

            total_out = {}
            out_assets = set()
            fee = 0
            for o in outs:
                if not crypto.is_address(o["owner"]):
                    return {"ok": False, "error": "bad output address"}
                if o.get("asset", ASSET_PQB) not in config.VALID_ASSETS:
                    return {"ok": False, "error": "unknown asset"}
                if admin.is_frozen(self.db, o["owner"]):
                    return {"ok": False, "error": "output owner is frozen"}
                # amounts may arrive as int or canonical decimal STRING —
                # 12-decimal base units exceed JS safe-int, so clients send
                # strings. Strings MUST match ^(0|[1-9][0-9]*)$ — "0100" and
                # "100" are the same value but different bytes, and the
                # signed payload/txid commits to the exact serialization.
                # We coerce for VALIDATION ONLY and never write back, so the
                # canonical signed payload stays byte-identical to what the
                # client hashed/signed.
                raw_amt = o["amount"]
                if isinstance(raw_amt, str):
                    if not _AMOUNT_RE.match(raw_amt):
                        return {"ok": False,
                                "error": "non-canonical amount string"}
                    amt = int(raw_amt)
                elif isinstance(raw_amt, int):
                    amt = raw_amt
                else:
                    return {"ok": False, "error": "bad output amount"}
                if amt <= 0 or amt > config.MAX_MONEY:
                    return {"ok": False, "error": "amount out of range"}
                out_assets.add(o.get("asset", ASSET_PQB))
                total_out[(o.get("asset", ASSET_PQB), o["owner"])] = \
                    total_out.get((o.get("asset", ASSET_PQB), o["owner"]), 0) \
                    + amt

            # conservation per asset: in - out = fee (PQB only pays fees)
            assets = {a for a, _ in total_in} | {a for a, _ in total_out}
            for asset in assets:
                tin = sum(v for (a, _), v in total_in.items() if a == asset)
                tout = sum(v for (a, _), v in total_out.items() if a == asset)
                if tin < tout:
                    return {"ok": False,
                            "error": f"insufficient {asset}: {tin} < {tout}"}
                if asset == ASSET_PQB:
                    fee = tin - tout
                elif tin != tout:
                    return {"ok": False, "error": f"{asset} must balance exactly"}
            min_fee = admin.get_int_param(self.db, "min_tx_fee") \
                or config.MIN_TX_FEE
            # Fee exemption: a tx touching NO PQB (e.g. pure RHD burn to the
            # provably-unspendable burn address) cannot move money supply or
            # pay fees, so it passes free. PQB txs always pay.
            pqb_free = ASSET_PQB not in (in_assets | out_assets)
            if fee < min_fee and not pqb_free:
                return {"ok": False,
                        "error": f"fee {fee} < min {min_fee}"}

            # optimistic spend marking — prevents mempool double-spend;
            # no RBF by design (fixes fee-sniping/Pinning issues)
            for inp in ins:
                self.db.execute(
                    "UPDATE utxos SET spent=1, spent_by=? WHERE txid=? AND vout=?",
                    (txid, inp["txid"], inp["vout"]))
            with self.db._lock:
                self.db.conn.execute(
                    "INSERT INTO mempool(txid,data_json,ts) VALUES(?,?,?)",
                    (txid, json.dumps(tx), int(time.time())))
                self.db.set_meta("fee_pool",
                                 str(int(self.db.get_meta("fee_pool")) + fee))
                self.db.conn.commit()
            return {"ok": True, "txid": txid, "fee": fee}
        except Exception as e:
            return {"ok": False, "error": f"tx error: {e}"}

    # --------------------------------------------------------- settlement
    def _scheduler(self):
        while not self._sched_stop.is_set():
            try:
                self.settle_due()
            except Exception:
                pass
            self._sched_stop.wait(0.5)

    def settle_due(self):
        """Settle every epoch whose window has fully elapsed."""
        now = int(time.time())
        # Fast-forward provably-empty epochs (no shares were ever submitted
        # for them): their only effect is carry += emission + a one-time
        # fee_pool flush — pure arithmetic, no per-epoch commits. Without
        # this, a node that was offline for days takes hours to catch up.
        try:
            target = (now - self._genesis_ts()) // config.EPOCH_SECONDS - 1
            self.fast_forward(target)
        except Exception:
            pass
        while True:
            cursor = int(self.db.get_meta("epoch_cursor"))
            nxt = cursor + 1
            end = self._genesis_ts() + (nxt + 1) * config.EPOCH_SECONDS
            if end > now:
                return
            self.settle_epoch(nxt)

    def _epoch_has_shares(self, e: int) -> bool:
        return self.db.query_one(
            "SELECT 1 x FROM epoch_shares WHERE epoch_index=? LIMIT 1",
            (e,)) is not None

    def fast_forward(self, upto_epoch: int):
        """Skip a run of consecutive share-less epochs in ONE commit.

        For an epoch with no miners, _settle_one does exactly:
            pot = emission + carry + fee_pool; carry = pot; fee_pool = 0
        Emission is constant across the run (issued doesn't change without
        payouts; halvings interval is ~1e18 epochs). Result is identical —
        just computed in bulk instead of 0.5s of SQLite commits per epoch.
        """
        with self._lock:
            cursor = int(self.db.get_meta("epoch_cursor"))
            e = cursor + 1
            # find run of empty epochs (shares are only recorded for the
            # epoch that was current at submit time — closed epochs are final)
            while e <= upto_epoch and not self._epoch_has_shares(e):
                e += 1
            last_empty = e - 1
            if last_empty <= cursor:
                return cursor
            carry = int(self.db.get_meta("carry"))
            fees = int(self.db.get_meta("fee_pool"))
            n = last_empty - cursor
            # emission may differ per epoch only via halvings/cap — evaluate
            # per epoch but without touching the DB writes
            for i, ep in enumerate(range(cursor + 1, last_empty + 1)):
                r = config.GENESIS_REWARD
                halvings = ep // config.HALVING_INTERVAL_EPOCHS
                if halvings < 60:
                    r >>= halvings
                issued = int(self.db.get_meta("issued"))
                if issued >= config.MAX_MONEY:
                    r = admin.get_int_param(self.db, "tail_emission_per_epoch")
                else:
                    r = min(r, config.MAX_MONEY - issued)
                carry += r + (fees if i == 0 else 0)
            self.db.set_meta("carry", str(carry))
            self.db.set_meta("fee_pool", "0")
            self.db.set_meta("epoch_cursor", str(last_empty))
            return last_empty

    def settle_epoch(self, epoch_index: int):
        with self._lock:
            cursor = int(self.db.get_meta("epoch_cursor"))
            if epoch_index <= cursor:
                return
            # catch-up: settle skipped epochs in order
            for e in range(cursor + 1, epoch_index + 1):
                self._settle_one(e)

    def _settle_one(self, e: int):
        emission = self._reward_for_epoch(e)
        carry = int(self.db.get_meta("carry"))
        fees = int(self.db.get_meta("fee_pool"))
        pot = emission + carry + fees
        self.db.set_meta("carry", "0")
        self.db.set_meta("fee_pool", "0")

        miners = self.db.query(
            "SELECT miner, share_count FROM epoch_shares WHERE epoch_index=?",
            (e,))
        active = [m["miner"] for m in miners]
        mempool = self.db.query(
            "SELECT txid,data_json FROM mempool ORDER BY ts LIMIT ?",
            (config.MEMPOOL_TX_PER_BLOCK,))
        checkpoint = (e % config.CHECKPOINT_EVERY_EPOCHS == 0)

        if not active:
            # nobody showed up: the whole pot (emission+carry+fees) rolls on
            self.db.set_meta("carry", str(pot))
            self.db.set_meta("epoch_cursor", str(e))
            return

        # ---- equal split among THIS epoch's miners -> pending_payouts ----
        # Batched liabilities: they become UTXOs only at threshold/batch flush.
        # This is the anti-dust fix — 1 PQB split 100k ways does NOT create
        # 100k UTXOs every 3 seconds.
        issued = int(self.db.get_meta("issued"))
        pay_pool = min(pot, max(0, config.MAX_MONEY - issued))
        leftover = pot - pay_pool
        if leftover > 0:
            self.db.set_meta("carry", str(leftover))
        each = pay_pool // len(active)
        rem = pay_pool - each * len(active)
        with self.db._lock:
            for j, m in enumerate(active):
                amt = each + (rem if j == 0 else 0)
                if amt <= 0:
                    continue
                self.db.conn.execute(
                    "INSERT INTO pending_payouts(miner,asset,amount,"
                    "last_epoch) VALUES(?,?,?,?) "
                    "ON CONFLICT(miner,asset) DO UPDATE SET "
                    "amount=amount+excluded.amount,"
                    "last_epoch=excluded.last_epoch",
                    (m, ASSET_PQB, amt, e))
            self.db.set_meta("issued", str(issued + pay_pool))
            self.db.conn.commit()

        # ---- flush: threshold or batch epoch -> real UTXOs ----
        flush = self._flush_payouts(e)
        produce = bool(flush) or bool(mempool) or checkpoint
        if not produce:
            self.db.set_meta("epoch_cursor", str(e))
            return
        self._produce_block(e, flush, [json.loads(t["data_json"])
                                       for t in mempool],
                            {"epoch_pot": pot, "epoch_miners": len(active)})
        if checkpoint:
            self.prune_blocks()
        self.db.set_meta("epoch_cursor", str(e))

    def prune_blocks(self, keep=None):
        """State-pruning: nodes only need the UTXO set + pending liabilities;
        old block rows are archival. Keeps last `keep` blocks (0=off)."""
        if keep is None:
            keep = admin.get_int_param(self.db, "prune_keep_blocks") \
                or config.PRUNE_KEEP_BLOCKS
        if keep <= 0:
            return {"ok": True, "pruned": 0}
        tip = int(self.db.get_meta("tip_height"))
        cutoff = tip - keep
        if cutoff <= 1:
            return {"ok": True, "pruned": 0}
        with self.db._lock:
            n = self.db.conn.execute(
                "DELETE FROM blocks WHERE height>0 AND height<?",
                (cutoff,)).rowcount
            m = 0
            if config.PRUNE_SPENT_UTXOS:
                m = self.db.conn.execute(
                    "DELETE FROM utxos WHERE spent=1").rowcount
            self.db.conn.commit()
        return {"ok": True, "pruned": n, "spent_utxos_pruned": m,
                "cutoff_height": cutoff}

    def _flush_payouts(self, epoch_index: int):
        """Return payouts ready to become UTXOs: over threshold, or all on a
        batch epoch (PAYOUT_BATCH_EPOCHS)."""
        threshold = admin.get_int_param(self.db, "payout_threshold") \
            or config.PAYOUT_THRESHOLD
        batch_due = (epoch_index % config.PAYOUT_BATCH_EPOCHS == 0)
        if batch_due:
            rows = self.db.query("SELECT * FROM pending_payouts")
        else:
            rows = self.db.query(
                "SELECT * FROM pending_payouts WHERE amount>=?", (threshold,))
        out = []
        with self.db._lock:
            for r in rows:
                out.append({"owner": r["miner"], "amount": r["amount"],
                            "asset": r["asset"]})
                self.db.conn.execute(
                    "DELETE FROM pending_payouts WHERE miner=? AND asset=?",
                    (r["miner"], r["asset"]))
            self.db.conn.commit()
        return out

    def _produce_block(self, epoch_index, payouts, txs, extra=None):
        tip_h = int(self.db.get_meta("tip_height"))
        tip = self.db.query_one("SELECT hash FROM blocks WHERE height=?",
                                (tip_h,))
        height = tip_h + 1
        w_start, w_end = self.epoch_window(epoch_index)
        coinbase = {
            "miner": "PQB-POW-POOL",
            "epoch": epoch_index,
            "window": [w_start, w_end],
            "payouts": payouts,
        }
        if extra:
            coinbase.update(extra)
        block = {
            "height": height,
            "epoch_index": epoch_index,
            "prev_hash": tip["hash"],
            "timestamp": int(time.time()),
            "coinbase": coinbase,
            "txs": [{"txid": crypto.txid_of(self._tx_sans_sigs(t)),
                     "data": t} for t in txs],
            "shares": self.db.query_one(
                "SELECT COUNT(*) c FROM epoch_shares WHERE epoch_index=?",
                (epoch_index,))["c"],
            "payouts": len(payouts),
            "reward": sum(p["amount"] for p in payouts),
            "version": 1,
        }
        block["hash"] = crypto.block_hash_of(block)

        with self.db._lock:
            self.db.conn.execute(
                "INSERT INTO blocks(height,hash,prev_hash,epoch_index,"
                "coinbase_json,data_json,timestamp) VALUES(?,?,?,?,?,?,?)",
                (height, block["hash"], block["prev_hash"], epoch_index,
                 json.dumps(coinbase), json.dumps(block),
                 block["timestamp"]))
            # payouts -> UTXOs
            for i, p in enumerate(payouts):
                txid = crypto.h3(crypto.canonical(
                    {"b": block["hash"], "o": i})).hex()
                self.db.conn.execute(
                    "INSERT INTO utxos(txid,vout,owner,amount,asset,height)"
                    " VALUES(?,?,?,?,?,?)",
                    (txid, 0, p["owner"], p["amount"], p["asset"], height))
            # confirm mempool txs
            for t in txs:
                txid = crypto.txid_of(self._tx_sans_sigs(t))
                self.db.conn.execute(
                    "INSERT INTO txs(txid,data_json,height,timestamp)"
                    " VALUES(?,?,?,?)",
                    (txid, json.dumps(t), height, block["timestamp"]))
                for j, o in enumerate(t.get("outputs", [])):
                    self.db.conn.execute(
                        "INSERT INTO utxos(txid,vout,owner,amount,asset,"
                        "height) VALUES(?,?,?,?,?,?)",
                        (txid, j, o["owner"], o["amount"],
                         o.get("asset", ASSET_PQB), height))
                self.db.conn.execute(
                    "DELETE FROM mempool WHERE txid=?", (txid,))
            self.db.set_meta("tip_height", str(height))
            # 'issued' is incremented at pending_payouts accrual time —
            # flushed UTXOs are already counted liabilities, not new issuance
            self.db.conn.commit()
        return block

    # ------------------------------------------------------------ queries
    def tip(self):
        h = int(self.db.get_meta("tip_height"))
        return self.db.query_one("SELECT * FROM blocks WHERE height=?", (h,))

    def stats(self):
        tip = self.tip()
        epoch = self.current_epoch()
        active = self.db.query_one(
            "SELECT COUNT(DISTINCT miner) c FROM epoch_shares WHERE epoch_index=?",
            (epoch,))["c"]
        return {
            "chain": config.CHAIN_NAME,
            "ticker": config.TICKER,
            "height": int(self.db.get_meta("tip_height")),
            "epoch": epoch,
            "epoch_active_miners": active,
            "tip_hash": tip["hash"] if tip else None,
            "issued": int(self.db.get_meta("issued")),
            "premine": int(self.db.get_meta("premine_issued")),
            "supply_cap": config.MAX_MONEY,
            "carry": int(self.db.get_meta("carry")),
            "fee_pool": int(self.db.get_meta("fee_pool")),
            "mempool": self.db.query_one("SELECT COUNT(*) c FROM mempool")["c"],
            "epoch_seconds": config.EPOCH_SECONDS,
            "consensus": "PoP-3s",
        }

    def balance(self, address: str, asset: str = ASSET_PQB) -> int:
        r = self.db.query_one(
            "SELECT COALESCE(SUM(amount),0) s FROM utxos "
            "WHERE owner=? AND asset=? AND spent=0",
            (address, asset))
        return r["s"]

    def utxos_of(self, address: str, asset: str = ASSET_PQB):
        return self.db.query(
            "SELECT txid,vout,amount,height FROM utxos "
            "WHERE owner=? AND asset=? AND spent=0", (address, asset))

    def stop(self):
        self._sched_stop.set()
