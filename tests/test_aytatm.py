#!/usr/bin/env python3
"""
test_aytatm.py — the AYT ATM test-suite (stdlib unittest, no network needed).

    python3 -m unittest discover -s tests -v
    AYTATM_LIVE=1 python3 -m unittest tests.test_aytatm.LiveBrokerTest -v

Covers the two things this build had to fix / add:
  * the broker symbol catalogue + watchlist (any broker symbol, any asset class)
  * broker-spec position sizing (lot step / min lot / min stop / value per unit)
  * Strategy-Mode parsing + rule gates
  * Agent O: decision validation, house rules, guards, paper lifecycle, personas
"""
from __future__ import annotations

import json

import os
import shutil
import sys
import tempfile
import time
import unittest

# isolate the test run from the user's real data directory
_TMP = tempfile.mkdtemp(prefix="aytatm_test_")
os.environ["AYTATM_DATA_DIR"] = _TMP

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from aytalgo import config, llm, risk, strategies, symbols  # noqa: E402
from aytalgo.agento import AGENT_O, PERSONAS, PERSONA_ORDER  # noqa: E402
from aytalgo.agents import Analyst, RiskManager  # noqa: E402
from aytalgo.mt5link import MT5Link, broker_spec, round_price, round_volume  # noqa: E402
from aytalgo.store import STORE  # noqa: E402

VOL75 = "Volatility 75 Index"
VOL100S = "Volatility 100 (1s) Index"
STEP = "Step Index"


def fake_ctx(symbol=VOL75, bid=42000.0, ask=42015.0, atr=200.0):
    spec = symbols.CATALOG.spec(symbol)
    return {"symbol": symbol, "spec": spec, "bid": bid, "ask": ask, "mid": (bid + ask) / 2,
            "spread": ask - bid, "atr": atr, "min_stop": risk.min_stop_distance(symbol, bid, spec),
            "blocks": {}, "entry_tf": "M1", "confirm_tf": "M5", "context_tf": "M15"}


# ---------------------------------------------------------------------------
class CatalogTest(unittest.TestCase):
    def test_catalog_loads_the_real_broker_list(self):
        cat = symbols.CATALOG.load()
        self.assertGreaterEqual(len(cat), 700)
        groups = {g["key"]: g for g in cat.groups()}
        for needed in ("volatility", "crashboom", "step", "jump", "forex", "metals", "crypto", "stocks"):
            self.assertIn(needed, groups, f"missing asset class {needed}")
        self.assertGreater(groups["volatility"]["count"], 20)
        self.assertTrue(groups["volatility"]["synthetic"])

    def test_resolve_is_case_insensitive_and_exact(self):
        self.assertEqual(symbols.CATALOG.resolve("volatility 75 index"), VOL75)
        self.assertEqual(symbols.CATALOG.resolve("VOLATILITY 100 (1S) INDEX"), VOL100S)
        self.assertEqual(symbols.CATALOG.resolve("eurusd"), "EURUSD")
        self.assertIsNone(symbols.CATALOG.resolve("NOT-A-SYMBOL"))
        self.assertTrue(symbols.CATALOG.suggest("volatilty 75"))

    def test_specs_come_from_the_broker_not_a_guess(self):
        s = symbols.CATALOG.spec(VOL75)
        self.assertTrue(s["known"])
        self.assertEqual(s["vol_min"], 0.01)
        self.assertEqual(s["vol_step"], 0.001)
        self.assertAlmostEqual(s["value_per_unit"], 1.0, places=2)
        self.assertGreater(s["min_stop"], 50)          # 107.7 price units on Deriv
        s2 = symbols.CATALOG.spec(VOL100S)
        self.assertEqual(s2["vol_min"], 1.0)            # 0.01 lot would be refused
        s3 = symbols.CATALOG.spec(STEP)
        self.assertAlmostEqual(s3["value_per_unit"], 10.0, delta=0.5)   # $10 per 1.0 move
        self.assertAlmostEqual(broker_spec("EURUSD")["value_per_unit"], 100000, delta=2000)

    def test_search_and_category_filter(self):
        cat = symbols.CATALOG
        vol = cat.list(q="volatility", limit=0)
        self.assertTrue(vol and all("volatility" in (r["symbol"] + " " + r["path"]).lower() for r in vol))
        crash = cat.list(cat="crashboom", limit=0)
        self.assertTrue(crash and all(r["cls"] == "crashboom" for r in crash))
        self.assertGreater(len(cat.list(cat="forex", limit=0)), 40)

    def test_classify(self):
        self.assertEqual(symbols.classify("Volatility Indices\\Volatility 75 Index", VOL75), "volatility")
        self.assertEqual(symbols.classify("Crash Boom Indices\\Boom 1000 Index", "Boom 1000 Index"), "crashboom")
        self.assertEqual(symbols.classify("Step Indices\\Step Index", STEP), "step")
        self.assertEqual(symbols.classify("Forex Major\\EURUSD", "EURUSD"), "forex")
        self.assertTrue(symbols.is_synthetic(VOL75))
        self.assertFalse(symbols.is_synthetic("EURUSD"))


