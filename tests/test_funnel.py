import sys
import unittest
from unittest import mock

for n in ("aiogram", "aiogram.exceptions", "aiogram.filters", "aiogram.types", "asyncpg", "aiohttp"):
    sys.modules.setdefault(n, mock.MagicMock())

import funnel  # noqa: E402


class FunnelText(unittest.TestCase):
    def test_results_shows_wins_and_losses(self):
        t = funnel.results_text([dict(symbol="BTC", side="LONG", status="tp2"),
                                 dict(symbol="ETH", side="SHORT", status="sl"),
                                 dict(symbol="SOL", side="LONG", status="tp1_be")])
        self.assertIn("🏆 BTC/USDT LONG  +3R", t)
        self.assertIn("❌ ETH/USDT SHORT  −1R", t)
        self.assertIn("🟡 SOL/USDT LONG  0R", t)
        self.assertEqual(funnel.results_text([]), "")

    def test_progress_net_r(self):
        s = dict(issued=6, tp2=2, be=1, sl=2, open=1, r_win=6.0)
        t = funnel.progress_text(s, 1)
        self.assertIn("<b>6</b> signals", t)
        self.assertIn("+4.0R", t)  # 6 - 2
        self.assertNotIn("plan below", t)
        self.assertIn("plan below", funnel.progress_text(s, 2))

    def test_progress_no_closed_has_no_net(self):
        t = funnel.progress_text(dict(issued=2, tp2=0, be=0, sl=0, open=2, r_win=0), 1)
        self.assertNotIn("Net on closed", t)

    def test_guide_mentions_trc20_and_exact_amount(self):
        g = funnel.guide_text()
        self.assertIn("TRC20", g)
        self.assertIn("exact amount", g)


if __name__ == "__main__":
    unittest.main()
