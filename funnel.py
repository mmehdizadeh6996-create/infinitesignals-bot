"""Conversion helpers: payment guide, payment reminders, recent results on /start, trial progress
reports (day 3 and day 5), and funnel step counts for admins (/steps).

Everything here uses real data only: no invented numbers, no fake urgency.
Turn the automatic messages off with the env var NUDGES=0.
"""
import asyncio
import html
import logging
import os

from aiogram import F, Router
from aiogram.exceptions import TelegramRetryAfter
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

import db
import growth
import wake
from config import ADMIN_IDS, SUPPORT_USERNAME, WALLET

log = logging.getLogger("funnel")
router = Router()

ENABLED = os.getenv("NUDGES", "1") != "0"
CHECK_EVERY = 1  # every scanner slot (15 min)
BATCH = 100
SKIPPED = 9

MIGRATE = [
    "CREATE TABLE IF NOT EXISTS events(id BIGSERIAL PRIMARY KEY, user_id BIGINT NOT NULL, event TEXT NOT NULL, "
    "at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE INDEX IF NOT EXISTS events_event_at ON events(event, at)",
    "ALTER TABLE payments ADD COLUMN IF NOT EXISTS nudge INT DEFAULT 0",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS nudge_stage INT DEFAULT 0",
    # people whose trial is already over are never sent the in-trial reports
    f"UPDATE users SET nudge_stage = {SKIPPED} WHERE coalesce(nudge_stage, 0) = 0 AND trial_end <= now()",
]

GUIDE = (
    "❓ <b>How to pay with USDT (TRC20)</b>\n\n"
    "1️⃣ Buy USDT on any exchange that lets you withdraw on the <b>TRON (TRC20)</b> network.\n"
    "2️⃣ Withdraw to the address shown in your payment request. Choose the network <b>TRON (TRC20)</b>. "
    "Other networks (ERC20, BEP20, …) will not arrive.\n"
    "3️⃣ Send the <b>exact amount</b> from the request (any cents in it are how we recognise your payment). "
    "If your exchange takes a fee out of the amount, add the fee on top so the received amount matches. "
    "Sending up to 0.99 USDT more is also fine.\n\n"
    "Your subscription activates by itself after the network confirms the transfer, usually within a few minutes.\n"
    "Tap “I've paid — check now” if you want to check right away."
)


def guide_text() -> str:
    extra = f"\n\nStuck? Message @{SUPPORT_USERNAME} and include your transaction ID." if SUPPORT_USERNAME else ""
    return GUIDE + extra


# ---------------------------------------------------------------- recent results
_LABEL = {"tp1_be": ("🟡", "0R"), "sl": ("❌", "−1R")}


def results_text(rows) -> str:
    if not rows:
        return ""
    lines = []
    for r in rows:
        if r["status"] == "tp2":
            icon, r_ = "🏆", f"+{r['r2'] if 'r2' in r.keys() else 3:g}R"
        else:
            icon, r_ = _LABEL.get(r["status"], ("•", ""))
        lines.append(f"{icon} {html.escape(r['symbol'])}/USDT {r['side']}  {r_}")
    return "📋 <b>Our latest closed signals</b> (wins and losses)\n" + "\n".join(lines) + "\n\nFull record: /stats"


async def recent_results(n: int = 5) -> str:
    rows = await db.pool.fetch(
        "SELECT symbol, side, status, round((abs(tp2-entry)/nullif(abs(entry-sl),0))::numeric, 1)::float r2 FROM signals WHERE status IN ('tp2','tp1_be','sl') "
        "ORDER BY closed_at DESC NULLS LAST, id DESC LIMIT $1", n)
    return results_text(rows)


# ---------------------------------------------------------------- guide + steps
@router.message(Command("usdt"))
@router.message(Command("pay_help"))
async def guide_cmd(m: Message):
    await db.track(m.from_user.id, "guide_open")
    await m.answer(guide_text())


@router.callback_query(F.data == "pay:guide")
async def guide_cb(c: CallbackQuery):
    await db.track(c.from_user.id, "guide_open")
    await c.message.answer(guide_text())
    await c.answer()


