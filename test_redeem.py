"""E2E test: RHD sale -> burn -> redeem (credit mode)."""
import json
import time

from pqbit.chain import Chain
from pqbit import admin_send, config, crypto, redeem

import os
if os.environ.get("PQBIT_ALLOW_LIVE_TESTS") != "1":
    raise SystemExit(
        "test_redeem writes to the LIVE chain DB (data/pqbit_chain.db) — "
        "set PQBIT_ALLOW_LIVE_TESTS=1 to run it deliberately")
c = Chain("data/pqbit_chain.db")
db = c.db
UID = "testuid-redeem"

# test-only: drop share difficulty so epochs settle quickly
from pqbit import admin
admin.set_param(db, "test", "share_target_bits", 8)

addr, pk, sk = crypto.keygen()
db.set_setting(f"user_addr:{UID}", addr)
db.set_setting(f"addr_owner:{addr}", UID)


def grind_and_submit(miner):
    """Find a valid nonce for the CURRENT epoch and submit it."""
    e = c.current_epoch()
    nonce = 0
    while True:
        h = c._share_hash(e, miner, nonce)
        if h < c._share_target():
            return c.submit_share(miner, nonce)
        nonce += 1


def wait_confirmed(txid, timeout=30):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if db.query_one("SELECT txid FROM txs WHERE txid=?", (txid,)):
            return True
        # keep an active miner so blocks get produced
        grind_and_submit(addr)
        time.sleep(0.4)
    return False


# 0. drain pending mempool from earlier runs so Treasury UTXOs settle
print("0. waiting for blocks...")
t0 = time.time()
while int(db.get_meta("tip_height")) == 0 and time.time() - t0 < 60:
    grind_and_submit(addr)
    time.sleep(0.3)
print("   tip:", db.get_meta("tip_height"),
      "mempool:", db.query_one("SELECT COUNT(*) c FROM mempool")["c"])

# 1. Treasury sends user 5 RHD
r = admin_send.send(db, c, "Treasury", addr, 5 * config.COIN,
                    config.ASSET_RHD)
print("1. treasury->user 5 RHD:", r)
assert r["ok"]
assert wait_confirmed(r["txid"]), "RHD send did not confirm"
print("   confirmed, tip:", db.get_meta("tip_height"))

# 2. user burns all RHD to burn address (pure-RHD tx, fee-exempt)
burn = redeem.burn_address(db)
uts = c.utxos_of(addr, config.ASSET_RHD)
print("2. user RHD utxos:", uts, "burn:", burn)
tx = {"version": 1,
      "inputs": [{"txid": u["txid"], "vout": u["vout"]} for u in uts],
      "outputs": [{"owner": burn, "amount": sum(u["amount"] for u in uts),
                   "asset": config.ASSET_RHD}]}
sans = {k: v for k, v in tx.items() if k not in ("signatures", "txid")}
tx["signatures"] = [
    {"sigset": "ML-DSA-65", "pubkey": pk,
     "sig": crypto.sign(crypto.SIG65, sk,
                        crypto.canonical({"tx": sans, "i": i}))}
    for i in range(len(uts))]
r = c.accept_tx(tx)
print("   burn tx accept:", r)
assert r["ok"], r
burn_txid = r["txid"]
assert wait_confirmed(burn_txid), "burn tx did not confirm"
print("   burn confirmed")

# 3. redeem -> credit mode (RHD_ONCHAIN_REDEEM=False)
res = redeem.handle_redeem(db, c, UID, burn_txid)
print("3. redeem:", res)
assert res["ok"] and res["mode"] == "credit"
assert redeem.credit_cents(db, UID) == res["credit_cents"] == 2500

# 4. idempotent
res2 = redeem.handle_redeem(db, c, UID, burn_txid)
print("4. replay:", res2)
assert not res2["ok"]

# 5. wrong-user attempt on same tx
res3 = redeem.handle_redeem(db, c, "other-uid", burn_txid)
print("5. other uid:", res3)
assert not res3["ok"]

print("ALL PASS — credit:", redeem.credit_cents(db, UID), "cents")