# ---------------------------------------------------------------------------
class WatchlistTest(unittest.TestCase):
    def setUp(self):
        config.save_settings(config.DEFAULT_SETTINGS)
        symbols.set_watchlist([])

    def test_add_any_broker_symbol_and_reject_unknown(self):
        res = symbols.add_symbols(["volatility 75 index", "Boom 1000 Index", " EURUSD "])
        self.assertEqual(res["added"], [VOL75, "Boom 1000 Index", "EURUSD"])
        self.assertEqual(res["rejected"], [])
        res2 = symbols.add_symbols(["volatility 75 index"])       # duplicate → ignored
        self.assertEqual(res2["added"], [])
        res3 = symbols.add_symbols(["TOTALLY-FAKE"], strict=True)
        self.assertEqual(res3["added"], [])
        self.assertEqual(res3["rejected"][0]["reason"], "not offered by your broker")
        self.assertEqual(len(symbols.get_watchlist()), 3)

    def test_remove_and_presets(self):
        symbols.add_symbols([VOL75, VOL100S, STEP])
        symbols.remove_symbol(VOL75)
        self.assertEqual(symbols.get_watchlist(), [VOL100S, STEP])
        symbols.save_preset("synth")
        symbols.set_watchlist(["EURUSD"])
        r = symbols.load_preset("synth")
        self.assertTrue(r["ok"])
        self.assertEqual(symbols.get_watchlist(), [VOL100S, STEP])
        symbols.delete_preset("synth")
        self.assertNotIn("synth", symbols.presets())

    def test_add_whole_category(self):
        res = symbols.add_group("volatility", limit=5)
        self.assertEqual(len(res["added"]), 5)
        self.assertTrue(all(symbols.CATALOG.spec(s)["cls"] == "volatility" for s in res["added"]))

    def test_watchlist_meta_carries_the_spec(self):
        symbols.add_symbols([VOL75])
        meta = symbols.watchlist_meta()
        self.assertEqual(meta[0]["symbol"], VOL75)
        self.assertEqual(meta[0]["min_lot"], 0.01)
        self.assertTrue(meta[0]["known"])

    def tearDown(self):
        symbols.set_watchlist([])


# ---------------------------------------------------------------------------
class SizingTest(unittest.TestCase):
    def test_volume_is_snapped_to_the_broker_step(self):
        self.assertEqual(round_volume(VOL75, 0.7344), 0.734)      # step 0.001
        self.assertEqual(round_volume(VOL75, 12.34567), 12.345)
        self.assertEqual(round_volume("EURUSD", 0.0134), 0.01)    # step 0.01
        self.assertEqual(round_volume(VOL100S, 7.89), 7.89)

    def test_below_min_lot_is_refused_not_silently_shrunk(self):
        self.assertEqual(round_volume(VOL100S, 0.31), 0.0)        # min lot 1.0 → not tradable
        self.assertEqual(round_volume(VOL100S, 0.9), 1.0)         # close enough → minimum lot
        self.assertEqual(round_volume(VOL75, 0.0), 0.0)

    def test_price_rounding(self):
        self.assertEqual(round_price(VOL75, 41947.8632), 41947.86)
        self.assertEqual(round_price("EURUSD", 1.0730912), 1.07309)

    def test_size_by_spec_respects_the_risk_budget(self):
        r = risk.size_by_spec(VOL75, 42100.0, 41950.0, 60.0)
        self.assertTrue(r["ok"])
        self.assertLessEqual(r["risk_amount"], 60.0 + 1e-6)
        self.assertGreater(r["risk_amount"], 50.0)
        self.assertAlmostEqual(r["value_per_unit"], 1.0, places=2)

    def test_size_by_spec_refuses_when_the_min_lot_risks_too_much(self):
        r = risk.size_by_spec(VOL100S, 2300.0, 2200.0, 1.0)       # min lot 1.0 × 100 pts = $100 risk
        self.assertFalse(r["ok"])
        self.assertIn("minimum", r["reason"])

    def test_step_index_is_not_oversized(self):
        r = risk.size_by_spec(STEP, 7256.0, 7240.0, 60.0)
        self.assertTrue(r["ok"])
        # value per unit is ~10 → 16 pts stop = $160 per lot → ~0.37 lot for $60
        self.assertAlmostEqual(r["volume"], 0.37, delta=0.02)
        self.assertLessEqual(r["risk_amount"], 60.0)

    def test_min_stop_distance_includes_level_and_spread(self):
        spec = symbols.CATALOG.spec(VOL75)
        d = risk.min_stop_distance(VOL75, 42000.0, spec)
        self.assertGreater(d, spec["min_stop"])
        geo = risk.geometry_from_spec(VOL75, "BUY", 42000.0, 41990.0)   # far too tight
        self.assertTrue(geo["widened_to_broker_min"])
        self.assertGreaterEqual(abs(42000.0 - geo["sl"]), spec["min_stop"])

    def test_tp_from_rr(self):
        self.assertAlmostEqual(risk.tp_from_rr("BUY", 100.0, 90.0, 2.0), 120.0)
        self.assertAlmostEqual(risk.tp_from_rr("SELL", 100.0, 110.0, 1.5, 2), 85.0)

    def test_risk_manager_sizes_synthetic_indices(self):
        rm = RiskManager()
        setup = {"symbol": VOL75, "side": "SELL", "entry": 42100.0, "sl": 42250.0, "atr": 250.0,
                 "spread": 15.43, "confidence": 80.0, "strategy": "test", "reasons": ["unit"],
                 "tp_rr": 2.0}
        acc = {"equity": 8000.0, "free_margin": 6000.0, "leverage": 1000}
        plans = rm.plan([setup], acc, [], config.settings(), mode="auto")
        self.assertEqual(len(plans), 1)
        p = plans[0]
        self.assertTrue(p["approved"], p.get("veto_reasons"))
        self.assertGreater(p["volume"], 0)
        self.assertLessEqual(p["risk_amount"], 8000 * 0.01 * 1.05)
        self.assertGreater(p["value_per_unit"], 0.9)

    def test_risk_manager_vetoes_a_stop_inside_the_spread(self):
        rm = RiskManager()
        setup = {"symbol": "Boom 1000 Index", "side": "SELL", "entry": 16148.0, "sl": 16149.2,
                 "atr": 30.0, "spread": 1.73, "confidence": 80.0, "strategy": "test", "reasons": []}
        acc = {"equity": 8000.0, "free_margin": 6000.0, "leverage": 1000}
        plans = rm.plan([setup], acc, [], config.settings(), mode="auto")
        self.assertFalse(plans[0]["approved"])
        self.assertTrue(any("spread" in r for r in plans[0]["veto_reasons"]))


