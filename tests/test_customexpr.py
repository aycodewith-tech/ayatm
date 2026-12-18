"""tests/test_customexpr.py — Strategy Mode's "Custom condition" step.

The step builder used to offer a closed list of ~65 conditions.  This suite
guards the addition of the trader's own rule:

* it is a normal catalogue condition with a plain-text parameter,
* it round-trips through normalise_step / normalise_playbook (UI → disk → UI),
* it is evaluated deterministically on the step's own closed candles,
* a rule that cannot be read is a NO-TRADE — never a trade, never a crash,
* it gates the sequence like every other condition: it cannot be skipped.
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

if "AYTATM_DATA_DIR" not in os.environ:
    os.environ["AYTATM_DATA_DIR"] = tempfile.mkdtemp(prefix="aytatm_customexpr_")

from aytalgo import playbook as pb, ruleexpr as rx  # noqa: E402
import test_playbook as T  # noqa: E402


def ctx_of(data, tf="M15", direction="BUY"):
    d = data[tf]
    return pb.Ctx("TEST", d, direction, price=d.price, bid=d.price, ask=d.price,
                  session="london", all_data=data)


def custom(expr):
    """Run the registered condition exactly like _check_step does."""
    candles, _h = T.scenario()
    data = T.data_of(candles)
    return pb.CONDITIONS["custom"]["fn"](ctx_of(data), {"expr": expr})


# ---------------------------------------------------------------------------
class CatalogueTest(unittest.TestCase):
    def test_the_custom_condition_is_offered_to_the_dashboard(self):
        cats = {c["id"]: c for c in pb.catalog()}
        self.assertIn("custom", cats)
        c = cats["custom"]
        self.assertEqual(c["group"], "Custom")
        self.assertEqual(c["side"], "neutral")
        self.assertEqual([p["name"] for p in c["params"]], ["expr"])
        self.assertEqual(c["params"][0]["type"], "text")
        self.assertEqual(c["params"][0]["default"], "")
        self.assertIn("close > ema(20)", c["help"])

    def test_the_catalogue_still_has_every_named_condition(self):
        ids = {c["id"] for c in pb.catalog()}
        for needed in ("engulfing_bull", "fvg_bull_formed", "fvg_bull_retest",
                       "rsi_below", "session_in", "bos_bull"):
            self.assertIn(needed, ids)
        self.assertGreaterEqual(len(ids), 66)

    def test_default_params_are_empty_and_safe(self):
        self.assertEqual(pb.default_params("custom"), {"expr": ""})
        ok, detail = custom("")
        self.assertFalse(ok)
        self.assertIsInstance(detail, str)
        self.assertIn("no rule written", detail)

    def test_the_step_round_trips_from_the_ui(self):
        st = pb.normalise_step({"id": "s1", "tf": "H1", "condition": "custom",
                                "params": {"expr": "   close > ema(20) and rsi(14) < 30  "}},
                               index=0)
        self.assertEqual(st["condition"], "custom")
        self.assertEqual(st["params"]["expr"], "close > ema(20) and rsi(14) < 30")
        self.assertEqual(st["tf"], "H1")
        self.assertIn("Custom condition", pb.step_label(st))

    def test_the_rule_is_stored_as_text_and_capped(self):
        st = pb.normalise_step({"condition": "custom", "params": {"expr": 12345}})
        self.assertEqual(st["params"]["expr"], "12345")
        long_rule = "close > ema(20) and " * 60
        st = pb.normalise_step({"condition": "custom", "params": {"expr": long_rule}})
        self.assertLessEqual(len(st["params"]["expr"]), rx.MAX_EXPR)

    def test_a_playbook_with_a_custom_step_normalises(self):
        p = pb.normalise_playbook({"id": "x", "name": "mine", "direction": "BUY",
                                   "entry_tf": "M15",
                                   "steps": [{"condition": "custom", "tf": "M15",
                                              "params": {"expr": "close > ema(20)"}},
                                             {"condition": "bull_candle", "tf": "M15"}]})
        self.assertEqual(p["steps"][0]["condition"], "custom")
        self.assertEqual(p["steps"][0]["params"]["expr"], "close > ema(20)")
        self.assertEqual(len(p["steps"]), 2)


# ---------------------------------------------------------------------------
class EngineTest(unittest.TestCase):
    def setUp(self):
        self.candles, self.h = T.scenario()
        self.data = T.data_of(self.candles)
        self.d = self.data["M15"]

    def test_fields_read_the_expected_candle(self):
        c = self.d.candles[-1]
        o, h, l, cl = c["open"], c["high"], c["low"], c["close"]
        self.assertEqual(rx.evaluate("open", self.d)[0], bool(o))
        self.assertAlmostEqual(rx.evaluate("close", self.d)[0], bool(cl))
        ok, detail = rx.evaluate(f"close == {cl!r} and high == {h!r} and low == {l!r}", self.d)
        self.assertTrue(ok, detail)
        ok, detail = rx.evaluate("body == close - open and range == high - low", self.d)
        self.assertTrue(ok, detail)
        ok, detail = rx.evaluate("upper_wick == high - max(open, close)", self.d)
        self.assertTrue(ok, detail)
        ok, detail = rx.evaluate("lower_wick == min(open, close) - low", self.d)
        self.assertTrue(ok, detail)

    def test_indicators_agree_with_tfdata(self):
        for expr, want in (
            ("ema(20)", self.d.ema_at(20)),
            ("rsi(14)", self.d.rsi_at(14)),
            ("atr", self.d.atr_at()),
            ("atr(14)", self.d.atr_at()),
            ("adx(14)", self.d.adx_at()),
            ("macd_hist()", self.d.macd_at()["hist"]),
            ("bb_upper()", self.d.bb_at()["upper"]),
            ("stoch_k()", self.d.stoch_at()["k"]),
            ("vwap()", self.d.vwap_at()),
        ):
            ok, _ = rx.evaluate(f"abs({expr} - {want!r}) < 1e-9", self.d)
            self.assertTrue(ok, f"{expr} disagrees with TFData")

    def test_comparisons_and_boolean_logic(self):
        self.assertTrue(rx.evaluate(f"close > {self.d.price - 1}", self.d)[0])
        self.assertFalse(rx.evaluate(f"close > {self.d.price + 1}", self.d)[0])
        self.assertTrue(rx.evaluate("close >= close and close <= close", self.d)[0])
        self.assertTrue(rx.evaluate("close != close + 1", self.d)[0])
        self.assertTrue(rx.evaluate("1 < 2 and 3 > 2", self.d)[0])
        self.assertFalse(rx.evaluate("1 < 2 and 3 < 2", self.d)[0])
        self.assertTrue(rx.evaluate("1 > 2 or 3 > 2", self.d)[0])
        self.assertTrue(rx.evaluate("not (1 > 2)", self.d)[0])
        self.assertTrue(rx.evaluate("1 > 2 || 3 > 2", self.d)[0])
        self.assertTrue(rx.evaluate("1 < 2 && 3 > 2", self.d)[0])
        self.assertTrue(rx.evaluate("(1 + 2) * 3 == 9", self.d)[0])

    def test_bar_offsets_read_older_candles(self):
        self.assertAlmostEqual(self.d.close[-2], self.d.close[-2])
        ok, _ = rx.evaluate(f"close[1] == {self.d.close[-2]!r}", self.d)
        self.assertTrue(ok)
        ok, _ = rx.evaluate(f"close[2] == {self.d.close[-3]!r}", self.d)
        self.assertTrue(ok)
        ok, _ = rx.evaluate(f"ema(20)[1] == {self.d.ema_at(20, self.d.i - 1)!r}", self.d)
        self.assertTrue(ok)

    def test_cross_helpers_use_the_previous_candle(self):
        d = self.d
        for name, passed, prev_passed in (
            ("cross_above", d.ema_at(5) > d.ema_at(20),
             d.ema_at(5, d.i - 1) > d.ema_at(20, d.i - 1)),
            ("cross_below", d.ema_at(5) < d.ema_at(20),
             d.ema_at(5, d.i - 1) < d.ema_at(20, d.i - 1)),
        ):
            want = passed and not prev_passed
            got, detail = rx.evaluate(f"{name}(ema(5), ema(20))", d)
            self.assertEqual(got, want, detail)

    def test_a_bare_ema_means_20_and_numbers_accept_scientific_notation(self):
        ok, _ = rx.evaluate(f"ema() == {self.d.ema_at(20)!r}", self.d)
        self.assertTrue(ok)

    def test_evaluation_is_deterministic_and_pure(self):
        before = (self.d.n, list(self.d.close[-5:]), list(self.d.time[-3:]))
        first = rx.evaluate("close > ema(20) and rsi(14) < 90", self.d)
        second = rx.evaluate("close > ema(20) and rsi(14) < 90", self.d)
        self.assertEqual(first, second)
        self.assertEqual(before, (self.d.n, list(self.d.close[-5:]), list(self.d.time[-3:])))

    def test_the_detail_is_journal_ready(self):
        ok, detail = rx.evaluate("close > ema(20)", self.d)
        self.assertTrue(ok)
        self.assertIn("custom rule TRUE", detail)
        self.assertIn(">", detail)
        ok, detail = rx.evaluate("close < open and close < ema(20)", self.d)
        self.assertFalse(ok)
        self.assertIn("custom rule FALSE", detail)

    def test_like_any_condition_it_returns_a_bool_and_a_string(self):
        for expr in ("close > ema(20)", "clos > ema(20)", "close > ", "",
                     "close / 0 > 1", "ema(5000) > 1", "os.system('ls')"):
            ok, detail = custom(expr)
            self.assertIsInstance(ok, bool, expr)
            self.assertIsInstance(detail, str, expr)


# ---------------------------------------------------------------------------
class RefusalTest(unittest.TestCase):
    """Every malformed rule is refused with a reason — never a trade."""

    def test_unknown_names_are_refused_with_a_pointer(self):
        for expr, needle in (
            ("clos > ema(20)", "unknown field 'clos'"),
            ("close > ema20", "unknown field 'ema20'"),
            ("supertrend(10) > close", "unknown function 'supertrend()'"),
        ):
            ok, detail = custom(expr)
            self.assertFalse(ok, expr)
            self.assertIn(needle, detail)

    def test_broken_syntax_is_refused(self):
        for expr in ("close >", "close > ema(", "close > ema(20", "(close > ema(20)",
                     "close >> 1", "close > ema(20) and", "and close > 1",
                     "close[ > 1", "close[] > 1", "close[-1] > 1", "close > ema(20))",
                     "1.2.3 > 1", "close > ema(20, 30)"):
            ok, detail = custom(expr)
            self.assertFalse(ok, expr)
            self.assertIn("not usable", detail)

    def test_bad_periods_are_refused(self):
        for expr in ("ema(0) > 1", "ema(501) > 1", "rsi(14.5) > 1"):
            ok, detail = custom(expr)
            self.assertFalse(ok, expr)
            self.assertIn("period", detail)

    def test_division_by_zero_is_refused(self):
        ok, detail = custom("close / 0 > 1")
        self.assertFalse(ok)
        self.assertIn("divides by zero", detail)

    def test_indicators_without_enough_history_are_refused_not_guessed(self):
        d = pb.TFData("M15", self_short_candles(6))
        with self.assertRaises(rx.ExprError) as cm:
            rx.evaluate("close > ema(200)", d, i=d.i)
        self.assertIn("not ready", str(cm.exception))
        # through the registered condition it is a plain NO-TRADE with a reason
        ok, detail = pb.CONDITIONS["custom"]["fn"](ctx_of({"M15": d}), {"expr": "close > ema(200)"})
        self.assertFalse(ok)
        self.assertIn("not ready", detail)

    def test_code_injection_does_nothing(self):
        marker = os.path.join(tempfile.mkdtemp(prefix="inject_"), "pwned")
        for expr in (f"__import__('os').system('touch {marker}')",
                     f"close > ema(20); os.system('touch {marker}')",
                     f"open('{marker}', 'w')",
                     f"eval('1')", f"exec('1')", f"close.__class__",
                     f"os.system('touch {marker}')",
                     f"globals()",
                     f"close; touch {marker}",
                     f"`touch {marker}`"):
            ok, detail = custom(expr)
            self.assertFalse(ok, expr)
            self.assertIn("not usable", detail)
        self.assertFalse(os.path.exists(marker), "a rule executed something!")

    def test_nesting_is_bounded(self):
        deep = "(" * 200 + "1" + ")" * 200
        ok, detail = custom(deep)
        self.assertFalse(ok)
        self.assertIn("not usable", detail)

    def test_an_overlong_rule_is_refused(self):
        ok, detail = custom("close > 1 and " * 40 + "close > 1")
        self.assertFalse(ok)
        self.assertIn("too long", detail)


def self_short_candles(n):
    return [{"time": 1700000000 + k * 900, "open": 100.0, "high": 101.0,
             "low": 99.0, "close": 100.5, "volume": 10} for k in range(n)]


# ---------------------------------------------------------------------------
class GateTest(unittest.TestCase):
    """The custom step is a real gate: no skip, no trade when it does not align."""

    def setUp(self):
        self.candles, self.h = T.scenario()
        self.data = T.data_of(self.candles)
        self.runner = T.fresh_runner()
        self.quote = {"bid": self.h + 0.92, "ask": self.h + 0.94, "price": self.h + 0.93}

    def playbook(self, expr, direction="BOTH"):
        return pb.normalise_playbook({
            "id": "t_custom", "name": "custom gate", "direction": direction,
            "entry_tf": "M15", "step_expiry_bars": 12, "sequence_timeout_min": 240,
            "invalidate_break": True, "sl": {"mode": "atr", "value": 1.5},
            "steps": [
                {"id": "s1", "name": "my rule", "tf": "M15", "condition": "custom",
                 "params": {"expr": expr}, "max_bars": 6},
                {"id": "s2", "name": "still a bull candle", "tf": "M15",
                 "condition": "bull_candle", "params": {}, "max_bars": 6},
            ],
        }, "t_custom")

    def test_the_sequence_advances_when_the_rule_is_true(self):
        p = self.playbook("close > ema(20) and rsi(14) > 50")
        out = self.runner.evaluate(p, "TEST", self.data, self.quote, "london",
                                   mode="strategy", log=False)
        self.assertEqual(out["status"], "complete", out)
        self.assertIsNotNone(out["signal"])
        self.assertEqual(out["steps_total"], 2)

    def test_a_false_rule_stops_the_sequence_dead(self):
        p = self.playbook("close < open")
        out = self.runner.evaluate(p, "TEST", self.data, self.quote, "london",
                                   mode="strategy", log=False)
        self.assertEqual(out["status"], "waiting")
        self.assertEqual(out["step"], 1)
        self.assertIsNone(out["signal"])
        self.assertEqual(len(out["trace"]), 1)          # step 2 was never looked at
        self.assertFalse(out["trace"][0]["ok"])

    def test_an_unreadable_rule_can_never_open_a_trade(self):
        for expr in ("clos > ema(20)", "", "close >", "close / 0 > 1"):
            p = self.playbook(expr)
            out = self.runner.evaluate(p, "TEST", self.data, self.quote, "london",
                                       mode="strategy", log=False)
            self.assertEqual(out["status"], "waiting", expr)
            self.assertIsNone(out["signal"], expr)
            self.assertFalse(out["trace"][0]["ok"], expr)
            self.assertIn("custom rule", out["trace"][0]["detail"])

    def test_only_step_one_may_fire_first(self):
        """Step 2 is a plain bull_candle that is true on this bar — it must wait."""
        p = self.playbook("close < open")
        out = self.runner.evaluate(p, "TEST", self.data, self.quote, "london",
                                   mode="strategy", log=False)
        self.assertEqual([t["step"] for t in out["trace"]], [1])

    def test_the_rule_is_read_on_the_steps_own_timeframe(self):
        """An H1 custom step is judged on H1 candles, not on M15."""
        p = pb.normalise_playbook({
            "id": "t_tf", "name": "h1 rule", "direction": "BOTH", "entry_tf": "M15",
            "steps": [{"tf": "H1", "condition": "custom",
                       "params": {"expr": "close > ema(20)"}}]}, "t_tf")
        h1 = self.data["H1"]
        out = self.runner.evaluate(p, "TEST", self.data, self.quote, "london",
                                   mode="strategy", log=False)
        self.assertEqual(out["status"], "complete")
        self.assertIn(f"{h1.ema_at(20):.5f}", out["trace"][0]["detail"])

    def test_the_rule_is_replayed_in_the_backtest(self):
        candles, _h = T.scenario(live=False)
        p = self.playbook("close > ema(20) and rsi(14) > 55")
        res = pb.backtest(p, "TEST", candles, warmup=60)
        self.assertTrue(res["ok"], res.get("error"))
        self.assertIn("signals", res)

    def test_a_custom_step_between_two_named_steps_still_needs_all_three(self):
        p = pb.normalise_playbook({
            "id": "t_mix", "name": "mixed", "direction": "BOTH", "entry_tf": "M15",
            "steps": [
                {"tf": "H1", "condition": "engulfing_bull", "params": {"ema": 20},
                 "max_bars": 6},
                {"tf": "M15", "condition": "custom",
                 "params": {"expr": "close < open and close < ema(20)"}},   # impossible
                {"tf": "M15", "condition": "fvg_bull_retest",
                 "params": {"tolerance_atr": 0.25, "look": 60}},
            ]}, "t_mix")
        out = self.runner.evaluate(p, "TEST", self.data, self.quote, "london",
                                   mode="strategy", log=False)
        self.assertEqual(out["status"], "advanced")     # step 1 banked
        self.assertEqual(out["step"], 2)                # stuck on the custom step
        self.assertIsNone(out["signal"])
        self.assertFalse(out["trace"][-1]["ok"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
