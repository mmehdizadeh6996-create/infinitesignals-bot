import asyncio
import datetime as dt
import html
import time
import logging
import re

import aiohttp
from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (BotCommand, BotCommandScopeChat, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup,
                           KeyboardButton, Message, ReplyKeyboardMarkup)

import analysis
import db
import funnel
import growth
import payments
import wake
import tracking
from config import (CHANNEL_URL, ADMIN_IDS, BOT_TOKEN, BTC_FILTER, SUPPORT_USERNAME, MAX_DAILY_SIGNALS, MIN_SCORE, PAYMENT_TTL_MIN, PLANS,
                    SCAN_INTERVAL, SIGNAL_MAX_AGE_HOURS, SYMBOL_COOLDOWN_HOURS, SYMBOLS,
                    TRIAL_DAYS, TP1_R, TP2_R, WALLET)

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("infinitesignals")
dp = Dispatcher()

BTN_TRACKER = "📊 Signal Tracker"
BTN_BUY = "💳 Subscribe"
BTN_ME = "👤 My Subscription"
BTN_STATS = "📈 Performance"
BTN_HELP = "ℹ️ Help"
MENU = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text=BTN_TRACKER), KeyboardButton(text=BTN_STATS)],
              [KeyboardButton(text=BTN_BUY), KeyboardButton(text=BTN_ME)],
              [KeyboardButton(text=BTN_HELP)]],
    resize_keyboard=True)

DISCLAIMER = ("⚠️ These signals are not financial advice. Crypto is high risk; "
              "always use proper risk management (risk no more than 1-2% per trade).")


def f(p):
    return analysis.fmt(p)


def stop_pct(entry: float, stop: float) -> float:
    return abs(entry - stop) / entry * 100


def signal_text(s) -> str:
    emoji, label = ("🟢", "LONG (Buy)") if s["side"] == "LONG" else ("🔴", "SHORT (Sell)")
    lo, hi, limit = tracking.entry_zone(s)
    dist = stop_pct(s["entry"], s["sl"])
    return (
        f"🚨 <b>New signal</b>\n\n"
        f"🪙 <b>{s['symbol']}/USDT</b> — {emoji} {label}\n"
        f"🎯 Entry (market price): <code>{f(s['entry'])}</code>\n"
        f"📍 Entry zone: <code>{f(lo)}</code> – <code>{f(hi)}</code>\n"
        f"🚫 Skip if price is already beyond <code>{f(limit)}</code>\n"
        f"🛑 Stop Loss: <code>{f(s['sl'])}</code>\n"
        f"✅ Target 1: <code>{f(s['tp1'])}</code>\n"
        f"✅ Target 2: <code>{f(s['tp2'])}</code>\n\n"
        f"📊 Strength: {s['score']}/8 | ⏱ Timeframe: 1H\n"
        f"⚖️ Stop distance {dist:.2f}%. To risk 1% of your account, the position size is "
        f"about {100 / dist:.0f}% of it.\n"
        f"💡 After Target 1 is hit, move your stop loss to the entry price.\n\n{DISCLAIMER}"
    )


async def broadcast(bot: Bot, ids, text):
    """Sends `text` to every id, waiting out Telegram rate limits. Returns (delivered, failed)."""
    ok = failed = 0
    for uid in ids:
        for attempt in (1, 2, 3):
            try:
                await bot.send_message(uid, text)
                ok += 1
                break
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after + 1)
            except TelegramForbiddenError:  # the user blocked the bot
                failed += 1
                break
            except Exception:
                log.exception("send to %s failed", uid)
                failed += 1
                break
        else:
            failed += 1
        await asyncio.sleep(0.05)
    if failed:
        log.warning("broadcast: %s delivered, %s failed", ok, failed)
    return ok, failed


async def need_access(m: Message) -> bool:
    if await db.has_access(m.from_user.id):
        return True
    await m.answer("⛔️ Your free trial or subscription has ended. Choose a plan to continue "
                   "(have a promo code? Send /promo CODE):",
                   reply_markup=await growth.plans_kb_for(m.from_user.id))
    return False