# ---------------------------------------------------------------------------
class StrategyTest(unittest.TestCase):
    def test_plain_english_becomes_rules(self):
        text = ("I trade trend pullbacks on M5 with H1 confirmation when RSI is below 40, "
                "ADX above 22, minimum RR 2, risk 0.5%, long only, volatility indices, london session")
        r = strategies.parse_strategy_text(text)
        self.assertEqual(r["rsi_buy"], 40.0)
        self.assertEqual(r["min_adx"], 22.0)
        self.assertEqual(r["min_rr"], 2.0)
        self.assertEqual(r["risk_pct"], 0.5)
        self.assertEqual(r["side"], "BUY")
        self.assertIn("volatility", r["asset_classes"])
        self.assertEqual(r["entry_tf"], "M5")
        self.assertEqual(r["confirm_tf"], "H1")
        self.assertIn("london", r["sessions"])
        self.assertIn("trend_pullback", r["engines"])

    def test_rule_gate_blocks_signals_that_break_the_user_rules(self):
        htf = {"adx": 30.0}
        ltf = {"rsi": 55.0, "adx": 28.0}
        sig = {"side": "BUY", "confidence": 80, "rr2": 2, "rr3": 3}
        self.assertIsNotNone(strategies._rules_gate(sig, htf, ltf, {"rsi_buy": 40}))
        self.assertIsNone(strategies._rules_gate(sig, htf, ltf, {"rsi_buy": 60}))
        self.assertIsNotNone(strategies._rules_gate(sig, htf, ltf, {"min_adx": 35}))
        sell = {"side": "SELL", "confidence": 80}
        self.assertIsNotNone(strategies._rules_gate(sell, htf, {"rsi": 55.0}, {"rsi_sell": 60}))
        self.assertTrue(strategies._has_hard_rules({"rsi_buy": 40}))
        self.assertFalse(strategies._has_hard_rules({}))

    def test_strategy_parse_endpoint_is_validated(self):
        from aytalgo import server
        out = server.do_strategy_parse({"text": "sell when RSI above 70, RR 1.5, short only"})
        self.assertTrue(out["ok"])
        self.assertEqual(out["rules"]["side"], "SELL")
        self.assertEqual(out["rules"]["rsi_sell"], 70.0)


# ---------------------------------------------------------------------------
class AgentOValidationTest(unittest.TestCase):
    def setUp(self):
        from aytalgo.agents import FEED
        FEED.invalidate()               # no cached simulator prices leaking in
        config.save_settings(config.DEFAULT_SETTINGS)
        self.persona = PERSONAS["scalper"]
        self.s = config.settings()

    def raw(self, **kw):
        base = {"analysis": "test", "bias": "bearish", "decision": "BUY", "conviction": 80,
                "setup": "pullback", "entry": 42015.0, "stop_loss": 41800.0, "take_profit": 42600.0,
                "thesis": "unit test thesis", "invalidation": "close below 41800",
                "manage": "trail", "key_levels": {}}
        base.update(kw)
        return base

    def test_good_idea_passes(self):
        ctx = fake_ctx()
        plan = AGENT_O.validate(self.raw(), ctx, self.persona, self.s, "llm")
        self.assertTrue(plan["ok"], plan.get("reason"))
        self.assertEqual(plan["side"], "BUY")
        self.assertAlmostEqual(plan["entry"], ctx["ask"], places=2)
        self.assertLess(plan["sl"], plan["entry"])
        self.assertGreater(plan["tp"], plan["entry"])
        self.assertGreaterEqual(plan["rr"], self.persona["min_rr"] - 1e-6)

    def test_low_conviction_is_a_wait(self):
        plan = AGENT_O.validate(self.raw(conviction=40), fake_ctx(), self.persona, self.s, "llm")
        self.assertFalse(plan["ok"])
        self.assertIn("conviction", plan["reason"])

    def test_missing_stop_is_refused(self):
        plan = AGENT_O.validate(self.raw(stop_loss=0), fake_ctx(), self.persona, self.s, "llm")
        self.assertFalse(plan["ok"])
        self.assertIn("stop", plan["reason"].lower())

    def test_wrong_side_stop_is_refused(self):
        plan = AGENT_O.validate(self.raw(stop_loss=42500.0), fake_ctx(), self.persona, self.s, "llm")
        self.assertFalse(plan["ok"])
        self.assertIn("geometry", plan["reason"])

    def test_stop_wider_than_the_persona_envelope_is_refused(self):
        plan = AGENT_O.validate(self.raw(stop_loss=41000.0), fake_ctx(atr=200.0), self.persona, self.s, "llm")
        self.assertFalse(plan["ok"])
        self.assertIn("ATR", plan["reason"])

    def test_tight_stop_is_widened_to_the_broker_minimum(self):
        plan = AGENT_O.validate(self.raw(stop_loss=42000.0, take_profit=42400.0), fake_ctx(),
                                self.persona, self.s, "llm")
        self.assertTrue(plan["ok"], plan.get("reason"))
        ctx = fake_ctx()
        self.assertGreaterEqual(abs(plan["entry"] - plan["sl"]), ctx["min_stop"] - 1e-6)

    def test_stop_tighter_than_the_persona_atr_envelope_is_widened(self):
        ctx = fake_ctx(atr=200.0)
        # 150 pts away: valid for the broker (min 133.9) but far tighter than 1.1 x ATR
        plan = AGENT_O.validate(self.raw(stop_loss=ctx["ask"] - 150.0), ctx, self.persona, self.s, "llm")
        self.assertTrue(plan["ok"], plan.get("reason"))
        self.assertTrue(plan["widened_to_broker_min"])
        self.assertGreaterEqual(plan["sl_distance"], 200.0 * self.persona["sl_atr"] * 0.8 - 1e-6)

    def test_target_below_min_rr_is_extended(self):
        plan = AGENT_O.validate(self.raw(take_profit=42060.0), fake_ctx(), self.persona, self.s, "llm")
        self.assertTrue(plan["ok"])
        self.assertGreaterEqual(plan["rr"], self.persona["min_rr"] - 1e-6)

    def test_wait_decision(self):
        plan = AGENT_O.validate(self.raw(decision="WAIT"), fake_ctx(), self.persona, self.s, "llm")
        self.assertFalse(plan["ok"])
        self.assertEqual(plan["decision"], "WAIT")

    def test_quant_fallback_builds_a_plan(self):
        ctx = fake_ctx()
        quant = {"side": "SELL", "confidence": 75.0, "best": {"sl_distance": 150.0, "strategy": "trend_pullback"},
                 "reasons": ["unit"], "signals": []}
        raw = AGENT_O.quant_decide(ctx, self.persona, self.s, quant)
        self.assertIsNotNone(raw)
        self.assertEqual(raw["decision"], "SELL")
        plan = AGENT_O.validate(raw, ctx, self.persona, self.s, "quant")
        self.assertTrue(plan["ok"], plan.get("reason"))

    def test_personas_all_present_with_a_complete_spec(self):
        self.assertEqual(PERSONA_ORDER, ["scalper", "intraday", "daytrader", "swing"])
        for k in PERSONA_ORDER:
            p = PERSONAS[k]
            for field in ("entry_tf", "confirm_tf", "context_tf", "risk_pct", "min_rr", "tp_rr",
                          "min_conviction", "style", "rules", "candles"):
                self.assertIn(field, p, f"{k} missing {field}")
            self.assertGreaterEqual(p["min_rr"], 1.0)

    def test_guard_blocks_a_second_position_on_the_same_symbol(self):
        STORE.trades = []
        STORE.add_trade({"id": "T1", "symbol": VOL75, "side": "BUY", "volume": 1, "entry": 42000,
                         "sl": 41800, "tp": 42400, "status": "open", "owner": "agent_o",
                         "opened_at": time.time(), "pnl": 0.0})
        ok, why = AGENT_O.guard({"symbol": VOL75, "side": "BUY", "volume": 1, "entry": 42000},
                                config.settings())
        self.assertFalse(ok)
        self.assertIn("already in a position", why)
        ok2, why2 = AGENT_O.guard({"symbol": "EURUSD", "side": "BUY", "volume": 1, "entry": 1.07},
                                  config.settings())
        # a different symbol is allowed by the per-symbol rule (may still hit other caps)
        self.assertNotIn("already in a position", why2)

    def test_guard_blocks_when_max_open_is_reached(self):
        STORE.trades = []
        for i in range(3):
            STORE.add_trade({"id": f"T{i}", "symbol": f"SYM{i}", "side": "BUY", "volume": 1,
                             "entry": 1, "sl": 0.5, "tp": 2, "status": "open", "owner": "agent_o",
                             "opened_at": time.time(), "pnl": 0.0})
        ok, why = AGENT_O.guard({"symbol": "EURUSD", "side": "BUY", "volume": 1, "entry": 1.07},
                                config.settings())
        self.assertFalse(ok)
        self.assertIn("max open", why)


