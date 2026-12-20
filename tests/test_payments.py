import asyncio
import datetime as dt
import unittest
from unittest import mock

import payments
from config import USDT_CONTRACT, WALLET


def now():
    return dt.datetime.now(dt.timezone.utc)


class FakeDb:
    def __init__(self):
        self.rows, self.settled, self.used = [], [], set()

    async def matchable_payments(self, ttl, grace):
        await asyncio.sleep(0.001)
        return [dict(r) for r in self.rows if r["status"] != "paid"]

    async def create_payment(self, uid, plan, amount, promo, pct):
        row = dict(id=len(self.rows) + 1, user_id=uid, plan=plan, amount_micro=amount, promo_code=promo,
                   discount_pct=pct, status="pending", created_at=now())
        self.rows.append(row)
        return row

    async def has_paid(self, uid):
        return any(r["user_id"] == uid and r["status"] == "paid" for r in self.rows)

    async def txid_used(self, txid):
        return txid in self.used

    async def settle_payment(self, pid, txid, days):
        row = self.rows[pid - 1]
        if row["status"] == "paid":
            return None
        row["status"] = "paid"
        self.used.add(txid)
        self.settled.append(pid)
        return now() + dt.timedelta(days=days)


class Bot:
    async def send_message(self, *a):
        pass


def tx(amount, txid, kind="Transfer", offset=60, contract=USDT_CONTRACT):
    return dict(type=kind, to=WALLET, value=str(amount), transaction_id=txid,
                block_timestamp=int((now().timestamp() + offset) * 1000), token_info={"address": contract})


class Payments(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db, self.txs = FakeDb(), []

        async def transfers(session, since):
            return self.txs

        for p in (mock.patch.object(payments, "db", self.db), mock.patch.object(payments, "_transfers", transfers),
                  mock.patch.object(payments, "_new_lock", asyncio.Lock()),
                  mock.patch.object(payments, "_process_lock", asyncio.Lock())):
            p.start()
            self.addCleanup(p.stop)

    async def test_amounts_are_unique_and_requests_reused(self):
        a, b = await asyncio.gather(payments.new_payment(1, "1m"), payments.new_payment(2, "1m"))
        self.assertNotEqual(a["amount_micro"], b["amount_micro"])
        self.assertEqual((await payments.new_payment(1, "1m"))["id"], a["id"])
        many = [(await payments.new_payment(100 + i, "1m"))["amount_micro"] for i in range(130)]
        self.assertEqual(len(set(many)), 130)

    async def test_only_real_transfers_activate_once(self):
        p = await payments.new_payment(1, "1m")
        self.txs = [tx(p["amount_micro"], "a", kind="Approval"), tx(p["amount_micro"], "b", contract="Tfake")]
        self.assertEqual(await payments.process(Bot()), 0)
        self.txs.append(tx(p["amount_micro"], "c"))
        done = await asyncio.gather(payments.process(Bot()), payments.process(Bot()))
        self.assertEqual((sum(done), self.db.settled), (1, [p["id"]]))

    async def test_first_month_price(self):
        self.assertEqual(payments.price_for("1m", 0, True), (39_000_000, True))
        self.assertEqual(payments.price_for("1m", 35, True), (39_000_000, True))
        self.assertEqual(payments.price_for("1m", 65, True), (34_650_000, False))  # the bigger sale wins
        self.assertEqual(payments.price_for("6m", 0, True), (499_000_000, False))
        self.assertEqual(payments.price_for("1m", 0, False), (99_000_000, False))
        self.assertTrue(await payments.intro_eligible(1))
        p = await payments.new_payment(1, "1m", payments.intro_pct(), None, 39_000_000)
        self.assertEqual(p["amount_micro"], 39_000_000)  # no other open request, so the round price
        self.txs = [tx(p["amount_micro"], "first")]
        self.assertEqual(await payments.process(Bot()), 1)
        self.assertFalse(await payments.intro_eligible(1))

    async def test_late_window(self):
        p = await payments.new_payment(1, "1m")
        p = self.db.rows[0]
        p.update(status="expired", created_at=now() - dt.timedelta(hours=30))
        self.txs = [tx(p["amount_micro"], "late")]
        self.assertEqual(await payments.process(Bot()), 0)
        p.update(created_at=now() - dt.timedelta(hours=3), discount_pct=35)
        self.assertEqual(await payments.process(Bot()), 0)
        p["discount_pct"] = 0
        self.assertEqual(await payments.process(Bot()), 1)


class ExactAmounts(Payments):
    async def test_round_price_then_cents_on_collision(self):
        a = await payments.new_payment(1, "1m", 0, None, 39_000_000)
        self.assertEqual(a["amount_micro"], 39_000_000)
        again = await payments.new_payment(1, "1m", 0, None, 39_000_000)
        self.assertEqual(again["id"], a["id"])  # same person, same request
        b = await payments.new_payment(2, "1m", 0, None, 39_000_000)
        self.assertTrue(39_000_000 < b["amount_micro"] < 40_000_000)  # someone else already holds the round price

    async def test_overpay_matches_only_when_unambiguous(self):
        a = await payments.new_payment(1, "1m", 0, None, 39_000_000)
        row = self.db.rows[0]
        self.assertIs(payments._match([row], 39_500_000, now().timestamp()), row)  # +0.50 fee on top
        self.assertIsNone(payments._match([row], 38_000_000, now().timestamp()))  # underpaid: never
        self.assertIsNone(payments._match([row], 40_000_000, now().timestamp()))  # more than 0.99 over
        b = await payments.new_payment(2, "1m", 0, None, 39_000_000)
        rows = [self.db.rows[0], self.db.rows[1]]
        two = [dict(self.db.rows[0]), dict(self.db.rows[0], id=99, amount_micro=39_010_000, user_id=3)]
        self.assertIsNone(payments._match(two, 39_500_000, now().timestamp()))  # could be either: leave it
        # exact amount still wins when two requests are open
        self.assertEqual(payments._match(rows, b["amount_micro"], now().timestamp())["id"], b["id"])
        self.assertEqual(payments._match(rows, 39_000_000, now().timestamp())["id"], a["id"])


if __name__ == "__main__":
    unittest.main()
