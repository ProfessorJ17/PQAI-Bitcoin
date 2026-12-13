"""Stripe rails: Rhodium Token sales ($5) + direct PQB packs.

Webhook-verified crediting only — never trust the client return URL.
Needs env: STRIPE_SECRET_KEY, STRIPE_WEBHOOK_SECRET,
           STRIPE_PRICE_RHD (optional fixed Price ID for $5 RHD).
"""
import json
import os
import time

import stripe

from . import admin, config


def _app_url() -> str:
    return os.environ.get("PQB_APP_URL",
                          "https://pqb.caimeo-ai.online").rstrip("/")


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

# A 'processing' webhook claim older than this is presumed crashed and
# may be reclaimed by a Stripe retry. Generous vs. credit latency
# (admin_send tx build is sub-second) but short vs. Stripe's retry gap.
CLAIM_STALE_S = 600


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
            # Idempotent refund: Stripe can redeliver events (lost 200,
            # dashboard resend) — without a claim key a duplicate
            # 'expired' delivery would restore the credit TWICE.
            # Claim-then-restore: a crash between them under-refunds
            # (safe direction, admin can restore manually) — never
            # double-credits.
            if cc > 0 and uid:
                from . import redeem as _redeem
                ck = "stripe_exp_credit:" + str(sess.get("id"))
                claim = db.execute(
                    "INSERT OR IGNORE INTO settings(key,value)"
                    " VALUES(?,?)", (ck, str(uid)))
                if claim.rowcount == 1:
                    try:
                        _redeem.restore_credit_cents(db, uid, cc)
                    except Exception:
                        db.execute(
                            "DELETE FROM settings WHERE key=?", (ck,))
                        raise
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
    # credit EXACTLY once. Two-phase claim: INSERT as 'processing', mark
    # 'done' only after the credit lands. A process crash between claim
    # and credit leaves a stale 'processing' row that a later retry can
    # reclaim — the old claim-then-lose design permanently dropped paid
    # purchases on any restart mid-webhook.
    now = int(time.time())
    was_reclaim = False
    orig_claim_ts = now
    claim = db.execute(
        "INSERT OR IGNORE INTO webhook_processed(event_id,kind,ts,status)"
        " VALUES(?,?,?,'processing')", (sess["id"], kind, now))
    if claim.rowcount == 0:
        row = db.query_one(
            "SELECT status,ts FROM webhook_processed WHERE event_id=?",
            (sess["id"],))
        if not row or row["status"] == "done":
            return {"ok": True, "duplicate": True}, 200
        # 'processing': either a concurrent delivery is mid-credit, or a
        # crashed one left it stale. Reclaim only after CLAIM_STALE_S.
        if now - int(row["ts"]) < CLAIM_STALE_S:
            # non-2xx -> Stripe retries later; by then the winner has
            # either finished ('done') or gone stale and been reclaimed
            return {"ok": False, "error": "credit in progress"}, 409
        orig_claim_ts = int(row["ts"])
        reclaim = db.execute(
            "UPDATE webhook_processed SET ts=?,kind=? "
            "WHERE event_id=? AND status='processing'",
            (now, kind, sess["id"]))
        if reclaim.rowcount == 0:
            return {"ok": True, "duplicate": True}, 200
        was_reclaim = True

    def _release():
        db.execute("DELETE FROM webhook_processed WHERE event_id=?",
                   (sess["id"],))

    def _done():
        db.execute("UPDATE webhook_processed SET status='done' "
                   "WHERE event_id=?", (sess["id"],))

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
        # reclaim-after-crash dedupe: if the first attempt already paid
        # out (rhodiate_mints/events row exists for this session) but
        # died before marking the claim done, re-minting would DOUBLE-PAY.
        # On a reclaim also verify ON CHAIN — the marker rows are written
        # AFTER the send commits, so a crash inside that gap leaves no
        # marker at all. sess.created floors the search so a customer's
        # earlier identical purchase can't false-match.
        rhd_amt = qty * config.COIN
        sess_floor = int(sess.get("created") or orig_claim_ts)
        minted = db.query_one(
            "SELECT 1 x FROM rhodium_mints WHERE ref=?", (sess["id"],))
        landed = (not minted) and was_reclaim and _treasury_payout_landed(
            db, addr, rhd_amt, config.ASSET_RHD, sess_floor)
        if minted or landed:
            if landed:
                # backfill the audit markers the crashed attempt never
                # reached — the on-chain payout is proven, the ledger
                # rows are bookkeeping
                db.execute(
                    "INSERT INTO rhodium_mints(to_addr,amount,ref,ts)"
                    " VALUES(?,?,?,?)",
                    (addr, rhd_amt, sess["id"], now))
                db.execute(
                    "INSERT INTO events(kind,ref,amount,ts)"
                    " VALUES('rhd_sale',?,?,?)",
                    (sess["id"], qty, now))
            admin.audit(db, "stripe", "rhd_credit_recovered",
                        {"uid": uid, "session": sess["id"]})
            _done()
            return {"ok": True, "credited": "already"}, 200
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
        _done()
        return {"ok": True, "credited": {"rhd": qty}}, 200

    if kind == "pqb":
        try:
            amount = int(md.get("pqb_amount", "0"))
        except Exception:
            _release()
            return {"ok": False, "error": "bad pqb_amount"}, 400
        # same reclaim dedupe as rhd: a completed-then-crashed attempt
        # already wrote its 'trade' event — don't pay twice. Reclaims
        # additionally verify on chain (markers post-date the send).
        sess_floor = int(sess.get("created") or orig_claim_ts)
        traded = db.query_one(
            "SELECT 1 x FROM events WHERE kind='trade' AND ref=?",
            (sess["id"],))
        landed = (not traded) and was_reclaim and _treasury_payout_landed(
            db, addr, amount, config.ASSET_PQB, sess_floor)
        if traded or landed:
            if landed:
                db.execute(
                    "INSERT INTO events(kind,ref,amount,ts)"
                    " VALUES('trade',?,?,?)",
                    (sess["id"], amount, now))
            admin.audit(db, "stripe", "pqb_credit_recovered",
                        {"uid": uid, "session": sess["id"]})
            _done()
            return {"ok": True, "credited": "already"}, 200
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
        _done()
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
            # reclaim-after-crash edge: the first attempt may have
            # settled on-chain then died before marking the claim done.
            # If the listing is already 'sold' against THIS session,
            # the sale is complete — don't release the claim into an
            # endless settle-fail/retry loop.
            lrow = db.query_one(
                "SELECT status,stripe_session FROM market_listings "
                "WHERE id=?", (listing_id,))
            if lrow and lrow["status"] == "sold" \
                    and (not lrow["stripe_session"]
                         or lrow["stripe_session"] == sess.get("id")):
                admin.audit(db, "stripe", "mkt_sale_recovered",
                            {"listing_id": listing_id,
                             "session": sess["id"]})
                _done()
                return {"ok": True, "settled": "already"}, 200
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
        _done()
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
    3.301 % tax is applied server-side in handle_webhook on confirmation.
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
                        f"3.301 % platform tax included"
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