# ---------------------------------------------------------------------------
class AgentOGovernorTest(unittest.TestCase):
    """The risk governor must react to a losing streak."""

    def setUp(self):
        config.save_settings(config.DEFAULT_SETTINGS)
        STORE.trades = []

    def _close(self, r, when=None):
        STORE.add_trade({"id": f"G{len(STORE.trades)}", "symbol": "Volatility 75 Index", "side": "BUY",
                         "volume": 0.1, "entry": 42000, "sl": 41900, "tp": 42200, "owner": "agent_o",
                         "persona": "scalper", "status": "closed", "pnl": r * 60.0,
                         "r_multiple": r, "opened_at": (when or time.time()) - 60,
                         "closed_at": when or time.time()})

    def test_normal_state_trades_full_size(self):
        self._close(1.5)
        self._close(-1.0)
        g = AGENT_O.governor(config.settings())
        self.assertEqual(g["factor"], 1.0)
        self.assertFalse(g["paused"])

    def test_three_losses_in_a_row_pause_and_halve_risk(self):
        for _ in range(3):
            self._close(-1.0)
        g = AGENT_O.governor(config.settings())
        self.assertEqual(g["factor"], 0.5)
        self.assertGreaterEqual(g["conviction_boost"], 6)
        self.assertTrue(g["paused"])
        ok, why = AGENT_O.guard({"symbol": "EURUSD", "side": "BUY", "volume": 1, "entry": 1.07},
                                config.settings())
        self.assertFalse(ok)
        self.assertIn("governor", why)

    def test_rolling_drawdown_halves_risk_without_pausing(self):
        for r in (-1.0, 0.5, -1.0, 0.5, -1.0, -1.0, 0.2, -1.25):
            self._close(r)
        g = AGENT_O.governor(config.settings())
        self.assertEqual(g["factor"], 0.5)
        self.assertEqual(g["conviction_boost"], 6.0)
        self.assertLessEqual(g["roll_r"], -4.0)

    def test_strong_run_keeps_full_risk(self):
        for r in (2.0, 1.5, -1.0, 2.0):
            self._close(r)
        g = AGENT_O.governor(config.settings())
        self.assertEqual(g["factor"], 1.0)
        self.assertGreaterEqual(g["roll_r"], 4.0)

    def test_conviction_threshold_is_raised_by_the_governor(self):
        for _ in range(3):
            self._close(-1.0)
        ctx = fake_ctx()
        persona = PERSONAS["scalper"]
        raw = {"analysis": "x", "bias": "bearish", "decision": "BUY", "conviction": 70,
               "setup": "pullback", "entry": ctx["ask"], "stop_loss": ctx["ask"] - 400.0,
               "take_profit": ctx["ask"] + 800.0, "thesis": "t", "invalidation": "i", "manage": "m"}
        plan = AGENT_O.validate(raw, ctx, persona, config.settings(), "llm")
        # 70 clears the 68 persona threshold but not 68 + 8 (governor boost)
        self.assertFalse(plan["ok"])
        self.assertIn("conviction", plan["reason"])