Q_STEPS = """
WITH u AS (SELECT id FROM users WHERE joined_at > now() - make_interval(days => $1)
           AND coalesce(source, '') NOT LIKE 'burst%'),
ev AS (SELECT DISTINCT e.user_id, e.event FROM events e JOIN users x ON x.id = e.user_id
       WHERE e.at > now() - make_interval(days => $1) AND coalesce(x.source, '') NOT LIKE 'burst%')
SELECT
  (SELECT count(*) FROM u) joined,
  (SELECT count(*) FROM ev WHERE event = 'tracker_open') tracker,
  (SELECT count(*) FROM ev WHERE event = 'stats_open') stats,
  (SELECT count(*) FROM ev WHERE event = 'buy_open') buy_open,
  (SELECT count(*) FROM ev WHERE event = 'guide_open') guide,
  (SELECT count(DISTINCT p.user_id) FROM payments p JOIN users x ON x.id = p.user_id
     WHERE p.created_at > now() - make_interval(days => $1) AND coalesce(x.source, '') NOT LIKE 'burst%') pay_created,
  (SELECT count(DISTINCT p.user_id) FROM payments p JOIN users x ON x.id = p.user_id
     WHERE p.status = 'paid' AND p.created_at > now() - make_interval(days => $1)
     AND coalesce(x.source, '') NOT LIKE 'burst%') paid
"""


@router.message(Command("steps"))
async def steps_cmd(m: Message, command: CommandObject):
    if m.from_user.id not in ADMIN_IDS:
        return
    days = int(command.args) if command.args and command.args.strip().isdigit() else 7
    days = min(max(days, 1), 90)
    s = await db.pool.fetchrow(Q_STEPS, days)
    await m.answer(
        f"🪜 <b>Funnel, last {days} days</b> (people, not clicks; bulk-import group excluded)\n\n"
        f"👋 Joined: {s['joined']}\n"
        f"📊 Opened the tracker: {s['tracker']}\n"
        f"📈 Opened performance: {s['stats']}\n"
        f"💳 Opened the plans: {s['buy_open']}\n"
        f"❓ Opened the payment guide: {s['guide']}\n"
        f"🧾 Created a payment request: {s['pay_created']}\n"
        f"✅ Paid: {s['paid']}\n\n"
        "Step events are counted from the day this feature went live.")


# ---------------------------------------------------------------- payment reminders
Q_PAY_OPEN = (
    "SELECT p.id, p.user_id FROM payments p JOIN users u ON u.id = p.user_id "
    "WHERE p.status = 'pending' AND coalesce(p.nudge, 0) = 0 "
    "AND p.created_at < now() - interval '15 minutes' AND p.created_at > now() - interval '55 minutes' "
    f"AND {growth.NOT_PAID.replace('sub_end', 'u.sub_end')} LIMIT {BATCH}")
Q_PAY_EXPIRED = (
    "SELECT p.id, p.user_id FROM payments p JOIN users u ON u.id = p.user_id "
    "WHERE p.status = 'expired' AND coalesce(p.nudge, 0) < 2 "
    "AND p.created_at < now() - interval '65 minutes' AND p.created_at > now() - interval '3 hours' "
    "AND NOT EXISTS (SELECT 1 FROM payments q WHERE q.user_id = p.user_id AND q.id > p.id "
    "AND q.status IN ('pending', 'paid')) "
    "AND NOT EXISTS (SELECT 1 FROM payments q WHERE q.user_id = p.user_id AND q.status = 'paid') "
    f"AND {growth.NOT_PAID.replace('sub_end', 'u.sub_end')} LIMIT {BATCH}")


async def _send(bot, uid: int, text: str, kb) -> bool:
    """False only when Telegram asks us to slow down; other failures (blocked bot, ...) are final."""
    try:
        await bot.send_message(uid, text, reply_markup=kb)
    except TelegramRetryAfter as e:
        await asyncio.sleep(e.retry_after + 1)
        return False
    except Exception as e:
        log.info("nudge to %s failed: %s", uid, e)
    return True


