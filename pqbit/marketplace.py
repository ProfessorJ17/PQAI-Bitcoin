"""PQB P2P Marketplace engine.

Users list PQB or RHD for sale at a USD price they set.
Buyers pay via Stripe checkout.  On payment confirmation:

  1. 3.301 % of gross USD is recorded as platform tax (Treasury revenue).
  2. 96.699 % goes to the seller (net).
  3. On-chain settlement:
       escrow UTXO  →  buyer_addr   (full asset amount — buyer paid for it)
       Treasury receives a matching USD-equivalent credit in the events log
       (actual PQB/RHD tax cut happens via the existing Treasury send path).

Design constraints
──────────────────
- Listings are ESCROW-based: when a seller lists, coins leave their wallet
  into a Treasury-held escrow UTXO immediately.  This guarantees the buyer
  always gets paid without trusting the seller to stay online.
- Cancellation returns the escrowed coins to the seller (minus network fee)
  only while status == 'open' (not yet reserved by a buyer payment intent).
- Race safety: status changes go through compare-and-swap SQL so two
  concurrent buyers can't both complete the same listing.
- Tax constant: PLATFORM_TAX_RATE = 0.03301  (3.301 %).
"""

import time
import uuid
from decimal import Decimal, ROUND_DOWN

from . import admin, admin_send, config

# ── Constants ────────────────────────────────────────────────────────
PLATFORM_TAX_RATE = Decimal("0.03301")      # 3.301 % to Treasury
SELLER_NET_RATE   = Decimal("1") - PLATFORM_TAX_RATE  # 96.699 %

MIN_LISTING_USD   = Decimal("0.50")         # floor so fees make sense
MAX_LISTING_USD   = Decimal("100000.00")

TREASURY_ADDR = "Treasury"   # maps to genesis_vault Treasury key in admin_send


def _escrow_vault(db) -> str:
    """Legacy single-key escrow vault name (pre-multisig listings only)."""
    return admin.get_param(db, "market_escrow_vault") or "Escrow"


def escrow_address(db) -> str:
    """Current escrow deposit address: the 2-of-2 multisig vault
    (EscrowA+EscrowB). New 'funding' deposits go here; legacy deposits
    at the old single-key vault still settle via _escrow_send."""
    return admin_send.escrow_script(db)["address"]


def _escrow_addr_for(db, row) -> str:
    """The vault address actually holding THIS listing's deposit —
    resolved from the funding UTXO so pre-upgrade listings keep
    settling from the legacy vault and new ones from the multisig."""
    if row.get("escrow_txid") is not None and row.get("escrow_vout") is not None:
        u = db.query_one(
            "SELECT owner FROM utxos WHERE txid=? AND vout=?",
            (row["escrow_txid"], row["escrow_vout"]))
        if u:
            return u["owner"]
    return escrow_address(db)


def _escrow_send(db, chain, from_addr: str, to: str,
                 amount: int, asset: str) -> dict:
    """Spend escrowed funds to `to`, dispatching on which vault holds
    them: the 2-of-2 multisig for new deposits, the legacy single-key
    vault for listings funded before the upgrade."""
    multi = admin_send.escrow_script(db)["address"]
    if from_addr == multi:
        return admin_send.send_multisig(db, chain, to, amount, asset)
    # legacy single-key vault — verify the configured wallet actually
    # owns from_addr before spending, so a repointed
    # market_escrow_vault param can't redirect another vault's funds
    w = admin_send.vault_wallet(_escrow_vault(db))
    if not w or w["address"] != from_addr:
        return {"ok": False,
                "error": "escrow vault mismatch — cannot locate keys"}
    return admin_send.send(db, chain, _escrow_vault(db), to, amount, asset)

# ── Bonding-curve pricing ─────────────────────────────────────────────
# Price discovery algorithm:
#
#   fair_price(t) = oracle_floor × (1 + k × volume_30d)^α × decay(t)
#
#   oracle_floor  — admin-set pqb_usd_price (never goes below this)
#   k             — sensitivity constant (0.0002 per USD traded)
#   α             — curve exponent (0.45 — sub-linear so early buyers
#                   don't get priced out instantly)
#   decay(t)      — time-decay: price decays back toward floor if no
#                   trades happen.  Half-life = 7 days.
#                   decay = 0.5 ^ (hours_since_last_trade / 168)
#
# This is NOT a bonding curve on supply (no AMM); it's a volume-weighted
# reference price that rises with demand and cools when stale.  Sellers
# set their own price, but we show this as the "suggested market price"
# so they know the current fair value.  Fully transparent — formula is
# documented in the API response.
#
# Legal note: this is a reference price for a closed platform token, not
# a registered security price feed.  It is advisory only and displayed
# as such in the UI.

import math as _math

_K      = 0.0002   # price sensitivity per USD of 30-day volume
_ALPHA  = 0.45     # curve exponent
_HALF_LIFE_HOURS = 168  # 7 days