def _treasury_payout_landed(db, addr: str, amount: int,
                            asset: str, since_ts: int) -> bool:
    """True if a Treasury->addr transfer of exactly `amount` `asset`
    exists in mempool or recent confirmed txs, admitted at/after
    `since_ts`. Reclaim dedupe for the crash window between the chain
    commit and the rhodium_mints/events marker write — without it a
    stale 'processing' webhook retry would mint twice. `since_ts` is
    this session's ORIGINAL claim time: a customer's earlier identical
    purchase predates it and can't false-match."""
    from . import admin_send
    from .btc_rails import _input_owner
    w = admin_send.vault_wallet("Treasury") or {}
    treasury = w.get("address")
    if not treasury:
        return False
    floor = (since_ts or 0) - 30
    candidates = []
    for r in db.query("SELECT data_json,ts FROM mempool"):
        try:
            candidates.append((json.loads(r["data_json"]),
                               int(r["ts"] or 0)))
        except Exception:
            pass
    for r in db.query(
            "SELECT data_json,timestamp FROM txs"
            " ORDER BY timestamp DESC LIMIT 2000"):
        try:
            candidates.append((json.loads(r["data_json"]),
                               int(r["timestamp"] or 0)))
        except Exception:
            pass
    for t, tts in candidates:
        if floor and tts and tts < floor:
            continue
        try:
            outs = t.get("outputs") or []
            hit = False
            for o in outs:
                try:
                    if o.get("owner") == addr \
                            and o.get("asset", config.ASSET_PQB) == asset \
                            and int(o.get("amount") or 0) == amount:
                        hit = True
                        break
                except (TypeError, ValueError):
                    continue
            if not hit:
                continue
            ins = t.get("inputs") or []
            if not ins:
                continue
            owners = {_input_owner(db, i) for i in ins}
            if owners and all(o == treasury for o in owners):
                return True
        except Exception:
            continue
    return False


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
