"""tests/test_grindlib.py — FIX 3: Grind Mode's 20-strategy library.

The user asked for: "the grind mode should have a list of up to 20 working trading
strategies which the user can choose from to get to their targets, the user should
be able to back test the strategies before choosing any one".

These tests pin that:
  * there really are 20 distinct strategies, each a complete step-gated playbook
  * every one of them is mechanically defined (steps validate, entry TF, TP/SL)
  * every one of them can be back-tested on candle history without raising, and the
    stats it returns are honest and internally consistent
  * the picker shows the last back-test, and a strategy can only run after it has
    been chosen (and, when require_backtest is on, only after a real back-test)
"""
from __future__ import annotations

import math
import os
import random
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

if "AYTATM_DATA_DIR" not in os.environ:
    os.environ["AYTATM_DATA_DIR"] = tempfile.mkdtemp(prefix="aytatm_grindlib_")

from aytalgo import config, grindlib, playbook  # noqa: E402

SYMBOL = "Volatility 75 Index"
_TF_SEC = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400, "D1": 86400}


# ---------------------------------------------------------------------------
# a deterministic synthetic market
# ---------------------------------------------------------------------------
def make_candles(n: int, tf: str, seed: int = 11, base: float = 1000.0):
    rnd = random.Random(seed)
    step = _TF_SEC.get(tf, 900)
    t0 = 1700000000
    out, p = [], base
    for i in range(n):
        drift = 0.7 * math.sin(i / 22.0)          # trends and ranges, so steps can fire
        o = p
        c = o * (1.0 + rnd.gauss(drift * 0.0012, 0.0018))
        h = max(o, c) * (1.0 + abs(rnd.gauss(0, 0.0006)))
        l = min(o, c) * (1.0 - abs(rnd.gauss(0, 0.0006)))
        out.append({"time": t0 + i * step, "open": o, "high": h, "low": l,
                    "close": c, "volume": 100 + (i % 50), "tick_volume": 100 + (i % 50)})
        p = c
    return out


def feed(symbol, tf, count):
    return make_candles(max(int(count), 260), tf)


def price_fn(symbol):
    return {"bid": 1000.0, "ask": 1000.4, "price": 1000.2, "spread": 0.4}


# ---------------------------------------------------------------------------
# 1. the library itself
# ---------------------------------------------------------------------------
class LibraryTest(unittest.TestCase):
    def test_there_are_twenty_strategies(self):
        self.assertEqual(len(grindlib.GRIND_STRATEGIES), 20,
                         "Grind Mode must ship 20 strategies")
        self.assertEqual(len(grindlib.GRIND_BY_ID), 20)

    def test_the_ids_are_unique(self):
        ids = [s["id"] for s in grindlib.GRIND_STRATEGIES]
        self.assertEqual(len(ids), len(set(ids)), "duplicate Grind strategy ids")

    def test_every_strategy_is_fully_declared(self):
        for s in grindlib.GRIND_STRATEGIES:
            for f in ("id", "name", "blurb", "tags", "entry_tf", "tp_rr",
                      "sl_atr", "step_expiry_bars", "sequence_timeout_min", "steps"):
                self.assertIn(f, s, f"{s.get('id')} is missing {f}")
            self.assertIn(s["entry_tf"], playbook.TIMEFRAMES, f"{s['id']} entry_tf invalid")
            self.assertGreater(s["tp_rr"], 0, f"{s['id']} has no target")
            self.assertGreater(s["sl_atr"], 0, f"{s['id']} has no stop")

    def test_every_strategy_is_a_step_gated_playbook_with_at_least_two_steps(self):
        for s in grindlib.GRIND_STRATEGIES:
            pb = grindlib.playbook_for_strategy(s["id"])
            steps = [x for x in pb["steps"] if x.get("enabled", True)]
            self.assertGreaterEqual(len(steps), 2,
                                    f"{s['id']} has fewer than 2 active steps")
            self.assertIn(pb.get("direction"), ("BUY", "SELL", "BOTH"),
                          f"{s['id']} has no direction")
            self.assertEqual(pb["entry_tf"], s["entry_tf"])

    def test_every_step_condition_is_a_real_condition(self):
        known = set(playbook.CONDITIONS)
        self.assertGreater(len(known), 10, "the condition catalogue is suspiciously small")
        for s in grindlib.GRIND_STRATEGIES:
            pb = grindlib.playbook_for_strategy(s["id"])
            self.assertTrue(pb["steps"], f"{s['id']} has no steps at all")
            for st in pb["steps"]:
                self.assertIn(st["condition"], known,
                              f"{s['id']} step uses unknown condition {st['condition']}")
                self.assertIn(st["tf"], playbook.TIMEFRAMES,
                              f"{s['id']} step uses unknown timeframe {st['tf']}")

    def test_the_strategies_are_actually_different(self):
        """20 copies of the same plan would be a fake library."""
        shapes = {tuple(st["condition"] for st in grindlib.playbook_for_strategy(s["id"])["steps"])
                  for s in grindlib.GRIND_STRATEGIES}
        self.assertGreaterEqual(len(shapes), 12,
                                "the Grind library has too many duplicate step sequences")

    def test_the_library_covers_a_mix_of_timeframes(self):
        tfs = {s["entry_tf"] for s in grindlib.GRIND_STRATEGIES}
        self.assertGreaterEqual(len(tfs), 3, "every Grind strategy uses the same timeframe")

    def test_an_unknown_id_yields_an_empty_playbook(self):
        """An unknown id must never hand the desk a tradable plan."""
        pb = grindlib.playbook_for_strategy("not_a_strategy")
        self.assertEqual(pb.get("steps") or [], [], "an unknown strategy produced steps")
        self.assertEqual(grindlib.select("not_a_strategy")["ok"], False)


