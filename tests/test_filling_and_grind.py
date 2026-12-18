#!/usr/bin/env python3
"""
test_filling_and_grind.py — AYT ATM 2.2.0 regression tests (stdlib only).

    python3 -m unittest tests.test_filling_and_grind -v
    python3 -m unittest discover -s tests -v

Two areas:

1. FILLING MODES — the "unsupported filling mode" (retcode 10030) fix.
   The Windows/direct adapter used to hard-code ORDER_FILLING_IOC for market
   orders and closes.  Deriv advertises filling_mode = 1 (FOK only) on all 730
   symbols, so every market order on a Windows PC came back as
   "Unsupported filling mode".  A stub MetaTrader5 module reproduces exactly
   that broker behaviour (accepts FOK, rejects IOC/RETURN with 10030) and the
   negotiation/retry ladder must still land the order.

2. GRIND MODE wiring — the two switches that used to be decorative:
   * grind.compound            -> fixed stake (start equity) vs live-equity %
   * grind.trail_to_breakeven  -> move the stop to BE at +1R in grind mode
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

if "AYTATM_DATA_DIR" not in os.environ:
    os.environ["AYTATM_DATA_DIR"] = tempfile.mkdtemp(prefix="aytatm_fill_")

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from aytalgo import config, risk, symbols  # noqa: E402
from aytalgo.agents import FEED, RiskManager, Supervisor  # noqa: E402
from aytalgo.mt5link import (  # noqa: E402
    MARKET_FILL_LADDER, PENDING_FILL_LADDER, MT5Link, filling_candidates, filling_names_from_mask,
    filling_mask, is_fill_error,
)
from aytalgo.store import STORE  # noqa: E402

VOL75 = "Volatility 75 Index"


# ---------------------------------------------------------------------------
# a MetaTrader5 stub that behaves like Deriv: FOK only
# ---------------------------------------------------------------------------
class _Res:
    def __init__(self, retcode, comment="", order=0, price=0.0, volume=0.0, profit=0.0):
        self.retcode = retcode
        self.comment = comment
        self.order = order
        self.price = price
        self.volume = volume
        self.profit = profit


class _Tick:
    def __init__(self, bid, ask):
        self.bid, self.ask, self.last, self.volume, self.time = bid, ask, bid, 1, 0


class _Info:
    def __init__(self, mask):
        self.filling_mode = mask


class DerivMT5Stub:
    """Minimal MetaTrader5 surface: accepts only the filling modes in `mask`."""

    TRADE_ACTION_DEAL = 1
    TRADE_ACTION_PENDING = 5
    TRADE_ACTION_SLTP = 6
    ORDER_TYPE_BUY = 0
    ORDER_TYPE_SELL = 1
    ORDER_TYPE_BUY_LIMIT = 2
    ORDER_TYPE_SELL_LIMIT = 3
    ORDER_TYPE_BUY_STOP = 4
    ORDER_TYPE_SELL_STOP = 5
    ORDER_TIME_GTC = 0
    ORDER_FILLING_FOK = 0
    ORDER_FILLING_IOC = 1
    ORDER_FILLING_RETURN = 2
    TRADE_RETCODE_DONE = 10009
    TRADE_RETCODE_INVALID_FILL = 10030
    TRADE_RETCODE_INVALID_STOPS = 10016

    def __init__(self, mask=1, accept_mask=None, bid=42000.0, ask=42015.0, positions=None,
                 next_retcode=None):
        self.mask = mask                          # what symbol_info() advertises
        self.accept_mask = mask if accept_mask is None else accept_mask  # what order_send() honors
        self.bid, self.ask = bid, ask
        self.positions = positions or []
        self.requests = []
        self.next_retcode = next_retcode     # force one specific rejection

    # ---- reads
    def symbol_select(self, sym, on=True):
        return True

    def symbol_info(self, sym):
        return _Info(self.mask)

    def symbol_info_tick(self, sym):
        return _Tick(self.bid, self.ask)

    def positions_get(self, ticket=None):
        if ticket is None:
            return list(self.positions)
        return [p for p in self.positions if p.ticket == int(ticket)]

    # ---- the broker's verdict
    def order_send(self, req):
        self.requests.append(dict(req))
        filling = req.get("type_filling")
        allowed = {1: self.ORDER_FILLING_FOK, 2: self.ORDER_FILLING_IOC, 4: self.ORDER_FILLING_RETURN}
        ok = {enum for bit, enum in allowed.items() if self.accept_mask & bit}
        if filling not in ok:
            return _Res(self.TRADE_RETCODE_INVALID_FILL, "Unsupported filling mode")
        if self.next_retcode:
            rc, self.next_retcode = self.next_retcode, None
            return _Res(rc, "forced for the test")
        return _Res(self.TRADE_RETCODE_DONE, "Request completed", order=555001,
                    price=req.get("price", 0.0), volume=req.get("volume", 0.0))


class _Pos:
    def __init__(self, ticket=777001, symbol=VOL75, type_=0, volume=0.5, sl=0.0, tp=0.0):
        self.ticket, self.symbol, self.type, self.volume = ticket, symbol, type_, volume
        self.sl, self.tp = sl, tp


# ---------------------------------------------------------------------------
class FillingNegotiationTest(unittest.TestCase):
    """mask -> candidate ladder, and the retcode-10030 walk."""

    def test_is_fill_error_recognises_the_broker_wording(self):
        for msg in ("order_send failed retcode=10030 Unsupported filling mode",
                    "Unsupported filling method", "INVALID_FILL", "retcode=10030",
                    "invalid filling type"):
            self.assertTrue(is_fill_error(msg), msg)
        for msg in ("order_send failed retcode=10016 Invalid stops", "no money", "", None,
                    "Invalid volume"):
            self.assertFalse(is_fill_error(msg), msg)

    def test_mask_to_names(self):
        self.assertEqual(filling_names_from_mask(1), ["FOK"])            # Deriv: all 730 symbols
        self.assertEqual(filling_names_from_mask(2), ["IOC"])
        self.assertEqual(filling_names_from_mask(3), ["IOC", "FOK"])     # both allowed, IOC preferred
        self.assertEqual(filling_names_from_mask(0), [])
        self.assertEqual(filling_names_from_mask(1, "pending"), ["FOK"])

    def test_candidates_put_the_broker_modes_first(self):
        mt5 = DerivMT5Stub(mask=1)
        names = [n for n, _ in filling_candidates(mt5, _Info(1), "market")]
        self.assertEqual(names[0], "FOK", "the only mode the broker allows must be tried first")
        self.assertEqual(set(names), {"FOK", "IOC", "RETURN"},
                         "the rest of the ladder stays as a last resort")
        # zero/unknown mask must not wedge trading: the default ladder is kept
        self.assertEqual([n for n, _ in filling_candidates(mt5, _Info(0), "market")],
                         list(MARKET_FILL_LADDER))
        # pending orders prefer RETURN
        self.assertEqual([n for n, _ in filling_candidates(mt5, _Info(0), "pending")][0],
                         PENDING_FILL_LADDER[0])
        self.assertEqual(filling_mask(_Info(None)), 0)
        self.assertEqual(filling_mask(object()), 0)

    def test_retcode_10030_walks_the_ladder_until_the_broker_accepts(self):
        # stale mask: symbol_info says FOK+IOC, the broker really only takes FOK
        link, mt5 = MT5Link(), DerivMT5Stub(mask=3, accept_mask=1)
        res, used, attempts = link._send_with_filling(
            mt5, lambda filling: {"type_filling": filling}, VOL75, "market",
            refresh=lambda: None)
        self.assertEqual(res.retcode, mt5.TRADE_RETCODE_DONE)
        self.assertEqual(used, "FOK")
        self.assertEqual([a["filling"] for a in attempts[:2]], ["IOC", "FOK"],
                         "IOC is tried first, refused with 10030, then FOK lands")
        self.assertEqual(attempts[0]["retcode"], 10030)

    def test_other_retcodes_do_not_waste_attempts(self):
        link, mt5 = MT5Link(), DerivMT5Stub(mask=3, accept_mask=1, next_retcode=10016)
        res, used, attempts = link._send_with_filling(
            mt5, lambda filling: {"type_filling": filling}, VOL75, "market",
            refresh=lambda: None)
        self.assertEqual(res.retcode, 10016)
        self.assertEqual(used, "")
        self.assertEqual(len(attempts), 2, "IOC refused the fill (10030) then FOK hit 10016 — stop")
        self.assertIn("10016", link._fill_failure("order", res, attempts))

    def test_market_order_uses_fok_on_a_fok_only_broker(self):
        link, mt5 = MT5Link(), DerivMT5Stub(mask=1)
        out = link._direct_market_order(mt5, VOL75, "BUY", 0.5)
        self.assertFalse(out["error"], out)
        self.assertEqual(out["data"]["filling"], "FOK")
        self.assertIn("Position ID: 555001", out["message"])
        last = mt5.requests[-1]
        self.assertEqual(last["type_filling"], mt5.ORDER_FILLING_FOK)
        self.assertEqual(last["price"], 42015.0, "BUY must be priced at the ask")
        self.assertAlmostEqual(last["volume"], 0.5)

    def test_market_order_message_when_nothing_is_accepted(self):
        link, mt5 = MT5Link(), DerivMT5Stub(mask=1)
        mt5.mask = 0                       # mask unknown -> full ladder is tried
        mt5.accept_mask = 0                # ...and the broker refuses every mode
        out = link._direct_market_order(mt5, VOL75, "SELL", 0.5)
        self.assertTrue(out["error"])
        self.assertTrue(is_fill_error(out["message"]))
        self.assertIn("unsupported filling", out["message"].lower())
        self.assertEqual(len(out["data"]["attempts"]), 3)

    def test_pending_order_prefers_return_and_falls_back(self):
        link, mt5 = MT5Link(), DerivMT5Stub(mask=2)      # IOC only: RETURN must be skipped
        out = link._direct_pending_order(mt5, VOL75, "BUY", 0.5, 41000.0, 40800.0, 41500.0)
        self.assertFalse(out["error"], out)
        self.assertEqual(out["data"]["filling"], "IOC")
        self.assertEqual(mt5.requests[-1]["type_filling"], mt5.ORDER_FILLING_IOC)

    def test_close_position_negotiates_the_filling_too(self):
        link = MT5Link()
        mt5 = DerivMT5Stub(mask=1, positions=[_Pos(ticket=777001, symbol=VOL75, type_=0, volume=0.5)])
        out = link._direct_close(mt5, 777001)
        self.assertFalse(out["error"], out)
        self.assertIn("filling=FOK", out["message"])
        self.assertEqual(mt5.requests[-1]["type_filling"], mt5.ORDER_FILLING_FOK)
        self.assertEqual(mt5.requests[-1]["type"], mt5.ORDER_TYPE_SELL, "closing a BUY = SELL")
        self.assertEqual(mt5.requests[-1]["price"], 42000.0, "SELL exits at the bid")

    def test_close_of_a_missing_position_is_reported_not_sent(self):
        link = MT5Link()
        mt5 = DerivMT5Stub(mask=1, positions=[])
        out = link._direct_close(mt5, 123)
        self.assertTrue(out["error"])
        self.assertEqual(mt5.requests, [])

    def test_mcp_fill_error_falls_back_to_the_direct_session(self):
        """Windows + MCP: the server refuses the filling mode, the direct session lands it."""
        link = MT5Link()
        link.mode = "mcp"
        calls = []

        def fake_oneshot(fn):
            mt5 = DerivMT5Stub(mask=1)
            calls.append(fn)
            return fn(mt5)

        link._direct_oneshot = fake_oneshot
        out = link._fill_safe_order(
            "place_market_order",
            lambda: {"error": True, "message": "Error 10030: Unsupported filling mode", "data": None},
            lambda mt5: link._direct_market_order(mt5, VOL75, "BUY", 0.5))
        self.assertEqual(len(calls), 1, "the direct fallback must be attempted exactly once")
        self.assertFalse(out["error"], out)
        self.assertTrue(out["fill_fallback"])
        self.assertIn("unsupported", out["note"].lower())
        self.assertIn("Position ID: 555001", out["message"])

    def test_fallback_is_not_used_for_a_healthy_mcp_reply(self):
        link = MT5Link()
        link.mode = "mcp"
        link._direct_oneshot = lambda fn: (_ for _ in ()).throw(AssertionError("must not be called"))
        ok = {"error": False, "message": "BUY EURUSD 0.1 LOT at 1.07 success (Position ID: 9)"}
        self.assertIs(link._fill_safe_order("x", lambda: ok, lambda mt5: None), ok)

    def test_direct_mode_never_reconnects_for_a_fill_error(self):
        link = MT5Link()
        link.mode = "direct"
        link._direct_oneshot = lambda fn: (_ for _ in ()).throw(AssertionError("must not be called"))
        bad = {"error": True, "message": "order failed retcode=10030 Unsupported filling mode"}
        self.assertIs(link._fill_safe_order("x", lambda: bad, lambda mt5: None), bad)

    def test_no_fill_error_means_no_fallback(self):
        link = MT5Link()
        link.mode = "mcp"
        link._direct_oneshot = lambda fn: (_ for _ in ()).throw(AssertionError("must not be called"))
        bad = {"error": True, "message": "order_send failed retcode=10019 no money"}
        self.assertIs(link._fill_safe_order("x", lambda: bad, lambda mt5: None), bad)


class CatalogFillingTest(unittest.TestCase):
    """The broker catalogue now carries the filling bitmask of every symbol."""

    def test_catalog_has_the_filling_mask(self):
        spec = symbols.CATALOG.spec(VOL75)
        self.assertIn("filling_mode", spec)
        self.assertIn(spec["filling"], ("FOK", "IOC", "FOK+IOC", "unknown"))
        self.assertEqual(symbols.filling_label(1), "FOK")
        self.assertEqual(symbols.filling_label(3), "FOK+IOC")
        self.assertEqual(symbols.filling_label(0), "unknown")

    def test_deriv_symbols_are_fok_only(self):
        """The evidence for the bug: 100% of this broker's symbols advertise FOK."""
        rows = symbols.CATALOG.load()._rows          # noqa: SLF001 — test reads the catalogue
        masks = {int(r.get("filling_mode") or 0) for r in rows}
        self.assertEqual(masks, {1}, f"Deriv-Demo advertises {masks}, expected only FOK (1)")
        spec = symbols.CATALOG.spec(VOL75)
        self.assertEqual(spec["filling_mode"], 1)
        self.assertEqual(spec["filling"], "FOK")