def suggested_price(db, pqb_oracle_usd: float,
                    asset: str = "PQB") -> dict:
    """Return the bonding-curve suggested price per unit of asset.

    Returns:
        {
          "oracle_floor": <float>,
          "suggested_usd": <float>,
          "volume_30d_usd": <float>,
          "decay_factor": <float>,
          "formula": "oracle × (1 + k×vol)^α × decay",
        }
    """
    oracle = float(pqb_oracle_usd) if pqb_oracle_usd else 0.005

    # 30-day volume: sum of gross price_usd across completed sales
    cutoff = int(__import__("time").time()) - 30 * 86400
    row = db.query_one(
        "SELECT COALESCE(SUM(price_usd), 0) vol,"
        "       MAX(ts) last_ts"
        " FROM market_sales"
        " WHERE asset=? AND ts >= ?",
        (asset, cutoff))
    vol_30d    = float(row["vol"])   if row else 0.0
    last_trade = int(row["last_ts"]) if (row and row["last_ts"]) else 0

    # Time decay
    if last_trade > 0:
        hours_since = max(0, (__import__("time").time() - last_trade) / 3600)
        decay = 0.5 ** (hours_since / _HALF_LIFE_HOURS)
    else:
        decay = 1.0   # no prior trades → no decay penalty

    # Bonding curve
    curve   = (1.0 + _K * vol_30d) ** _ALPHA
    raw     = oracle * curve * decay
    # Floor: never below oracle, never below $0.0001
    floor   = max(oracle, 0.0001)
    suggest = max(raw, floor)

    return {
        "oracle_floor":    round(oracle,  8),
        "suggested_usd":   round(suggest, 8),
        "volume_30d_usd":  round(vol_30d, 4),
        "decay_factor":    round(decay,   6),
        "curve_factor":    round(curve,   6),
        "formula":         "oracle × (1 + 0.0002×vol_30d)^0.45 × 0.5^(h/168)",
        "note": (
            "Advisory reference price only — sellers set their own price. "
            "Not a registered price feed. PQB is a closed-platform utility token."
        ),
    }


# ── Market price (windowed VWAP) ─────────────────────────────────────
# Live market price = volume-weighted average price of recent confirmed
# marketplace sales:
#
#   vwap = Σ(price_usd) / Σ(amount_coin)
#
# over the trailing 24h window (max 50 most recent sales), computed with
# Decimal arithmetic — amounts are 1e12-base-unit integers, so float math
# would silently lose precision.
#
# Guards:
#   - fewer than VWAP_MIN_TRADES sales, or window volume below
#     VWAP_MIN_VOLUME_USD  →  fall back to the oracle reference price and
#     label source='oracle' so the UI can say which price is shown.
#   - hard floor at the oracle price: the market price can rise or fall
#     with trading but NEVER below the configured starting price.
#
# This is a display/valuation feed only — Chain consensus never reads it,
# so price movement cannot affect ledger determinism.

VWAP_WINDOW_SECONDS = 24 * 3600
VWAP_MAX_TRADES     = 50
VWAP_MIN_TRADES     = 3
VWAP_MIN_VOLUME_USD = Decimal("10")


def market_price(db, asset: str = "PQB", oracle_usd: float = 0.005) -> dict:
    """Return the live market price for `asset`.

    {market_usd, source: 'vwap'|'oracle', window_trades,
     window_volume_usd, window_coins, oracle_floor, formula, note}
    """
    oracle = Decimal(str(oracle_usd or 0.005))
    cutoff = int(time.time()) - VWAP_WINDOW_SECONDS
    rows = db.query(
        "SELECT price_usd, amount FROM market_sales"
        " WHERE asset=? AND ts>=? ORDER BY ts DESC LIMIT ?",
        (asset, cutoff, VWAP_MAX_TRADES))
    trades = len(rows)
    vol   = sum((Decimal(str(r["price_usd"])) for r in rows), Decimal(0))
    coins = sum((Decimal(r["amount"]) / Decimal(config.COIN)
                 for r in rows), Decimal(0))
    base = {
        "oracle_floor":       float(oracle),
        "window_hours":       24,
        "window_trades":      trades,
        "window_volume_usd":  float(vol),
        "window_coins":       float(coins),
        "formula":            "Σ price_usd / Σ amount_coin, trailing 24h (≤50 sales)",
    }
    if trades < VWAP_MIN_TRADES or vol < VWAP_MIN_VOLUME_USD or coins <= 0:
        return {**base, "market_usd": float(oracle), "source": "oracle",
                "note": "thin trading — showing reference price"}
    vwap = vol / coins
    px   = max(vwap, oracle)          # hard floor: never below start price
    return {**base, "market_usd": float(px), "source": "vwap",
            "vwap_raw_usd": float(vwap),
            "note": "volume-weighted average of recent marketplace sales"}


# ── Official-listing detection ───────────────────────────────────────
_OFFICIAL_CACHE: dict = {}
_OFFICIAL_TTL = 300.0   # seconds — admin claims can change; don't cache
                        # a stale verdict for the process lifetime


def _is_official(seller_uid: str) -> bool:
    """Admin/official seller = Firebase admin claim (cached per process)."""
    ent = _OFFICIAL_CACHE.get(seller_uid)
    if ent is not None and time.time() - ent[1] < _OFFICIAL_TTL:
        return ent[0]
    try:
        from . import auth as _auth
        ok = bool(_auth.is_admin(seller_uid))
    except Exception:
        ok = False
    _OFFICIAL_CACHE[seller_uid] = (ok, time.time())
    return ok

# ── Internal helpers ─────────────────────────────────────────────────

def _coin(base_units: int) -> Decimal:
    return Decimal(base_units) / Decimal(config.COIN)


def _units(coin_decimal: Decimal) -> int:
    return int((coin_decimal * Decimal(config.COIN)).to_integral_value(ROUND_DOWN))


def _listing_id() -> str:
    return uuid.uuid4().hex


def _now() -> int:
    return int(time.time())


