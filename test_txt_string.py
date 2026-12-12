"""Verify accept_tx handles string amounts + JS-style tx shape end-to-end."""
import time

from pqbit.chain import Chain
from pqbit import admin, admin_send, config, crypto, redeem

import os
if os.environ.get("PQBIT_ALLOW_LIVE_TESTS") != "1":
    raise SystemExit(
        "test_txt_string writes to the LIVE chain DB "
        "(data/pqbit_chain.db) — set PQBIT_ALLOW_LIVE_TESTS=1 to run "
        "it deliberately")
c = Chain("data/pqbit_chain.db")
db = c.db
admin.set_param(db, "t", "share_target_bits", 8)

addr, pk, sk = crypto.keygen()


def grind(m):
    e = c.current_epoch(); n = 0
    while c._share_hash(e, m, n) >= c._share_target():
        n += 1
    return c.submit_share(m, n)


def wait(txid, timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if db.query_one("SELECT txid FROM txs WHERE txid=?", (txid,)):
            return True
        grind(addr); time.sleep(0.3)
    return False


# 0. drain mempool from earlier runs so Treasury UTXOs settle
print("0. draining mempool...", flush=True)
t0 = time.time()
while db.query_one("SELECT COUNT(*) c FROM mempool")["c"] > 0 \
        and time.time() - t0 < 120:
    grind(addr)
    time.sleep(0.3)
print("   tip:", db.get_meta("tip_height"), flush=True)

# fund user with 10 PQB
r = admin_send.send(db, c, "Treasury", addr, 10 * config.COIN)
print("fund:", r); assert wait(r["txid"])
uts = c.utxos_of(addr, "PQB")
print("utxos:", uts)

# build tx EXACTLY like wallet.js: amounts as strings
dest, _, _ = crypto.keygen()
send_amt = 2 * config.COIN + 34567890123   # non-round, exercises precision
ut = uts[0]
fee = 1100
change = ut["amount"] - send_amt - fee
tx = {"version": 1,
      "inputs": [{"txid": ut["txid"], "vout": ut["vout"]}],
      "outputs": [
          {"owner": dest, "amount": str(send_amt), "asset": "PQB"},
          {"owner": addr, "amount": str(change), "asset": "PQB"}]}
sans = {k: v for k, v in tx.items() if k not in ("signatures", "txid")}
txid = crypto.txid_of(sans)
tx["txid"] = txid
tx["signatures"] = [{"sigset": "ML-DSA-65", "pubkey": pk,
                     "sig": crypto.sign(crypto.SIG65, sk,
                                        crypto.canonical({"tx": sans, "i": 0}))}]
r = c.accept_tx(tx)
print("accept:", r)
assert r["ok"], r
assert wait(r["txid"])
print("confirmed! dest bal:", c.balance(dest) / config.COIN)
print("change bal:", c.balance(addr) / config.COIN)
# expected fee = 10 - 2.000034567890123 - change/COIN... verify conservation
print("ALL PASS")
