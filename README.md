# InfiniteSignals Bot

Telegram crypto signals bot (major coins + meme coins) with a live tracker, subscriptions and USDT (TRC20) payments.

## Plans
| Plan | Price |
|---|---|
| 1 Month | 99 USDT |
| 6 Months | 499 USDT |
| 1 Year | 999 USDT |

New users get a 7-day free trial (`TRIAL_DAYS`).

## Signal rules
Score of at least `MIN_SCORE` (of 8), stop at `SL_ATR` x ATR, targets at 1.5R and 3R, only in the direction of the BTC 4H trend (`BTC_FILTER`), at most `MAX_DAILY_SIGNALS` per 24h.

## Tests
`python -m unittest discover -s tests -t .`

## Hosting (free tier)
- Runs as a **Render free Web Service** (`python main.py`). A tiny HTTP server answers `/health` so an uptime monitor (e.g. UptimeRobot, every 5 min) can keep the service awake.
- Database: external **Neon Postgres** via `DATABASE_URL` (Render's free Postgres expires after 30 days).

## Environment variables
| Name | Description | Default |
|---|---|---|
| BOT_TOKEN | Telegram bot token (from @BotFather) | - |
| DATABASE_URL | Neon Postgres connection string | - |
| ADMIN_IDS | Comma-separated admin Telegram IDs | - |
| USDT_WALLET | TRC20 receiving address | configured |
| TRONGRID_API_KEY | TronGrid API key (recommended) | - |
| PRICE_1M / PRICE_6M / PRICE_12M | Plan prices (USDT) | 99 / 499 / 999 |
| INTRO_PRICE_1M | 1-month price for people who never paid, 0 disables | 39 |
| NUDGES | Payment reminders and trial progress reports; 0 turns them off | 1 |
| CHANNEL_URL | Public channel linked from the welcome message; empty hides the button | t.me/infinitesignalsVIP |
| MAX_DAILY_SIGNALS | Max signals per 24h | 2 |
| SL_ATR | Stop distance in ATRs | 2.0 |
| BTC_FILTER | 0 disables the BTC trend filter | 1 |
| TRIAL_DAYS | Free trial length | 7 |
| SUPPORT_USERNAME | Telegram username shown by /support | - |
| MIN_SCORE | Minimum signal score (of 8) | 6 |

## Admin commands
`/admin` stats, `/grant <user_id> <days>` manual activation, `/broadcast <text>` message all users

## How payments work
Each purchase gets a unique amount (e.g. 99.37 USDT). While a request is open the bot polls confirmed TRC20 transfers every 45 seconds via TronGrid, matches the amount and activates the subscription once. Transfers sent up to 24h after the request are still matched (2h for discounted requests).
