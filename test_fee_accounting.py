"""Fee-accounting regression tests for chain._settle_one.

Covers the mempool->block settlement edge cases that fuzz_accept_tx
can't reach (they need a full epoch settle):

  1. EVICTED tx fee is DESTROYED — a tx that passes mempool admission
     but fails re-validation at block time (e.g. owner frozen in the
     gap) has its inputs restored AND its fee credit removed from
     fee_pool. Otherwise the fee is paid to miners next epoch as an
     unbacked credit and conservation drifts by the fee amount.

  2. DEFERRED tx fee is RETAINED — when the mempool is deeper than
     MEMPOOL_TX_PER_BLOCK, unprocessed txs stay pending; their fees
     must remain in fee_pool (owed next epoch) and must NOT enter this
     epoch's pot (they haven't confirmed — paying now AND retaining
     the credit would double-count).

  3. CONFIRMED tx fee is CONSUMED — paid via pot/carry exactly once.

Runs against a THROWAWAY temp DB. Stdlib only.

    python test_fee_accounting.py
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from pqbit import admin, config, crypto
from pqbit.chain import Chain

FEE = 5000  # 1e12 input - (1e12 - 5000) output, PQB only


def _fund_utxo(db, owner, amount=10**12):
    txid = crypto.h3(os.urandom(32)).hex()
    db.execute(
        "INSERT INTO utxos(txid,vout,owner,amount,asset,height,spent)"
        " VALUES(?,?,?,?,'PQB',0,0)", (txid, 0, owner, amount))
    return txid


def _make_tx(utxo_txid, sk, pk, to_addr, amount):
    tx = {"version": 1, "chain": config.CHAIN_ID,
          "inputs": [{"txid": utxo_txid, "vout": 0}],
          "outputs": [{"owner": to_addr, "amount": amount,
                       "asset": "PQB"}]}
    sans = {k: v for k, v in tx.items()
            if k not in ("signatures", "txid")}
    cls = crypto.sigset_cls("ML-DSA-65")
    tx["signatures"] = [{
        "sigset": "ML-DSA-65", "pubkey": pk,
        "sig": crypto.sign(cls, sk,
                           crypto.canonical({"tx": sans, "i": 0}))}]
    return tx


def _fee_pool(chain):
    return int(chain.db.get_meta("fee_pool"))


def _mempool_count(chain):
    return chain.db.query_one("SELECT COUNT(*) c FROM mempool")["c"]


def test_evicted_fee_destroyed():
    """Tx admitted, then owner frozen before settle -> evicted at block
    time. Its fee must NOT survive in fee_pool."""
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    chain = Chain(tmp.name, start_scheduler=False)
    db = chain.db
    try:
        owner, pk, sk = crypto.keygen()
        to, _, _ = crypto.keygen()
        utxo = _fund_utxo(db, owner)
        tx = _make_tx(utxo, sk, pk, to, 10**12 - FEE)
        res = chain.accept_tx(tx)
        assert res["ok"], res
        assert _fee_pool(chain) == FEE, _fee_pool(chain)

        # freeze AFTER admission — the settle-time revalidation must
        # evict it (this is the exact gap the re-check exists for)
        admin.freeze_address(db, "t", owner, True)
        try:
            chain._settle_one(1)   # no epoch_shares -> carry path
        finally:
            admin.freeze_address(db, "t", owner, False)

        assert _mempool_count(chain) == 0, "evicted tx still in mempool"
        assert _fee_pool(chain) == 0, \
            f"evicted fee survived in fee_pool: {_fee_pool(chain)}"
        # inputs restored: the synthetic UTXO is unspent again
        row = db.query_one("SELECT spent FROM utxos WHERE txid=?",
                           (utxo,))
        assert row["spent"] == 0, "evicted tx inputs still marked spent"
    finally:
        chain.db.close()
        os.unlink(tmp.name)


def test_deferred_fee_retained():
    """Mempool deeper than MEMPOOL_TX_PER_BLOCK: the overflow tx's fee
    stays in fee_pool and stays OUT of this epoch's pot."""
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    chain = Chain(tmp.name, start_scheduler=False)
    db = chain.db
    old_cap = config.MEMPOOL_TX_PER_BLOCK
    config.MEMPOOL_TX_PER_BLOCK = 1   # force deferral with 2 txs
    try:
        to, _, _ = crypto.keygen()
        txs = []
        for _ in range(2):
            owner, pk, sk = crypto.keygen()
            utxo = _fund_utxo(db, owner)
            tx = _make_tx(utxo, sk, pk, to, 10**12 - FEE)
            res = chain.accept_tx(tx)
            assert res["ok"], res
            txs.append(tx)
        # deterministic settle order: first-accepted tx confirms
        rows = db.query("SELECT txid,ts FROM mempool ORDER BY ts,txid")
        db.execute("UPDATE mempool SET ts=1000 WHERE txid=?",
                   (rows[0]["txid"],))
        db.execute("UPDATE mempool SET ts=2000 WHERE txid=?",
                   (rows[1]["txid"],))
        assert _fee_pool(chain) == 2 * FEE

        carry_before = int(db.get_meta("carry"))
        chain._settle_one(1)

        assert _mempool_count(chain) == 1, \
            "deferred tx should still be pending"
        # deferred fee retained; confirmed fee consumed
        assert _fee_pool(chain) == FEE, \
            f"fee_pool={_fee_pool(chain)}, want {FEE} (deferred only)"
        # carry got emission + confirmed fee only (not deferred fee)
        emission = chain._reward_for_epoch(1)
        carry = int(db.get_meta("carry"))
        assert carry - carry_before == emission + FEE, \
            f"carry delta {carry - carry_before}, " \
            f"want emission({emission}) + confirmed fee({FEE})"
    finally:
        config.MEMPOOL_TX_PER_BLOCK = old_cap
        chain.db.close()
        os.unlink(tmp.name)