async def pay_reminders(bot) -> int:
    sent = 0
    for r in await db.pool.fetch(Q_PAY_OPEN):
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="❓ How to pay", callback_data="pay:guide")],
            [InlineKeyboardButton(text="✅ I've paid — check now", callback_data=f"chk:{r['id']}")]])
        if await _send(bot, r["user_id"],
                       "⏳ Your payment request is still open.\n\nSending USDT for the first time? "
                       "Most problems are the network (it must be TRON / TRC20) or the exact amount. "
                       "Tap “How to pay” for the steps.", kb):
            await db.pool.execute("UPDATE payments SET nudge = 1 WHERE id = $1", r["id"])
            sent += 1
        await asyncio.sleep(0.1)
    for r in await db.pool.fetch(Q_PAY_EXPIRED):
        if await _send(bot, r["user_id"],
                       "⌛️ Your payment request has expired.\n\nIf you already sent the exact amount, "
                       "it will still be matched automatically, so no action is needed. "
                       "Otherwise choose a plan to create a new request:", await growth.plans_kb_for(r["user_id"])):
            await db.pool.execute("UPDATE payments SET nudge = 2 WHERE id = $1", r["id"])
            sent += 1
        await asyncio.sleep(0.1)
    return sent


# ---------------------------------------------------------------- trial progress reports
Q_PROGRESS = (
    "SELECT count(*) issued, count(*) FILTER (WHERE s.status = 'tp2') tp2, "
    "count(*) FILTER (WHERE s.status = 'tp1_be') be, count(*) FILTER (WHERE s.status = 'sl') sl, "
    "count(*) FILTER (WHERE s.status IN ('open', 'tp1')) open, "
    "coalesce(sum(abs(s.tp2-s.entry)/nullif(abs(s.entry-s.sl),0)) FILTER (WHERE s.status = 'tp2'), 0) r_win "
    "FROM signals s JOIN users u ON u.id = $1 WHERE s.created_at >= u.joined_at")
STAGE_DUE = {
    1: ("SELECT id FROM users WHERE coalesce(nudge_stage, 0) = 0 AND joined_at + interval '3 days' <= now() "
        f"AND trial_end > now() AND coalesce(winback_stage, 0) <> {SKIPPED} AND {growth.NOT_PAID} "
        f"AND NOT {growth.HAS_PAID} LIMIT {BATCH}"),
    2: ("SELECT id FROM users WHERE coalesce(nudge_stage, 0) = 1 AND joined_at + interval '5 days' <= now() "
        f"AND trial_end > now() AND coalesce(winback_stage, 0) <> {SKIPPED} AND {growth.NOT_PAID} "
        f"AND NOT {growth.HAS_PAID} LIMIT {BATCH}"),
}


def progress_text(s, stage: int) -> str:
    closed = s["tp2"] + s["be"] + s["sl"]
    head = ("📊 <b>Your trial so far</b>" if stage == 1 else "⏳ <b>2 days left in your trial</b>")
    body = (f"\n\nSince you joined, <b>{s['issued']}</b> signals were issued:\n"
            f"🏆 Reached Target 2: {s['tp2']}\n🟡 Break-even after Target 1: {s['be']}\n"
            f"❌ Stopped out: {s['sl']}\n⏳ Still open: {s['open']}")
    if closed:
        body += f"\nNet on closed signals: <b>{float(s['r_win']) - s['sl']:+.1f}R</b>"
    tail = ("\n\nLosses are part of trading, which is why every signal has a stop-loss. "
            "Size each trade with /risk. Full record: /stats") if stage == 1 else (
            "\n\nKeep your access without a gap: pick a plan below. Full record: /stats")
    return head + body + tail + "\n\n<i>Trading carries risk. Not financial advice.</i>"


async def trial_reports(bot) -> int:
    sent = 0
    for stage, sql in STAGE_DUE.items():
        for r in await db.pool.fetch(sql):
            uid = r["id"]
            s = await db.pool.fetchrow(Q_PROGRESS, uid)
            if s and s["issued"]:
                kb = await growth.plans_kb_for(uid) if stage == 2 else None
                if not await _send(bot, uid, progress_text(s, stage), kb):
                    continue
                sent += 1
            await db.pool.execute("UPDATE users SET nudge_stage = $2 WHERE id = $1", uid, stage)
            await asyncio.sleep(0.1)
    return sent


async def loop(bot):
    await wake.tick()
    while True:
        try:
            n = await pay_reminders(bot) + await trial_reports(bot)
            if n:
                log.info("nudges: %s messages sent", n)
        except Exception:
            log.exception("nudges")
        await wake.every(CHECK_EVERY)


_task = None


async def on_startup(bot):
    global _task
    for sql in MIGRATE:
        await db.pool.execute(sql)
    if ENABLED:
        _task = asyncio.create_task(loop(bot))
        log.info("nudges enabled")
    else:
        log.info("nudges disabled (NUDGES=0)")
