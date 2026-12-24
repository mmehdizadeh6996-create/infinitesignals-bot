import datetime as dt
import unittest

import analysis
import tracking


def candles(start, step, n=260):
    out = []
    for i in range(n):
        c = start + step * i + (0.6 if i % 2 else -0.6)
        out.append([str(i * 3_600_000), str(c), str(c + 1), str(c - 1), str(c), "10", "0", "0", "1"])
    return out


class Rules(unittest.TestCase):
    def test_trend_and_market_filter(self):
        self.assertEqual(analysis.trend(candles(100, 0.5)), 1)
        self.assertEqual(analysis.trend(candles(500, -0.5)), -1)
        self.assertEqual(analysis.trend(candles(100, 0.5, 100)), 0)
        self.assertTrue(analysis.follows_market({"side": "SHORT"}, -1))
        self.assertFalse(analysis.follows_market({"side": "LONG"}, -1))
        self.assertFalse(analysis.follows_market({"side": "LONG"}, 0))

    def test_levels_scale_with_stop(self):
        c1, c4 = candles(500, -0.5), candles(500, -0.5)
        s = analysis.analyze("X", c1, c4)
        self.assertIsNotNone(s)
        risk = abs(s["entry"] - s["sl"])
        atr = analysis.atr([float(x[2]) for x in c1], [float(x[3]) for x in c1], [float(x[4]) for x in c1])
        self.assertAlmostEqual(risk, analysis.SL_ATR * atr)
        self.assertAlmostEqual(abs(s["tp2"] - s["entry"]), 3 * risk)

    def test_position_size(self):
        self.assertAlmostEqual(analysis.position_size(1000, 100, 95, 1), 200)
        for bad in ((0, 1, 2, 1), (1000, 1, 1, 1), (1000, 1, 2, float("nan"))):
            with self.assertRaises(ValueError):
                analysis.position_size(*bad)

    def test_stop_assumed_first(self):
        g = dict(side="LONG", entry=100, sl=90, tp1=115, tp2=130,
                 created_at=dt.datetime.fromtimestamp(0, dt.timezone.utc))
        self.assertEqual(tracking.simulate(g, [["1", "0", "131", "89"]]), "sl")
        self.assertEqual(tracking.simulate(g, [["1", "0", "116", "99"], ["2", "0", "110", "100"]]), "tp1_be")


if __name__ == "__main__":
    unittest.main()


class ExitProfile(unittest.TestCase):
    def test_safe_profile_levels_and_old_signal_candles(self):
        import importlib, os, sys
        os.environ["SIGNAL_PROFILE"] = "safe"
        for m in ("config", "tracking"):
            sys.modules.pop(m, None)
        import config, tracking
        self.assertEqual((config.TP1_R, config.TP2_R), (1.0, 1.5))
        sig = dict(symbol="X", side="SHORT", entry=100.0, sl=102.0, tp1=98, tp2=97, score=7)
        out = tracking.refresh_entry(sig, 100.0)
        self.assertAlmostEqual(out["tp1"], 98.0)
        self.assertAlmostEqual(out["tp2"], 97.0)
        os.environ.pop("SIGNAL_PROFILE")
        for m in ("config", "tracking"):
            sys.modules.pop(m, None)