def test_confirmed_fee_consumed_once():
    """A normal confirm: fee enters pot exactly once, fee_pool drains."""
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    chain = Chain(tmp.name, start_scheduler=False)
    db = chain.db
    try:
        owner, pk, sk = crypto.keygen()
        to, _, _ = crypto.keygen()
        utxo = _fund_utxo(db, owner)
        tx = _make_tx(utxo, sk, pk, to, 10**12 - FEE)
        res = chain.accept_tx(tx)
        assert res["ok"], res

        carry_before = int(db.get_meta("carry"))
        chain._settle_one(1)

        assert _mempool_count(chain) == 0
        assert _fee_pool(chain) == 0, _fee_pool(chain)
        emission = chain._reward_for_epoch(1)
        carry = int(db.get_meta("carry"))
        # emission + the confirmed fee rolled into carry (no miners)
        assert carry - carry_before == emission + FEE, \
            f"carry delta {carry - carry_before}"
        # next epoch: fee_pool is empty so carry must not re-add it
        chain._settle_one(2)
        carry2 = int(db.get_meta("carry"))
        emission2 = chain._reward_for_epoch(2)
        assert carry2 - carry == emission2, \
            f"epoch2 carry delta {carry2 - carry}, want {emission2}"
    finally:
        chain.db.close()
        os.unlink(tmp.name)


def test_reorg_fee_restored():
    """A tx confirmed in a block that gets rolled back re-enters the
    mempool — its fee must re-enter fee_pool, or the next settle
    consumes credit that was never deposited."""
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    chain = Chain(tmp.name, start_scheduler=False)
    db = chain.db
    try:
        owner, pk, sk = crypto.keygen()
        to, _, _ = crypto.keygen()
        utxo = _fund_utxo(db, owner)
        tx = _make_tx(utxo, sk, pk, to, 10**12 - FEE)
        res = chain.accept_tx(tx)
        assert res["ok"], res
        chain._settle_one(1)          # confirms tx into block 1
        assert _fee_pool(chain) == 0
        assert _mempool_count(chain) == 0

        # roll the whole chain back to genesis — tx returns to mempool
        r = chain.reorg_to(0)
        assert r["ok"], r
        assert _mempool_count(chain) == 1, "rolled-back tx not re-queued"
        assert _fee_pool(chain) == FEE, \
            f"fee_pool={_fee_pool(chain)} after reorg, want {FEE}"

        # and it settles cleanly exactly once on the new fork
        chain._settle_one(1)
        assert _fee_pool(chain) == 0, _fee_pool(chain)
        assert _mempool_count(chain) == 0
    finally:
        chain.db.close()
        os.unlink(tmp.name)


def main():
    for name, fn in [
        ("evicted_fee_destroyed", test_evicted_fee_destroyed),
        ("deferred_fee_retained", test_deferred_fee_retained),
        ("confirmed_fee_consumed_once", test_confirmed_fee_consumed_once),
        ("reorg_fee_restored", test_reorg_fee_restored),
    ]:
        fn()
        print(f"  {name}: PASS")
    print("fee-accounting: all tests passed")


if __name__ == "__main__":
    main()
