import asyncio
import datetime as dt
import logging
import random
import aiohttp
from config import (ADMIN_IDS, WALLET, TRONGRID_API_KEY, USDT_CONTRACT, PLANS, PAYMENT_TTL_MIN, PAYMENT_GRACE_HOURS,
                    DISCOUNT_GRACE_HOURS, LOOKBACK_EXTRA_HOURS, INTRO_PRICE_1M)
import db

log = logging.getLogger("payments")

REUSE_MARGIN_MIN = 15  # an open request is shown again only if it still has at least this long to live
MAX_PAGES = 10

_new_lock = asyncio.Lock()  # two checkouts must not pick the same amount
_process_lock = asyncio.Lock()  # the background loop and the "check now" button must not run together


def fmt_amount(micro: int) -> str:
    return f"{micro / 1_000_000:.2f}" if micro % 10_000 == 0 else f"{micro / 1_000_000:.4f}"


async def intro_eligible(uid: int) -> bool:
    """The first-month price is for people who have never paid."""
    return INTRO_PRICE_1M > 0 and not await db.has_paid(uid)


def price_for(plan: str, pct: int = 0, intro: bool = False):
    """(price in micro-USDT, True if it is the first-month price). The cheaper offer wins; they never stack."""
    price = PLANS[plan]["price"] * 1_000_000 * (100 - pct) // 100
    first = INTRO_PRICE_1M * 1_000_000
    if intro and plan == "1m" and 0 < first < price:
        return first, True
    return price, False


def intro_pct() -> int:
    """Stored with a first-month request, so it gets the short matching window of a discount."""
    return max(1, round(100 - INTRO_PRICE_1M * 100 / PLANS["1m"]["price"]))


async def new_payment(uid: int, plan: str, pct: int = 0, promo: str | None = None, price: int | None = None):
    """Creates a unique amount (price, minus any promo discount, plus a few cents) so the
    payment can be matched automatically. Tapping the same plan again returns the open request."""
    base = price_for(plan, pct)[0] if price is None else price
    async with _new_lock:
        rows = await db.matchable_payments(PAYMENT_TTL_MIN, PAYMENT_GRACE_HOURS + LOOKBACK_EXTRA_HOURS)
        now = dt.datetime.now(dt.timezone.utc)
        reuse_after = now - dt.timedelta(minutes=PAYMENT_TTL_MIN - REUSE_MARGIN_MIN)
        for p in rows:
            if (p["status"] == "pending" and p["user_id"] == uid and p["plan"] == plan
                    and p["promo_code"] == promo and p["discount_pct"] == pct
                    and p["created_at"] > reuse_after and 0 <= p["amount_micro"] - base < 1_000_000):
                return p
        taken = {p["amount_micro"] for p in rows}
        # Prefer the round price itself when no other person's request could be confused with it
        # (the user's own older requests are fine: they are the same person).
        if base not in {p["amount_micro"] for p in rows if p["user_id"] != uid}:
            return await db.create_payment(uid, plan, base, promo, pct)
        # whole cents first; four decimals only if all 99 cent amounts are taken
        for step, count in ((10_000, 99), (100, 9999)):
            free = [a for a in (base + i * step for i in range(1, count + 1)) if a not in taken]
            if free:
                return await db.create_payment(uid, plan, random.choice(free), promo, pct)
    raise RuntimeError("no free amount")


async def _transfers(session, since_ms: int):
    """Confirmed incoming USDT transfers since `since_ms`, oldest first. Raises on API errors."""
    headers = {"TRON-PRO-API-KEY": TRONGRID_API_KEY} if TRONGRID_API_KEY else {}
    params = {"only_to": "true", "only_confirmed": "true", "limit": 200, "contract_address": USDT_CONTRACT,
              "min_timestamp": since_ms, "order_by": "block_timestamp,asc"}
    out = []
    for _ in range(MAX_PAGES):
        async with session.get(f"https://api.trongrid.io/v1/accounts/{WALLET}/transactions/trc20",
                               params=params, headers=headers, timeout=aiohttp.ClientTimeout(total=20)) as r:
            r.raise_for_status()
            j = await r.json()
        out += j.get("data", [])
        mark = (j.get("meta") or {}).get("fingerprint")
        if not mark:
            break
        params = {**params, "fingerprint": mark}
    else:
        log.warning("more than %s pages of transfers; the newest ones were not read", MAX_PAGES)
    return out


def _is_usdt_transfer(tx) -> bool:
    # "Approval" events appear in the same list and move no money
    return (tx.get("type") == "Transfer" and tx.get("to") == WALLET
            and tx.get("token_info", {}).get("address") == USDT_CONTRACT)


def _window_s(p) -> int:
    return (DISCOUNT_GRACE_HOURS if p["discount_pct"] else PAYMENT_GRACE_HOURS) * 3600


OVERPAY_TOLERANCE = 990_000  # a transfer up to 0.99 USDT above the request still counts (e.g. fees added on top)


def _match(rows, value: int, ts: float):
    """An exact amount wins. Otherwise an overpayment (up to OVERPAY_TOLERANCE) is accepted only when
    exactly one open request could be meant; an ambiguous one is left for a human to resolve."""
    fits = [p for p in rows if -120 <= ts - p["created_at"].timestamp() <= _window_s(p)]
    exact = [p for p in fits if p["amount_micro"] == value]
    if exact:
        return max(exact, key=lambda p: (p["status"] == "pending", p["created_at"]))
    near = [p for p in fits if 0 < value - p["amount_micro"] <= OVERPAY_TOLERANCE]
    return near[0] if len(near) == 1 else None


async def _notify(bot, chat, text):
    try:
        await bot.send_message(chat, text)
    except Exception:
        log.exception("notify failed")


async def process(bot) -> int:
    """Matches open payment requests with incoming wallet transfers. Returns the number confirmed."""
    async with _process_lock:
        rows = list(await db.matchable_payments(PAYMENT_TTL_MIN, PAYMENT_GRACE_HOURS + LOOKBACK_EXTRA_HOURS))
        if not rows:
            return 0
        since = min(p["created_at"].timestamp() for p in rows) - 120
        async with aiohttp.ClientSession() as s:
            txs = await _transfers(s, int(since * 1000))
        done = 0
        for tx in txs:
            if not _is_usdt_transfer(tx):
                continue
            value, ts, txid = int(tx["value"]), tx["block_timestamp"] / 1000, tx["transaction_id"]
            p = _match(rows, value, ts)
            if p is None or await db.txid_used(txid):
                continue
            end = await db.settle_payment(p["id"], txid, PLANS[p["plan"]]["days"])
            rows.remove(p)
            if end is None:
                continue
            done += 1
            title = PLANS[p["plan"]]["title"]
            await _notify(bot, p["user_id"],
                          f"✅ Payment confirmed!\nYour <b>{title}</b> subscription is now active.\n"
                          f"📅 Valid until: {end:%Y-%m-%d} (UTC)")
            for admin in ADMIN_IDS:
                await _notify(bot, admin, f"💰 New payment: <b>{fmt_amount(value)} USDT</b> · {title} · "
                                          f"user <code>{p['user_id']}</code>")
        return done