def _official_reserve_units(db, asset: str) -> int:
    """Base units an official (admin-claim) seller must ALWAYS keep in
    their own wallet. They can only list the surplus above this; regular
    sellers have no reserve (returns 0 for them via caller check)."""
    key = "official_reserve_pqb" if asset == config.ASSET_PQB \
        else "official_reserve_rhd"
    try:
        coins = int(admin.get_param(db, key, 0) or 0)
    except (TypeError, ValueError):
        coins = 0
    return max(0, coins) * config.COIN


# ── Public API ───────────────────────────────────────────────────────

def create_listing(db, chain, seller_uid: str, seller_addr: str,
                   asset: str, amount_units: int, price_usd: float) -> dict:
    """Escrow seller's coins and create an open listing.

    amount_units  — base units of PQB or RHD to sell
    price_usd     — gross ask price in USD (what the buyer will pay)

    Returns {ok, id, price_usd, tax_usd, seller_net_usd} or {ok:False, error}.
    """
    if asset not in config.VALID_ASSETS:
        return {"ok": False, "error": f"invalid asset '{asset}' — must be PQB or RHD"}
    if amount_units <= 0:
        return {"ok": False, "error": "amount must be positive"}
    # amounts land in SQLite INTEGER columns — an absurd listing would
    # pass balance checks then fail settlement forever (webhook retry
    # loop, buyer paid, no coins). Cap at the same bound consensus uses.
    if amount_units > config.DB_SAFE_MAX:
        return {"ok": False,
                "error": "amount exceeds per-output safety bound"}

    price = Decimal(str(price_usd))
    if not price.is_finite():
        return {"ok": False, "error": "price must be a finite number"}
    price = price.quantize(Decimal("0.01"))
    if price < MIN_LISTING_USD:
        return {"ok": False, "error": f"minimum listing price is ${MIN_LISTING_USD}"}
    if price > MAX_LISTING_USD:
        return {"ok": False, "error": f"maximum listing price is ${MAX_LISTING_USD}"}

    tax_usd        = (price * PLATFORM_TAX_RATE).quantize(Decimal("0.0001"))
    seller_net_usd = (price * SELLER_NET_RATE ).quantize(Decimal("0.0001"))

    # ── v2 escrow: listing starts 'funding' — it only becomes 'open'
    # (buyable) after the seller sends the exact amount to the Escrow
    # vault on-chain and sync_escrow() matches the confirmed deposit.
    # Until then the coins never leave the seller's control and nobody
    # can buy an unfunded listing.
    bal = chain.balance(seller_addr, asset)
    if bal < amount_units:
        coin_amt = _coin(amount_units)
        coin_bal = _coin(bal)
        return {
            "ok": False,
            "error": (f"insufficient balance: listing requires {coin_amt} {asset}, "
                      f"wallet holds {coin_bal} {asset}")
        }

    # Official (admin) sellers keep a permanent reserve — they may only
    # list the surplus above it, so their wallet can never be sold down
    # to/below the reserve. Enforced again at settlement for legacy
    # non-escrow listings.
    if _is_official(seller_uid):
        reserve = _official_reserve_units(db, asset)
        if reserve:
            # coins already committed to this seller's other listings must
            # count against the reserve too — 'funding' rows haven't moved
            # coins yet (still in wallet), legacy non-escrow open/reserved
            # rows settle from the wallet later. Escrow-backed open rows
            # already left the wallet so they're excluded (no double-count).
            committed = db.query_one(
                "SELECT COALESCE(SUM(amount),0) s FROM market_listings"
                " WHERE seller_uid=? AND asset=? AND ("
                "   status='funding'"
                "   OR (status IN ('open','reserved','expired','settling')"
                "       AND escrow_txid IS NULL))",
                (seller_uid, asset))["s"]
            avail = bal - int(committed)
            if avail <= reserve:
                return {"ok": False,
                        "error": (f"official reserve: uncommitted balance "
                                  f"is {_coin(max(0, avail))} {asset} — "
                                  f"must keep {_coin(reserve)} {asset} "
                                  f"in reserve, nothing is sellable")}
            max_list = avail - reserve
            if amount_units > max_list:
                return {"ok": False,
                        "error": (f"official reserve: listing would drop "
                                  f"wallet below the {_coin(reserve)} "
                                  f"{asset} reserve — max listable is "
                                  f"{_coin(max_list)} {asset}")}

    # per-seller cap on live listings — without it one account can flood
    # market_listings with 'funding' rows (DB bloat + public-listing spam)
    live = db.query_one(
        "SELECT COUNT(*) c FROM market_listings"
        " WHERE seller_uid=? AND status IN ('funding','open','reserved',"
        "'expired','settling')",
        (seller_uid,))["c"]
    if live >= 50:
        return {"ok": False,
                "error": "too many active listings (max 50) — "
                         "cancel or complete some first"}

    lid = _listing_id()
    now = _now()
    esc_addr = escrow_address(db)
    db.execute(
        "INSERT INTO market_listings"
        "(id,seller_uid,seller_addr,asset,amount,price_usd,status,created_ts,updated_ts)"
        " VALUES(?,?,?,?,?,?,'funding',?,?)",
        (lid, seller_uid, seller_addr, asset, amount_units,
         float(price), now, now)
    )

    return {
        "ok": True,
        "id": lid,
        "asset": asset,
        "amount": float(_coin(amount_units)),
        "amount_units": amount_units,
        "price_usd": float(price),
        "tax_usd": float(tax_usd),
        "seller_net_usd": float(seller_net_usd),
        "tax_rate_pct": float(PLATFORM_TAX_RATE * 100),
        "status": "funding",
        "escrow_address": esc_addr,
        "escrow_amount_units": amount_units,
        "note": (
            "Send exactly the listed amount of " + asset + " to the escrow "
            "address below from your wallet. The listing activates "
            "automatically once the deposit confirms. Cancel before "
            "funding costs nothing; cancelling after funding refunds "
            "automatically."
        ),
    }