# ---------------------------------------------------------------------------
class GrindCompoundTest(unittest.TestCase):
    """grind.compound — live-equity % vs a fixed stake off the start equity."""

    SETUP = {"symbol": VOL75, "side": "SELL", "entry": 42100.0, "sl": 42250.0, "atr": 250.0,
             "spread": 15.43, "confidence": 80.0, "strategy": "test", "reasons": ["unit"],
             "tp_rr": 2.0}
    ACC = {"equity": 8000.0, "free_margin": 6000.0, "leverage": 1000}

    def setUp(self):
        config.save_settings(config.DEFAULT_SETTINGS)

    def _plan(self, compound, start_equity=4000.0, aggression=4):
        config.patch_settings({"grind": {"compound": compound, "risk_per_trade_pct": 1.0,
                                         "aggression": aggression, "target_rr": 1.5,
                                         "max_trades_per_minute": 99, "max_trades_per_hour": 99,
                                         "max_trades_per_day": 99, "max_concurrent": 99,
                                         "daily_loss_limit_pct": 99}})
        rm = RiskManager()
        plans = rm.plan([dict(self.SETUP)], dict(self.ACC), [], config.settings(), mode="grind",
                        trade_counts={"per_minute": 0, "per_hour": 0, "per_day": 0, "total": 0},
                        grind_state={"start_equity": start_equity})
        self.assertEqual(len(plans), 1)
        return plans[0]

    def test_compound_on_risks_a_percentage_of_live_equity(self):
        p = self._plan(True)
        self.assertTrue(p["compound"])
        self.assertEqual(p["risk_equity"], 8000.0)
        # 1% of 8000 × aggression 4 (multiplier 1.0) = 80
        self.assertAlmostEqual(p["risk_amount"], 80.0, delta=2.0)

    def test_compound_off_freezes_the_stake_at_the_start_equity(self):
        p = self._plan(False)
        self.assertFalse(p["compound"])
        self.assertEqual(p["risk_equity"], 4000.0)
        # 1% of 4000 = 40 — half the compounded stake
        self.assertAlmostEqual(p["risk_amount"], 40.0, delta=1.5)
        self.assertLess(p["risk_amount"], self._plan(True)["risk_amount"])

    def test_aggression_still_multiplies_the_fixed_stake(self):
        low = self._plan(False, aggression=1)        # multiplier 0.5
        high = self._plan(False, aggression=10)      # multiplier 2.8
        self.assertAlmostEqual(low["aggression_multiplier"], 0.5)
        self.assertAlmostEqual(high["aggression_multiplier"], 2.8)
        self.assertGreater(high["risk_amount"], low["risk_amount"] * 4)

    def test_compound_off_without_a_start_equity_falls_back_to_live_equity(self):
        p = self._plan(False, start_equity=0.0)
        self.assertEqual(p["risk_equity"], 8000.0)


