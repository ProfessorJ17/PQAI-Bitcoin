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
import os
import threading
import time

from . import admin, config, crypto
from .db import DB

ASSET_PQB = config.ASSET_PQB

# canonical base-unit string: no leading zeros, no sign, no decimals,
# no exponent, no whitespace — "0" or [1-9][0-9]* only
import re as _re
_AMOUNT_RE = _re.compile(r"^(0|[1-9][0-9]*)$")


def canon_key(block: dict):
    """Canonical fork-choice key for a block: higher is better.
    height -> epoch shares (participation weight) -> hash.
    Deterministic across all nodes given the same blocks."""
    return (int(block.get("height", -1)),
            int(block.get("shares") or 0),
            str(block.get("hash") or ""))


def canon_better(a: dict, b: dict) -> bool:
    return canon_key(a) > canon_key(b)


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
            self.db.set_meta("genesis_ts",
                             str(config.GENESIS_TS or int(time.time())))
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
                    vault = crypto.normalize_vault_addresses(
                        json.load(open(config.VAULT_PATH)))
                except Exception:
                    vault = {}
            # FAIR_LAUNCH: every coin enters via block rewards only —
            # genesis allocates zero (wallets still created so the named
            # accounts exist and can receive mining payouts).
            z = 0 if config.FAIR_LAUNCH else 1
            for name in config.GENESIS_ALLOCATIONS:
                # existence = the wallet record itself (post-fix records
                # carry no 'mnemonic' key — keying on it would regenerate
                # and orphan funds if genesis ever re-ran)
                if not isinstance(vault.get(name), dict) \
                        or not vault[name].get("secret_key"):
                    w = hd.wallet_from_mnemonic(
                        hd.generate_mnemonic(24), "", 0, crypto.VAULT_SIG)
                    # never persist the mnemonic/passphrase — the expanded
                    # secret_key is sufficient to sign and the phrase is
                    # redundant secret material at rest (write-only: no
                    # code path ever reads vault[..]['mnemonic'])
                    w.pop("mnemonic", None)
                    w.pop("passphrase", None)
                    vault[name] = w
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
                self.db.set_meta("genesis_hash", block["hash"])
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

    def _is_pristine_genesis(self) -> bool:
        """True only when the local chain holds NOTHING but its own
        self-created genesis: one block, zero txs, zero pending state.
        Anything more means real history exists and adoption is unsafe."""
        try:
            if int(self.db.get_meta("tip_height")) != 0:
                return False
            if self.db.query_one("SELECT COUNT(*) c FROM blocks")["c"] != 1:
                return False
            if self.db.query_one("SELECT COUNT(*) c FROM txs")["c"] != 0:
                return False
            if self.db.query_one(
                    "SELECT COUNT(*) c FROM mempool")["c"] != 0:
                return False
            if self.db.query_one(
                    "SELECT COUNT(*) c FROM pending_payouts")["c"] != 0:
                return False
            if self.db.query_one(
                    "SELECT COUNT(*) c FROM epoch_shares")["c"] != 0:
                return False
            return True
        except Exception:
            return False

    def _adopt_genesis(self, block: dict) -> dict:
        """Replace the pristine self-genesis with a peer's block-0 after
        full structural validation (same checks import_block applies).
        Genesis payouts are bounded by _validate_block_economics, so a
        malicious peer can claim at most MAX_MONEY per output — and the
        PQBIT_GENESIS_HASH pin, when set, rejects any other genesis."""
        if not isinstance(block, dict) or block.get("height") != 0:
            return {"ok": False, "error": "bad genesis"}
        if block.get("prev_hash") != "0" * 64:
            return {"ok": False, "error": "bad genesis prev"}
        sans = {k: v for k, v in block.items()
                if k not in ("hash", "producer")}
        if crypto.block_hash_of(sans) != block.get("hash"):
            return {"ok": False, "error": "bad block hash"}
        pin = os.environ.get("PQBIT_GENESIS_HASH") \
            or self.db.get_meta("genesis_pin_expected")
        if pin and block.get("hash") != pin:
            return {"ok": False, "error": "genesis hash mismatch"}
        err = self._validate_block_economics(block, 0)
        if err:
            return {"ok": False, "error": err}
        coinbase = block.get("coinbase") or {}
        payouts = coinbase.get("payouts") or []
        try:
            ts = int(block.get("timestamp") or time.time())
        except (TypeError, ValueError):
            ts = int(time.time())
        eidx = block.get("epoch_index", -1)
        if isinstance(eidx, bool) or not isinstance(eidx, int):
            eidx = -1
        pqb_total = sum(p["amount"] for p in payouts
                        if p.get("asset", ASSET_PQB) == ASSET_PQB)
        with self._lock, self.db._lock:
            conn = self.db.conn
            for t in ("blocks", "utxos", "txs", "mempool",
                      "pending_payouts", "epoch_shares"):
                conn.execute(f"DELETE FROM {t}")
            conn.execute(
                "INSERT INTO blocks(height,hash,prev_hash,epoch_index,"
                "coinbase_json,data_json,timestamp) "
                "VALUES(0,?,?,?,?,?,?)",
                (block["hash"], block["prev_hash"], eidx,
                 json.dumps(coinbase), json.dumps(block), ts))
            for i, p in enumerate(payouts):
                conn.execute(
                    "INSERT INTO utxos(txid,vout,owner,amount,asset,"
                    "height) VALUES(?,?,?,?,?,0)",
                    ("GENESIS", i,
                     crypto.canonical_address(p["owner"]) or p["owner"],
                     p["amount"],
                     p.get("asset", ASSET_PQB)))
            for k, v in (("genesis_hash", block["hash"]),
                         ("genesis_ts", str(ts)),
                         ("genesis_done", "1"),
                         ("premine_issued", str(pqb_total)),
                         ("issued", str(pqb_total)),
                         ("tip_height", "0"), ("epoch_cursor", "0"),
                         ("carry", "0"), ("fee_pool", "0")):
                conn.execute(
                    "INSERT INTO meta(key,value) VALUES(?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (k, v))
            conn.commit()
        return {"ok": True, "height": 0, "adopted": True}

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
        # canonical spelling — a QBC-aliased miner would otherwise flow
        # into pending_payouts/payout UTXOs verbatim and be unspendable
        miner = crypto.canonical_address(miner) or miner
        epoch = self.current_epoch()
        h = self._share_hash(epoch, miner, nonce)
        valid = h < self._share_target()
        if valid:
            # db._lock: the miner-cap COUNT and INSERT must be atomic —
            # concurrent submits could otherwise both pass the cap check
            with self.db._lock:
                # cap distinct miners per epoch — otherwise a botnet could
                # split every pot into hundreds of thousands of dust
                # pending_payouts -> UTXO-set bloat at flush time
                already = self.db.query_one(
                    "SELECT 1 x FROM epoch_shares "
                    "WHERE epoch_index=? AND miner=?", (epoch, miner))
                if not already:
                    cnt = self.db.query_one(
                        "SELECT COUNT(*) c FROM epoch_shares "
                        "WHERE epoch_index=?", (epoch,))["c"]
                    if cnt >= config.MAX_EPOCH_MINERS:
                        return {"ok": False,
                                "error": "epoch miner cap reached"}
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

    def _check_sig(self, sig: dict, msg: bytes):
        """Verify one signature candidate. Returns (signer_address, None)
        on success or (None, error) on failure. The sigset tag selects the
        scheme; unknown tags are REJECTED — never silently downgraded."""
        try:
            sigset_name = sig.get("sigset", "ML-DSA-65")
            sigset = crypto.sigset_cls(sigset_name)
            if sigset is None:
                return None, f"unknown sigset {sigset_name!r}"
            if len(sig.get("sig", "")) > config.MAX_SIG_HEX \
                    or len(sig.get("pubkey", "")) > config.MAX_PUBKEY_HEX:
                return None, "oversized signature material"
            pk_hex = sig.get("pubkey", "")
            if not crypto.verify(sigset, pk_hex, msg, sig.get("sig", "")):
                return None, "bad signature"
            return crypto.address_from_pubkey(bytes.fromhex(pk_hex)), None
        except Exception:
            return None, "signature error"

    def _evicted_tx_fee(self, txid: str, t) -> int:
        """PQB fee of a mempool tx being evicted, measured the way the
        conservation ledger sees it: PQB inputs minus PQB outputs that
        were counted in mempool_outputs (zero when unparseable — the
        ledger never counted its outputs either)."""
        tin = 0
        if isinstance(t, dict):
            for inp in t.get("inputs", []):
                r = self.db.query_one(
                    "SELECT amount FROM utxos WHERE txid=? AND vout=? "
                    "AND asset=?",
                    (inp.get("txid"), inp.get("vout"), ASSET_PQB))
                if r:
                    tin += int(r["amount"])
        else:
            for r in self.db.query(
                    "SELECT amount FROM utxos WHERE spent_by=? "
                    "AND asset=? AND spent=1", (txid, ASSET_PQB)):
                tin += int(r["amount"])
        tout = 0
        if isinstance(t, dict):
            tout = sum(int(o.get("amount", 0))
                       for o in t.get("outputs", [])
                       if o.get("asset", ASSET_PQB) == ASSET_PQB)
        return max(0, tin - tout)

    # ------------------------------------------------------------ txs
    def _tx_sans_sigs(self, tx: dict) -> dict:
        return {k: v for k, v in tx.items()
                if k not in ("signatures", "txid")}

    def accept_tx(self, tx: dict) -> dict:
        """Validate + enter mempool. Returns {ok, txid?, error?}.

        Validation, optimistic spend-marking, and mempool insertion happen
        in ONE transaction under the chain lock: two concurrent txs racing
        for the same UTXO can no longer both pass (the conditional
        `spent=0` UPDATE is the arbiter), and a crash can't leave a UTXO
        marked spent with no mempool entry (frozen funds)."""
        txid, res = self._validate_tx(tx)
        if txid is None:
            return {"ok": False, "error": res}
        fee = res
        # db._lock MUST be held too: db.execute()/set_meta() on other
        # threads share this same sqlite connection and commit()
        # unconditionally — without it they can commit our spend-marks
        # mid-transaction (frozen UTXOs) or split the atomic admit.
        with self._lock, self.db._lock:
            cnt = self.db.query_one(
                "SELECT COUNT(*) c FROM mempool")["c"]
            if cnt >= config.MAX_MEMPOOL_TX:
                return {"ok": False, "error": "mempool full"}
            try:
                for inp in tx.get("inputs", []):
                    cur = self.db.conn.execute(
                        "UPDATE utxos SET spent=1, spent_by=? "
                        "WHERE txid=? AND vout=? AND spent=0",
                        (txid, inp["txid"], inp["vout"]))
                    if cur.rowcount == 0:
                        self.db.conn.rollback()
                        return {"ok": False,
                                "error": "input already spent "
                                         "(mempool conflict)"}
                self.db.conn.execute(
                    "INSERT INTO mempool(txid,data_json,ts) "
                    "VALUES(?,?,?)",
                    (txid, json.dumps(tx), int(time.time())))
                self.db.conn.execute(
                    "INSERT INTO meta(key,value) VALUES('fee_pool',?) "
                    "ON CONFLICT(key) DO UPDATE SET "
                    "value=CAST(value AS INTEGER)+?",
                    (str(fee), fee))
                self.db.conn.commit()
            except Exception:
                self.db.conn.rollback()
                raise
        return {"ok": True, "txid": txid, "fee": fee}

    def _validate_tx(self, tx: dict, import_mode: bool = False):
        """Consensus checks shared by mempool admission and block import.
        Returns (txid, fee) or (None, error). No state mutation.

        import_mode=True is used by follower nodes applying a sealed block:
        inputs may already be optimistically spent BY THIS tx (mempool
        marking sets spent_by=txid before confirmation), and the
        mempool-duplicate check is skipped (the tx IS the mempool entry).
        """
        try:
            ins = tx.get("inputs") or []
            outs = tx.get("outputs") or []
            sigs = tx.get("signatures") or []
            if not ins or not outs:
                return None, "empty tx"
            if len(ins) > config.MAX_TX_INPUTS \
                    or len(outs) > config.MAX_TX_OUTPUTS:
                return None, "tx exceeds input/output bounds"
            if len(sigs) != len(ins):
                return None, "signature count mismatch"
            # payload-size caps: without these a "valid" tx could carry
            # megabytes of junk keys into txid/mempool/DB rows
            try:
                if len(json.dumps(tx)) > config.MAX_TX_BYTES:
                    return None, "tx too large"
            except Exception:
                return None, "tx not serializable"
            # optional chain binding: new clients embed "chain" inside the
            # signed payload, so a tx crafted for a sibling chain (testnet,
            # fork) can't replay here. Absent = legacy tx (still valid —
            # UTXO sets differ across chains anyway); present-but-wrong
            # is always rejected.
            if tx.get("chain") is not None \
                    and tx.get("chain") != config.CHAIN_ID:
                return None, "chain_id mismatch"
            # canonicalize legacy-prefix (QBC) output owners BEFORE the
            # txid is computed — the digest is identical but the stored
            # spelling must be the PQB canonical form or the UTXO can
            # never be spent (signer check emits PQB-prefixed addresses)
            for o in tx.get("outputs") or []:
                if isinstance(o, dict):
                    ca = crypto.canonical_address(o.get("owner"))
                    if ca:
                        o["owner"] = ca
            sans = self._tx_sans_sigs(tx)
            try:
                if len(crypto.canonical(sans)) > config.MAX_TX_SANS_BYTES:
                    return None, "tx payload too large"
            except Exception:
                return None, "tx not canonicalizable"
            txid = crypto.txid_of(sans)
            if tx.get("txid") and tx["txid"] != txid:
                return None, "txid mismatch"
            if self.db.query_one("SELECT txid FROM txs WHERE txid=?", (txid,)):
                return None, "duplicate txid"
            if not import_mode and self.db.query_one(
                    "SELECT txid FROM mempool WHERE txid=?", (txid,)):
                return None, "already in mempool"

            total_in = {}
            in_assets = set()
            seen_ins = set()
            for i, (inp, sig) in enumerate(zip(ins, sigs)):
                # CVE-2018-17144 class: the same UTXO listed twice would be
                # counted twice in total_in before the spent flag is set
                # (marking happens post-validation) -> unbacked outputs.
                in_key = (inp.get("txid"), inp.get("vout"))
                if in_key in seen_ins:
                    return None, f"duplicate input {i}"
                seen_ins.add(in_key)
                ut = self.db.query_one(
                    "SELECT * FROM utxos WHERE txid=? AND vout=?",
                    (inp["txid"], inp["vout"]))
                if not ut:
                    return None, f"input {i} missing"
                if ut["spent"]:
                    # import_mode: spent_by==txid means OUR optimistic
                    # mempool mark on this very tx — still valid.
                    if not (import_mode and ut.get("spent_by") == txid):
                        return None, f"input {i} missing/spent"
                if admin.is_frozen(self.db, ut["owner"]):
                    return None, f"input {i} owner is frozen"
                in_assets.add(ut["asset"])
                # signature must verify against the pubkey that owns the UTXO;
                # sigset tag lets vault (ML-DSA-87) and user (ML-DSA-65/44)
                # keys coexist — PQ param agility without hard forks
                msg = crypto.canonical({"tx": sans, "i": i})
                # Multisig: if the UTXO owner is a registered M-of-N script
                # address, ANY `threshold` valid signatures from the script's
                # signer set authorize the spend (primary sig + cosigners).
                # Otherwise the classic rule applies: the single signer must
                # BE the owner, and cosigner fields are rejected outright.
                ms = self.db.query_one(
                    "SELECT * FROM multisig_scripts WHERE address=?",
                    (ut["owner"],))
                cos = sig.get("cosigners") or []
                if ms is None and cos:
                    return None, f"cosigners on non-multisig input {i}"
                if len(cos) > config.MAX_COSIGNERS_PER_INPUT:
                    return None, "too many cosigners"
                if ms is not None:
                    need = int(ms["threshold"])
                    allowed = set(json.loads(ms["signer_addrs"]))
                    good = set()
                    for s in [sig] + list(cos):
                        sa, _err = self._check_sig(s, msg)
                        if sa is not None and sa in allowed:
                            good.add(sa)
                            if len(good) >= need:
                                break
                    if len(good) < need:
                        return None, (f"multisig input {i}: "
                                      f"{len(good)}/{need} valid signers")
                else:
                    sa, err = self._check_sig(sig, msg)
                    if sa is None:
                        return None, f"{err} on input {i}"
                    if sa != ut["owner"]:
                        return None, f"signer != owner on input {i}"
                key = (ut["asset"], ut["owner"])
                total_in[key] = total_in.get(key, 0) + ut["amount"]

            total_out = {}
            out_assets = set()
            fee = 0
            for o in outs:
                if not crypto.is_address(o["owner"]):
                    return None, "bad output address"
                if o.get("asset", ASSET_PQB) not in config.VALID_ASSETS:
                    return None, "unknown asset"
                if admin.is_frozen(self.db, o["owner"]):
                    return None, "output owner is frozen"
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
                        return None, "non-canonical amount string"
                    amt = int(raw_amt)
                elif isinstance(raw_amt, int) \
                        and not isinstance(raw_amt, bool):
                    amt = raw_amt
                else:
                    return None, "bad output amount"
                # DB_SAFE_MAX (not MAX_MONEY): amounts land in SQLite
                # INTEGER columns — an output above int64 range would
                # pass validation then crash block production and stall
                # settlement permanently
                if amt <= 0 or amt > config.DB_SAFE_MAX:
                    return None, "amount out of range"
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
                    return None, f"insufficient {asset}: {tin} < {tout}"
                if asset == ASSET_PQB:
                    fee = tin - tout
                elif tin != tout:
                    return None, f"{asset} must balance exactly"
            min_fee = admin.get_int_param(self.db, "min_tx_fee") \
                or config.MIN_TX_FEE
            # Fee exemption: a tx touching NO PQB (e.g. pure RHD burn to the
            # provably-unspendable burn address) cannot move money supply or
            # pay fees, so it passes free. PQB txs always pay.
            pqb_free = ASSET_PQB not in (in_assets | out_assets)
            if fee < min_fee and not pqb_free:
                return None, f"fee {fee} < min {min_fee}"

            return txid, fee
        except Exception as e:
            return None, f"tx error: {e}"

    # --------------------------------------------------------- settlement
    def _scheduler(self):
        while not self._sched_stop.is_set():
            try:
                self.settle_due()
            except Exception:
                # settlement failures must be LOUD — a swallowed error
                # here can strand issued liabilities or stall the cursor
                import traceback
                print("[chain] settle_due failed:\n"
                      + traceback.format_exc(), flush=True)
            self._sched_stop.wait(0.5)

    def settle_due(self):
        """Settle every epoch whose window has fully elapsed."""
        # Mesh mode: the writer lease is per-EPOCH — argmin over eligible
        # (writer-key-proven) alive nodes of SHA3(epoch|node_id). Only the
        # designated writer for epoch e may settle e; everyone else waits
        # for e's block via import_block. Non-writers return early —
        # their epoch state arrives inside imported blocks' coinbase.meta,
        # keeping economics identical.
        mesh = None
        if config.MESH:
            try:
                from .mesh import mesh as _mesh
                mesh = _mesh
                # wait for the first peer refresh before writing —
                # otherwise a rebooting node sees an empty peer table,
                # thinks it's alone, and forks the chain for ~2s
                if mesh._last_refresh == 0:
                    return int(self.db.get_meta("epoch_cursor"))
            except Exception:
                mesh = None   # mesh layer failure must not stall the
                              # chain — worst case is a fork, which
                              # canon_key resolves
        now = int(time.time())
        # Fast-forward provably-empty epochs (no shares were ever submitted
        # for them): their only effect is carry += emission + a one-time
        # fee_pool flush — pure arithmetic, no per-epoch commits. Without
        # this, a node that was offline for days takes hours to catch up.
        # Gate on being the writer for the NEXT unsettled epoch: the
        # mempool check inside is local state, so non-writers must not run.
        try:
            # 2s gossip slack: a share submitted at an epoch's last
            # instant may still be in flight to this node — skipping the
            # epoch now would diverge from a peer that received it.
            # Shares can't be submitted for past epochs, so the set is
            # final once the window closes.
            target = (now - 2 - self._genesis_ts()) \
                // config.EPOCH_SECONDS - 1
            cursor = int(self.db.get_meta("epoch_cursor"))
            if mesh is None or mesh.writer_for_epoch(cursor + 1) \
                    == mesh.NODE_ID:
                self.fast_forward(target)
        except Exception:
            pass
        while True:
            cursor = int(self.db.get_meta("epoch_cursor"))
            nxt = cursor + 1
            end = self._genesis_ts() + (nxt + 1) * config.EPOCH_SECONDS
            if end > now:
                return
            if mesh is not None:
                try:
                    if mesh.writer_for_epoch(nxt) != mesh.NODE_ID:
                        # another node owns this epoch — its settlement
                        # arrives via block import; do NOT skip ahead
                        return
                except Exception:
                    pass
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
            # mempool txs must reach _settle_one to confirm — never
            # fast-forward while the pool is non-empty
            mempool_pending = self.db.query_one(
                "SELECT 1 x FROM mempool LIMIT 1") is not None
            # find run of skippable epochs: no shares AND not a checkpoint
            # epoch (checkpoints must reach _settle_one to produce their
            # block — skipping them would stall the ledger on idle nets)
            while e <= upto_epoch and not self._epoch_has_shares(e) \
                    and (e % config.CHECKPOINT_EVERY_EPOCHS != 0) \
                    and not mempool_pending:
                e += 1
            last_empty = e - 1
            if last_empty <= cursor:
                return cursor
            carry = int(self.db.get_meta("carry"))
            fees = int(self.db.get_meta("fee_pool"))
            n = last_empty - cursor
            # emission may differ per epoch only via halvings/cap.
            # issued/tail-emission cannot change during a share-less run
            # (no payouts happen), so read them ONCE — a node catching
            # up after months offline would otherwise run one SQL query
            # per skipped epoch (~10M queries for a year of downtime).
            # Semantics must match _reward_for_epoch exactly.
            issued = int(self.db.get_meta("issued"))
            if issued >= config.MAX_MONEY:
                # post-cap: constant tail emission for every skipped epoch
                tail = admin.get_int_param(
                    self.db, "tail_emission_per_epoch")
                carry += tail * n + fees
            else:
                room = config.MAX_MONEY - issued
                halv = config.HALVING_INTERVAL_EPOCHS
                # reward is constant within each halving epoch — cache by
                # halvings index so a million-epoch skip is ~60 lookups
                r_cache = {}
                for ep in range(cursor + 1, last_empty + 1):
                    h = ep // halv
                    if h not in r_cache:
                        r = config.GENESIS_REWARD
                        if h < 60:
                            r >>= h
                        r_cache[h] = min(r, room)
                    carry += r_cache[h] \
                        + (fees if ep == cursor + 1 else 0)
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
        # carry/fee_pool are NOT zeroed here: the reset must commit in
        # the SAME transaction as the payouts/carry-write/epoch_cursor
        # advance below. Zeroing up-front meant a crash (watchdog
        # restart) stranded fees+carry in limbo — conservation diff —
        # and advancing the cursor late meant a crash after the payout
        # commit re-settled the epoch into a DOUBLE payout.

        # ORDER BY: the remainder unit goes to active[0] — without a
        # deterministic order, competing mesh writers could split the
        # pot differently and fork on a coin flip
        miners = self.db.query(
            "SELECT miner, share_count FROM epoch_shares WHERE epoch_index=?"
            " ORDER BY miner", (e,))
        active = [m["miner"] for m in miners]
        # Re-validate every candidate tx at block-production time and
        # enforce a consumed-input set across the block: admission-time
        # checks can be invalidated by reorgs (txs re-enter the mempool
        # unmarked) or by races that predated atomic accept_tx. A tx that
        # fails now, or double-spends an earlier tx in this same block,
        # is evicted — never confirmed.
        mempool_rows = self.db.query(
            "SELECT txid,data_json FROM mempool ORDER BY ts, txid LIMIT ?",
            (config.MEMPOOL_TX_PER_BLOCK,))
        mempool = []
        consumed = set()
        drop_ids = []
        evict_fee = 0
        confirmed_fee = 0
        for row in mempool_rows:
            try:
                t = json.loads(row["data_json"])
            except Exception:
                drop_ids.append(row["txid"])
                evict_fee += self._evicted_tx_fee(row["txid"], None)
                continue
            txid, fee_res = self._validate_tx(t, import_mode=True)
            dup = txid is not None and any(
                (i.get("txid"), i.get("vout")) in consumed
                for i in t.get("inputs", []))
            if txid is None or dup:
                drop_ids.append(row["txid"])
                evict_fee += self._evicted_tx_fee(row["txid"], t)
                continue
            mempool.append(t)
            confirmed_fee += int(fee_res or 0)
            for i in t.get("inputs", []):
                consumed.add((i.get("txid"), i.get("vout")))
        if drop_ids:
            # release this tx's optimistic spend marks so its inputs
            # aren't frozen forever, then evict it from the pool.
            # db._lock: the unspend + mempool-delete must commit
            # atomically vs concurrent db.execute() writers.
            with self.db._lock:
                for did in drop_ids:
                    self.db.conn.execute(
                        "UPDATE utxos SET spent=0, spent_by=NULL "
                        "WHERE spent_by=?", (did,))
                    self.db.conn.execute(
                        "DELETE FROM mempool WHERE txid=?", (did,))
                self.db.conn.commit()
        if evict_fee:
            # the evicted tx's fee was already folded into `pot` — back it
            # out or miners get paid a fee for a tx that never confirmed
            # and conservation drifts by the fee amount per eviction
            pot -= evict_fee
            fees = max(0, fees - evict_fee)
        # Deferred txs (mempool deeper than MEMPOOL_TX_PER_BLOCK) stay
        # pending — their fees are still owed, not earned. Exclude them
        # from this epoch's pot AND from the fee_pool decrement below,
        # or they'd be paid now AND again next epoch (double-count).
        deferred_fee = max(0, fees - confirmed_fee)
        if deferred_fee:
            pot -= deferred_fee
            fees = confirmed_fee
        checkpoint = (e % config.CHECKPOINT_EVERY_EPOCHS == 0)

        if not active:
            # nobody showed up: the whole pot (emission+carry+fees) rolls on
            # ...but checkpoint/mempool epochs still produce a block so the
            # ledger visibly advances and replicas receive fresh settlement
            # meta even when no miner showed up (spec: §4.3)
            # ONE commit for carry+fee_pool+cursor: a crash between the
            # old separate set_meta calls re-settled this epoch and
            # double-counted its emission into carry (inflation).
            with self.db._lock:
                for k, v in (("carry", str(pot)),
                             ("epoch_cursor", str(e))):
                    self.db.conn.execute(
                        "INSERT INTO meta(key,value) VALUES(?,?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (k, v))
                # fee_pool: decrement by confirmed+evicted fees, not the
                # whole snapshot — deferred txs keep their credit, and
                # evicted fees are destroyed (unbacked after input
                # restore). A fee admitted after our read belongs to the
                # next epoch and is preserved by the cur_fees re-read.
                cur_fees = int(self.db.get_meta("fee_pool"))
                self.db.conn.execute(
                    "INSERT INTO meta(key,value) VALUES('fee_pool',?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (str(max(0, cur_fees - confirmed_fee - evict_fee)),))
                self.db.conn.commit()
            if mempool or checkpoint:
                self._produce_block(
                    e, [], mempool,
                    {"epoch_pot": pot, "epoch_miners": 0})
            return

        # ---- equal split among THIS epoch's miners -> pending_payouts ----
        # Batched liabilities: they become UTXOs only at threshold/batch flush.
        # This is the anti-dust fix — 1 PQB split 100k ways does NOT create
        # 100k UTXOs every 3 seconds.
        issued = int(self.db.get_meta("issued"))
        # DB_SAFE_MAX cap: pay_pool becomes pending_payouts/UTXO amounts
        # in INTEGER columns — a revived dead chain could otherwise carry
        # a pot larger than int64 and crash every settlement attempt.
        # The excess simply stays in carry for future epochs.
        pay_pool = min(pot, max(0, config.MAX_MONEY - issued),
                       config.DB_SAFE_MAX)
        leftover = pot - pay_pool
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
            # fees recycled through the pot are NOT new issuance — they
            # were already counted in `issued` when first created. Only
            # emission+carry (genuinely new value) grows supply, or
            # conservation drifts upward by the cumulative fee volume.
            recycled = min(fees, pay_pool)
            # ALL settlement state in ONE commit: payouts, issued, the
            # carry/fee_pool reset AND epoch_cursor. Previously the
            # cursor advanced only after _produce_block — a crash in
            # that window re-settled the epoch and paid every miner a
            # SECOND time (pending_payouts accumulate on conflict).
            cur_fees = int(self.db.get_meta("fee_pool"))
            for k, v in (("issued", str(issued + pay_pool - recycled)),
                         ("carry", str(leftover)),
                         # fee_pool loses exactly the fees of txs that
                         # LEFT the mempool: confirmed (paid via pot)
                         # and evicted (unbacked — inputs restored, fee
                         # destroyed). Deferred txs keep their fee
                         # credit for next epoch.
                         ("fee_pool", str(max(
                             0, cur_fees - confirmed_fee - evict_fee))),
                         ("epoch_cursor", str(e))):
                self.db.conn.execute(
                    "INSERT INTO meta(key,value) VALUES(?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (k, v))
            self.db.conn.commit()

        # ---- flush: threshold or batch epoch -> real UTXOs ----
        pending_rows = self._flush_payouts(e)
        flush = [{"owner": r["miner"], "amount": r["amount"],
                  "asset": r["asset"]} for r in pending_rows]
        produce = bool(flush) or bool(mempool) or checkpoint
        if not produce:
            return
        self._produce_block(e, flush, mempool,
                            {"epoch_pot": pot, "epoch_miners": len(active)},
                            pending_rows=pending_rows)
        if checkpoint:
            self.prune_blocks()
        # epoch_shares rows are only needed for recent stats/history —
        # prune anything older than ~4h so the table can't grow forever
        if e % 100 == 0:
            self.db.execute(
                "DELETE FROM epoch_shares WHERE epoch_index<?",
                (max(0, e - 5000),))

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
        """Return pending payout ROWS ready to become UTXOs: over
        threshold, or all on a batch epoch (PAYOUT_BATCH_EPOCHS).
        Does NOT delete — _produce_block removes them inside the same
        commit as the payout UTXOs, so a failed block can never orphan
        issued liabilities."""
        threshold = admin.get_int_param(self.db, "payout_threshold") \
            or config.PAYOUT_THRESHOLD
        batch_due = (epoch_index % config.PAYOUT_BATCH_EPOCHS == 0)
        # count-triggered full flush: pending rows accumulate across
        # epochs and MAX_BLOCK_PAYOUTS bounds both payouts AND the
        # committed meta list — flushing early keeps both under the cap
        # (see PAYOUT_FLUSH_COUNT). Same economics as a batch flush,
        # just sooner.
        cnt = self.db.query_one(
            "SELECT COUNT(*) c FROM pending_payouts")["c"]
        if batch_due or cnt >= config.PAYOUT_FLUSH_COUNT:
            return self.db.query(
                "SELECT * FROM pending_payouts ORDER BY miner, asset")
        return self.db.query(
            "SELECT * FROM pending_payouts WHERE amount>=?"
            " ORDER BY miner, asset", (threshold,))

    def _produce_block(self, epoch_index, payouts, txs, extra=None,
                       pending_rows=None):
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
        # P2P: commit the post-settlement ledger state into the block so
        # follower nodes can reconstruct IDENTICAL state (issued/carry/
        # pending liabilities/param overrides/freeze set) — all bound by
        # the block hash, so a peer can't silently rewrite economics.
        # The snapshot must EXCLUDE liabilities flushed into THIS block's
        # payout UTXOs (deleted in the same commit) — including them would
        # double-count on followers that apply meta verbatim.
        coinbase["meta"] = self._settlement_snapshot(
            epoch_index, pending_rows)
        # tx_root commits to every txid in the block (SPV inclusion proofs).
        # Payout pseudo-txids are excluded — they commit to the block hash
        # itself, so they can't be leaves without a circular dependency.
        leaves = [crypto.txid_of(self._tx_sans_sigs(t)) for t in txs]
        block = {
            "height": height,
            "epoch_index": epoch_index,
            "prev_hash": tip["hash"],
            "timestamp": int(time.time()),
            "coinbase": coinbase,
            "txs": [{"txid": crypto.txid_of(self._tx_sans_sigs(t)),
                     "data": t} for t in txs],
            "tx_root": crypto.merkle_root(leaves) if leaves else "",
            "shares": self.db.query_one(
                "SELECT COUNT(*) c FROM epoch_shares WHERE epoch_index=?",
                (epoch_index,))["c"],
            "payouts": len(payouts),
            "reward": sum(p["amount"] for p in payouts),
            "version": 2,
        }
        block["hash"] = crypto.block_hash_of(block)
        producer = self._sign_block(block)
        if producer:
            # producer sig is EXCLUDED from the block hash (same pattern
            # as tx signatures) — it authenticates the payload, it does
            # not commit to itself
            block["producer"] = producer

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
                    (txid, 0,
                     crypto.canonical_address(p["owner"]) or p["owner"],
                     p["amount"], p["asset"], height))
            # flushed liabilities leave pending_payouts in the SAME commit
            # as their UTXOs — a crash between them can't burn issued coins
            for r in pending_rows or []:
                self.db.conn.execute(
                    "DELETE FROM pending_payouts WHERE miner=? AND asset=?",
                    (r["miner"], r["asset"]))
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

    def _local_writer_keys(self):
        """This node's block-signing keys, filtered to the authorized
        writer set. Empty set = dev mode (no producer auth)."""
        try:
            from . import admin_send
            auth = config.WRITER_PUBKEYS
            if not auth:
                return []
            return [w for w in admin_send.writer_keys()
                    if str(w.get("public_key", "")).lower() in auth]
        except Exception:
            return []

    def _sign_block(self, block: dict):
        """Producer authentication: ML-DSA signature(s) over the block
        hash from local writer keys in genesis_vault.json.

        Format: legacy {sigset,pubkey,sig} when this node holds exactly
        one authorized key and threshold==1 (byte-identical to the
        original scheme); otherwise {scheme:'m-of-n', sigs:[...]} carrying
        one signature per local writer key. Returns None when no writer
        key exists (dev/single-node)."""
        try:
            keys = self._local_writer_keys()
            if not keys:
                return None
            msg = bytes.fromhex(block["hash"])
            sigs = []
            for w in keys:
                sname = w.get("sigset", "ML-DSA-87")
                cls = crypto.sigset_cls(sname)
                if cls is None or not w.get("secret_key"):
                    continue
                sigs.append({"sigset": sname,
                             "pubkey": w["public_key"],
                             "sig": crypto.sign(cls, w["secret_key"], msg)})
            if not sigs:
                return None
            if len(sigs) == 1 and config.WRITER_THRESHOLD <= 1:
                s = sigs[0]
                return {"sigset": s["sigset"], "pubkey": s["pubkey"],
                        "sig": s["sig"]}
            return {"scheme": "m-of-n", "sigs": sigs}
        except Exception:
            return None

    def _valid_writer_sig_count(self, prod: dict, msg: bytes) -> int:
        """Count DISTINCT authorized writer keys with a valid signature
        in an m-of-n producer field. Dedup by pubkey — one key's sig can
        never count twice toward the threshold."""
        sigs = prod.get("sigs")
        if not isinstance(sigs, list):
            return 0
        auth = config.WRITER_PUBKEYS
        seen = set()
        good = 0
        for s in sigs[:32]:                # bound verify cost
            if not isinstance(s, dict):
                continue
            pk = str(s.get("pubkey", "")).lower()
            if pk not in auth or pk in seen:
                continue
            cls = crypto.sigset_cls(s.get("sigset"))
            if cls is None:
                continue
            try:
                if crypto.verify(cls, s.get("pubkey"), msg,
                                 s.get("sig") or ""):
                    seen.add(pk)
                    good += 1
            except Exception:
                continue
        return good

    def _verify_block_producer(self, block: dict, height: int = 0):
        """Check a block's producer authentication against the configured
        writer set/threshold. Only enforced at heights >= WRITER_SIG_FROM
        when an authorized writer pubkey is configured — earlier blocks
        predate the feature.

        threshold<=1: legacy single-sig OR m-of-n with >=1 valid sig.
        threshold>1 : m-of-n REQUIRED with >=threshold distinct valid
        signatures (a single-key compromise can no longer forge blocks)."""
        if not config.WRITER_PUBKEYS or height < config.WRITER_SIG_FROM:
            return None
        prod = block.get("producer")
        if not isinstance(prod, dict):
            return "missing producer signature"
        try:
            msg = bytes.fromhex(block["hash"])
        except Exception:
            return "bad block hash"
        if prod.get("scheme") == "m-of-n" or "sigs" in prod:
            need = config.WRITER_THRESHOLD
            good = self._valid_writer_sig_count(prod, msg)
            if good < need:
                return (f"producer sigs {good}/{need} below "
                        f"threshold {need}")
            return None
        # legacy single-signer format
        if config.WRITER_THRESHOLD > 1:
            return "m-of-n producer signatures required"
        if str(prod.get("pubkey", "")).lower() \
                not in config.WRITER_PUBKEYS:
            return "producer key mismatch"
        if prod.get("sigset") != config.WRITER_SIGSET:
            return "producer sigset mismatch"
        cls = crypto.sigset_cls(prod.get("sigset"))
        if cls is None:
            return "bad producer sigset"
        if not crypto.verify(cls, prod.get("pubkey"), msg,
                             prod.get("sig") or ""):
            return "bad producer signature"
        return None

    # ------------------------------------------------------------ P2P sync
    @staticmethod
    def _clean_meta_params(raw):
        """Keep only admin-editable params whose values parse and range-
        check. A hostile/buggy writer can't inject garbage that crashes
        get_int_param() or smuggle unknown keys into settings."""
        out = {}
        if not isinstance(raw, dict):
            return out
        for k, v in raw.items():
            if k not in admin.EDITABLE_PARAMS:
                continue
            lo, hi, typ = admin.EDITABLE_PARAMS[k]
            try:
                if typ == "sigset_choice":
                    sv = str(v)
                    if sv not in crypto.SIGSETS:
                        continue
                    out[k] = sv
                    continue
                vv = typ(v)
            except Exception:
                continue
            if lo is not None and not (lo <= vv <= hi):
                continue
            out[k] = vv
        return out

    def _validate_block_economics(self, block: dict, h: int):
        """Structural validation of everything import_block applies
        verbatim: coinbase payouts, settlement meta, pending liabilities.
        The block hash binds these fields, but nothing stops a malicious
        mesh peer from serving a self-consistent forged chain — bounds,
        types, and address checks cap the blast radius. Returns error or
        None."""
        coinbase = block.get("coinbase") or {}
        payouts = coinbase.get("payouts") or []
        if not isinstance(payouts, list) \
                or len(payouts) > config.MAX_BLOCK_PAYOUTS:
            return "bad coinbase payouts"
        for p in payouts:
            if not isinstance(p, dict):
                return "bad payout entry"
            if not crypto.is_address(str(p.get("owner", ""))):
                return "payout owner not an address"
            amt = p.get("amount")
            if isinstance(amt, bool) or not isinstance(amt, int) \
                    or amt <= 0 or amt > config.DB_SAFE_MAX:
                return "payout amount out of range"
            if p.get("asset", ASSET_PQB) not in config.VALID_ASSETS:
                return "payout asset invalid"
        # aggregate bound — per-entry caps alone allow MAX_BLOCK_PAYOUTS
        # × MAX_MONEY of minted value; genesis has no producer signature
        # so this sum is the only supply cap it faces
        pay_totals = {}
        for p in payouts:
            a = p.get("asset", ASSET_PQB)
            pay_totals[a] = pay_totals.get(a, 0) + p["amount"]
        pay_cap = config.MAX_MONEY if h == 0 else config.MAX_MONEY * 4
        for a, tot in pay_totals.items():
            if tot > pay_cap:
                return "payout total exceeds supply cap"
        meta = coinbase.get("meta")
        if h > 0:
            if not isinstance(meta, dict):
                return "block missing settlement meta"
            for k in ("issued", "carry", "fee_pool", "epoch_cursor"):
                v = meta.get(k)
                if isinstance(v, bool) or not isinstance(v, int) \
                        or v < 0 or v > config.MAX_MONEY * 4:
                    return f"settlement meta '{k}' out of range"
            pp = meta.get("pending_payouts") or []
            if not isinstance(pp, list) \
                    or len(pp) > config.MAX_BLOCK_PAYOUTS:
                return "bad pending_payouts"
            for r in pp:
                if not isinstance(r, dict) \
                        or not crypto.is_address(str(r.get("miner", ""))):
                    return "pending payout miner invalid"
                amt = r.get("amount")
                if isinstance(amt, bool) or not isinstance(amt, int) \
                        or amt <= 0 or amt > config.DB_SAFE_MAX:
                    return "pending payout amount invalid"
                if r.get("asset", ASSET_PQB) not in config.VALID_ASSETS:
                    return "pending payout asset invalid"
            pp_totals = {}
            for r in pp:
                a = r.get("asset", ASSET_PQB)
                pp_totals[a] = pp_totals.get(a, 0) + r["amount"]
            for a, tot in pp_totals.items():
                if tot > config.MAX_MONEY * 4:
                    return "pending payout total exceeds supply cap"
            em = meta.get("epoch_miners") or []
            if not isinstance(em, list) \
                    or len(em) > config.MAX_BLOCK_PAYOUTS:
                return "bad epoch_miners"
            for m in em:
                if not isinstance(m, dict) \
                        or not isinstance(m.get("miner"), str) \
                        or not (0 < len(m["miner"]) < 200):
                    return "epoch miner entry invalid"
                sc = m.get("share_count", 0)
                if isinstance(sc, bool) or not isinstance(sc, int) \
                        or sc < 0 or sc > 1_000_000_000:
                    return "share_count invalid"
            fr = meta.get("frozen") or []
            if not isinstance(fr, list):
                return "bad frozen list"
            for a in fr:
                if not crypto.is_address(str(a)):
                    return "frozen entry not an address"
        # tx_root must commit to the tx set when present — otherwise
        # SPV/txproof verifiers can be fed a root that doesn't match
        txs = block.get("txs") or []
        tx_root = block.get("tx_root")
        if tx_root is not None and tx_root != "" :
            leaves = []
            for e in txs:
                t = e.get("data") if isinstance(e, dict) else e
                try:
                    leaves.append(crypto.txid_of(self._tx_sans_sigs(t)))
                except Exception:
                    return "tx entry unhashable"
            if crypto.merkle_root(leaves) != tx_root:
                return "tx_root mismatch"
        return None

    def _settlement_snapshot(self, epoch_index: int,
                             flushed_rows=None) -> dict:
        """Full ledger-economics state committed into each new block's
        coinbase.meta — followers apply it verbatim (hash-bound).
        flushed_rows: pending_payouts rows being converted to UTXOs in
        THIS block — excluded so followers don't double-count them."""
        flushed = {(r["miner"], r["asset"]) for r in flushed_rows or []}
        params = {}
        for k in admin.EDITABLE_PARAMS:
            v = self.db.get_setting(f"param:{k}")
            if v is not None:
                params[k] = v
        frozen = [r["key"].split(":", 1)[1] for r in self.db.query(
            "SELECT key FROM settings WHERE key LIKE 'frozen:%' "
            "AND value='1'")]
        return {
            "issued": int(self.db.get_meta("issued")),
            "carry": int(self.db.get_meta("carry")),
            "fee_pool": int(self.db.get_meta("fee_pool")),
            "epoch_cursor": epoch_index,
            "pending_payouts": [
                r for r in self.db.query(
                    "SELECT miner,asset,amount,last_epoch "
                    "FROM pending_payouts")
                if (r["miner"], r["asset"]) not in flushed],
            "epoch_miners": self.db.query(
                "SELECT miner,share_count FROM epoch_shares "
                "WHERE epoch_index=?", (epoch_index,)),
            "params": params,
            "frozen": frozen,
        }

    def import_block(self, block: dict) -> dict:
        """Apply a block produced by the authoritative primary (follower).

        Verifies: sequential height, prev_hash linkage, block hash
        recomputation, every tx's signatures/UTXO/conservation rules, and
        coinbase payout structure. Settlement economics (issued/carry/
        pending payouts/params/frozen) are taken from coinbase.meta —
        committed by the block hash, so they cannot be altered in transit.
        All-or-nothing: any failure rolls the whole block back.
        """
        if not isinstance(block, dict):
            return {"ok": False, "error": "bad block"}
        try:
            # db._lock for the whole import: the all-or-nothing block
            # transaction below shares the connection with db.execute()
            # callers — an outside commit() mid-import would split it.
            with self._lock, self.db._lock:
                h = block.get("height")
                if not isinstance(h, int) or h < 0:
                    return {"ok": False, "error": "bad height"}
                tip_h = int(self.db.get_meta("tip_height"))
                if h <= tip_h:
                    # already have this height — same hash = duplicate,
                    # different hash = competing fork (caller reorgs)
                    row = self.db.query_one(
                        "SELECT hash FROM blocks WHERE height=?", (h,))
                    if row and row["hash"] == block.get("hash"):
                        return {"ok": True, "height": h,
                                "duplicate": True}
                    # pristine self-genesis adoption: a fresh node that
                    # booted without a snapshot holds only its OWN
                    # (different) genesis — vault mnemonics are random
                    # per install, so hashes always differ. If the local
                    # chain is still pristine, swap in the peer's
                    # validated genesis so block-sync can proceed.
                    # Trust level == snapshot bootstrap, but only the
                    # genesis block itself is taken on faith; every
                    # later block is fully verified.
                    if h == 0 and tip_h == 0 \
                            and self._is_pristine_genesis():
                        return self._adopt_genesis(block)
                    return {"ok": False, "error": "fork_conflict",
                            "height": h}
                if h != tip_h + 1:
                    return {"ok": False,
                            "error": f"expected height {tip_h + 1}, "
                                     f"got {h}"}
                if h == 0:
                    if block.get("prev_hash") != "0" * 64:
                        return {"ok": False, "error": "bad genesis prev"}
                else:
                    tip = self.db.query_one(
                        "SELECT hash FROM blocks WHERE height=?", (tip_h,))
                    if not tip or block.get("prev_hash") != tip["hash"]:
                        return {"ok": False, "error": "prev_hash mismatch"}
                sans = {k: v for k, v in block.items()
                        if k not in ("hash", "producer")}
                if crypto.block_hash_of(sans) != block.get("hash"):
                    return {"ok": False, "error": "bad block hash"}
                # writer auth: above the activation height a block must
                # be signed by the configured node key — PoP shares are
                # not PoW, so this is what stops a peer feeding a forged
                # (but structurally valid) chain to followers
                if config.WRITER_PUBKEYS and h > 0 \
                        and h >= config.WRITER_SIG_FROM:
                    perr = self._verify_block_producer(block, h)
                    if perr:
                        return {"ok": False, "error": perr}
                # genesis pin: once known (local genesis, snapshot meta,
                # or PQBIT_GENESIS_HASH env), a peer can never feed a
                # different genesis — premine amounts are unbounded by
                # any PoW, so this is the only thing standing between a
                # malicious first-peer and arbitrary mint
                if h == 0:
                    pin = os.environ.get("PQBIT_GENESIS_HASH") \
                        or self.db.get_meta("genesis_hash")
                    if pin and block.get("hash") != pin:
                        return {"ok": False,
                                "error": "genesis hash mismatch"}
                econ_err = self._validate_block_economics(block, h)
                if econ_err:
                    return {"ok": False, "error": econ_err}
                ts = int(block.get("timestamp") or time.time())
                coinbase = block.get("coinbase") or {}
                payouts = coinbase.get("payouts") or []

                conn = self.db.conn

                def _setmeta(k, v):
                    # direct write — set_meta() would commit mid-block and
                    # break the all-or-nothing transaction
                    conn.execute(
                        "INSERT INTO meta(key,value) VALUES(?,?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (k, str(v)))

                try:
                    if h == 0:
                        # genesis: payouts -> GENESIS utxos, derive meta
                        for i, p in enumerate(payouts):
                            conn.execute(
                                "INSERT INTO utxos(txid,vout,owner,amount,"
                                "asset,height) VALUES(?,?,?,?,?,0)",
                                ("GENESIS", i, p["owner"], p["amount"],
                                 p.get("asset", ASSET_PQB)))
                        pqb_total = sum(p["amount"] for p in payouts
                                        if p.get("asset", ASSET_PQB) == ASSET_PQB)
                        _setmeta("genesis_ts", ts)
                        _setmeta("genesis_done", "1")
                        _setmeta("premine_issued", pqb_total)
                        _setmeta("issued", pqb_total)
                        _setmeta("carry", "0")
                        _setmeta("fee_pool", "0")
                        _setmeta("epoch_cursor", "0")
                    else:
                        meta = coinbase.get("meta")
                        if not isinstance(meta, dict):
                            return {"ok": False,
                                    "error": "block missing settlement "
                                             "meta — resync from snapshot"}
                        # apply consensus params + freeze set FIRST — tx
                        # validation below resolves min_tx_fee/is_frozen
                        # against the producer's committed values. Params
                        # are sanitized: unknown keys and out-of-range
                        # values are dropped, never written raw.
                        clean_params = self._clean_meta_params(
                            meta.get("params"))
                        for k in admin.EDITABLE_PARAMS:
                            pv = clean_params.get(k)
                            conn.execute(
                                "DELETE FROM settings WHERE key=?",
                                (f"param:{k}",))
                            if pv is not None:
                                conn.execute(
                                    "INSERT INTO settings(key,value) "
                                    "VALUES(?,?)", (f"param:{k}", str(pv)))
                        conn.execute(
                            "DELETE FROM settings WHERE key LIKE 'frozen:%'")
                        for a in meta.get("frozen") or []:
                            conn.execute(
                                "INSERT INTO settings(key,value) "
                                "VALUES(?,?)",
                                (f"frozen:{crypto.canonical_address(a) or a}",
                                 "1"))
                        # payout UTXOs (same deterministic txids as producer)
                        for i, p in enumerate(payouts):
                            ptx = crypto.h3(crypto.canonical(
                                {"b": block["hash"], "o": i})).hex()
                            conn.execute(
                                "INSERT INTO utxos(txid,vout,owner,amount,"
                                "asset,height) VALUES(?,?,?,?,?,?)",
                                (ptx, 0,
                                 crypto.canonical_address(p["owner"])
                                 or p["owner"],
                                 p["amount"],
                                 p.get("asset", ASSET_PQB), h))
                        # confirm txs: validate against evolving UTXO set,
                        # then write — all inside this transaction
                        for entry in block.get("txs") or []:
                            t = entry.get("data") if isinstance(entry, dict) \
                                else entry
                            txid, res = self._validate_tx(t,
                                                         import_mode=True)
                            if txid is None:
                                return {"ok": False,
                                        "error": f"block tx invalid: {res}"}
                            conn.execute(
                                "INSERT INTO txs(txid,data_json,height,"
                                "timestamp) VALUES(?,?,?,?)",
                                (txid, json.dumps(t), h, ts))
                            for j, o in enumerate(t.get("outputs", [])):
                                conn.execute(
                                    "INSERT INTO utxos(txid,vout,owner,"
                                    "amount,asset,height) VALUES(?,?,?,?,?,?)",
                                    (txid, j, o["owner"], o["amount"],
                                     o.get("asset", ASSET_PQB), h))
                            for inp in t.get("inputs", []):
                                conn.execute(
                                    "UPDATE utxos SET spent=1, spent_by=? "
                                    "WHERE txid=? AND vout=?",
                                    (txid, inp["txid"], inp["vout"]))
                            conn.execute(
                                "DELETE FROM mempool WHERE txid=?", (txid,))
                        # settlement economics — verbatim from committed meta
                        _setmeta("issued", meta["issued"])
                        _setmeta("carry", meta["carry"])
                        _setmeta("fee_pool", meta["fee_pool"])
                        _setmeta("epoch_cursor", meta["epoch_cursor"])
                        conn.execute("DELETE FROM pending_payouts")
                        for r in meta.get("pending_payouts") or []:
                            conn.execute(
                                "INSERT INTO pending_payouts(miner,asset,"
                                "amount,last_epoch) VALUES(?,?,?,?)",
                                (crypto.canonical_address(r["miner"])
                                 or r["miner"],
                                 r.get("asset", ASSET_PQB),
                                 r["amount"], r.get("last_epoch", h)))

                    conn.execute(
                        "INSERT INTO blocks(height,hash,prev_hash,"
                        "epoch_index,coinbase_json,data_json,timestamp) "
                        "VALUES(?,?,?,?,?,?,?)",
                        (h, block["hash"], block.get("prev_hash", ""),
                         block.get("epoch_index", -1),
                         json.dumps(coinbase), json.dumps(block), ts))
                    _setmeta("tip_height", h)
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
            return {"ok": True, "height": h, "hash": block["hash"]}
        except Exception as e:
            return {"ok": False, "error": f"import error: {e}"}

    # ------------------------------------------------------------ reorg
    def reorg_to(self, fork_height: int) -> dict:
        """Roll back every block above fork_height and restore the exact
        settlement state committed in that block's coinbase.meta.

        Used when a peer's chain wins fork choice (mesh mode). All-or-
        nothing inside one transaction. Rolled-back confirmed txs return
        to the mempool so they can confirm on the winning fork.
        """
        try:
            # db._lock: rollback + state restore is one transaction on
            # the shared connection — same split-commit hazard as import.
            with self._lock, self.db._lock:
                tip_h = int(self.db.get_meta("tip_height"))
                if not isinstance(fork_height, int) or fork_height < 0:
                    return {"ok": False, "error": "bad fork height"}
                if fork_height >= tip_h:
                    return {"ok": True, "rolled": 0}
                conn = self.db.conn
                txrows = conn.execute(
                    "SELECT txid,data_json FROM txs WHERE height>?",
                    (fork_height,)).fetchall()
                # unspend inputs of every rolled-back tx FIRST
                for r in txrows:
                    try:
                        t = json.loads(r["data_json"])
                    except Exception:
                        continue
                    for inp in t.get("inputs", []):
                        conn.execute(
                            "UPDATE utxos SET spent=0, spent_by=NULL "
                            "WHERE txid=? AND vout=?",
                            (inp.get("txid"), inp.get("vout")))
                # remove everything the rolled-back blocks created
                conn.execute("DELETE FROM utxos WHERE height>?",
                             (fork_height,))
                conn.execute("DELETE FROM txs WHERE height>?",
                             (fork_height,))
                conn.execute("DELETE FROM blocks WHERE height>?",
                             (fork_height,))
                # restore settlement state committed at the fork point
                if fork_height > 0:
                    fblk = conn.execute(
                        "SELECT coinbase_json FROM blocks WHERE height=?",
                        (fork_height,)).fetchone()
                    meta = {}
                    if fblk:
                        try:
                            meta = (json.loads(fblk["coinbase_json"])
                                    .get("meta") or {})
                        except Exception:
                            meta = {}
                    if not meta:
                        conn.rollback()
                        return {"ok": False,
                                "error": "fork block lacks settlement "
                                         "meta — cannot reorg safely"}
                    clean_params = self._clean_meta_params(
                        meta.get("params"))
                    for k in admin.EDITABLE_PARAMS:
                        pv = clean_params.get(k)
                        conn.execute(
                            "DELETE FROM settings WHERE key=?",
                            (f"param:{k}",))
                        if pv is not None:
                            conn.execute(
                                "INSERT INTO settings(key,value) "
                                "VALUES(?,?)", (f"param:{k}", str(pv)))
                    conn.execute(
                        "DELETE FROM settings WHERE key LIKE 'frozen:%'")
                    for a in meta.get("frozen") or []:
                        conn.execute(
                            "INSERT INTO settings(key,value) "
                            "VALUES(?,?)",
                            (f"frozen:{crypto.canonical_address(a) or a}",
                             "1"))
                    for k in ("issued", "carry", "fee_pool", "epoch_cursor"):
                        if meta.get(k) is not None:
                            conn.execute(
                                "INSERT INTO meta(key,value) VALUES(?,?) "
                                "ON CONFLICT(key) DO UPDATE SET "
                                "value=excluded.value",
                                (k, str(meta[k])))
                    conn.execute("DELETE FROM pending_payouts")
                    for r in meta.get("pending_payouts") or []:
                        conn.execute(
                            "INSERT INTO pending_payouts(miner,asset,"
                            "amount,last_epoch) VALUES(?,?,?,?)",
                            (crypto.canonical_address(r["miner"])
                             or r["miner"],
                             r.get("asset", ASSET_PQB),
                             r["amount"], r.get("last_epoch", fork_height)))
                else:
                    # genesis fork point: premine state, empty liabilities
                    conn.execute(
                        "INSERT INTO meta(key,value) VALUES('issued',?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (self.db.get_meta("premine_issued") or "0",))
                    for k, v in (("carry", "0"), ("fee_pool", "0"),
                                 ("epoch_cursor", "0")):
                        conn.execute(
                            "INSERT INTO meta(key,value) VALUES(?,?) "
                            "ON CONFLICT(key) DO UPDATE SET "
                            "value=excluded.value", (k, v))
                    conn.execute("DELETE FROM pending_payouts")
                conn.execute(
                    "INSERT INTO meta(key,value) VALUES('tip_height',?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (str(fork_height),))
                # rolled-back txs re-enter the mempool for the new fork
                for r in txrows:
                    conn.execute(
                        "INSERT OR IGNORE INTO mempool(txid,data_json,ts) "
                        "VALUES(?,?,?)",
                        (r["txid"], r["data_json"], int(time.time())))
                # ...and their fees must re-enter fee_pool: the restored
                # snapshot value only covers txs that were STILL pending
                # at the fork point. Without this, the next settle would
                # decrement fee_pool by confirmed fees that were never
                # deposited — conservation drifts by the fee per tx.
                reorg_fee = 0
                for r in txrows:
                    try:
                        rt = json.loads(r["data_json"])
                    except Exception:
                        continue
                    reorg_fee += self._evicted_tx_fee(r["txid"], rt)
                if reorg_fee:
                    cur = conn.execute(
                        "SELECT value FROM meta WHERE key='fee_pool'"
                    ).fetchone()
                    conn.execute(
                        "INSERT INTO meta(key,value) VALUES('fee_pool',?) "
                        "ON CONFLICT(key) DO UPDATE SET "
                        "value=excluded.value",
                        (str((int(cur["value"]) if cur else 0)
                             + reorg_fee),))
                conn.commit()
            return {"ok": True, "rolled": tip_h - fork_height,
                    "tip_height": fork_height}
        except Exception as e:
            return {"ok": False, "error": f"reorg error: {e}"}

    # ------------------------------------------------------------ audit
    def verify_integrity(self) -> dict:
        """Independent chain audit — anyone can run this against any node.

        Checks, in order:
          1. every stored block's hash recomputes from its canonical payload
          2. prev_hash linkage is unbroken from genesis to tip
          3. supply conservation: issued == unspent PQB UTXOs
             + pending payouts + unspent fee pool + mempool tx outputs
             (spent rows are excluded — their value lives on as outputs
             plus the fee, which sits in fee_pool until the next pot;
             mempool outputs materialize as UTXOs only at confirmation)
          4. epoch cursor hasn't run past wall-clock epochs
        Does NOT replay signatures (that's import_block's job per block);
        this catches DB corruption, truncation, and state tampering.
        """
        checks = {}
        rows = self.db.query(
            "SELECT height,hash,prev_hash,data_json FROM blocks "
            "ORDER BY height")
        ok = True
        prev = None
        for i, r in enumerate(rows):
            try:
                d = json.loads(r["data_json"])
            except Exception:
                return {"ok": False, "error": f"block {r['height']} "
                        "unparseable"}
            sans = {k: v for k, v in d.items()
                    if k not in ("hash", "producer")}
            if crypto.block_hash_of(sans) != r["hash"]:
                return {"ok": False,
                        "error": f"block {r['height']} hash mismatch"}
            if r["height"] == 0:
                if r["prev_hash"] != "0" * 64:
                    return {"ok": False, "error": "genesis prev bad"}
            elif prev is not None and r["prev_hash"] != prev:
                return {"ok": False,
                        "error": f"block {r['height']} broken linkage"}
            prev = r["hash"]
        checks["blocks_verified"] = len(rows)

        tip_h = int(self.db.get_meta("tip_height"))
        tip = self.db.query_one(
            "SELECT hash FROM blocks WHERE height=?", (tip_h,))
        checks["tip_height"] = tip_h
        checks["tip_ok"] = bool(tip)

        issued = int(self.db.get_meta("issued"))
        utxo_sum = self.db.query_one(
            "SELECT COALESCE(SUM(amount),0) s FROM utxos "
            "WHERE asset=? AND spent=0", (ASSET_PQB,))["s"]
        pend_sum = self.db.query_one(
            "SELECT COALESCE(SUM(amount),0) s FROM pending_payouts "
            "WHERE asset=?", (ASSET_PQB,))["s"]
        checks["issued"] = issued
        # mempool txs: inputs already spent=1, outputs not yet UTXOs —
        # count their PQB outputs or every in-flight tx reads as a leak
        mp_out = 0
        for r in self.db.query("SELECT data_json FROM mempool"):
            try:
                t = json.loads(r["data_json"])
                mp_out += sum(
                    int(o["amount"]) for o in t.get("outputs", [])
                    if o.get("asset", ASSET_PQB) == ASSET_PQB)
            except Exception:
                pass
        checks["mempool_outputs"] = mp_out
        accounted = (utxo_sum + pend_sum + mp_out
                      + int(self.db.get_meta("fee_pool")))
        checks["conservation_diff"] = issued - accounted
        checks["conservation_ok"] = checks["conservation_diff"] == 0
        if not checks["conservation_ok"]:
            ok = False
        cur = self.current_epoch()
        cursor = int(self.db.get_meta("epoch_cursor"))
        checks["epoch_cursor"] = cursor
        checks["epoch_ok"] = cursor <= cur
        if not checks["epoch_ok"]:
            ok = False
        return {"ok": ok and checks["tip_ok"], "checks": checks}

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

    # ---------------------------------------------------------- SPV / light
    @staticmethod
    def _header_of(block: dict) -> dict:
        """Compact header for light clients: hash-linkage fields +
        commitments (tx_root) + producer auth. tx data is excluded —
        fetch /chain/block/<h> or /tx/proof for full verification."""
        return {"height": block["height"], "hash": block["hash"],
                "prev_hash": block["prev_hash"],
                "timestamp": block["timestamp"],
                "epoch_index": block["epoch_index"],
                "version": block.get("version"),
                "tx_root": block.get("tx_root", ""),
                "tx_count": len(block.get("txs") or []),
                "producer": block.get("producer"),
                "shares": block.get("shares"),
                "payouts": block.get("payouts"),
                "reward": block.get("reward")}

    def header(self, height: int):
        row = self.db.query_one(
            "SELECT data_json FROM blocks WHERE height=?", (height,))
        if not row:
            return None
        return self._header_of(json.loads(row["data_json"]))

    def headers_since(self, since_height: int, count: int) -> list:
        rows = self.db.query(
            "SELECT height FROM blocks WHERE height>? "
            "ORDER BY height LIMIT ?", (since_height, count))
        out = []
        for r in rows:
            h = self.header(r["height"])
            if h:
                out.append(h)
        return out

    def block_at(self, height: int):
        row = self.db.query_one(
            "SELECT data_json FROM blocks WHERE height=?", (height,))
        return json.loads(row["data_json"]) if row else None

    def tx_proof(self, txid: str):
        """SPV inclusion proof: the block header, the tx's position,
        the sibling path against tx_root, and the full block so a light
        client can recompute the block hash and re-verify everything."""
        row = self.db.query_one(
            "SELECT height FROM txs WHERE txid=?", (txid,))
        if not row:
            return None
        block = self.block_at(row["height"])
        if not block:
            return None
        txs = block.get("txs") or []
        idx = next((i for i, e in enumerate(txs)
                    if isinstance(e, dict) and e.get("txid") == txid),
                   None)
        if idx is None:
            return None
        leaves = [crypto.txid_of(self._tx_sans_sigs(e["data"]))
                  for e in txs]
        return {"txid": txid, "height": block["height"], "index": idx,
                "header": self._header_of(block),
                "proof": crypto.merkle_proof(leaves, idx),
                "block": block}

    def balance(self, address: str, asset: str = ASSET_PQB) -> int:
        address = crypto.canonical_address(address) or address
        r = self.db.query_one(
            "SELECT COALESCE(SUM(amount),0) s FROM utxos "
            "WHERE owner=? AND asset=? AND spent=0",
            (address, asset))
        return r["s"]

    def utxos_of(self, address: str, asset: str = ASSET_PQB):
        address = crypto.canonical_address(address) or address
        return self.db.query(
            "SELECT txid,vout,amount,height FROM utxos "
            "WHERE owner=? AND asset=? AND spent=0", (address, asset))

    def stop(self):
        self._sched_stop.set()
