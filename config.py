import os

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
DATABASE_URL = os.getenv("DATABASE_URL", "")
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x}

# USDT wallet address (TRON / TRC20 network)
WALLET = os.getenv("USDT_WALLET", "TGxbTVemMshonvKXxvKgo5yEkPQJgTjREN")
TRONGRID_API_KEY = os.getenv("TRONGRID_API_KEY", "")
USDT_CONTRACT = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"

TRIAL_DAYS = int(os.getenv("TRIAL_DAYS", "7"))
SUPPORT_USERNAME = os.getenv("SUPPORT_USERNAME", "").lstrip("@")  # shown by /support when set

# Prices in USDT (can be overridden with environment variables)
PLANS = {
    "1m": {"title": "1 Month", "days": 30, "price": int(os.getenv("PRICE_1M", "99"))},
    "6m": {"title": "6 Months", "days": 180, "price": int(os.getenv("PRICE_6M", "499"))},
    "12m": {"title": "1 Year", "days": 365, "price": int(os.getenv("PRICE_12M", "999"))},
}

# one-month price for people who have never paid (0 turns it off)
INTRO_PRICE_1M = int(os.getenv("INTRO_PRICE_1M", "39"))

MAX_DAILY_SIGNALS = int(os.getenv("MAX_DAILY_SIGNALS", "2"))  # max signals per 24h
MIN_SCORE = int(os.getenv("MIN_SCORE", "6"))  # minimum score out of 8
SCAN_INTERVAL = int(os.getenv("SCAN_INTERVAL", "900"))  # seconds
SL_ATR = float(os.getenv("SL_ATR", "2.0"))  # stop distance in ATRs; targets scale with it
# Exit profile: "balanced" (TP1 1.5R / TP2 3R, best expectancy in backtests) or
# "safe" (TP1 1R / TP2 1.5R: more signals reach a target, lower average result).
SIGNAL_PROFILE = os.getenv("SIGNAL_PROFILE", "balanced").lower()
TP1_R, TP2_R = (1.0, 1.5) if SIGNAL_PROFILE == "safe" else (1.5, 3.0)
BTC_FILTER = os.getenv("BTC_FILTER", "1") != "0"  # only trade in the direction of the BTC 4H trend
SYMBOL_COOLDOWN_HOURS = 12
SIGNAL_MAX_AGE_HOURS = 72
PAYMENT_TTL_MIN = 60
PAYMENT_GRACE_HOURS = 24  # a transfer sent this long after a request still counts (late transfers, downtime)
DISCOUNT_GRACE_HOURS = 2  # shorter for discounted requests, so an ended offer cannot be used a day later
LOOKBACK_EXTRA_HOURS = 24  # keep checking this much longer, to see an in-time transfer late

MAJORS = [
    "BTC", "ETH", "BNB", "SOL", "XRP", "ADA", "AVAX", "DOT", "LINK", "LTC",
    "TRX", "ATOM", "NEAR", "APT", "ARB", "OP", "SUI", "SEI", "INJ",
    "AAVE", "UNI", "FIL", "ICP", "ETC", "XLM", "HBAR", "RENDER", "TIA", "FET",
]
MEMES = ["DOGE", "SHIB", "PEPE", "FLOKI", "BONK", "WIF", "BOME", "TURBO", "MEME", "ORDI"]
SYMBOLS = MAJORS + MEMES

# public channel linked from the welcome message ("" turns the button off)
CHANNEL_URL = os.getenv("CHANNEL_URL", "https://t.me/infinitesignalsVIP")