# ---------------- handlers ----------------
@dp.message(CommandStart())
async def start(m: Message, command: CommandObject):
    src = (command.args or "").strip()
    src = src[:64] if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", src) else None  # ad / campaign tag
    _, new = await db.upsert_user(m.from_user.id, m.from_user.username, src)
    txt = ("👋 Welcome to <b>InfiniteSignals</b>\n\n"
           f"📡 Up to {MAX_DAILY_SIGNALS} rule-based crypto signals a day, each with an entry, a stop loss "
           "and two targets\n"
           "📊 Every signal is tracked to its result, wins and losses alike\n"
           "💳 Pay with USDT (TRC20 network)\n\n"
           "Please read /how before your first trade.\n\n")
    txt += (f"🎁 Your <b>{TRIAL_DAYS}-day free trial</b> is now active!" if new
            else "Tap “👤 My Subscription” to see your status.")
    await m.answer(txt, reply_markup=MENU)
    await db.track(m.from_user.id, "start")
    res = await funnel.recent_results()
    if res:
        await m.answer(res)
    if CHANNEL_URL:
        await m.answer("See the signals and results we publish before you decide:",
                       reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
                           text="📈 Open our channel", url=CHANNEL_URL)]]))
    code, pct = await growth.user_discount(m.from_user.id)  # applies the campaign code, if one is running
    if code:
        await m.answer(f"🔥 <b>{pct}% OFF every plan</b> — your code <b>{code}</b> is already applied.\n"
                       "Prices below include the discount:", reply_markup=await growth.plans_kb_for(m.from_user.id))
    elif await payments.intro_eligible(m.from_user.id):
        first, applies = payments.price_for("1m", 0, True)
        if applies:
            await m.answer(f"🏷 New subscribers: your first month is <b>{first / 1_000_000:g} USDT</b> "
                           f"instead of {PLANS['1m']['price']}.",
                           reply_markup=await growth.plans_kb_for(m.from_user.id))


@dp.message(F.text == BTN_HELP)
@dp.message(Command("help"))
async def help_(m: Message):
    await m.answer(
        "ℹ️ <b>Help</b>\n\n"
        "• Every signal includes the market entry price, an entry zone, a stop loss and two targets.\n"
        "• If price is already beyond the “skip” level when you see a signal, do not chase it.\n"
        f"• At most {MAX_DAILY_SIGNALS} signals are sent per 24 hours, so you are never overwhelmed.\n"
        "• Use “📊 Signal Tracker” to see the live status of all open signals.\n"
        "• The result of every signal (target / stop loss) is sent to you automatically.\n\n"
        "/how how to read results · /risk position size · /support\n\n" + DISCLAIMER)


@dp.message(Command("how"))
async def how(m: Message):
    market = " Signals are only issued in the direction of the Bitcoin 4-hour trend." if BTC_FILTER else ""
    await m.answer(
        "🧭 <b>How these signals work</b>\n\n"
        "• They come from fixed technical rules (trend, MACD, RSI, volume) on 1H and 4H charts." + market + "\n"
        "• <b>R</b> is what you risk on one trade: the distance from entry to stop.\n"
        f"• Target 1 is +{TP1_R:g}R, Target 2 is +{TP2_R:g}R. After Target 1, the stop moves to entry.\n"
        f"• <b>Expect stopped trades.</b> Long losing streaks happen. The method only "
        f"works if the winners outweigh the losses, and that is not guaranteed.\n"
        "• Risk the same small amount (1% or less) on every signal. Use /risk to size a position.\n\n" + DISCLAIMER)


