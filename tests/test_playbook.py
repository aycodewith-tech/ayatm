"""tests/test_playbook.py — the strict step-gate engine of Strategy Mode.

These tests are the guarantee the user asked for: the desk follows the steps in
order, never skips one, never trades when a step did not align, resets the
sequence when a step expires or the idea is invalidated, and each mode keeps
its own journal.
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

# never touch the user's real data/ folder from a test run
if "AYTATM_DATA_DIR" not in os.environ:
    os.environ["AYTATM_DATA_DIR"] = tempfile.mkdtemp(prefix="aytatm_playbook_")

from aytalgo import config, playbook as pb  # noqa: E402


# ---------------------------------------------------------------------------
# deterministic market fixtures
# ---------------------------------------------------------------------------
def _mk(rows, tf, start_epoch):
    sec = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400}.get(tf, 900)
    out = []
    for k, (o, h, l, c) in enumerate(rows):
        out.append({"time": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(start_epoch + k * sec)),
                    "open": o, "high": h, "low": l, "close": c, "volume": 100})
    return out


def _resample(m15, factor=4):
    out = []
    for i in range(0, len(m15) - factor + 1, factor):
        chunk = m15[i:i + factor]
        out.append({"time": chunk[0]["time"], "open": chunk[0]["open"],
                    "high": max(c["high"] for c in chunk), "low": min(c["low"] for c in chunk),
                    "close": chunk[-1]["close"], "volume": 100})
    return out


BASE = 100.0


def scenario(live=True):
    """A clean 3-step scenario, consistent across M15 and H1.

    * 50 hours of gentle uptrend (EMA20 stays well below price)
    * hour -1  : bearish H1 candle              → the candle to be engulfed
    * hour  0  : bullish engulfing H1 candle    → STEP 1 (closes above EMA20)
    * hour +1  : displacement leaves a 15m FVG  → STEP 2 (after the H1 close)
    * hour +2  : price returns into that gap    → STEP 3 (retest → trade)

    ``live=True`` stops mid-hour+1 (what MT5 looks like while hour +1 is still
    forming: the H1 series only holds CLOSED bars, the M15 series holds the
    bars of the hour in progress).  ``live=False`` adds hour +2 for the backtest.
    """
    rows = []
    p = BASE
    for _ in range(200):                       # 50 hours of uptrend
        o = p
        c = p + 0.06
        rows.append((o, c + 0.05, o - 0.05, c))
        p = c
    h = p
    # hour -1 : bearish H1 candle
    rows += [
        (h, h + 0.05, h - 0.15, h - 0.10),
        (h - 0.10, h - 0.05, h - 0.25, h - 0.20),
        (h - 0.20, h - 0.10, h - 0.30, h - 0.25),
        (h - 0.25, h - 0.15, h - 0.30, h - 0.20),
    ]
    # hour 0 : bullish engulfing H1 candle
    rows += [
        (h - 0.25, h - 0.10, h - 0.32, h - 0.10),      # m1
        (h - 0.10, h + 0.05, h - 0.12, h + 0.02),      # m2
        (h + 0.02, h + 0.75, h + 0.00, h + 0.70),      # m3  displacement
        (h + 0.70, h + 0.85, h + 0.35, h + 0.80),      # m4
    ]
    # hour +1 : displacement that leaves the 15m FVG at m7
    rows += [
        (h + 0.80, h + 0.85, h + 0.78, h + 0.84),      # m5  high = gap bottom
        (h + 0.84, h + 1.50, h + 0.82, h + 1.45),      # m6
        (h + 1.45, h + 1.60, h + 1.00, h + 1.55),      # m7  low > high(m5) → FVG
        (h + 1.55, h + 1.62, h + 1.30, h + 1.40),      # m8
    ]
    if not live:
        # hour +2 : price dips back into the gap and holds → the retest
        rows += [
            (h + 1.40, h + 1.45, h + 1.05, h + 1.10),
            (h + 1.10, h + 1.15, h + 0.60, h + 0.75),  # ← retest bar
            (h + 0.75, h + 1.05, h + 0.72, h + 0.98),
            (h + 0.98, h + 1.20, h + 0.95, h + 1.15),
        ]
    else:
        rows = rows[:-1]                               # hour +1 still forming (m5..m7)
    start = time.time() - (len(rows) * 900) - 86400
    m15 = _mk(rows, "M15", start)
    h1 = _resample(m15, 4)                             # only complete hours
    return {"M15": m15, "H1": h1}, h


PLAYBOOK = {
    "id": "t_strategy", "name": "test playbook", "direction": "BOTH", "entry_tf": "M15",
    "step_expiry_bars": 12, "sequence_timeout_min": 240, "invalidate_break": True,
    "sl": {"mode": "atr", "value": 1.5},
    "steps": [
        {"id": "s1", "name": "H1 bullish engulfing above the 20 EMA", "tf": "H1",
         "condition": "engulfing_bull", "params": {"ema": 20}, "max_bars": 6},
        {"id": "s2", "name": "15m bullish FVG", "tf": "M15",
         "condition": "fvg_bull_formed", "params": {"min_atr": 0.15, "within": 3}, "max_bars": 8},
        {"id": "s3", "name": "retest of the 15m FVG", "tf": "M15",
         "condition": "fvg_bull_retest", "params": {"tolerance_atr": 0.25, "look": 60}, "max_bars": 12},
    ],
}


def data_of(candles):
    return {"H1": pb.TFData("H1", candles["H1"]), "M15": pb.TFData("M15", candles["M15"])}


def fresh_runner():
    path = os.path.join(tempfile.mkdtemp(prefix="pb_"), "state.json")
    return pb.PlaybookRunner(path)


# ---------------------------------------------------------------------------
class CatalogueTest(unittest.TestCase):
    def test_the_documented_groups_exist(self):
        groups = {c["group"] for c in pb.catalog()}
        for g in ("Candle behaviour", "Indicator", "Structure / SMC", "Market context"):
            self.assertIn(g, groups)
        self.assertGreaterEqual(len(pb.catalog()), 40)

    def test_the_ids_a_user_needs_are_present(self):
        for cid in ("engulfing_bull", "engulfing_bear", "fvg_bull_formed", "fvg_bull_retest",
                    "fvg_bear_formed", "fvg_bear_retest", "price_above_ema", "price_below_ema",
                    "rsi_below", "rsi_above", "adx_above", "bos_bull", "sweep_bull",
                    "ob_bull_retest", "session_in", "trend_up", "trend_down"):
            self.assertIn(cid, pb.CONDITIONS, cid)

    def test_normalise_step_clamps_numbers_and_rejects_unknown(self):
        s = pb.normalise_step({"condition": "rsi_below", "tf": "m5", "params": {"value": 999}})
        self.assertEqual(s["tf"], "M5")
        self.assertEqual(s["params"]["value"], 99)     # clamped to the max
        with self.assertRaises(ValueError):
            pb.normalise_step({"condition": "no_such_condition"})

    def test_default_playbook_is_the_three_step_example(self):
        p = pb.normalise_playbook(config.DEFAULT_SETTINGS["strategy"]["playbook"])
        self.assertEqual([s["tf"] for s in p["steps"]], ["H1", "M15", "M15"])
        self.assertEqual([s["condition"] for s in p["steps"]],
                         ["engulfing_bull", "fvg_bull_formed", "fvg_bull_retest"])
        self.assertEqual(p["steps"][0]["params"]["ema"], 20)

    def test_required_timeframes_covers_steps_and_helpers(self):
        p = pb.normalise_playbook({"entry_tf": "M5", "steps": [
            {"tf": "H1", "condition": "trend_up", "params": {"tf": "H4"}}]})
        tfs = pb.required_timeframes(p)
        self.assertIn("H1", tfs)
        self.assertIn("H4", tfs)
        self.assertIn("M5", tfs)


# ---------------------------------------------------------------------------
class SequenceTest(unittest.TestCase):
    def setUp(self):
        self.candles, self.h = scenario()
        self.data = data_of(self.candles)
        self.pb = pb.normalise_playbook(PLAYBOOK, "t_strategy")
        self.runner = fresh_runner()
        self.quote = {"bid": self.h + 0.92, "ask": self.h + 0.94, "price": self.h + 0.93}

    # -- fixtures sanity ----------------------------------------------------
    def test_the_fixture_really_contains_the_three_setups(self):
        h1 = self.data["H1"]
        self.assertEqual(h1.pattern_at()["engulfing"], "bullish")
        self.assertGreater(h1.price, h1.ema_at(20))
        gaps = [g for g in self.data["M15"].fvgs(0.15) if g["kind"] == "bullish"]
        self.assertTrue(gaps, "no bullish FVG in the fixture")
        top, bottom = gaps[-1]["top"], gaps[-1]["bottom"]
        self.assertTrue(bottom <= self.quote["price"] <= top,
                        (bottom, top, self.quote["price"]))
        # the H1 series must hold only CLOSED hours
        self.assertEqual(len(self.data["H1"].candles), len(self.data["M15"].candles) // 4)

    # -- the strictness guarantees -----------------------------------------
    def test_all_three_steps_fire_in_order_and_emit_a_signal(self):
        out = self.runner.evaluate(self.pb, "TEST", self.data, self.quote, "london",
                                   mode="strategy", log=False)
        self.assertEqual(out["status"], "complete")
        self.assertEqual(out["steps_total"], 3)
        sig = out["signal"]
        self.assertIsNotNone(sig)
        self.assertEqual(sig["side"], "BUY")                 # inferred from step 1 (bullish)
        self.assertEqual(sig["confidence"], 100.0)
        self.assertEqual(len(sig["reasons"]), 3)
        self.assertLess(sig["sl"], sig["entry"])
        self.assertAlmostEqual(sig["sl_distance"], sig["entry"] - sig["sl"], places=8)

    def test_no_step_is_ever_skipped(self):
        """A broken step 1 must stop the sequence dead, even though 2 and 3 are true."""
        bad = pb.normalise_playbook(dict(PLAYBOOK, steps=[
            dict(PLAYBOOK["steps"][0], condition="engulfing_bear"),   # impossible here
            PLAYBOOK["steps"][1], PLAYBOOK["steps"][2],
        ]), "t_strategy")
        out = self.runner.evaluate(bad, "TEST", self.data, self.quote, "london",
                                   mode="strategy", log=False)
        self.assertEqual(out["status"], "waiting")
        self.assertEqual(out["step"], 1)
        self.assertIsNone(out["signal"])
        self.assertEqual(len(out["trace"]), 1)               # only step 1 was looked at
        self.assertFalse(out["trace"][0]["ok"])

    def test_the_sequence_needs_every_step_even_when_step_3_is_true(self):
        """Steps 1+2 true but the retest never happens → no trade at all."""
        far = {"bid": self.h + 3.0, "ask": self.h + 3.02, "price": self.h + 3.01}
        out = self.runner.evaluate(self.pb, "TEST", self.data, far, "london",
                                   mode="strategy", log=False)
        self.assertEqual(out["status"], "advanced")
        self.assertEqual(out["step"], 3)
        self.assertIsNone(out["signal"])
        st = self.runner.state("t_strategy", "TEST")
        self.assertEqual(st["step"], 2)                      # two steps banked, waiting on #3

    def test_progress_is_remembered_between_ticks(self):
        far = {"bid": self.h + 3.0, "ask": self.h + 3.02, "price": self.h + 3.01}
        self.runner.evaluate(self.pb, "TEST", self.data, far, "london", log=False)
        out = self.runner.evaluate(self.pb, "TEST", self.data, self.quote, "london",
                                   mode="strategy", log=False)
        self.assertEqual(out["status"], "complete")          # resumes at step 3, finishes
        self.assertIsNotNone(out["signal"])

    def test_the_state_rearms_after_a_signal(self):
        self.runner.evaluate(self.pb, "TEST", self.data, self.quote, "london", log=False)
        st = self.runner.state("t_strategy", "TEST")
        self.assertEqual(st["step"], 0)                     # back to step 1 for the next setup

    def test_step_expiry_resets_the_sequence(self):
        """A step that stays unsatisfied past its bar budget resets to step 1."""
        dead = pb.normalise_playbook(dict(PLAYBOOK, steps=[
            PLAYBOOK["steps"][0],
            {"id": "s2", "tf": "M15", "condition": "rsi_above", "params": {"value": 99.9},
             "max_bars": 4},                                   # can never fire
            PLAYBOOK["steps"][2],
        ]), "t_strategy")
        out = self.runner.evaluate(dead, "TEST", self.data, self.quote, log=False)
        self.assertEqual(out["status"], "advanced")
        self.assertEqual(out["step"], 2)                      # step 1 banked, waiting on #2
        # pretend 10 more M15 bars went by without the condition firing
        st = self.runner.state("t_strategy", "TEST")
        st["since"] -= 10 * 900
        out2 = self.runner.evaluate(dead, "TEST", self.data, self.quote, log=False)
        self.assertEqual(out2["status"], "reset")
        self.assertEqual(self.runner.state("t_strategy", "TEST")["step"], 0)

    def test_sequence_timeout_resets(self):
        far = {"bid": self.h + 3.0, "ask": self.h + 3.02, "price": self.h + 3.01}
        self.runner.evaluate(self.pb, "TEST", self.data, far, log=False)
        st = self.runner.state("t_strategy", "TEST")
        self.assertEqual(st["step"], 2)
        st["started_at"] = time.time() - 20_000              # older than the 240m timeout
        out = self.runner.evaluate(self.pb, "TEST", self.data, far, log=False)
        self.assertEqual(out["status"], "reset")
        self.assertEqual(self.runner.state("t_strategy", "TEST")["step"], 0)

    def test_invalidation_resets_the_sequence(self):
        far = {"bid": self.h + 3.0, "ask": self.h + 3.02, "price": self.h + 3.01}
        self.runner.evaluate(self.pb, "TEST", self.data, far, log=False)
        self.assertEqual(self.runner.state("t_strategy", "TEST")["step"], 2)
        # price crashes back through the trigger candle → idea is dead
        m15 = [dict(c) for c in self.candles["M15"]]
        for c in m15[-2:]:
            c["close"] = self.h - 1.0
            c["low"] = self.h - 1.1
        h1 = _resample(m15, 4)
        d = {"M15": pb.TFData("M15", m15), "H1": pb.TFData("H1", h1)}
        out = self.runner.evaluate(self.pb, "TEST", d, {"bid": self.h - 1.0, "ask": self.h - 0.98,
                                                        "price": self.h - 0.99}, log=False)
        self.assertEqual(out["status"], "reset")
        self.assertEqual(self.runner.state("t_strategy", "TEST")["step"], 0)

    # -- direction & signal geometry ---------------------------------------
    def test_explicit_sell_direction_wins_over_the_step_side(self):
        p = pb.normalise_playbook(dict(PLAYBOOK, direction="SELL"), "t_strategy")
        out = self.runner.evaluate(p, "TEST", self.data, self.quote, log=False)
        self.assertEqual(out["signal"]["side"], "SELL")
        self.assertGreater(out["signal"]["sl"], out["signal"]["entry"])

    def test_disabled_steps_are_ignored_entirely(self):
        p = pb.normalise_playbook(dict(PLAYBOOK, steps=[
            PLAYBOOK["steps"][0], dict(PLAYBOOK["steps"][1], enabled=False),
            PLAYBOOK["steps"][2]]), "t_strategy")
        self.assertEqual(len([s for s in p["steps"] if s.get("enabled", True)]), 2)
        out = self.runner.evaluate(p, "TEST", self.data, self.quote, log=False)
        self.assertEqual(out["steps_total"], 2)

    def test_sl_modes(self):
        ed = self.data["M15"]
        st = {"side": "BUY"}
        atr_sl = pb.PlaybookRunner.sl_price({"sl": {"mode": "atr", "value": 1.5}}, "BUY",
                                            100.0, ed, st)
        self.assertAlmostEqual(100.0 - atr_sl, 1.5 * ed.atr_at(), places=6)
        pct_sl = pb.PlaybookRunner.sl_price({"sl": {"mode": "percent", "value": 1.0}}, "BUY",
                                            100.0, ed, st)
        self.assertAlmostEqual(pct_sl, 99.0, places=6)
        st_sl = pb.PlaybookRunner.sl_price({"sl": {"mode": "structure", "value": 12}}, "BUY",
                                           100.0, ed, st)
        self.assertLess(st_sl, 100.0)

    def test_an_empty_playbook_never_signals(self):
        p = pb.normalise_playbook({"id": "empty", "steps": []}, "empty")
        out = self.runner.evaluate(p, "TEST", self.data, self.quote, log=False)
        self.assertEqual(out["status"], "waiting")
        self.assertIsNone(out["signal"])


# ---------------------------------------------------------------------------
class ConditionSmokeTest(unittest.TestCase):
    def test_every_condition_evaluates_without_raising(self):
        candles, _h = scenario()
        data = data_of(candles)
        m15 = data["M15"]
        ctx = pb.Ctx("TEST", m15, "BUY", since=0.0, price=m15.price, bid=m15.price,
                     ask=m15.price, session="london", all_data=data)
        for cid, cond in pb.CONDITIONS.items():
            params = pb.default_params(cid)
            ok, detail = cond["fn"](ctx, params)
            self.assertIsInstance(ok, bool, cid)
            self.assertIsInstance(detail, str, cid)

    def test_engulfing_above_ema_respects_the_filter(self):
        candles, _h = scenario()
        d = pb.TFData("H1", candles["H1"])
        ctx = pb.Ctx("TEST", d, "BUY", price=d.price, bid=d.price, ask=d.price, all_data={"H1": d})
        ok, _ = pb.CONDITIONS["engulfing_bull"]["fn"](ctx, {"ema": 20})
        self.assertTrue(ok)
        ok2, _ = pb.CONDITIONS["engulfing_bull"]["fn"](ctx, {"ema": 5000})   # unreachable EMA
        self.assertFalse(ok2)

    def test_session_filter(self):
        candles, _h = scenario()
        d = pb.TFData("M15", candles["M15"])
        ctx = pb.Ctx("TEST", d, "BUY", price=d.price, bid=d.price, ask=d.price,
                     session="asia", all_data={"M15": d})
        ok, _ = pb.CONDITIONS["session_in"]["fn"](ctx, {"sessions": ["london"]})
        self.assertFalse(ok)
        ok, _ = pb.CONDITIONS["session_in"]["fn"](ctx, {"sessions": ["asia"]})
        self.assertTrue(ok)


# ---------------------------------------------------------------------------
class BacktestReplayTest(unittest.TestCase):
    def test_the_playbook_can_be_replayed_over_history(self):
        candles, _h = scenario(live=False)
        res = pb.backtest(PLAYBOOK, "TEST", candles, warmup=60)
        self.assertTrue(res["ok"], res)
        self.assertGreaterEqual(len(res["signals"]), 1)
        sig = res["signals"][0]
        self.assertEqual(sig["side"], "BUY")
        self.assertLess(sig["sl"], sig["entry"])

    def test_an_empty_playbook_cannot_be_backtested(self):
        candles, _h = scenario(live=False)
        res = pb.backtest({"id": "x", "steps": []}, "TEST", candles)
        self.assertFalse(res["ok"])


# ---------------------------------------------------------------------------
class JournalTest(unittest.TestCase):
    def test_each_mode_writes_its_own_journal(self):
        before = {m: len(config.read_mode_journal(m, 10 ** 6)) for m in ("strategy", "agent", "grind")}
        config.mode_journal("strategy", {"event": "unit_test_strategy"})
        config.mode_journal("grind", {"event": "unit_test_grind"})
        after = {m: len(config.read_mode_journal(m, 10 ** 6)) for m in ("strategy", "agent", "grind")}
        self.assertEqual(after["strategy"], before["strategy"] + 1)
        self.assertEqual(after["grind"], before["grind"] + 1)
        self.assertEqual(after["agent"], before["agent"])
        self.assertEqual(config.read_mode_journal("strategy", 1)[-1]["event"], "unit_test_strategy")

    def test_agent_o_is_an_alias_of_the_agent_journal(self):
        self.assertEqual(config.mode_journal_file("agent_o"), config.AGENT_JOURNAL_FILE)

    def test_step_transitions_are_journalled(self):
        candles, h = scenario()
        d = data_of(candles)
        p = pb.normalise_playbook(PLAYBOOK, "t_journal")
        runner = fresh_runner()
        n0 = len(config.read_mode_journal("strategy", 10 ** 6))
        runner.evaluate(p, "JTEST", d, {"bid": h + 0.92, "ask": h + 0.94, "price": h + 0.93},
                        "london", mode="strategy", log=True)
        rows = config.read_mode_journal("strategy", 10 ** 6)[n0:]
        events = [r["event"] for r in rows]
        self.assertEqual(events.count("step_passed"), 3)
        self.assertIn("sequence_complete", events)
        self.assertTrue(all(r["symbol"] == "JTEST" for r in rows))


if __name__ == "__main__":
    unittest.main(verbosity=2)