# ---------------------------------------------------------------------------
# 2. choosing one
# ---------------------------------------------------------------------------
class SelectionTest(unittest.TestCase):
    def setUp(self):
        config.save_settings({"grind": {"strategy_id": "", "backtests": {},
                                        "require_backtest": False}})

    def test_grind_cannot_run_before_a_strategy_is_picked(self):
        st = grindlib.can_run(config.settings())
        self.assertFalse(st["ok"])
        self.assertIn("pick one of the Grind strategies", st["message"])

    def test_selecting_an_unknown_strategy_is_refused(self):
        r = grindlib.select("grind_does_not_exist")
        self.assertFalse(r["ok"])
        self.assertIn("unknown Grind strategy", r["message"])

    def test_selecting_one_makes_it_the_only_strategy(self):
        sid = grindlib.GRIND_STRATEGIES[0]["id"]
        out = grindlib.select(sid)
        self.assertTrue(out["ok"], out.get("message"))
        s = config.settings()
        self.assertEqual(s["grind"]["strategy_id"], sid)
        self.assertEqual(grindlib.selected(s)["id"], sid)
        self.assertTrue(grindlib.can_run(s)["ok"])
        pb = grindlib.playbook_for(s)
        self.assertGreaterEqual(len([x for x in pb["steps"] if x.get("enabled", True)]), 2)

    def test_selecting_sets_the_target_from_that_strategy(self):
        st = grindlib.GRIND_STRATEGIES[3]
        grindlib.select(st["id"])
        self.assertEqual(config.settings()["grind"]["target_rr"], st["tp_rr"])

    def test_catalog_marks_exactly_one_selection(self):
        sid = grindlib.GRIND_STRATEGIES[5]["id"]
        grindlib.select(sid)
        rows = grindlib.catalog(config.settings())
        self.assertEqual(len(rows), 20)
        self.assertEqual(sum(1 for r in rows if r["selected"]), 1)
        chosen = next(r for r in rows if r["selected"])
        self.assertEqual(chosen["id"], sid)
        for r in rows:
            self.assertIn("steps_preview", r)
            self.assertGreaterEqual(r["step_count"], 2)
            self.assertNotIn("steps", r, "the catalogue should send previews, not raw steps")

    def test_require_backtest_blocks_a_strategy_that_was_never_tested(self):
        sid = grindlib.GRIND_STRATEGIES[1]["id"]
        grindlib.select(sid)
        config.patch_settings({"grind": {"require_backtest": True}})
        st = grindlib.can_run(config.settings())
        self.assertFalse(st["ok"])
        self.assertIn("has not been back-tested", st["message"])

    def test_a_solid_backtest_unlocks_the_strategy(self):
        sid = grindlib.GRIND_STRATEGIES[1]["id"]
        grindlib.select(sid)
        config.patch_settings({"grind": {"require_backtest": True,
                                         "backtests": {sid: {"trades": 40,
                                                             "profit_factor": 1.6}}}})
        self.assertTrue(grindlib.can_run(config.settings())["ok"])

    def test_a_thin_backtest_does_not_unlock_the_strategy(self):
        sid = grindlib.GRIND_STRATEGIES[1]["id"]
        grindlib.select(sid)
        config.patch_settings({"grind": {"require_backtest": True, "min_backtest_trades": 20,
                                         "backtests": {sid: {"trades": 3,
                                                             "profit_factor": 1.6}}}})
        st = grindlib.can_run(config.settings())
        self.assertFalse(st["ok"])
        self.assertIn("too thin", st["message"])

    def test_a_losing_backtest_does_not_unlock_the_strategy(self):
        sid = grindlib.GRIND_STRATEGIES[1]["id"]
        grindlib.select(sid)
        config.patch_settings({"grind": {"require_backtest": True, "min_backtest_pf": 1.2,
                                         "backtests": {sid: {"trades": 40,
                                                             "profit_factor": 0.8}}}})
        st = grindlib.can_run(config.settings())
        self.assertFalse(st["ok"])
        self.assertIn("profit factor", st["message"])