@dp.message(Command("risk"))
async def risk_cmd(m: Message, command: CommandObject):
    usage = ("🧮 <b>Position size</b>\n\n<code>/risk BALANCE ENTRY STOP [RISK%]</code>\n"
             "Example: <code>/risk 1000 2.50 2.60 1</code>")
    try:
        parts = [float(x) for x in (command.args or "").split()]  # "1000,5" is rejected, not guessed
        balance, entry, stop = parts[:3]
        pct = parts[3] if len(parts) == 4 else 1.0
        size = analysis.position_size(balance, entry, stop, pct)
        if len(parts) > 4:
            raise ValueError
    except ValueError:
        return await m.answer(usage)
    await m.answer(f"🧮 Risking <b>{balance * pct / 100:,.2f} USDT</b> ({pct:g}%)\n"
                   f"Stop distance: {stop_pct(entry, stop):.2f}%\n"
                   f"Position size: <b>{size:,.2f} USDT</b>"
                   + ("\n⚠️ That is more than your balance, so it would need leverage." if size > balance else "")
                   + "\n\nFees and slippage can make the real loss larger.")


@dp.message(Command("support"))
async def support(m: Message):
    if SUPPORT_USERNAME:
        return await m.answer(f"🆘 Support: @{SUPPORT_USERNAME}\nFor payment questions, include your transaction ID.")
    await m.answer("🆘 Payments activate automatically. If yours did not within an hour, "
                   "keep your transaction ID and contact the channel admin.")


@dp.message(F.text == BTN_ME)
@dp.message(Command("me"))
async def me(m: Message):
    u = await db.get_user(m.from_user.id)
    if not u:
        u, _ = await db.upsert_user(m.from_user.id, m.from_user.username)
    now = dt.datetime.now(dt.timezone.utc)
    lines = ["👤 <b>Subscription status</b>\n"]
    if u["sub_end"] and u["sub_end"] > now:
        lines.append(f"✅ Active until {u['sub_end']:%Y-%m-%d} (UTC)")
    elif u["trial_end"] and u["trial_end"] > now:
        lines.append(f"🎁 Free trial until {u['trial_end']:%Y-%m-%d %H:%M} (UTC)")
    else:
        lines.append("⛔️ You have no active subscription.")
    await m.answer("\n".join(lines), reply_markup=await growth.plans_kb_for(m.from_user.id))


@dp.message(F.text == BTN_BUY)
@dp.message(Command("buy"))
async def buy(m: Message):
    await db.upsert_user(m.from_user.id, m.from_user.username)
    await db.track(m.from_user.id, "buy_open")
    await m.answer("💳 Choose a plan (promo code? Send /promo CODE):",
                   reply_markup=await growth.plans_kb_for(m.from_user.id))


@dp.callback_query(F.data.startswith("buy:"))
async def buy_cb(c: CallbackQuery):
    plan = c.data.split(":")[1]
    if plan not in PLANS:
        return await c.answer()
    await db.upsert_user(c.from_user.id, c.from_user.username)
    code, pct = await growth.user_discount(c.from_user.id)
    price, first = payments.price_for(plan, pct, await payments.intro_eligible(c.from_user.id))
    if first:  # cheaper than the code, so the code is not used up
        code, pct = None, payments.intro_pct()
    test = plan == "1m" and await db.testpay_on(c.from_user.id)
    if test:  # admin test mode: the 1-month plan costs 1 USDT (plus the matching cents), no discounts
        price, first, code, pct = TEST_PRICE_MICRO, False, None, 0
    p = await payments.new_payment(c.from_user.id, plan, pct, code, price)
    watch_payments()
    amount = payments.fmt_amount(p["amount_micro"])
    disc = ("🧪 Admin test price: 1 USDT\n" if test
            else "🏷 First-month price for new subscribers\n" if first
            else f"🏷 Code <b>{code}</b>: {pct}% off\n" if code else "")
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ I've paid — check now", callback_data=f"chk:{p['id']}")],
        [InlineKeyboardButton(text="❓ How to pay with USDT", callback_data="pay:guide")]])
    await c.message.answer(
        f"🧾 <b>{PLANS[plan]['title']} plan</b>\n{disc}\n"
        f"Send exactly this amount to the address below:\n\n"
        f"💰 Amount: <code>{amount}</code> USDT\n"
        f"🌐 Network: <b>TRON (TRC20)</b>\n"
        f"📬 Address:\n<code>{WALLET}</code>\n\n"
        f"⚠️ The amount <b>received</b> must match <b>exactly</b>"
        f"{' (the extra cents identify your payment)' if p['amount_micro'] != price else ''}. "
        f"If your exchange takes its fee out of the amount, add the fee on top. "
        f"Sending up to 0.99 USDT more is also fine.\n"
        f"⏳ This request is valid for {PAYMENT_TTL_MIN} minutes. Your subscription activates "
        f"automatically once the network confirms the transfer.",
        reply_markup=kb)
    await c.answer()