class AgentOPaperTest(unittest.TestCase):
    """Paper trading path against the built-in offline simulator."""

    def setUp(self):
        config.save_settings(config.DEFAULT_SETTINGS)
        config.patch_settings({"agent_o": {"paper": True, "min_conviction": 0}, "llm": {"enabled": False}})
        STORE.trades = []
        from aytalgo.mt5link import LINK
        from aytalgo.agents import FEED
        st = LINK.connect(mode="sim", force=True)
        self.assertTrue(st.get("connected"), st)
        FEED.invalidate()

    def tearDown(self):
        from aytalgo.mt5link import LINK
        from aytalgo.agents import FEED
        FEED.invalidate()
        LINK.disconnect()

    def test_paper_round_trip(self):
        s = config.settings()
        persona = PERSONAS["scalper"]
        ctx = AGENT_O.read_chart(VOL75, persona)
        self.assertIsNotNone(ctx, "simulator should serve Volatility 75 candles")
        self.assertEqual(set(ctx["blocks"].keys()), {"M1", "M5", "M15"})
        plan = {"symbol": VOL75, "side": "BUY", "entry": ctx["ask"], "sl": ctx["ask"] - 400.0,
                "tp": ctx["ask"] + 800.0, "rr": 2.0, "conviction": 80.0, "setup": "unit",
                "thesis": "unit test", "analysis": "", "invalidation": "", "manage_plan": "",
                "source": "unit", "model": "unit", "latency": 0.0}
        plan = AGENT_O.size_plan(plan, ctx, persona, s)
        self.assertGreater(plan["volume"], 0, plan.get("sizing"))
        res = AGENT_O.execute(plan, s, persona)
        self.assertTrue(res.get("ok"), res)
        tid = res["trade_id"]
        self.assertIn(tid, [t["id"] for t in STORE.open_trades()])
        # force the take-profit to be crossed so the paper fill must close it
        STORE.update_trade(tid, tp=ctx["bid"] * 0.5)
        AGENT_O.manage_pass(s)
        closed = [t for t in STORE.closed_trades() if t["id"] == tid]
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0]["status"], "closed")
        self.assertIn("TP", closed[0]["close_reason"])
        self.assertGreaterEqual(AGENT_O.stats()["trades"], 1)

    def test_persona_reads_its_own_timeframes(self):
        for key, tfs in (("intraday", {"M5", "M15", "H1"}), ("daytrader", {"M15", "H1", "H4"}),
                         ("swing", {"H1", "H4", "D1"})):
            ctx = AGENT_O.read_chart(VOL75, PERSONAS[key])
            self.assertIsNotNone(ctx, f"{key} could not read the chart")
            self.assertEqual(set(ctx["blocks"].keys()), tfs, key)

    def test_decision_record_and_diary(self):
        s = config.settings()
        ctx = AGENT_O.read_chart(VOL75, PERSONAS["scalper"])
        rec = AGENT_O._record(ctx, {"decision": "WAIT", "conviction": 55.0, "analysis": "unit"},
                              PERSONAS["scalper"], "unit", "unit test reason", status="wait")
        self.assertEqual(rec["decision"], "WAIT")
        self.assertEqual(rec["status"], "wait")
        self.assertTrue(len(AGENT_O.decisions) >= 1)
        snap = AGENT_O.snapshot()
        for key in ("persona", "personas", "config", "counters", "stats", "decisions", "market"):
            self.assertIn(key, snap)


# ---------------------------------------------------------------------------
class LiveBrokerTest(unittest.TestCase):
    """Requires the MetaTrader 5 connection (run with AYTATM_LIVE=1)."""

    def setUp(self):
        if os.environ.get("AYTATM_LIVE") != "1":
            self.skipTest("set AYTATM_LIVE=1 to run the live broker tests")

    def test_live_chart_read_and_spec_on_a_synthetic_index(self):
        from aytalgo.mt5link import LINK
        from aytalgo.agents import FEED
        st = LINK.connect(mode="auto")
        self.assertTrue(st.get("connected"), st.get("error"))
        ctx = AGENT_O.read_chart(VOL75, PERSONAS["scalper"])
        self.assertIsNotNone(ctx)
        self.assertEqual(set(ctx["blocks"].keys()), {"M1", "M5", "M15"})
        self.assertGreater(ctx["atr"], 0)
        self.assertGreater(ctx["min_stop"], 50)
        px = FEED.price(VOL75)
        self.assertGreater(float(px["ask"]), 0)