# ---------------------------------------------------------------------------
# 3. back-testing
# ---------------------------------------------------------------------------
class BacktestTest(unittest.TestCase):
    """Replays all 20 strategies once, then asserts across the results."""

    BARS = 600
    results: dict = {}

    @classmethod
    def setUpClass(cls):
        for st in grindlib.GRIND_STRATEGIES:
            cls.results[st["id"]] = grindlib.backtest_strategy(
                st["id"], SYMBOL, bars=cls.BARS, feed=feed, price_fn=price_fn)

    def test_an_unknown_strategy_cannot_be_backtested(self):
        r = grindlib.backtest_strategy("nope", SYMBOL, feed=feed, price_fn=price_fn)
        self.assertFalse(r["ok"])
        self.assertIn("unknown strategy", r["error"])

    def test_too_little_history_is_reported_not_faked(self):
        r = grindlib.backtest_strategy(grindlib.GRIND_STRATEGIES[0]["id"], SYMBOL, bars=20,
                                       feed=lambda s, tf, n: make_candles(30, tf),
                                       price_fn=price_fn)
        self.assertFalse(r["ok"])
        self.assertIn("not enough", r["error"])

    def test_every_strategy_backtests_without_failing(self):
        self.assertEqual(len(self.results), 20)
        for sid, r in self.results.items():
            self.assertTrue(r.get("ok"), f"{sid} failed to backtest: {r.get('error')}")

    def test_the_stats_are_honest_and_internally_consistent(self):
        for sid, r in self.results.items():
            self.assertEqual(r["wins"] + r["losses"], r["trades"], f"{sid} trade count mismatch")
            self.assertGreaterEqual(r["win_rate"], 0.0)
            self.assertLessEqual(r["win_rate"], 100.0)
            self.assertGreaterEqual(r["profit_factor"], 0.0)
            self.assertGreaterEqual(r["max_drawdown_pct"], 0.0)
            self.assertEqual(r["strategy_id"], sid)
            if r["trades"]:
                expect_wr = round(100.0 * r["wins"] / r["trades"], 1)
                self.assertAlmostEqual(r["win_rate"], expect_wr, delta=0.15,
                                       msg=f"{sid} win_rate does not match wins/trades")
            else:
                self.assertEqual(r["win_rate"], 0.0)
                self.assertEqual(r["net_pnl"], 0.0)

    def test_the_synthetic_market_actually_produces_trades(self):
        """If nothing ever traded, the tests above would pass vacuously."""
        total = sum(r["trades"] for r in self.results.values())
        self.assertGreater(total, 10,
                           "no Grind strategy traded on the fixture — the replay is not running")

    def test_the_backtest_is_deterministic(self):
        sid = grindlib.GRIND_STRATEGIES[0]["id"]
        again = grindlib.backtest_strategy(sid, SYMBOL, bars=self.BARS,
                                           feed=feed, price_fn=price_fn)
        first = self.results[sid]
        for k in ("trades", "wins", "losses", "win_rate", "profit_factor", "net_pnl",
                  "max_drawdown_pct"):
            self.assertEqual(first[k], again[k], f"{sid}: {k} changed between identical runs")

    def test_a_custom_target_is_honoured(self):
        sid = grindlib.GRIND_STRATEGIES[0]["id"]
        tight = grindlib.backtest_strategy(sid, SYMBOL, bars=400, tp_rr=0.5,
                                           feed=feed, price_fn=price_fn)
        wide = grindlib.backtest_strategy(sid, SYMBOL, bars=400, tp_rr=6.0,
                                          feed=feed, price_fn=price_fn)
        self.assertTrue(tight["ok"] and wide["ok"])
        self.assertEqual(tight["tp_rr"], 0.5)
        self.assertEqual(wide["tp_rr"], 6.0)

    def test_the_window_is_reported_and_sane(self):
        for sid, r in self.results.items():
            if r["trades"]:
                self.assertLessEqual(r.get("from") or 0, r.get("to") or 0,
                                     f"{sid} reports a backwards trade window")


class BacktestSpeedTest(unittest.TestCase):
    """The replay used to re-parse every candle of every timeframe on every bar.

    300 entry bars took ~30s (271,320 strptime calls) and 1200 bars ran for
    minutes, which made "back-test before you choose" unusable.  Epoch parsing
    is memoised and the history slice is found by bisect now, so the same work
    is ~30x faster.  This guard fails loudly if that regresses.
    """

    def test_a_backtest_completes_in_a_reasonable_time(self):
        import time as _t
        t0 = _t.time()
        r = grindlib.backtest_strategy(grindlib.GRIND_STRATEGIES[0]["id"], SYMBOL,
                                       bars=500, feed=feed, price_fn=price_fn)
        dt = _t.time() - t0
        self.assertTrue(r["ok"], r.get("error"))
        self.assertLess(dt, 60.0,
                        f"backtest of 500 bars took {dt:.1f}s — the replay is slow again")


if __name__ == "__main__":
    unittest.main(verbosity=2)