@dp.callback_query(F.data.startswith("chk:"))
async def check_cb(c: CallbackQuery):
    pid = int(c.data.split(":")[1])
    watch_payments()
    try:
        await payments.process(c.bot)
    except Exception:
        log.exception("payment check")
    p = await db.get_payment(pid)
    if p and p["user_id"] != c.from_user.id:
        return await c.answer()
    if p and p["status"] == "paid":
        await c.answer("✅ Payment confirmed", show_alert=True)
    elif p and p["status"] == "expired":
        await c.answer("⌛️ This request has expired. Already sent it? If you sent it in time, it still activates automatically.", show_alert=True)
    else:
        await c.answer("No transaction found yet. Please check again in a few minutes.", show_alert=True)


@dp.message(F.text == BTN_TRACKER)
@dp.message(Command("tracker"))
async def tracker(m: Message):
    if not await need_access(m):
        return
    await db.track(m.from_user.id, "tracker_open")
    sigs = await db.open_signals()
    if not sigs:
        return await m.answer("📭 There are no open signals right now. You'll get a message as soon as a new one is issued.")
    out = ["📊 <b>Open signals</b>\n"]
    async with aiohttp.ClientSession() as s:
        for g in sigs:
            price = await analysis.ticker(s, f"{g['symbol']}-USDT")
            if price is None:
                continue
            sign = 1 if g["side"] == "LONG" else -1
            pnl = (price - g["entry"]) / g["entry"] * 100 * sign
            st = "🎯 Target 1 hit (stop moved to entry)" if g["status"] == "tp1" else "⏳ In progress"
            icon = "🟢" if pnl >= 0 else "🔴"
            out.append(f"<b>{g['symbol']}</b> {g['side']} — {st}\n"
                       f"Entry <code>{f(g['entry'])}</code> | Now <code>{f(price)}</code> | {icon} {pnl:+.2f}%\n"
                       f"SL <code>{f(g['sl'])}</code> | TP1 <code>{f(g['tp1'])}</code> | TP2 <code>{f(g['tp2'])}</code>\n")
    await m.answer("\n".join(out))


@dp.message(F.text == BTN_STATS)
@dp.message(Command("stats"))
async def stats(m: Message):
    await db.track(m.from_user.id, "stats_open")
    s = await db.pool.fetchrow(STATS_SQL)
    await m.answer(stats_text(s))


STATS_SQL = (
    "SELECT count(*) FILTER (WHERE status='tp2') tp2, "
    "count(*) FILTER (WHERE status='tp1_be') be, "
    "count(*) FILTER (WHERE status='sl') sl, "
    "count(*) FILTER (WHERE status='expired') expired, "
    "count(*) FILTER (WHERE status IN ('open','tp1')) open, "
    "count(*) FILTER (WHERE status='tp2' AND closed_at > now() - interval '30 days') tp2_30, "
    "count(*) FILTER (WHERE status='sl' AND closed_at > now() - interval '30 days') sl_30, "
    "coalesce(sum(abs(tp2-entry)/nullif(abs(entry-sl),0)) FILTER (WHERE status='tp2'),0) r_win, "
    "coalesce(sum(abs(tp2-entry)/nullif(abs(entry-sl),0)) FILTER (WHERE status='tp2' "
    "AND closed_at > now() - interval '30 days'),0) r_win_30, "
    "min(created_at) since FROM signals")


