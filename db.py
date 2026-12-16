import asyncpg
from config import DATABASE_URL, TRIAL_DAYS

pool: asyncpg.Pool | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
    id BIGINT PRIMARY KEY,
    username TEXT,
    joined_at TIMESTAMPTZ DEFAULT now(),
    trial_end TIMESTAMPTZ,
    sub_end TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS payments(
    id SERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    plan TEXT NOT NULL,
    amount_micro BIGINT NOT NULL,
    status TEXT DEFAULT 'pending',
    created_at TIMESTAMPTZ DEFAULT now(),
    txid TEXT UNIQUE
);
CREATE TABLE IF NOT EXISTS signals(
    id SERIAL PRIMARY KEY,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    entry DOUBLE PRECISION, sl DOUBLE PRECISION, tp1 DOUBLE PRECISION, tp2 DOUBLE PRECISION,
    score INT,
    status TEXT DEFAULT 'open',
    created_at TIMESTAMPTZ DEFAULT now(),
    closed_at TIMESTAMPTZ
);
ALTER TABLE users ADD COLUMN IF NOT EXISTS source TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS promo_code TEXT;
ALTER TABLE payments ADD COLUMN IF NOT EXISTS promo_code TEXT;
ALTER TABLE payments ADD COLUMN IF NOT EXISTS discount_pct INT DEFAULT 0;
CREATE TABLE IF NOT EXISTS promo_codes(
    code TEXT PRIMARY KEY,
    percent INT NOT NULL,
    max_uses INT,
    used INT NOT NULL DEFAULT 0,
    expires_at TIMESTAMPTZ,
    active BOOLEAN NOT NULL DEFAULT true,
    created_at TIMESTAMPTZ DEFAULT now()
);
CREATE TABLE IF NOT EXISTS settings(
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS ad_spend(
    id SERIAL PRIMARY KEY,
    source TEXT NOT NULL,
    usdt DOUBLE PRECISION NOT NULL,
    created_at TIMESTAMPTZ DEFAULT now()
);
"""


async def testpay_on(uid) -> bool:
    return bool(await pool.fetchval("SELECT 1 FROM settings WHERE key = $1 AND value = '1'", f"testpay:{uid}"))


async def set_testpay(uid, on: bool):
    if on:
        await pool.execute("INSERT INTO settings(key, value) VALUES($1, '1') ON CONFLICT (key) DO UPDATE SET value = '1'",
                           f"testpay:{uid}")
    else:
        await pool.execute("DELETE FROM settings WHERE key = $1", f"testpay:{uid}")


async def track(uid, event):
    """Records a funnel step. Never raises: analytics must not break the bot."""
    try:
        await pool.execute("INSERT INTO events(user_id, event) VALUES($1, $2)", uid, event)
    except Exception:
        pass


async def init():
    global pool
    pool = await asyncpg.create_pool(DATABASE_URL, min_size=0, max_size=5,
                                     max_inactive_connection_lifetime=60, timeout=30)
    await pool.execute(SCHEMA)


# ---------- users ----------
async def upsert_user(uid, username, source=None):
    row = await pool.fetchrow("SELECT * FROM users WHERE id=$1", uid)
    if row:
        return row, False
    row = await pool.fetchrow(
        "INSERT INTO users(id,username,trial_end,source) VALUES($1,$2, now()+make_interval(days=>$3), $4) RETURNING *",
        uid, username, TRIAL_DAYS, source,
    )
    return row, True


async def get_user(uid):
    return await pool.fetchrow("SELECT * FROM users WHERE id=$1", uid)


async def has_access(uid) -> bool:
    return bool(await pool.fetchval(
        "SELECT 1 FROM users WHERE id=$1 AND (trial_end > now() OR sub_end > now())", uid))


async def active_user_ids():
    rows = await pool.fetch("SELECT id FROM users WHERE trial_end > now() OR sub_end > now()")
    return [r["id"] for r in rows]


async def all_user_ids():
    return [r["id"] for r in await pool.fetch("SELECT id FROM users")]


async def activate(uid, days):
    return await pool.fetchval(
        "UPDATE users SET sub_end = GREATEST(now(), COALESCE(sub_end, now())) + make_interval(days=>$2) "
        "WHERE id=$1 RETURNING sub_end", uid, days)


async def count_users():
    return await pool.fetchrow(
        "SELECT count(*) total, count(*) FILTER (WHERE sub_end > now()) paid, "
        "count(*) FILTER (WHERE trial_end > now() AND (sub_end IS NULL OR sub_end <= now())) trial FROM users")


# ---------- payments ----------
async def create_payment(uid, plan, amount_micro, promo=None, pct=0):
    return await pool.fetchrow(
        "INSERT INTO payments(user_id,plan,amount_micro,promo_code,discount_pct) VALUES($1,$2,$3,$4,$5) RETURNING *",
        uid, plan, amount_micro, promo, pct)


async def pending_payments(ttl_min):
    await pool.execute(
        "UPDATE payments SET status='expired' WHERE status='pending' AND created_at < now() - make_interval(mins=>$1)",
        ttl_min)
    return await pool.fetch("SELECT * FROM payments WHERE status='pending'")


async def matchable_payments(ttl_min, grace_h):
    """Pending requests plus recently expired ones: a transfer may confirm late, or arrive while the bot is down."""
    await pending_payments(ttl_min)
    return await pool.fetch(
        "SELECT * FROM payments WHERE status='pending' "
        "OR (status='expired' AND created_at > now() - make_interval(hours=>$1))", grace_h)


async def txid_used(txid):
    return bool(await pool.fetchval("SELECT 1 FROM payments WHERE txid=$1", txid))


# One statement, so it is atomic: only the caller that flips the row to 'paid' extends the subscription
# and counts the promo use. A second caller finds no row to update.
SETTLE_SQL = """
WITH paid AS (
    UPDATE payments SET status='paid', txid=$2 WHERE id=$1 AND status IN ('pending','expired')
    RETURNING user_id, promo_code
), promo AS (
    UPDATE promo_codes SET used = used + 1 WHERE code = (SELECT promo_code FROM paid)
)
UPDATE users SET sub_end = GREATEST(now(), COALESCE(sub_end, now())) + make_interval(days=>$3)
WHERE id = (SELECT user_id FROM paid)
RETURNING sub_end
"""


async def settle_payment(pid, txid, days):
    """Marks a payment paid and activates it. Returns the new sub_end, or None if there was nothing to do."""
    try:
        return await pool.fetchval(SETTLE_SQL, pid, txid, days)
    except asyncpg.UniqueViolationError:  # this transfer already paid another request
        return None


async def has_paid(uid) -> bool:
    return bool(await pool.fetchval("SELECT 1 FROM payments WHERE user_id=$1 AND status='paid' LIMIT 1", uid))


async def get_payment(pid):
    return await pool.fetchrow("SELECT * FROM payments WHERE id=$1", pid)


# ---------- signals ----------
async def signals_last_24h():
    return await pool.fetchval("SELECT count(*) FROM signals WHERE created_at > now() - interval '24 hours'")


async def symbol_busy(sym, cooldown_h):
    return bool(await pool.fetchval(
        "SELECT 1 FROM signals WHERE symbol=$1 AND (status IN ('open','tp1') "
        "OR created_at > now() - make_interval(hours=>$2)) LIMIT 1", sym, cooldown_h))


async def add_signal(s):
    return await pool.fetchrow(
        "INSERT INTO signals(symbol,side,entry,sl,tp1,tp2,score) VALUES($1,$2,$3,$4,$5,$6,$7) RETURNING *",
        s["symbol"], s["side"], s["entry"], s["sl"], s["tp1"], s["tp2"], s["score"])


async def open_signals():
    return await pool.fetch("SELECT * FROM signals WHERE status IN ('open','tp1') ORDER BY created_at DESC")


async def set_status(sid, status, closed=False):
    await pool.execute(
        "UPDATE signals SET status=$2, closed_at = CASE WHEN $3 THEN now() ELSE closed_at END WHERE id=$1",
        sid, status, closed)


async def stats():
    return await pool.fetchrow(
        "SELECT count(*) FILTER (WHERE status IN ('tp2','tp1_be')) wins, "
        "count(*) FILTER (WHERE status='sl') losses, "
        "count(*) FILTER (WHERE status='expired') expired, "
        "count(*) FILTER (WHERE status IN ('open','tp1')) open FROM signals")