# ---------------------------------------------------------------------------
class GrindBreakevenTest(unittest.TestCase):
    """grind.trail_to_breakeven — the stop only moves to BE when the switch is on."""

    def setUp(self):
        config.save_settings(config.DEFAULT_SETTINGS)
        STORE.trades = []
        self._orig_price = FEED.price
        # entry 42000, stop 42000-200 → risk 200; a quote of 42400 = +2R
        FEED.price = lambda sym: {"bid": 42400.0, "ask": 42410.0, "mid": 42405.0}
        self.trade = STORE.add_trade({
            "id": "T-GRIND-BE", "symbol": VOL75, "side": "BUY", "entry": 42000.0, "sl": 41800.0,
            "tp": 42600.0, "volume": 0.1, "value_per_unit": 1.0, "paper": True, "owner": "engine",
            "status": "open", "opened_at": __import__("time").time(),
        })

    def tearDown(self):
        FEED.price = self._orig_price
        STORE.trades = []

    def _manage(self, mode, trail):
        config.patch_settings({"grind": {"trail_to_breakeven": trail, "time_stop_minutes": 45}})
        out = Supervisor().manage(config.settings(), mode=mode)
        trade = [t for t in STORE.trades if t["id"] == "T-GRIND-BE"][0]
        return out, trade

    def test_switch_on_moves_the_stop_to_breakeven(self):
        out, t = self._manage("grind", True)
        self.assertTrue(t.get("be_moved"), out)
        self.assertGreater(t["sl"], 42000.0)
        self.assertLess(t["sl"], 42010.0)
        self.assertTrue(any(a.get("action") == "breakeven" for a in out["actions"]))

    def test_switch_off_leaves_the_stop_alone(self):
        out, t = self._manage("grind", False)
        self.assertFalse(t.get("be_moved"), out)
        self.assertEqual(t["sl"], 41800.0)
        self.assertFalse(any(a.get("action") == "breakeven" for a in out["actions"]))

    def test_other_modes_ignore_the_grind_switch(self):
        out, t = self._manage("auto", False)
        self.assertTrue(t.get("be_moved"), "auto mode keeps its usual breakeven behaviour")
        self.assertGreater(t["sl"], 42000.0)


