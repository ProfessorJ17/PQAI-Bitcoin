"""Stripe rails: Rhodium Token sales ($5) + direct PQB packs.

Webhook-verified crediting only — never trust the client return URL.
Needs env: STRIPE_SECRET_KEY, STRIPE_WEBHOOK_SECRET,
           STRIPE_PRICE_RHD (optional fixed Price ID for $5 RHD).
"""
import os
import time

import stripe

from . import admin, config


def _app_url() -> str:
    return os.environ.get("PQB_APP_URL",
                          "https://app.welcome-back.online").rstrip("/")


def _init():
    stripe.api_key = os.environ.get("STRIPE_SECRET_KEY", "")


def rhd_price_usd() -> float:
    return float(admin.get_param(_DB, "rhd_price_usd")) \
        if _DB is not None else config.RHD_PRICE_USD


def pqb_usd_price() -> float:
    return float(admin.get_param(_DB, "pqb_usd_price")) \
        if _DB is not None else 1.0


def pqb_sale_price() -> float:
    """Price charged when SELLING PQB for USD (Stripe checkout + credit
    paths): marketplace VWAP when real trades exist, else the oracle
    floor — the same source the portal displays, so buyers can't arb
    treasury sales against marketplace sellers."""
    oracle = pqb_usd_price()
    try:
        from . import marketplace
        if _DB is not None:
            mp = marketplace.market_price(_DB, config.ASSET_PQB, oracle)
            px = float(mp.get("market_usd") or 0)
            if px > 0:
                return px
    except Exception:
        pass
    return oracle


_DB = None


def bind(db):
    global _DB
    _DB = db
    _init()