def stats_text(s) -> str:
    closed = s["tp2"] + s["be"] + s["sl"]
    rate = f"{s['tp2'] / closed * 100:.0f}%" if closed else "—"
    first = f"{(s['tp2'] + s['be']) / closed * 100:.0f}%" if closed else "—"
    net = float(s["r_win"]) - s["sl"]
    per = f"{net / closed:+.2f}R" if closed else "—"
    since = f" since {s['since']:%Y-%m-%d}" if s["since"] else ""
    return (
        f"📈 <b>Performance</b>{since}\n\n"
        f"🏆 Target 2 hit: {s['tp2']}\n"
        f"🟡 Break-even after Target 1 (0R): {s['be']}\n"
        f"❌ Stopped out (−1R): {s['sl']}\n"
        f"⌛️ Expired (not counted in R): {s['expired']}\n"
        f"⏳ Open: {s['open']}\n\n"
        f"🎯 Reached Target 2: {rate}\n"
        f"🛡 Reached Target 1 or better: {first}\n"
        f"📐 Net result: <b>{net:+.1f}R</b> ({per} per closed signal)\n"
        f"🗓 Last 30 days: {float(s['r_win_30']) - s['sl_30']:+.1f}R\n\n"
        "Measured from the entry price in each signal, before fees and slippage. "
        "Past results do not guarantee future results. /how explains R.")


# ---------------- admin ----------------
@dp.message(Command("admin"))
async def admin(m: Message):
    if m.from_user.id not in ADMIN_IDS:
        return
    u = await db.count_users()
    await m.answer(f"👥 Users: {u['total']}\n💎 Subscribed: {u['paid']}\n🎁 On trial: {u['trial']}\n\n"
                   "/dashboard · /funnel · /users · /user &lt;id&gt;\n"
                   "/spend &lt;source&gt; &lt;usdt&gt;\n"
                   "/segments · /msg &lt;segment&gt; [code=CODE] &lt;text&gt;\n"
                   "/promo_add · /promo_list · /promo_off · /steps\n"
                   "/grant — pick a user and give a plan\n/testpay on|off — 1 USDT test price for your own 1-month plan\n/broadcast &lt;text&gt;\n/health")


TEST_PRICE_MICRO = 1_000_000


@dp.message(Command("testpay"))
async def testpay_cmd(m: Message, command: CommandObject):
    """Admin only. /testpay on|off: while on, YOUR 1-month plan costs 1 USDT (real payment, real activation)."""
    if m.from_user.id not in ADMIN_IDS:
        return await m.answer("⛔️ This command is for admins only.")
    arg = (command.args or "").strip().lower()
    if arg in ("on", "off"):
        await db.set_testpay(m.from_user.id, arg == "on")
    on = await db.testpay_on(m.from_user.id)
    await m.answer(
        f"🧪 Test price is <b>{'ON' if on else 'OFF'}</b> for your account.\n"
        + ("Open /buy and choose <b>1 month</b>: the request will be about 1 USDT (the extra cents identify "
           "it). Pay it, and your subscription should activate by itself. Turn it off with /testpay off.\n"
           "It only affects your own account and only the 1-month plan." if on else
           "Send /testpay on to make the 1-month plan cost 1 USDT for your account only."))


GRANT_PAGE = 8


def _who(u) -> str:
    name = f"@{u['username']}" if u["username"] else str(u["id"])
    now = dt.datetime.now(dt.timezone.utc)
    if u["sub_end"] and u["sub_end"] > now:
        st = f"💎 until {u['sub_end']:%m-%d}"
    elif u["trial_end"] and u["trial_end"] > now:
        st = "🎁 trial"
    else:
        st = "—"
    return f"{name} · {st}"