# ---------------------------------------------------------------------------
# 2.0.1 regression tests
# ---------------------------------------------------------------------------
class AccountTypeFixTest(unittest.TestCase):
    """The MCP bridge maps trade_mode 0 (DEMO) to "real" — the desk must not.

    metatrader_client.get_account_type() returns:
        trade_mode 0 (ACCOUNT_TRADE_MODE_DEMO)    -> "real"      <-- wrong
        trade_mode 1 (ACCOUNT_TRADE_MODE_CONTEST) -> "demo"
        trade_mode 2 (ACCOUNT_TRADE_MODE_REAL)    -> "contest"
    Deriv-Demo login 5856944 therefore arrives as "real".  mt5link re-derives
    the type from MT5's own journal / the login server name, and fails safe.
    """

    def _journal(self, lines, encoding="utf-16"):
        import tempfile
        d = tempfile.mkdtemp(prefix="mt5logs_")
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "20261218.log")
        with open(path, "w", encoding=encoding, newline="\r\n") as fh:
            fh.write("\n".join(lines) + "\n")
        return d, path

    def test_mt5_journal_line_is_read_as_demo(self):
        from aytalgo import mt5link
        _d, path = self._journal([
            "PP\t0\t05:44:15.979\tTerminal\tMetaTrader 5 x64 build 6390 started",
            "MN\t0\t05:44:18.006\tNetwork\t'5856944': authorized on Deriv-Demo through Access Server",
            "MR\t0\t05:44:19.858\tNetwork\t'5856944': trading has been enabled, demo account - hedging mode",
        ])
        rec = mt5link._scan_journal(path, "5856944")
        self.assertEqual(rec["kind"], "demo")
        self.assertEqual(rec["login"], "5856944")
        self.assertIn("trading has been enabled", rec["line"])
        self.assertTrue(rec["when"].startswith("2026-12-18"))

    def test_journal_scan_prefers_the_trading_line_and_filters_by_login(self):
        from aytalgo import mt5link
        _d, path = self._journal([
            "AA\t0\t09:00:00.100\tNetwork\t'5856944': trading has been enabled, demo account - hedging mode",
            "AB\t0\t10:00:00.200\tNetwork\t'9999999': trading has been enabled, real account - hedging mode",
            "AC\t0\t10:00:01.300\tNetwork\t'5856944': balance management has been disabled - demo account",
        ])
        rec = mt5link._scan_journal(path, "5856944")
        self.assertEqual(rec["kind"], "demo", "another login's real-account line must be ignored")
        self.assertIn("trading has been enabled", rec["line"])

    def test_journal_without_an_account_kind_is_not_evidence(self):
        from aytalgo import mt5link
        _d, path = self._journal([
            "CP\t0\t17:53:18.146\tNetwork\t'5856944': trading has been enabled - hedging mode",
        ])
        self.assertEqual(mt5link._scan_journal(path, "5856944"), {})

    def test_probe_reads_the_newest_file_of_the_journal_dir(self):
        from aytalgo import mt5link
        d, _path = self._journal([
            "MR\t0\t05:44:19.858\tNetwork\t'5856944': trading has been enabled, demo account - hedging mode",
        ])
        old = mt5link.mt5_journal_dirs
        mt5link.mt5_journal_dirs = lambda: [d]
        mt5link._ACCT_PROBE_CACHE.update({"ts": 0.0, "data": None})
        try:
            ev = mt5link.probe_terminal_account("5856944")
        finally:
            mt5link.mt5_journal_dirs = old
            mt5link._ACCT_PROBE_CACHE.update({"ts": 0.0, "data": None})
        self.assertEqual(ev.get("kind"), "demo")

    def test_terminal_evidence_wins_over_the_misreported_type(self):
        from aytalgo import mt5link
        out = mt5link.resolve_account_type(
            {"account_type": "real", "balance": 5966.79, "equity": 5966.79},
            server_hint="Deriv-Demo", login_hint="5856944",
            evidence={"kind": "demo", "line": "'5856944': trading has been enabled, demo account - hedging mode",
                      "when": "2026-12-18 08:36:45.525"})
        self.assertEqual(out["account_type"], "demo")
        self.assertEqual(out["account_type_source"], "terminal-journal")
        self.assertEqual(out["account_type_reported"], "real")
        self.assertEqual(out["account_type_original"], "real")
        self.assertIn("demo account", out["account_type_evidence"])

    def test_server_name_is_used_when_no_journal_is_available(self):
        from aytalgo import mt5link
        out = mt5link.resolve_account_type({"account_type": "real"}, server_hint="Deriv-Demo", probe=False)
        self.assertEqual(out["account_type"], "demo")
        self.assertEqual(out["account_type_source"], "server-name")

    def test_live_server_name_means_real_money(self):
        from aytalgo import mt5link
        out = mt5link.resolve_account_type({"account_type": "demo"}, server_hint="Deriv-Live", probe=False)
        self.assertEqual(out["account_type"], "real")
        self.assertEqual(out["account_type_source"], "server-name")

    def test_unconfirmed_account_is_treated_as_real(self):
        from aytalgo import mt5link
        out = mt5link.resolve_account_type({"account_type": "real"}, server_hint="", probe=False)
        self.assertEqual(out["account_type"], "real")
        self.assertEqual(out["account_type_source"], "unverified")
        self.assertIn("REAL", out["account_type_note"])

    def test_account_hook_normalises_mcp_payloads(self):
        from aytalgo import mt5link
        config.patch_settings({"mt5": {"server": "Deriv-Demo", "login": "5856944"}})
        lk = MT5Link()
        lk.mode = "mcp"
        lk.call = lambda *a, **k: {"account_type": "real", "balance": 1234.5, "equity": 1234.5}
        orig = mt5link.probe_terminal_account
        mt5link.probe_terminal_account = lambda login="": {}
        try:
            acc = lk.account()
        finally:
            mt5link.probe_terminal_account = orig
        self.assertEqual(acc["account_type"], "demo")
        self.assertEqual(acc["account_type_source"], "server-name")
        self.assertEqual(acc["balance"], 1234.5)

    def test_agent_o_prompt_says_demo_when_the_book_is_demo(self):
        from unittest import mock
        ctx = dict(fake_ctx())
        ctx.update({"spread_pct": 0.04, "spread_atr": 0.4,
                    "blocks": {k: {"candles": []} for k in ("M1", "M5", "M15")}})
        persona = PERSONAS["scalper"]
        orig = AGENT_O.account_for_prompt if hasattr(AGENT_O, "account_for_prompt") else None
        with mock.patch.dict(os.environ, {}, clear=False):
            with mock.patch("aytalgo.mt5link.LINK.account",
                            return_value={"account_type": "demo", "account_type_source": "terminal-journal",
                                          "equity": 5966.79, "currency": "USD", "leverage": 1000,
                                          "free_margin": 5966.79}):
                with mock.patch.object(AGENT_O, "_structure_lines", return_value=[]), \
                     mock.patch.object(AGENT_O, "_ohlc_table", return_value="(candles)"), \
                     mock.patch.object(AGENT_O, "_tf_line", return_value="(timeframe read)"), \
                     mock.patch.object(AGENT_O, "_feedback_block", return_value=[]):
                    system, user = AGENT_O.build_prompt(ctx, persona, config.settings(),
                                                        {"side": None, "reasons": []})
        self.assertIn("DEMO account", system)
        self.assertNotIn("trading a real account", system)
        self.assertIn("=== QUANT DESK VIEW", user)
        del orig