def create_rhd_checkout(uid: str, email: str, quantity: int = 1):
    """$5-per-Rhodium checkout. Returns {checkoutUrl} or {error}."""
    if quantity < 1 or quantity > 1000:
        return {"ok": False, "error": "quantity 1..1000"}
    _init()
    if not stripe.api_key:
        return {"ok": False, "error": "stripe not configured"}
    price_id = os.environ.get("STRIPE_PRICE_RHD")
    try:
        if price_id:
            sess = stripe.checkout.Session.create(
                mode="payment", customer_email=email,
                line_items=[{"price": price_id, "quantity": quantity}],
                metadata={"kind": "rhd", "uid": uid, "qty": str(quantity)},
                success_url=f"{_app_url()}/?paid=rhd",
                cancel_url=f"{_app_url()}/?cancel=1")
        else:
            sess = stripe.checkout.Session.create(
                mode="payment", customer_email=email,
                line_items=[{"price_data": {
                    "currency": "usd",
                    "unit_amount": int(rhd_price_usd() * 100),
                    "product_data": {"name": f"{quantity} Rhodium Token(s)"}},
                    # MUST be `quantity` — metadata.qty mints that many RHD;
                    # quantity:1 here would sell N tokens for the price of 1
                    "quantity": quantity}],
                metadata={"kind": "rhd", "uid": uid, "qty": str(quantity)},
                success_url=f"{_app_url()}/?paid=rhd",
                cancel_url=f"{_app_url()}/?cancel=1")
        return {"ok": True, "checkoutUrl": sess.url, "session": sess.id}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def create_pqb_checkout(uid: str, email: str, usd_amount: float,
                        credit_cents: int = 0):
    """Buy PQB directly with card. PQB amount fixed at purchase-time oracle.
    credit_cents = RHD voucher credit applied as a discount — caller
    deducts it from the user's balance when the session is created."""
    _init()
    if not stripe.api_key:
        return {"ok": False, "error": "stripe not configured"}
    if usd_amount < 1 or usd_amount > 100_000:
        return {"ok": False, "error": "amount $1..$100,000"}
    charge_usd = usd_amount - credit_cents / 100.0
    if charge_usd < 0.5:
        return {"ok": False, "error": "credit covers purchase — use claim"}
    pqb = usd_amount / pqb_sale_price()
    # Minted amount lands in a SQLite INTEGER UTXO column — a purchase
    # large enough to exceed DB_SAFE_MAX would pay Stripe successfully
    # then fail crediting forever (webhook retry loop, user paid, no
    # coins). Reject up front with the real ceiling instead.
    pqb_units = int(pqb * config.COIN)
    if pqb_units > config.DB_SAFE_MAX:
        max_coins = config.DB_SAFE_MAX // config.COIN
        return {"ok": False,
                "error": f"amount too large — max {max_coins:,} PQB "
                         f"per purchase at current price"}
    try:
        sess = stripe.checkout.Session.create(
            mode="payment", customer_email=email,
            line_items=[{"price_data": {
                "currency": "usd",
                "unit_amount": int(round(charge_usd * 100)),
                "product_data": {"name": f"{pqb:,.8f} PQ-Bitcoin"
                                 + (f" (${credit_cents/100:.2f} credit)"
                                    if credit_cents else "")}},
                "quantity": 1}],
            metadata={"kind": "pqb", "uid": uid,
                      "pqb_amount": f"{pqb_units}",
                      "credit_cents": str(int(credit_cents))},
            success_url=f"{_app_url()}/?paid=pqb",
            cancel_url=f"{_app_url()}/?cancel=1")
        return {"ok": True, "checkoutUrl": sess.url,
                "pqb": pqb, "charge_usd": charge_usd,
                "credit_applied": credit_cents / 100.0,
                "session": sess.id}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def handle_webhook(payload: bytes, sig_header: str, chain, db):
    """Verify signature, credit ledger on checkout.session.completed."""
    _init()
    secret = os.environ.get("STRIPE_WEBHOOK_SECRET", "")
    if not stripe.api_key or not secret:
        return {"ok": False, "error": "stripe webhook not configured"}, 503
    try:
        event = stripe.Webhook.construct_event(payload, sig_header, secret)
    except Exception as e:
        return {"ok": False, "error": f"bad signature: {e}"}, 400

    sess = event["data"]["object"]

    # Abandoned checkout: pqb sessions deduct voucher credit optimistically
    # at creation. If the session expires unpaid, refund it — otherwise
    # credit leaks out of the user's balance for a purchase never made.
    if event["type"] == "checkout.session.expired":
        md = sess.get("metadata") or {}
        if md.get("kind") == "pqb":
            try:
                cc = int(md.get("credit_cents", "0") or 0)
            except Exception:
                cc = 0
            uid = md.get("uid")
            if cc > 0 and uid:
                from . import redeem as _redeem
                _redeem.restore_credit_cents(db, uid, cc)
                admin.audit(db, "stripe", "credit_refund_expired",
                            {"uid": uid, "cents": cc,
                             "session": sess.get("id")})
        # marketplace: release the listing reservation so it doesn't
        # stay locked 'reserved' forever after an abandoned checkout
        if md.get("kind") == "marketplace_buy":
            lid = md.get("listing_id")
            if lid:
                from . import marketplace as _mkt_rel
                rel = _mkt_rel.release_reservation(
                    db, lid, sess.get("id"))
                if rel.get("ok"):
                    admin.audit(db, "stripe", "mkt_reservation_released",
                                {"listing_id": lid,
                                 "session": sess.get("id")})
        return {"ok": True, "ignored": "session expired"}, 200

    # async payment methods (bank debit, wallets) can complete a session
    # with payment_status="unpaid" — crediting then mints coins for money
    # never received. Only paid sessions (or async_payment_succeeded,
    # which always arrives paid) may credit.
    if event["type"] not in ("checkout.session.completed",
                             "checkout.session.async_payment_succeeded"):
        return {"ok": True, "ignored": event["type"]}, 200
    # "no_payment_required" means Stripe collected nothing (100%-off
    # coupon etc.) — that must never mint coins either.
    if sess.get("payment_status") != "paid":
        return {"ok": True,
                "ignored": f"payment_status={sess.get('payment_status')}"}, 200

    md = sess.get("metadata") or {}
    kind, uid = md.get("kind"), md.get("uid")
    if kind not in ("rhd", "pqb", "marketplace_buy"):
        return {"ok": False, "error": "unknown kind"}, 400
    # marketplace_buy uses buyer_uid; rhd/pqb use uid
    if kind == "marketplace_buy":
        uid = md.get("buyer_uid")
    if not uid:
        return {"ok": False, "error": "no uid in metadata"}, 400

    # Idempotency: Stripe retries webhook deliveries, and a session must
    # credit EXACTLY once. Claim the session id before crediting; release
    # the claim on any failure so a legitimate retry can reprocess.
    claim = db.execute(
        "INSERT OR IGNORE INTO webhook_processed(event_id,kind,ts)"
        " VALUES(?,?,?)", (sess["id"], kind, int(time.time())))
    if claim.rowcount == 0:
        return {"ok": True, "duplicate": True}, 200

    def _release():
        db.execute("DELETE FROM webhook_processed WHERE event_id=?",
                   (sess["id"],))

    # resolve user's PQB address (registered wallet) — not needed for marketplace_buy
    # (buyer_addr comes from checkout metadata)
    addr = None
    if kind in ("rhd", "pqb"):
        addr = db.get_setting(f"user_addr:{uid}")
        if not addr:
            _release()
            return {"ok": False, "error": "user has no PQB address"}, 400

    if kind == "rhd":
        try:
            qty = int(md.get("qty", "1"))
        except Exception:
            _release()
            return {"ok": False, "error": "bad qty"}, 400
        res = _mint_rhd(chain, db, addr, qty, ref=sess["id"])
        if not res.get("ok"):
            _release()
            admin.audit(db, "stripe", "rhd_credit_failed",
                        {"uid": uid, "qty": qty, "err": res.get("error")})
            return {"ok": False,
                    "error": f"treasury payout failed: {res.get('error')}"}, 502
        db.execute(
            "INSERT INTO events(kind,ref,amount,ts) VALUES('rhd_sale',?,?,?)",
            (sess["id"], qty, int(time.time())))
        admin.audit(db, "stripe", "rhd_credit",
                    {"uid": uid, "qty": qty, "session": sess["id"]})
        return {"ok": True, "credited": {"rhd": qty}}, 200

    if kind == "pqb":
        try:
            amount = int(md.get("pqb_amount", "0"))
        except Exception:
            _release()
            return {"ok": False, "error": "bad pqb_amount"}, 400
        res = _mint_pqb(chain, db, addr, amount, ref=sess["id"])
        if not res.get("ok"):
            _release()
            admin.audit(db, "stripe", "pqb_credit_failed",
                        {"uid": uid, "pqb": amount, "err": res.get("error")})
            return {"ok": False,
                    "error": f"treasury payout failed: {res.get('error')}"}, 502
        db.execute(
            "INSERT INTO events(kind,ref,amount,ts) VALUES('trade',?,?,?)",
            (sess["id"], amount, int(time.time())))
        admin.audit(db, "stripe", "pqb_credit",
                    {"uid": uid, "pqb": amount, "session": sess["id"]})
        return {"ok": True, "credited": {"pqb": amount}}, 200

    if kind == "marketplace_buy":
        listing_id = md.get("listing_id")
        buyer_uid  = md.get("buyer_uid")
        buyer_addr = md.get("buyer_addr")
        if not listing_id or not buyer_uid or not buyer_addr:
            _release()
            return {"ok": False, "error": "marketplace metadata incomplete"}, 400
        from . import marketplace as _mkt
        res = _mkt.settle_sale(db, chain, listing_id,
                               session_id=sess.get("id"))
        if not res.get("ok"):
            _release()
            admin.audit(db, "stripe", "mkt_settle_failed",
                        {"listing_id": listing_id, "err": res.get("error")})
            return {"ok": False,
                    "error": f"marketplace settlement failed: {res.get('error')}"}, 502
        admin.audit(db, "stripe", "mkt_sale",
                    {"listing_id": listing_id, "buyer": buyer_uid,
                     "tax_usd": res.get("tax_usd"),
                     "seller_net": res.get("seller_net_usd"),
                     "session": sess["id"]})
        return {"ok": True, "settled": res}, 200

    _release()   # unreachable (kind pre-checked) — defensive
    return {"ok": False, "error": "unknown kind"}, 400