# ---------------------------------------------------------------------------
class PaperCapTest(unittest.TestCase):
    """Grind's max_concurrent / risk caps must also hold for PAPER trades.

    Found live in the sim during the 2.2.0 verification: max_concurrent was 2
    and the engine opened 4 paper trades, because the broker's position list is
    empty in paper mode.  with_paper_positions() is the fix.
    """

    SETUP = {"symbol": VOL75, "side": "SELL", "entry": 42100.0, "sl": 42250.0, "atr": 250.0,
             "spread": 15.43, "confidence": 80.0, "strategy": "test", "reasons": ["unit"],
             "tp_rr": 2.0}

    def setUp(self):
        config.save_settings(config.DEFAULT_SETTINGS)
        STORE.trades = []

    def tearDown(self):
        STORE.trades = []

    def test_paper_trades_are_counted_and_agent_o_ones_are_not(self):
        from aytalgo.engine import with_paper_positions
        STORE.add_trade({"id": "P1", "symbol": VOL75, "side": "BUY", "paper": True, "owner": "engine",
                         "status": "open", "entry": 42000.0, "sl": 41900.0, "tp": 42200.0,
                         "volume": 0.1, "pnl": 0.0})
        STORE.add_trade({"id": "P2", "symbol": "EURUSD", "side": "SELL", "paper": True,
                         "owner": "engine", "status": "open", "entry": 1.07, "sl": 1.08, "tp": 1.05,
                         "volume": 0.1, "pnl": 0.0})
        STORE.add_trade({"id": "P3", "symbol": "GBPUSD", "side": "BUY", "paper": True,
                         "owner": "agent_o", "status": "open", "entry": 1.26, "sl": 1.25, "tp": 1.28,
                         "volume": 0.1, "pnl": 0.0})
        STORE.add_trade({"id": "P4", "symbol": "XAUUSD", "side": "BUY", "paper": True,
                         "owner": "engine", "status": "closed", "entry": 4310.0, "sl": 4300.0,
                         "tp": 4330.0, "volume": 0.1, "pnl": 12.0})
        live = [{"id": 99, "symbol": "USDJPY", "type": "SELL", "volume": 0.1}]
        out = with_paper_positions(live)
        syms = sorted(p["symbol"] for p in out)
        self.assertEqual(syms, ["EURUSD", "USDJPY", VOL75])
        self.assertNotIn("GBPUSD", syms, "Agent O manages its own book")
        self.assertNotIn("XAUUSD", syms, "closed trades must not count")

    def test_grind_max_concurrent_now_vetoes_the_third_paper_trade(self):
        from aytalgo.engine import with_paper_positions
        for i in range(2):
            STORE.add_trade({"id": f"P{i}", "symbol": "EURUSD", "side": "BUY", "paper": True,
                             "owner": "engine", "status": "open", "entry": 1.07, "sl": 1.06,
                             "tp": 1.09, "volume": 0.1, "pnl": 0.0})
        config.patch_settings({"grind": {"max_concurrent": 2, "max_trades_per_minute": 99,
                                         "max_trades_per_hour": 99, "max_trades_per_day": 99,
                                         "aggression": 4, "risk_per_trade_pct": 1.0,
                                         "daily_loss_limit_pct": 99, "compound": True, "target_rr": 2.0},
                               "risk": {"max_open_trades": 99, "min_rr": 1.0, "max_spread_multiple": 9.0}})
        rm = RiskManager()
        acc = {"equity": 8000.0, "free_margin": 6000.0, "leverage": 1000}
        # without the paper positions the trade would pass
        free = rm.plan([dict(self.SETUP)], acc, [], config.settings(), mode="grind",
                       trade_counts={"per_minute": 0, "per_hour": 0, "per_day": 0, "total": 0})
        self.assertTrue(free[0]["approved"], free[0]["veto_reasons"])
        # with them, the grind cap stops it
        capped = rm.plan([dict(self.SETUP)], acc, with_paper_positions([]), config.settings(),
                         mode="grind",
                         trade_counts={"per_minute": 0, "per_hour": 0, "per_day": 0, "total": 0})
        self.assertFalse(capped[0]["approved"])
        self.assertTrue(any("max concurrent" in r for r in capped[0]["veto_reasons"]),
                        capped[0]["veto_reasons"])


# ---------------------------------------------------------------------------
class GrindDefaultsTest(unittest.TestCase):
    def test_grind_block_is_complete(self):
        g = config.DEFAULT_SETTINGS["grind"]
        for key in ("profit_target_usd", "profit_target_pct", "aggression", "risk_per_trade_pct",
                    "max_trades_per_minute", "max_trades_per_hour", "max_trades_per_day",
                    "max_concurrent", "compound", "trail_to_breakeven", "time_stop_minutes",
                    "target_rr", "stop_on_target", "daily_loss_limit_pct"):
            self.assertIn(key, g, f"grind.{key} missing from the defaults")
        self.assertEqual(g["target_rr"], 1.5)

    def test_every_grind_default_is_actually_used_somewhere(self):
        """Guards against decorative switches: each key must be read by the code."""
        import pathlib
        root = pathlib.Path(HERE) / "aytalgo"
        src = "\n".join(p.read_text() for p in list(root.glob("*.py")) +
                        list((root / "web").glob("*.js")))
        for key in config.DEFAULT_SETTINGS["grind"]:
            self.assertIn(key, src, f"grind.{key} is never referenced — decorative switch")


if __name__ == "__main__":
    unittest.main(verbosity=2)