class QuietServerTest(unittest.TestCase):
    """A browser closing the SSE stream used to dump a traceback per event."""

    def setUp(self):
        self._log_dir = config.LOG_DIR
        self._tmp_logs = tempfile.mkdtemp(prefix="aytatm_logs_")
        config.LOG_DIR = self._tmp_logs

    def tearDown(self):
        config.LOG_DIR = self._log_dir
        shutil.rmtree(self._tmp_logs, True)

    def test_serve_builds_the_quiet_server(self):
        from aytalgo import server as srv
        httpd = srv.serve(0, "127.0.0.1")
        self.assertIsInstance(httpd, srv.QuietThreadingHTTPServer)
        httpd.server_close()

    def test_client_disconnects_do_not_log_tracebacks(self):
        import socket, threading
        from aytalgo import server as srv
        httpd = srv.serve(0, "127.0.0.1")
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        log = os.path.join(config.LOG_DIR, "app.log")
        before = os.path.getsize(log) if os.path.exists(log) else 0
        try:
            for _ in range(3):
                s = socket.create_connection(("127.0.0.1", port), timeout=3)
                s.sendall(b"GET /api/health HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
                s.recv(64)
                # abrupt RST instead of a polite FIN — what a closing tab does
                s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00")
                s.close()
            time.sleep(0.4)
            after = os.path.getsize(log) if os.path.exists(log) else 0
            data = open(log, "rb").read()[before:after] if after > before else b""
            self.assertNotIn(b"Traceback", data)
            self.assertNotIn(b"ConnectionResetError", data)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_real_errors_are_still_recorded(self):
        from aytalgo import server as srv
        httpd = srv.serve(0, "127.0.0.1")
        log = os.path.join(config.LOG_DIR, "app.log")
        before = os.path.getsize(log) if os.path.exists(log) else 0
        try:
            try:
                raise ValueError("boom")
            except ValueError:
                httpd.handle_error(None, ("127.0.0.1", 0))
            data = open(log, "rb").read()[before:]
            self.assertIn(b"ValueError: boom", data)
            self.assertNotIn(b"Traceback", data)
        finally:
            httpd.server_close()


class SingleInstanceTest(unittest.TestCase):
    """A second launch must reuse the running desk, not start a twin on 8771."""

    def test_lock_lifecycle(self):
        import app as desktop
        desktop._write_lock(8770)
        info = desktop._read_lock()
        self.assertEqual(info["pid"], os.getpid())
        self.assertEqual(info["port"], 8770)
        self.assertTrue(desktop._pid_alive(os.getpid()))
        self.assertFalse(desktop._pid_alive(999999))
        desktop._drop_lock()
        self.assertEqual(desktop._read_lock(), {})

    def test_live_instance_is_detected_from_health(self):
        import threading
        import app as desktop
        from aytalgo import server as srv
        httpd = srv.serve(0, "127.0.0.1")
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            live = desktop._live_instance("127.0.0.1", port)
            self.assertIsNotNone(live)
            self.assertEqual(live["port"], port)
            self.assertTrue(live["health"].get("ok"))
            self.assertEqual(int(live["health"].get("uptime", -1) or -1) >= 0, True)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_second_launch_reuses_the_running_desk(self):
        import subprocess
        import threading
        from aytalgo import server as srv
        httpd = srv.serve(0, "127.0.0.1")
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            r = subprocess.run([sys.executable, os.path.join(HERE, "AYT_ATM.py"),
                                "--port", str(port), "--no-browser", "--no-connect"],
                               capture_output=True, text=True, timeout=60,
                               env=dict(os.environ, AYTATM_DATA_DIR=_TMP))
            self.assertEqual(r.returncode, 0, r.stderr[-400:])
            self.assertIn("already running", r.stdout)
            self.assertNotIn("Dashboard :", r.stdout, "a second server must not be started")
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_health_payload_identifies_the_installation(self):
        import threading
        import urllib.request
        from aytalgo import server as srv
        httpd = srv.serve(0, "127.0.0.1")
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=5) as r:
                h = json.loads(r.read().decode())
            self.assertEqual(h.get("version"), config.VERSION)
            self.assertEqual(os.path.realpath(h.get("root")), os.path.realpath(config.ROOT))
            self.assertEqual(os.path.realpath(h.get("data_dir")), os.path.realpath(config.DATA_DIR))
            self.assertEqual(int(h.get("pid")), os.getpid())
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_a_different_installation_on_the_port_is_not_reused(self):
        """AYT ATM and 'upgrade ayt' share port 8770 — a launch must never hijack the other."""
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer
        import app as desktop

        other_root = "/tmp/some-other-ayt-installation"

        class Foreign(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                body = json.dumps({"ok": True, "uptime": 5.0, "connected": True, "mode": "mcp",
                                   "catalog": 730, "agent_o": False, "app": "AYT ATM",
                                   "version": "2.0.1", "root": other_root,
                                   "data_dir": other_root + "/data", "pid": 1}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):  # silence
                pass

        httpd = HTTPServer(("127.0.0.1", 0), Foreign)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            self.assertIsNone(desktop._live_instance("127.0.0.1", port),
                              "a foreign installation's desk must not be reused")
            foreign = desktop._foreign_instance("127.0.0.1", port)
            self.assertIsNotNone(foreign)
            self.assertEqual(foreign.get("root"), other_root)
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ------------------------------------------------------------------
    # 2.3.1 — a desk is only reusable when it runs the SAME code as the disk.
    #         Reusing an older process is what made Strategy Mode render empty:
    #         the new modes.js called /api/strategy/state on a 2.2.0 backend.
    # ------------------------------------------------------------------
    def _fake_desk(self, version: str, pid: int | None = None):
        """A minimal HTTP server that answers /api/health like THIS install."""
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        payload = {"ok": True, "uptime": 5.0, "connected": True, "mode": "mcp",
                   "catalog": 730, "agent_o": False, "app": "AYT ATM",
                   "version": version, "root": config.ROOT,
                   "data_dir": config.DATA_DIR,
                   "pid": int(pid if pid is not None else os.getpid())}

        class H(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                body = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        httpd = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd

    def test_dashboard_version_constant_matches_the_backend(self):
        """app.js stamps the version its files belong to; it must equal config.VERSION.

        That stamp is what the in-page banner compares /api/health against, so a
        drift here would either hide a stale backend or cry wolf on a good one.
        """
        import re
        with open(os.path.join(HERE, "aytalgo", "web", "app.js"), encoding="utf-8") as fh:
            js = fh.read()
        m = re.search(r"UI_VERSION\s*=\s*'([^']+)'", js)
        self.assertIsNotNone(m, "app.js must define UI_VERSION")
        self.assertEqual(m.group(1), config.VERSION)
        with open(os.path.join(HERE, "aytalgo", "web", "index.html"), encoding="utf-8") as fh:
            html = fh.read()
        self.assertIn('id="api-banner"', html)
        self.assertIn("checkBackendVersion", js)

    def test_mode_refresh_reports_a_failed_endpoint(self):
        """A 404 from a stale backend must render an error, not an empty pane."""
        with open(os.path.join(HERE, "aytalgo", "web", "modes.js"), encoding="utf-8") as fh:
            js = fh.read()
        self.assertIn("function failPane", js)
        for ep in ("/api/strategy/state", "/api/agentmode/state", "/api/grind/state"):
            self.assertIn(ep, js)
        self.assertEqual(js.count("failPane('#"), 3,
                         "all three mode panes must surface a load failure")

    def test_same_version_matches_the_running_desk(self):
        import threading
        from aytalgo import server as srv
        import app as desktop
        httpd = srv.serve(0, "127.0.0.1")
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            h = desktop._health("127.0.0.1", port)
            self.assertTrue(desktop._same_version(h))
            self.assertIsNone(desktop._stale_instance("127.0.0.1", port),
                              "a desk running the same version is never 'stale'")
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_an_older_version_desk_is_stale_and_never_reused(self):
        import app as desktop
        httpd = self._fake_desk("2.2.0")
        port = httpd.server_address[1]
        try:
            self.assertFalse(desktop._same_version(desktop._health("127.0.0.1", port)))
            self.assertIsNone(desktop._live_instance("127.0.0.1", port),
                              "an older build must never be handed to the browser")
            stale = desktop._stale_instance("127.0.0.1", port)
            self.assertIsNotNone(stale, "the older desk must be reported as stale")
            self.assertEqual(stale["port"], port)
            self.assertEqual(stale["health"]["version"], "2.2.0")
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_launch_retires_a_stale_desk_and_boots_a_fresh_one(self):
        """End-to-end: old-version process on the port → launcher kills it and starts 2.3.x."""
        import signal as sig
        import socket
        import subprocess
        import threading

        # a real, separate process that claims to be this folder on an old build
        stub_src = (
            "import json,os,sys\n"
            "from http.server import BaseHTTPRequestHandler,HTTPServer\n"
            "root = sys.argv[1]\n"
            "class H(BaseHTTPRequestHandler):\n"
            "    def do_GET(self):\n"
            "        b=json.dumps({'ok':True,'uptime':1.0,'connected':False,'mode':'sim',\n"
            "                      'catalog':1,'agent_o':False,'app':'AYT ATM',\n"
            "                      'version':'2.2.0','root':root,'data_dir':root+'/data',\n"
            "                      'pid':os.getpid()}).encode()\n"
            "        self.send_response(200)\n"
            "        self.send_header('Content-Type','application/json')\n"
            "        self.send_header('Content-Length',str(len(b)))\n"
            "        self.end_headers(); self.wfile.write(b)\n"
            "    def log_message(self,*a): pass\n"
            "s=HTTPServer(('127.0.0.1',int(sys.argv[2])),H)\n"
            "s.serve_forever()\n"
        )
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()

        stub = subprocess.Popen([sys.executable, "-c", stub_src, config.ROOT, str(port)])
        launcher = None
        try:
            import urllib.request
            deadline = time.time() + 15
            up = False
            while time.time() < deadline:
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1) as r:
                        if json.loads(r.read().decode()).get("version") == "2.2.0":
                            up = True
                            break
                except Exception:
                    time.sleep(0.2)
            self.assertTrue(up, "stub desk never came up")

            launcher = subprocess.Popen(
                [sys.executable, "-u", os.path.join(HERE, "AYT_ATM.py"),
                 "--port", str(port), "--no-browser", "--no-connect"],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                env=dict(os.environ, AYTATM_DATA_DIR=_TMP, PYTHONUNBUFFERED="1"))

            out = ""
            deadline = time.time() + 60
            fresh = False
            while time.time() < deadline:
                line = launcher.stdout.readline()
                if not line:
                    break
                out += line
                if "Dashboard :" in line:
                    fresh = True
                    break
            self.assertIn("restarting it", out, out[-600:])
            self.assertTrue(fresh, "a fresh desk must be started after retiring the stale one\n" + out[-600:])
            self.assertTrue(stub.poll() is not None or not _alive(stub.pid),
                        "the stale process must be terminated")
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=5) as r:
                h = json.loads(r.read().decode())
            self.assertEqual(h.get("version"), config.VERSION)
            self.assertNotEqual(h.get("pid"), stub.pid)
            for p in ("/api/strategy/state", "/api/agentmode/state", "/api/grind/state"):
                with urllib.request.urlopen(f"http://127.0.0.1:{port}{p}", timeout=15) as r:
                    self.assertTrue(json.loads(r.read().decode()).get("ok"), p)
        finally:
            for pr in (launcher, stub):
                if pr is None:
                    continue
                if pr.poll() is None:
                    try:
                        pr.send_signal(sig.SIGTERM)
                        pr.wait(timeout=8)
                    except Exception:
                        try:
                            pr.kill()
                        except Exception:
                            pass
                if pr.stdout is not None:
                    try:
                        pr.stdout.close()
                    except Exception:
                        pass

    def test_same_install_is_still_reused(self):
        import threading
        from aytalgo import server as srv
        import app as desktop
        httpd = srv.serve(0, "127.0.0.1")
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            self.assertTrue(desktop._same_install(desktop._health("127.0.0.1", port)))
            self.assertIsNotNone(desktop._live_instance("127.0.0.1", port))
            self.assertIsNone(desktop._foreign_instance("127.0.0.1", port))
        finally:
            httpd.shutdown()
            httpd.server_close()


def _alive(pid: int) -> bool:
    """True while ``pid`` is still running (used by the stale-desk test)."""
    try:
        os.kill(int(pid), 0)
        return True
    except Exception:
        return False


if __name__ == "__main__":
    unittest.main(verbosity=2)