async def grant_users_view(page: int):
    total = await db.pool.fetchval("SELECT count(*) FROM users")
    pages = max(1, -(-total // GRANT_PAGE))
    page = min(max(page, 1), pages)
    rows = await db.pool.fetch(
        "SELECT id, username, trial_end, sub_end FROM users ORDER BY joined_at DESC NULLS LAST, id DESC "
        "LIMIT $1 OFFSET $2", GRANT_PAGE, (page - 1) * GRANT_PAGE)
    kb = [[InlineKeyboardButton(text=_who(u), callback_data=f"gr:u:{u['id']}")] for u in rows]
    nav = []
    if page > 1:
        nav.append(InlineKeyboardButton(text="◀️", callback_data=f"gr:l:{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"{page}/{pages}", callback_data="gr:l:%d" % page))
    if page < pages:
        nav.append(InlineKeyboardButton(text="▶️", callback_data=f"gr:l:{page + 1}"))
    kb.append(nav)
    return f"🎁 <b>Grant a plan</b> — {total} users, newest first.\nTap a user:", InlineKeyboardMarkup(inline_keyboard=kb)


@dp.message(Command("grant"))
async def grant(m: Message, command: CommandObject):
    if m.from_user.id not in ADMIN_IDS:
        return await m.answer("⛔️ This command is for admins only.")
    if command.args:  # old form: /grant <user_id> <days>
        try:
            uid, days = (int(x) for x in command.args.split())
            if not 0 < days <= 3650:
                raise ValueError
        except ValueError:
            return await m.answer("Send /grant alone to pick a user from the list.\n(Or: /grant &lt;numeric user id&gt; &lt;days&gt;)")
        end = await db.activate(uid, days)
        if end is None:
            return await m.answer("User not found (they must have pressed /start).")
        return await m.answer(f"Done. Active until {end:%Y-%m-%d}")
    text, kb = await grant_users_view(1)
    await m.answer(text, reply_markup=kb)


@dp.callback_query(F.data.startswith("gr:"))
async def grant_cb(c: CallbackQuery):
    if c.from_user.id not in ADMIN_IDS:
        return await c.answer("Admins only", show_alert=True)
    _, kind, arg, *rest = c.data.split(":")
    if kind == "l":
        text, kb = await grant_users_view(int(arg))
        try:
            await c.message.edit_text(text, reply_markup=kb)
        except TelegramBadRequest:  # "message is not modified" when the same page is tapped again
            pass
    elif kind == "u":
        u = await db.pool.fetchrow("SELECT id, username, trial_end, sub_end FROM users WHERE id=$1", int(arg))
        if not u:
            return await c.answer("User not found", show_alert=True)
        kb = [[InlineKeyboardButton(text=f"{p['title']} (+{p['days']} days)", callback_data=f"gr:p:{u['id']}:{k}")]
              for k, p in PLANS.items()]
        kb.append([InlineKeyboardButton(text="⬅️ Back", callback_data="gr:l:1")])
        await c.message.edit_text(f"👤 <b>{html.escape(_who(u))}</b>\nID: <code>{u['id']}</code>\n\nChoose the plan to give:",
                                  reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    elif kind == "p":
        plan = rest[0] if rest else ""
        if plan not in PLANS:
            return await c.answer()
        uid = int(arg)
        end = await db.activate(uid, PLANS[plan]["days"])
        if end is None:
            return await c.answer("User not found", show_alert=True)
        try:
            await c.bot.send_message(uid, f"🎁 Your <b>{PLANS[plan]['title']}</b> plan is active until "
                                          f"<b>{end:%Y-%m-%d}</b>.")
            note = "User notified."
        except Exception:
            note = "Could not message the user (they may have blocked the bot)."
        await c.message.edit_text(f"✅ <code>{uid}</code> · {PLANS[plan]['title']} · active until {end:%Y-%m-%d}\n{note}",
                                  reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
                                      text="🎁 Grant to another user", callback_data="gr:l:1")]]))
    await c.answer()


@dp.message(Command("broadcast"))
async def bc(m: Message, command: CommandObject):
    if m.from_user.id not in ADMIN_IDS or not command.args:
        return
    ok, failed = await broadcast(m.bot, await db.all_user_ids(), command.args)
    await m.answer(f"Sent: {ok} delivered, {failed} failed.")


@dp.message(Command("health"))
async def health_cmd(m: Message):
    if m.from_user.id not in ADMIN_IDS:
        return
    when = f"{health['last_scan']:%Y-%m-%d %H:%M} UTC" if health["last_scan"] else "not yet since restart"
    await m.answer(f"🩺 Last completed scan: {when}\nScan failures in a row: {health['failures']}\n"
                   f"Last error: {html.escape(health['error']) or '—'}")


# ---------------- background loops ----------------
health = {"last_scan": None, "failures": 0, "error": ""}
ALERT_AFTER = 4  # failed scans in a row (about an hour) before the admins are told


async def scan_once(bot: Bot):
    invalidate_open()
    used = await db.signals_last_24h()
    if used >= MAX_DAILY_SIGNALS:
        return
    cands, errors = [], 0
    async with aiohttp.ClientSession() as s:
        market = analysis.trend(await analysis.candles(s, "BTC-USDT", "4H")) if BTC_FILTER else None
        if market == 0:
            return  # Bitcoin has no clear trend: nothing can pass the filter
        for sym in SYMBOLS:
            if await db.symbol_busy(sym, SYMBOL_COOLDOWN_HOURS):
                continue
            try:
                c1 = await analysis.candles(s, f"{sym}-USDT", "1H")
                c4 = await analysis.candles(s, f"{sym}-USDT", "4H")
                sig = analysis.analyze(sym, c1, c4)
                if sig and sig["score"] >= MIN_SCORE and (market is None or analysis.follows_market(sig, market)):
                    cands.append(sig)
            except Exception as e:
                errors += 1
                log.warning("scan %s failed: %s", sym, e)
            await asyncio.sleep(0.2)
        if errors > len(SYMBOLS) // 2:
            raise RuntimeError(f"market data failed for {errors} symbols")
        cands.sort(key=lambda x: x["score"], reverse=True)
        quota = min(tracking.MAX_PER_SCAN, MAX_DAILY_SIGNALS - used)
        sent = 0
        for sig in cands:
            if sent >= quota:
                break
            live = await analysis.ticker(s, f"{sig['symbol']}-USDT")
            fresh = tracking.refresh_entry(sig, live)
            if fresh is None:
                log.info("skip %s %s: candle-close entry %s vs live %s is stale",
                         sig["symbol"], sig["side"], sig["entry"], live)
                continue
            row = await db.add_signal(fresh)
            await broadcast(bot, await db.active_user_ids(), signal_text(row))
            sent += 1


async def scanner(bot: Bot):
    """Scans right after each hourly candle closes (:01, :16, :31, :46)."""
    await asyncio.sleep(tracking.seconds_to_next_scan(SCAN_INTERVAL))
    while True:
        try:
            await scan_once(bot)
            health.update(last_scan=dt.datetime.now(dt.timezone.utc), failures=0)
        except Exception as e:
            log.exception("scanner")
            health.update(failures=health["failures"] + 1, error=f"{type(e).__name__}: {e}"[:300])
            if health["failures"] == ALERT_AFTER:
                await broadcast(bot, ADMIN_IDS, f"⚠️ The scanner failed {ALERT_AFTER} times in a row.\n"
                                                f"{html.escape(health['error'])}")
        await asyncio.sleep(tracking.seconds_to_next_scan(SCAN_INTERVAL))


COMMANDS = [("start", "Start / main menu"), ("how", "How the signals work"), ("tracker", "Open signals"),
            ("stats", "Performance record"), ("buy", "Plans"), ("me", "My subscription"),
            ("risk", "Position size calculator"), ("promo", "Apply a promo code"), ("support", "Help with payments")]
SHORT_ABOUT = "Rule-based crypto signals with stop loss, targets and a public win/loss record."
ADMIN_COMMANDS = [("admin", "Admin panel"), ("grant", "Give a plan to a user"), ("users", "List users"),
                  ("dashboard", "Dashboard")]
ABOUT = (f"{SHORT_ABOUT}\n\n{TRIAL_DAYS}-day free trial, then paid plans in USDT (TRC20).\n"
         "Not financial advice. Trading carries a high risk of loss.")


async def publish_profile(bot: Bot):
    """Keeps the command menu and profile texts in step with what the bot really does."""
    try:
        await bot.set_my_commands([BotCommand(command=c, description=d) for c, d in COMMANDS])
        for aid in ADMIN_IDS:  # admins also see the admin commands in their own menu
            try:
                await bot.set_my_commands([BotCommand(command=c, description=d) for c, d in COMMANDS + ADMIN_COMMANDS],
                                          scope=BotCommandScopeChat(chat_id=aid))
            except Exception:
                log.warning("admin menu for %s not set (they must have started the bot)", aid)
        await bot.set_my_short_description(SHORT_ABOUT)
        await bot.set_my_description(ABOUT)
    except Exception:
        log.exception("profile update failed")


_open_cache = None  # open signals, kept in memory so the 60 s price check does not touch the database
_pay_until = 0.0  # payments are polled every 45 s only while a payment is pending


def invalidate_open():
    global _open_cache
    _open_cache = None


def watch_payments():
    global _pay_until
    _pay_until = time.time() + (PAYMENT_TTL_MIN + 5) * 60


async def tracker_loop(bot: Bot):
    global _open_cache
    await asyncio.sleep(20)
    while True:
        try:
            if _open_cache is None:
                _open_cache = list(await db.open_signals())
            sigs = _open_cache
            if sigs:
                async with aiohttp.ClientSession() as s:
                    for g in sigs:
                        try:
                            rows = await tracking.candles_since(s, f"{g['symbol']}-USDT", g["created_at"])
                        except Exception as e:
                            log.warning("tracker %s failed: %s", g["symbol"], e)
                            continue
                        if rows is None:
                            continue
                        await handle_signal(bot, g, rows)
        except Exception:
            log.exception("tracker")
        await asyncio.sleep(60)


async def handle_signal(bot: Bot, g, rows):
    result = tracking.simulate(g, rows)
    prev = g["status"]
    if prev == "tp1" and result in ("open", "tp1"):
        result = "tp1"
    elif prev == "tp1" and result == "sl":
        result = "tp1_be"  # Target 1 was already announced; never downgrade to a plain loss
    age = dt.datetime.now(dt.timezone.utc) - g["created_at"]
    head = f"<b>{g['symbol']}/USDT {g['side']}</b>\n"
    msg = None
    if result == "tp2":
        await db.set_status(g["id"], "tp2", True)
        msg = head + "🏆 Target 2 reached! Signal closed with full profit."
    elif result == "tp1_be":
        await db.set_status(g["id"], "tp1_be", True)
        msg = head + "🟡 Price returned to entry after Target 1; signal closed at break-even."
    elif result == "sl":
        await db.set_status(g["id"], "sl", True)
        msg = head + "❌ Stop loss hit. Signal closed."
    elif result == "tp1" and prev == "open":
        await db.set_status(g["id"], "tp1")
        msg = head + f"🎯 Target 1 reached! Move your stop loss to entry (<code>{f(g['entry'])}</code>)."
    elif age > dt.timedelta(hours=SIGNAL_MAX_AGE_HOURS):
        await db.set_status(g["id"], "expired", True)
        msg = head + "⌛️ Signal closed because it expired."
    if msg:
        invalidate_open()
        await broadcast(bot, await db.active_user_ids(), msg)


async def payment_loop(bot: Bot):
    watch_payments()  # after a restart, cover payments that were pending
    await asyncio.sleep(15)
    quiet = 0
    while True:
        try:
            if time.time() < _pay_until:
                await payments.process(bot)
                quiet = 0
            elif quiet >= 4:  # safety net, hourly: late transfers, expiring old requests
                await payments.process(bot)
                quiet = 0
        except Exception:
            log.exception("payments")
        if time.time() < _pay_until:
            await asyncio.sleep(45)
        else:
            await wake.tick()
            quiet += 1


async def main():
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN is not set")
    await db.init()
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    await bot.delete_webhook(drop_pending_updates=False)
    await publish_profile(bot)
    for loop in (scanner, tracker_loop, payment_loop):
        asyncio.create_task(loop(bot))
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