SETTLE_STALE_SECONDS = 600


def _settle_tx_landed(chain, db, row) -> str:
    """-> buyer txid if an escrow->buyer transfer for this listing is
    already on chain/mempool, else "". Used by crash recovery when the
    settle_txid marker was lost between the chain commit and the DB
    write — searching the chain is the only way to know the send
    happened (the two live on different connections, so no shared
    transaction is possible)."""
    src = _escrow_addr_for(db, row)
    want = {(row["buyer_addr"], int(row["amount"]), row["asset"])}
    for tbl in ("mempool", "txs"):
        rows = db.query(
            f"SELECT txid,data_json FROM {tbl} ORDER BY rowid DESC LIMIT 5000")
        for r in rows:
            try:
                tx = json.loads(r["data_json"])
            except Exception:
                continue
            try:
                hits = {(o.get("owner"),
                         int(o.get("amount") or 0),
                         o.get("asset", config.ASSET_PQB))
                        for o in tx.get("outputs", [])}
            except (TypeError, ValueError):
                continue
            if not want & hits:
                continue
            # confirm the tx actually spent FROM the escrow vault —
            # an unrelated payment to the buyer of the same amount
            # must not count as our settle. UTXO rows can be pruned
            # (PRUNE_SPENT_UTXOS), so fall back to the prev tx's
            # recorded outputs for input ownership.
            for inp in tx.get("inputs", []):
                owner = None
                ut = db.query_one(
                    "SELECT owner FROM utxos WHERE txid=? AND vout=?",
                    (inp.get("txid"), inp.get("vout")))
                if ut:
                    owner = ut["owner"]
                else:
                    prev = db.query_one(
                        "SELECT data_json FROM txs WHERE txid=?",
                        (inp.get("txid"),))
                    if prev:
                        try:
                            ptx = json.loads(prev["data_json"])
                            vout = int(inp.get("vout"))
                            pouts = ptx.get("outputs") or []
                            if 0 <= vout < len(pouts):
                                owner = pouts[vout].get("owner")
                        except Exception:
                            pass
                if owner == src:
                    return r["txid"]
    return ""


def _recover_stale_settles(db, chain):
    """Crash recovery for listings stuck in 'settling' >10min.

    settle_sale claims 'settling' before the irreversible escrow send.
    If the node dies mid-settle:
      - settle_txid recorded  -> send landed; finalize as 'sold'
      - marker lost but the tx is on chain/mempool -> same
      - neither                  -> send never happened; revert to
        'expired' so the session can still settle or the seller can
        cancel+refund. Never blindly re-send: that could double-pay
        the buyer from the pooled escrow."""
    stale = db.query(
        "SELECT * FROM market_listings WHERE status='settling'"
        " AND updated_ts<?", (_now() - SETTLE_STALE_SECONDS,))
    for row in stale:
        txid = row.get("settle_txid") or _settle_tx_landed(chain, db, row)
        if txid:
            if not row.get("settle_txid"):
                db.execute(
                    "UPDATE market_listings SET settle_txid=?,"
                    " updated_ts=? WHERE id=? AND status='settling'",
                    (txid, _now(), row["id"]))
            _record_sale(db, row, txid)
            db.execute(
                "UPDATE market_listings SET status='sold', updated_ts=?"
                " WHERE id=? AND status='settling'",
                (_now(), row["id"]))
        else:
            db.execute(
                "UPDATE market_listings SET status='expired',"
                " updated_ts=? WHERE id=? AND status='settling'",
                (_now(), row["id"]))


def sync_escrow(db, chain) -> dict:
    """Match confirmed deposits into the Escrow vault to 'funding' listings.

    A deposit UTXO (owner = escrow vault, unspent) is attributed to a
    listing only when ALL of these hold:
      - the funding tx has exactly ONE distinct input owner (the seller)
      - that owner has a 'funding' listing with matching asset+amount
      - exactly ONE such listing exists (ambiguous -> left for admin)

    Idempotent: matched listings flip to 'open' so they never rematch.
    """
    _recover_stale_settles(db, chain)
    esc_addr = escrow_address(db)
    # bound the scan — the escrow address is permissionlessly depositable,
    # so unbounded growth would slow every sync call (2 queries per UTXO)
    deposits = db.query(
        "SELECT txid,vout,amount,asset FROM utxos"
        " WHERE owner=? AND spent=0 LIMIT 5000", (esc_addr,))
    matched = 0
    for d in deposits:
        # who funded this escrow output? inputs of tx d.txid are marked
        # spent_by=<txid> on their prevout rows — distinct owners = senders
        senders = db.query(
            "SELECT DISTINCT owner FROM utxos WHERE spent_by=?",
            (d["txid"],))
        if len(senders) != 1:
            continue                      # multi-party tx — admin reviews
        seller = senders[0]["owner"]
        if seller == esc_addr:
            continue                      # escrow change output, not a deposit
        cands = db.query(
            "SELECT id FROM market_listings"
            " WHERE status='funding' AND seller_addr=? AND asset=?"
            " AND amount=?", (seller, d["asset"], d["amount"]))
        if len(cands) != 1:
            continue                      # 0 or ambiguous — no guessing
        cur = db.execute(
            "UPDATE market_listings SET status='open',"
            " escrow_txid=?, escrow_vout=?, updated_ts=?"
            " WHERE id=? AND status='funding'",
            (d["txid"], d["vout"], _now(), cands[0]["id"]))
        if cur.rowcount:
            matched += 1
    return {"ok": True, "matched": matched,
            "escrow_addr": esc_addr,
            "escrow_utxos": len(deposits)}


