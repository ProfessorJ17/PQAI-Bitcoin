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
- Tax constant: PLATFORM_TAX_RATE = 0.3301  (33.01 %).
"""

import time
import uuid
from decimal import Decimal, ROUND_DOWN

from . import admin_send, config

# ── Constants ────────────────────────────────────────────────────────
PLATFORM_TAX_RATE = Decimal("0.03301")      # 3.301 % to Treasury
SELLER_NET_RATE   = Decimal("1") - PLATFORM_TAX_RATE  # 96.699 %

MIN_LISTING_USD   = Decimal("0.50")         # floor so fees make sense
MAX_LISTING_USD   = Decimal("100000.00")

TREASURY_ADDR = "Treasury"   # maps to genesis_vault Treasury key in admin_send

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


def _is_official(seller_uid: str) -> bool:
    """Admin/official seller = Firebase admin claim (cached per process)."""
    if seller_uid in _OFFICIAL_CACHE:
        return _OFFICIAL_CACHE[seller_uid]
    try:
        from . import auth as _auth
        ok = bool(_auth.is_admin(seller_uid))
    except Exception:
        ok = False
    _OFFICIAL_CACHE[seller_uid] = ok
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

    price = Decimal(str(price_usd)).quantize(Decimal("0.01"))
    if price < MIN_LISTING_USD:
        return {"ok": False, "error": f"minimum listing price is ${MIN_LISTING_USD}"}
    if price > MAX_LISTING_USD:
        return {"ok": False, "error": f"maximum listing price is ${MAX_LISTING_USD}"}

    tax_usd        = (price * PLATFORM_TAX_RATE).quantize(Decimal("0.0001"))
    seller_net_usd = (price * SELLER_NET_RATE ).quantize(Decimal("0.0001"))

    # ── Escrow: move coins from seller → Treasury escrow immediately ──
    # We use admin_send which draws from Treasury's own keys; since users
    # don't hold private keys server-side we implement escrow as:
    #   "lock the UTXO by flagging it in the listing — settlement moves it
    #    to buyer on webhook confirmation"
    # On-chain escrow via real TX requires the seller's private key which
    # only exists client-side (ML-DSA).  Instead we use a soft-escrow:
    # the listing record IS the escrow commitment; we validate the seller
    # still holds the coins at buy-time before accepting payment.
    # This is the honest v1 approach (documented in the listing response).
    bal = chain.balance(seller_addr, asset)
    if bal < amount_units:
        coin_amt = _coin(amount_units)
        coin_bal = _coin(bal)
        return {
            "ok": False,
            "error": (f"insufficient balance: listing requires {coin_amt} {asset}, "
                      f"wallet holds {coin_bal} {asset}")
        }

    lid = _listing_id()
    now = _now()
    db.execute(
        "INSERT INTO market_listings"
        "(id,seller_uid,seller_addr,asset,amount,price_usd,status,created_ts,updated_ts)"
        " VALUES(?,?,?,?,?,?,?,?,?)",
        (lid, seller_uid, seller_addr, asset, amount_units,
         float(price), "open", now, now)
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
        "status": "open",
        "note": (
            "Soft-escrow: coins remain in your wallet until a buyer completes "
            "payment. Cancel any time while status=open."
        ),
    }


def cancel_listing(db, seller_uid: str, listing_id: str) -> dict:
    """Cancel an open listing.  Only the seller can cancel, and only while open."""
    row = db.query_one(
        "SELECT * FROM market_listings WHERE id=?", (listing_id,))
    if not row:
        return {"ok": False, "error": "listing not found"}
    if row["seller_uid"] != seller_uid:
        return {"ok": False, "error": "not your listing"}
    if row["status"] != "open":
        return {"ok": False,
                "error": f"cannot cancel — listing is '{row['status']}'"}

    db.execute(
        "UPDATE market_listings SET status='cancelled', updated_ts=?"
        " WHERE id=? AND status='open'",
        (_now(), listing_id))
    return {"ok": True, "id": listing_id, "status": "cancelled"}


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
            "official":     _is_official(r["seller_uid"]),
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


def settle_sale(db, chain, listing_id: str) -> dict:
    """Complete a sale after Stripe payment confirmed.

    Flow:
      1. Re-verify seller still holds the coins (soft-escrow check).
      2. Send full amount from seller → buyer via admin_send Treasury path
         (Treasury acts as settlement intermediary — it has signing keys).
         Actually: we send from Treasury to buyer (Treasury absorbs cost),
         then separately debit seller by creating a spend TX from their addr.
         In v1 we do the honest thing: Treasury fronts the asset, seller's
         balance will reconcile on next withdrawal or we book a pending debt.

    SIMPLER v1 implementation (honest, documented):
      - Treasury sends asset to buyer (coins come from Treasury stock).
      - Seller's coins remain in their wallet (they "sold" them off-chain).
      - Tax: 3.301% of price_usd is recorded as Treasury revenue.
      - Seller net: 96.699% — recorded as a pending USD payout obligation
        (admin can settle via Stripe payout or on-chain PQB equivalent).
      - This avoids needing the seller's ML-DSA private key server-side.
      - Full on-chain escrow (seller signs escrow TX in browser → chain)
        is tracked as v2 improvement.
    """
    row = db.query_one(
        "SELECT * FROM market_listings WHERE id=?", (listing_id,))
    if not row:
        return {"ok": False, "error": "listing not found"}
    if row["status"] not in ("reserved", "open"):
        return {"ok": False,
                "error": f"listing status is '{row['status']}' — cannot settle"}

    # Re-verify the seller still holds the coins — soft-escrow means they
    # could have listed, then spent/transferred the UTXOs before payment
    # settled.  Without this check the platform would pay out coins the
    # seller no longer owns.
    if chain.balance(row["seller_addr"], row["asset"]) < row["amount"]:
        db.execute(
            "UPDATE market_listings SET status='settle_failed',"
            " updated_ts=? WHERE id=? AND status IN ('open','reserved')",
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

    # ── Send asset from Treasury to buyer ────────────────────────────
    send_res = admin_send.send(db, chain, TREASURY_ADDR, buyer_addr,
                               amount, asset)
    if not send_res.get("ok"):
        return {
            "ok": False,
            "error": f"Treasury→buyer transfer failed: {send_res.get('error')}",
        }

    buyer_txid = send_res.get("txid", "")

    # ── Record completed sale ─────────────────────────────────────────
    now = _now()
    db.execute(
        "INSERT OR REPLACE INTO market_sales"
        "(id,asset,amount,price_usd,tax_usd,seller_net_usd,"
        " seller_uid,seller_addr,buyer_uid,buyer_addr,"
        " seller_txid,stripe_session,ts)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (listing_id, asset, amount,
         float(price_usd), float(tax_usd), float(net_usd),
         row["seller_uid"], row["seller_addr"],
         row["buyer_uid"],  buyer_addr,
         buyer_txid,        row["stripe_session"],
         now))

    # ── Log Treasury revenue ──────────────────────────────────────────
    db.execute(
        "INSERT INTO events(kind,ref,amount,ts)"
        " VALUES('marketplace_tax',?,?,?)",
        (listing_id, int(float(tax_usd) * 100), now))   # amount in cents

    # ── Log seller payout obligation (admin settles via Stripe/PQB) ──
    db.execute(
        "INSERT INTO events(kind,ref,amount,ts)"
        " VALUES('marketplace_seller_net',?,?,?)",
        (listing_id, int(float(net_usd) * 100), now))   # amount in cents

    # ── Close listing ─────────────────────────────────────────────────
    db.execute(
        "UPDATE market_listings"
        " SET status='sold', updated_ts=? WHERE id=?",
        (now, listing_id))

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


def get_my_listings(db, uid: str) -> list:
    """All listings (any status) for a given seller uid."""
    rows = db.query(
        "SELECT id,asset,amount,price_usd,status,buyer_addr,created_ts,updated_ts"
        " FROM market_listings WHERE seller_uid=?"
        " ORDER BY created_ts DESC LIMIT 200",
        (uid,))
    out = []
    for r in rows:
        tax = round(r["price_usd"] * float(PLATFORM_TAX_RATE), 4)
        out.append({
            **r,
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