# ── Marketplace checkout ──────────────────────────────────────────────

def create_marketplace_checkout(buyer_uid: str, buyer_email: str,
                                buyer_addr: str, listing_id: str,
                                price_usd: float, asset: str,
                                amount_coin: float) -> dict:
    """Stripe checkout for a P2P listing.
    Buyer pays the full gross price_usd.
    33.01 % tax is applied server-side in handle_webhook on confirmation.
    """
    _init()
    if not stripe.api_key:
        return {"ok": False, "error": "stripe not configured"}
    if price_usd < 0.50:
        return {"ok": False, "error": "listing price below Stripe minimum ($0.50)"}
    label = f"{amount_coin:,.6f} {asset}"
    try:
        sess = stripe.checkout.Session.create(
            mode="payment",
            customer_email=buyer_email,
            line_items=[{"price_data": {
                "currency": "usd",
                "unit_amount": int(round(price_usd * 100)),
                "product_data": {
                    "name": f"PQB Marketplace — {label}",
                    "description": (
                        f"P2P listing {listing_id[:8]}… · "
                        f"33.01 % platform tax included"
                    ),
                }},
                "quantity": 1}],
            metadata={
                "kind":       "marketplace_buy",
                "buyer_uid":  buyer_uid,
                "buyer_addr": buyer_addr,
                "listing_id": listing_id,
                "price_usd":  str(price_usd),
            },
            success_url=f"{_app_url()}/?paid=mkt&lid={listing_id}",
            cancel_url =f"{_app_url()}/?cancel=mkt&lid={listing_id}",
        )
        return {"ok": True, "checkoutUrl": sess.url, "session": sess.id}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _mint_rhd(chain, db, to_addr, whole_tokens: int, ref: str):
    """RHD sales spend the Treasury's RHD UTXO — real tx, no minting.
    Fails honestly if Treasury is out of RHD (admin must restock)."""
    from . import admin_send
    amount = whole_tokens * config.COIN
    res = admin_send.send(db, chain, "Treasury", to_addr, amount,
                          config.ASSET_RHD)
    if res.get("ok"):
        db.execute(
            "INSERT INTO rhodium_mints(to_addr,amount,ref,ts) VALUES(?,?,?,?)",
            (to_addr, amount, ref, int(time.time())))
    return res


def _mint_pqb(chain, db, to_addr, amount: int, ref: str):
    """PQB sales spend the Treasury's PQB UTXO — real tx, no minting."""
    from . import admin_send
    return admin_send.send(db, chain, "Treasury", to_addr, amount,
                           config.ASSET_PQB)


def _credit_asset(chain, db, to_addr, amount, asset, ref):
    """DEPRECATED silent-mint path — kept only for BTC deposits which
    credit against real BTC received (not inflation)."""
    txid = "MINT-" + __import__("hashlib").sha3_256(
        f"{ref}:{to_addr}:{amount}:{asset}".encode()).hexdigest()[:32]
    vout = 0
    while db.query_one("SELECT 1 x FROM utxos WHERE txid=? AND vout=?",
                       (txid, vout)):
        vout += 1
    h = int(db.get_meta("tip_height"))
    db.execute(
        "INSERT INTO utxos(txid,vout,owner,amount,asset,height)"
        " VALUES(?,?,?,?,?,?)", (txid, vout, to_addr, amount, asset, h))