def cancel_listing(db, chain, seller_uid: str, listing_id: str) -> dict:
    """Cancel a listing.  Only the seller can cancel.

    - 'funding' (unpaid deposit yet): free cancel, nothing moved.
    - 'open' (funded, escrowed): refund the escrowed coins back to the
      seller automatically, then mark cancelled.  If the refund tx
      fails the listing stays open so funds are never stranded silently.
    - 'expired' (checkout lapsed, async payment may still land): same
      escrow refund — the seller decides no late payment is coming.
    """
    row = db.query_one(
        "SELECT * FROM market_listings WHERE id=?", (listing_id,))
    if not row:
        return {"ok": False, "error": "listing not found"}
    if row["seller_uid"] != seller_uid:
        return {"ok": False, "error": "not your listing"}
    if row["status"] not in ("funding", "open", "expired"):
        return {"ok": False,
                "error": f"cannot cancel — listing is '{row['status']}'"}

    # Claim the cancellation FIRST with a CAS — if a buyer reserves
    # concurrently, exactly one of us wins and the other sees the new
    # status. Previously the escrow refund was sent BEFORE the status
    # update and the update's rowcount was never checked: a reserve
    # landing mid-refund left the listing 'reserved' with the seller
    # already refunded — settle would then pay the buyer too, spending
    # the escrow pool twice for one listing.
    claimed = db.execute(
        "UPDATE market_listings SET status='cancelled', updated_ts=?"
        " WHERE id=? AND status IN ('funding','open','expired')",
        (_now(), listing_id))
    if claimed.rowcount == 0:
        return {"ok": False,
                "error": "listing status changed — try again"}

    if row["status"] in ("open", "expired") and row["escrow_txid"]:
        # funded — return the escrowed coins, from whichever vault
        # actually holds this listing's deposit
        ref = _escrow_send(db, chain, _escrow_addr_for(db, row),
                           row["seller_addr"], row["amount"], row["asset"])
        if not ref.get("ok"):
            # refund failed — restore the pre-cancel status so funds
            # aren't stranded and the seller can retry (nothing else
            # can claim a 'cancelled' row, so this revert can't race
            # a reservation or a late async-payment settle)
            db.execute(
                "UPDATE market_listings SET status=?, updated_ts=?"
                " WHERE id=? AND status='cancelled'",
                (row["status"], _now(), listing_id))
            return {"ok": False,
                    "error": f"escrow refund failed: {ref.get('error')} — "
                             "listing restored, try again or "
                             "contact admin"}
        db.execute(
            "INSERT INTO events(kind,ref,amount,ts) VALUES('escrow_refund',"
            "?,?,?)",
            (listing_id, row["amount"], _now()))

    return {"ok": True, "id": listing_id, "status": "cancelled",
            "refunded": row["status"] in ("open", "expired")}


def get_listings(db, asset: str = None, status: str = "open",
                 limit: int = 50, offset: int = 0,
                 sort: str = "official") -> list:
    """Return listings with deterministic ordering.

    sort='official' (default): admin/official listings first, then by
    unit price ascending — like an exchange's official book then the
    open market.  sort='price': pure best-price.  sort='newest': newest
    first.  Ties break on created_ts then id so pagination is stable.
    """
    params: list = []
    clauses = ["status=?"]
    params.append(status)
    if asset:
        clauses.append("asset=?")
        params.append(asset)
    where = " AND ".join(clauses)
    rows = db.query(
        f"SELECT id,seller_uid,seller_addr,asset,amount,price_usd,status,created_ts"
        f" FROM market_listings WHERE {where}"
        f" ORDER BY created_ts DESC LIMIT 1000", params)
    out = []
    for r in rows:
        tax    = round(r["price_usd"] * float(PLATFORM_TAX_RATE), 4)
        net    = round(r["price_usd"] - tax, 4)
        coin   = float(_coin(r["amount"]))
        unit   = r["price_usd"] / coin if coin else 0.0
        out.append({
            "id":           r["id"],
            "seller_uid":   r["seller_uid"],
            "seller_addr":  r["seller_addr"],
            "asset":        r["asset"],
            "amount":       coin,
            "amount_units": r["amount"],
            "price_usd":    r["price_usd"],
            "unit_price_usd": round(unit, 8),
            "official":     _is_official(r["seller_uid"])
                            or r["seller_uid"] == OFFICIAL_UID,
            "tax_usd":      tax,
            "seller_net_usd": net,
            "tax_rate_pct": float(PLATFORM_TAX_RATE * 100),
            "status":       r["status"],
            "created_ts":   r["created_ts"],
        })
    if sort == "price":
        out.sort(key=lambda l: (l["unit_price_usd"], l["created_ts"], l["id"]))
    elif sort == "newest":
        out.sort(key=lambda l: (-l["created_ts"], l["id"]))
    else:  # official: official first, then best unit price
        out.sort(key=lambda l: (not l["official"],
                                l["unit_price_usd"], l["created_ts"], l["id"]))
    return out[offset:offset + limit]


def get_listing(db, listing_id: str) -> dict | None:
    """Fetch a single listing by id."""
    row = db.query_one(
        "SELECT * FROM market_listings WHERE id=?", (listing_id,))
    if not row:
        return None
    tax  = round(row["price_usd"] * float(PLATFORM_TAX_RATE), 4)
    net  = round(row["price_usd"] - tax, 4)
    return {
        **dict(row),
        "amount_coin": float(_coin(row["amount"])),
        "tax_usd": tax,
        "seller_net_usd": net,
        "tax_rate_pct": float(PLATFORM_TAX_RATE * 100),
    }


def reserve_listing(db, listing_id: str, buyer_uid: str,
                    buyer_addr: str, stripe_session: str) -> dict:
    """Atomically mark a listing 'reserved' for a buyer.

    Called when the Stripe checkout session is CREATED (before payment),
    so we don't sell the same listing to two buyers.
    Returns {ok, already_reserved} or {ok:False, error}.
    """
    row = db.query_one(
        "SELECT status FROM market_listings WHERE id=?", (listing_id,))
    if not row:
        return {"ok": False, "error": "listing not found"}
    if row["status"] != "open":
        return {"ok": False,
                "error": f"listing is {row['status']} — no longer available"}

    # CAS: only update if still 'open'
    cur = db.execute(
        "UPDATE market_listings"
        " SET status='reserved', buyer_uid=?, buyer_addr=?,"
        "     stripe_session=?, updated_ts=?"
        " WHERE id=? AND status='open'",
        (buyer_uid, buyer_addr, stripe_session, _now(), listing_id))
    if cur.rowcount == 0:
        return {"ok": False,
                "error": "listing was taken by another buyer — try another"}
    return {"ok": True}


def _record_sale(db, row: dict, buyer_txid: str, now: int = None):
    """Write the market_sales row + tax/seller-net ledger events for a
    completed escrow->buyer transfer. Shared by settle_sale and the
    stale-'settling' crash recovery in sync_escrow — the listing row
    carries every field needed, so recovery reconstructs identical
    records (INSERT OR REPLACE keeps it idempotent)."""
    now = now or _now()
    price_usd = Decimal(str(row["price_usd"]))
    tax_usd   = (price_usd * PLATFORM_TAX_RATE).quantize(Decimal("0.0001"))
    net_usd   = (price_usd * SELLER_NET_RATE ).quantize(Decimal("0.0001"))
    db.execute(
        "INSERT OR REPLACE INTO market_sales"
        "(id,asset,amount,price_usd,tax_usd,seller_net_usd,"
        " seller_uid,seller_addr,buyer_uid,buyer_addr,"
        " seller_txid,stripe_session,ts)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (row["id"], row["asset"], row["amount"],
         float(price_usd), float(tax_usd), float(net_usd),
         row["seller_uid"], row["seller_addr"],
         row["buyer_uid"],  row["buyer_addr"],
         buyer_txid,        row["stripe_session"],
         now))
    # events have no unique key — guard with NOT EXISTS so the crash-
    # recovery path (which re-runs _record_sale for the same listing)
    # can't double-count tax/net revenue
    for kind, cents in (("marketplace_tax", int(float(tax_usd) * 100)),
                        ("marketplace_seller_net",
                         int(float(net_usd) * 100))):
        db.execute(
            "INSERT INTO events(kind,ref,amount,ts)"
            " SELECT ?,?,?,? WHERE NOT EXISTS"
            " (SELECT 1 FROM events WHERE kind=? AND ref=?)",
            (kind, row["id"], cents, now, kind, row["id"]))


def settle_sale(db, chain, listing_id: str,
                session_id: str = None) -> dict:
    """Complete a sale after Stripe payment confirmed.

    Flow:
      1. Re-verify seller still holds the coins (soft-escrow check).
      2. Send full amount from seller → buyer via admin_send Treasury path
         (Treasury acts as settlement intermediary — it has signing keys).
         Actually: we send from Treasury to buyer (Treasury absorbs cost),
         then separately debit seller by creating a spend TX from their addr.
         In v1 we do the honest thing: Treasury fronts the asset, seller's
         balance will reconcile on next withdrawal or we book a pending debt.

    CURRENT (v1.3+): real on-chain escrow.
      - Funded listings lock coins in the escrow vault (2-of-2 ML-DSA
        multisig for new deposits; legacy single-key vault for older ones).
      - Settlement spends those exact escrowed coins vault → buyer.
      - Tax: 3.301% of price_usd is recorded as Treasury revenue.
      - Seller net: 96.699% — recorded as a pending USD payout obligation
        (admin can settle via Stripe payout or on-chain PQB equivalent).
      - No Treasury float: the asset never leaves the escrow vault except
        to the buyer (sale) or back to the seller (cancel/refund).
    """
    row = db.query_one(
        "SELECT * FROM market_listings WHERE id=?", (listing_id,))
    if not row:
        return {"ok": False, "error": "listing not found"}
    # only a 'reserved' listing has a buyer+session attached — an 'open'
    # row has NULL buyer fields, so settling it would send escrowed
    # coins to a NULL address (and retry-loop the webhook forever)
    # 'expired' = checkout window lapsed but an async payment may still
    # settle later — the ORIGINAL session must be allowed to complete.
    if row["status"] not in ("reserved", "expired"):
        return {"ok": False,
                "error": f"listing status is '{row['status']}' — cannot settle"}
    # the webhook must belong to the session that reserved this listing —
    # otherwise a stale/foreign session id could settle someone else's sale
    if row.get("stripe_session"):
        if not session_id or row["stripe_session"] != session_id:
            return {"ok": False, "error": "stripe session mismatch"}
    prev_status = row["status"]

    # Claim the settle BEFORE any irreversible step: 'settling' blocks
    # seller cancel/refund AND competing settles for the whole
    # check+send+record window — otherwise a cancel landing mid-send
    # could refund the seller while this send still pays the buyer,
    # spending the pooled escrow twice for one deposit. A crash leaves
    # a stale 'settling' row; sync_escrow recovers it (verifying on
    # chain whether the escrow->buyer tx actually landed).
    claimed = db.execute(
        "UPDATE market_listings SET status='settling', updated_ts=?"
        " WHERE id=? AND status IN ('reserved','expired')",
        (_now(), listing_id))
    if claimed.rowcount == 0:
        return {"ok": False,
                "error": "listing status changed — cannot settle"}

    # Re-verify the coins are still backing this sale. v2 escrow: the
    # seller's deposit sits in the pooled Escrow vault — settlement
    # spends from the POOL (fungible), so the invariant is vault balance
    # >= listing amount, NOT that this listing's specific UTXO is
    # unspent (another listing's settle may legitimately consume it).
    # The seller's own balance legitimately no longer covers the amount
    # after funding, so it is never checked here. Legacy listings (no
    # escrow_txid) fall back to the seller balance check.
    if row.get("escrow_txid"):
        # check the vault that actually holds THIS deposit — new
        # listings sit in the 2-of-2 multisig, legacy ones in the
        # single-key vault; pooled-balance checks stay honest either way
        src = _escrow_addr_for(db, row)
        if chain.balance(src, row["asset"]) < row["amount"]:
            db.execute(
                "UPDATE market_listings SET status='settle_failed',"
                " updated_ts=? WHERE id=?",
                (_now(), listing_id))
            return {"ok": False,
                    "error": "escrow vault underfunded — listing voided"}
    else:
        # legacy non-escrow listing: coins leave the seller wallet at
        # settlement, so official sellers must still hold amount+reserve
        # AFTER accounting for their other committed listings.
        need = row["amount"]
        if _is_official(row["seller_uid"]):
            need += _official_reserve_units(db, row["asset"])
            other = db.query_one(
                "SELECT COALESCE(SUM(amount),0) s FROM market_listings"
                " WHERE seller_uid=? AND asset=? AND id!=? AND ("
                "   status='funding'"
                "   OR (status IN ('open','reserved','expired','settling')"
                "       AND escrow_txid IS NULL))",
                (row["seller_uid"], row["asset"], listing_id))["s"]
            need += int(other)
        if chain.balance(row["seller_addr"], row["asset"]) < need:
            db.execute(
                "UPDATE market_listings SET status='settle_failed',"
                " updated_ts=? WHERE id=?",
                (_now(), listing_id))
            return {"ok": False,
                    "error": "seller no longer holds the listed coins — "
                             "listing voided"}

    buyer_addr  = row["buyer_addr"]
    asset       = row["asset"]
    amount      = row["amount"]          # base units
    price_usd   = Decimal(str(row["price_usd"]))
    tax_usd     = (price_usd * PLATFORM_TAX_RATE).quantize(Decimal("0.0001"))
    net_usd     = (price_usd * SELLER_NET_RATE ).quantize(Decimal("0.0001"))

    # ── Send asset from the escrow vault holding this deposit to buyer ──
    # The seller's coins were locked at funding time (2-of-2 multisig for
    # new listings, legacy vault for pre-upgrade ones). Settlement moves
    # those exact coins escrow → buyer — real escrow, no Treasury float.
    send_res = _escrow_send(db, chain, _escrow_addr_for(db, row),
                            buyer_addr, amount, asset)
    if not send_res.get("ok"):
        # revert the claim so a Stripe retry can re-settle — the send
        # never happened, nothing was spent
        db.execute(
            "UPDATE market_listings SET status=?, updated_ts=?"
            " WHERE id=? AND status='settling'",
            (prev_status, _now(), listing_id))
        return {
            "ok": False,
            "error": f"escrow→buyer transfer failed: {send_res.get('error')}",
        }

    buyer_txid = send_res.get("txid", "")
    # durable marker BEFORE the bookkeeping rows: if we die between the
    # chain commit and the market_sales insert, sync_escrow's stale-
    # 'settling' recovery finds this txid and finalizes as 'sold'
    # instead of double-sending.
    db.execute(
        "UPDATE market_listings SET settle_txid=?, updated_ts=?"
        " WHERE id=? AND status='settling'",
        (buyer_txid, _now(), listing_id))
    _record_sale(db, row, buyer_txid, now=_now())
    db.execute(
        "UPDATE market_listings SET status='sold', updated_ts=?"
        " WHERE id=? AND status='settling'",
        (_now(), listing_id))

    return {
        "ok":            True,
        "listing_id":    listing_id,
        "asset":         asset,
        "amount_coin":   float(_coin(amount)),
        "buyer_addr":    buyer_addr,
        "buyer_txid":    buyer_txid,
        "price_usd":     float(price_usd),
        "tax_usd":       float(tax_usd),
        "seller_net_usd": float(net_usd),
        "tax_rate_pct":  float(PLATFORM_TAX_RATE * 100),
    }


# ── Always-on treasury book ────────────────────────────────────────────
# The protocol itself is always willing to sell: $5 per 1,000 PQB and
# $5 per 1 RHD, payable by Stripe checkout OR BTC (market/buy-btc).
# ensure_official_listings keeps exactly one buyable listing per SKU,
# escrow-funded from the Treasury vault, and auto-replenishes after a
# sale. RHD activates automatically once Treasury holds RHD inventory
# (genesis supply is finite — currently sold out, so the RHD leg is
# dormant until restocked).
OFFICIAL_UID    = "official-treasury"
OFFICIAL_SKUS   = (
    (config.ASSET_PQB, 1_000 * config.COIN, 5.00),
    (config.ASSET_RHD,         config.COIN, 5.00),
)


def ensure_official_listings(db, chain) -> dict:
    """Keep the treasury book listed. Called from the 30s escrow loop —
    cheap (two COUNT queries) unless a SKU needs (re)funding."""
    from . import admin_send
    w = admin_send.vault_wallet("Treasury") or {}
    treasury_addr = w.get("address")
    if not treasury_addr:
        return {"ok": False, "error": "no Treasury vault"}
    esc_addr = escrow_address(db)
    out = {"created": [], "skipped": []}
    for asset, units, price in OFFICIAL_SKUS:
        # expire-then-recreate: an 'expired' official listing still holds
        # its escrow — cancel it (auto-refunds to Treasury) so the SKU
        # slot frees for a fresh buyable one.
        for stale in db.query(
                "SELECT id FROM market_listings WHERE seller_uid=?"
                " AND asset=? AND amount=? AND status='expired'",
                (OFFICIAL_UID, asset, units)):
            cancel_listing(db, chain, OFFICIAL_UID, stale["id"])
        live = db.query_one(
            "SELECT COUNT(*) c FROM market_listings WHERE seller_uid=?"
            " AND asset=? AND amount=? AND status IN"
            " ('funding','open','reserved','settling')",
            (OFFICIAL_UID, asset, units))["c"]
        if live:
            continue
        if chain.balance(treasury_addr, asset) < units:
            out["skipped"].append(asset)      # e.g. RHD sold out
            continue
        res = create_listing(db, chain, OFFICIAL_UID, treasury_addr,
                             asset, units, price)
        if not res.get("ok"):
            out["skipped"].append(f"{asset}:{res.get('error')}")
            continue
        send = admin_send.send(db, chain, "Treasury", esc_addr,
                               units, asset)
        if not send.get("ok"):
            # leave the 'funding' row — it can't match a deposit that
            # never happened; cancel it so the next pass retries cleanly
            cancel_listing(db, chain, OFFICIAL_UID, res["id"])
            out["skipped"].append(f"{asset}:funding send failed")
            continue
        out["created"].append(res["id"])
    return {"ok": True, **out}


def release_reservation(db, listing_id: str, session_id: str) -> dict:
    """Expire a 'reserved' listing when its Stripe checkout expired unpaid.

    -> 'expired', NOT 'open': async payment methods (bank debit etc.) can
    still complete AFTER the session window and fire
    checkout.session.async_payment_succeeded — the buyer DID pay, so the
    original session must remain able to settle. 'expired' blocks new
    reservations/browse but keeps buyer_addr + stripe_session for the
    late settle; the seller can cancel it for a refund once sure no
    payment is coming."""
    cur = db.execute(
        "UPDATE market_listings SET status='expired', updated_ts=?"
        " WHERE id=? AND status='reserved' AND stripe_session=?",
        (_now(), listing_id, session_id))
    return {"ok": cur.rowcount == 1}


def get_my_listings(db, uid: str) -> list:
    """All listings (any status) for a given seller uid."""
    rows = db.query(
        "SELECT id,asset,amount,price_usd,status,buyer_addr,created_ts,"
        "updated_ts,escrow_txid,escrow_vout"
        " FROM market_listings WHERE seller_uid=?"
        " ORDER BY created_ts DESC LIMIT 200",
        (uid,))
    out = []
    for r in rows:
        tax = round(r["price_usd"] * float(PLATFORM_TAX_RATE), 4)
        out.append({
            **dict(r),
            "amount_coin": float(_coin(r["amount"])),
            "tax_usd":     tax,
            "seller_net_usd": round(r["price_usd"] - tax, 4),
            "tax_rate_pct": float(PLATFORM_TAX_RATE * 100),
        })
    return out


def get_my_purchases(db, uid: str) -> list:
    """Completed purchases for a given buyer uid."""
    rows = db.query(
        "SELECT * FROM market_sales WHERE buyer_uid=?"
        " ORDER BY ts DESC LIMIT 200",
        (uid,))
    return [dict(r) for r in rows]


def get_sales_stats(db) -> dict:
    """Platform-wide totals for the admin dashboard."""
    tot = db.query_one(
        "SELECT COUNT(*) cnt, COALESCE(SUM(price_usd),0) gross,"
        "       COALESCE(SUM(tax_usd),0) tax,"
        "       COALESCE(SUM(seller_net_usd),0) net"
        " FROM market_sales")
    open_ct = db.query_one(
        "SELECT COUNT(*) cnt FROM market_listings WHERE status='open'")
    return {
        "total_sales":    tot["cnt"],
        "gross_usd":      round(tot["gross"], 2),
        "tax_revenue_usd": round(tot["tax"], 2),
        "seller_net_usd": round(tot["net"], 2),
        "open_listings":  open_ct["cnt"],
        "tax_rate_pct":   float(PLATFORM_TAX_RATE * 100),
    }
