#!/usr/bin/env python3
"""
test_tokens.py — the TOKEN VAULT test-suite (AYT ATM 2.1.0, stdlib only).

    python3 -m unittest discover -s tests -v
    python3 -m unittest tests.test_tokens -v

Covers:
  * token accounting: pricing, ledger rows, aggregates, failure handling
  * the budget governor: warn / slow / quant, daily token + $ + monthly caps
  * consumption profiles: low / medium / high / custom, clamping, Agent O wiring
  * the calculator: profile ordering, parameter sensitivity, observed averages
  * the HTTP endpoints: /api/tokens, /api/tokens/profile, /api/tokens/budget,
    /api/tokens/calc, /api/tokens/prices, /api/tokens/reset
"""
from __future__ import annotations

import http.server
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.request

# isolate from the user's real data directory when run on its own
if "AYTATM_DATA_DIR" not in os.environ:
    os.environ["AYTATM_DATA_DIR"] = tempfile.mkdtemp(prefix="aytatm_tokens_")

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from aytalgo import config, llm, tokens  # noqa: E402
from aytalgo.agento import AGENT_O, PERSONAS  # noqa: E402


def _clean_settings():
    config.save_settings(config.DEFAULT_SETTINGS)


class _LedgerCase(unittest.TestCase):
    def setUp(self):
        _clean_settings()
        tokens.clear_ledger()

    def tearDown(self):
        tokens.clear_ledger()


# ---------------------------------------------------------------------------
class TokenAccountingTest(_LedgerCase):
    def test_prices_and_cost_math(self):
        p = tokens.price_for("deepseek", "deepseek-chat")
        self.assertTrue(p["known"])
        self.assertAlmostEqual(p["in"], 0.27)
        self.assertAlmostEqual(p["out"], 1.10)
        # 1M prompt tokens at $0.27/1M = $0.27 ; 1M completion at $1.10 = $1.10
        self.assertAlmostEqual(tokens.cost_usd(1_000_000, 0, p), 0.27, places=6)
        self.assertAlmostEqual(tokens.cost_usd(0, 1_000_000, p), 1.10, places=6)
        self.assertAlmostEqual(tokens.cost_usd(2800, 300, p), 0.001086, places=6)

    def test_local_models_are_free_and_unknown_models_are_flagged(self):
        for prov in ("ollama", "lmstudio", "openrouter"):
            p = tokens.price_for(prov, "whatever")
            self.assertEqual((p["in"], p["out"]), (0.0, 0.0), prov)
            self.assertTrue(p["known"])
        unknown = tokens.price_for("acme", "super-model")
        self.assertFalse(unknown["known"])
        self.assertEqual(unknown["in"], tokens.DEFAULT_PRICE["in"])

    def test_meter_writes_a_ledger_row_and_aggregates_it(self):
        r = tokens.meter("deepseek", "deepseek-chat", 2800, 300,
                         meta={"kind": "decision", "symbol": "Volatility 75 Index", "persona": "scalper"},
                         latency=2.5)
        self.assertEqual(r["total_tokens"], 3100)
        self.assertFalse(r["usage_estimated"])
        self.assertAlmostEqual(r["cost_usd"], 0.001086, places=6)
        self.assertTrue(os.path.exists(tokens.ledger_file()))
        with open(tokens.ledger_file()) as fh:
            row = json.loads(fh.readline())
        self.assertEqual(row["kind"], "decision")
        self.assertEqual(row["symbol"], "Volatility 75 Index")
        self.assertEqual(row["total_tokens"], 3100)
        sm = tokens.summary()
        self.assertEqual(sm["today"]["calls"], 1)
        self.assertEqual(sm["today"]["total_tokens"], 3100)
        self.assertEqual(sm["all_time"]["ok"], 1)
        self.assertIn("decision", sm["by_kind"])
        self.assertIn("deepseek/deepseek-chat", sm["by_model"])
        self.assertEqual(sum(sm["by_hour_today"]), 3100)
        self.assertEqual(len(sm["recent"]), 1)

    def test_missing_usage_is_estimated_and_flagged(self):
        r = tokens.meter("deepseek", "deepseek-chat", 0, 0,
                         prompt_text="x" * 4000, completion_text="y" * 400, meta={"kind": "decision"})
        self.assertTrue(r["usage_estimated"])
        self.assertEqual(r["prompt_tokens"], 1000)
        self.assertEqual(r["completion_tokens"], 100)
        sm = tokens.summary()
        self.assertEqual(sm["today"]["estimated_calls"], 1)

    def test_failed_call_is_logged_but_burns_no_tokens(self):
        tokens.meter("deepseek", "deepseek-chat", 0, 0, meta={"kind": "decision"},
                     ok=False, error="HTTP 401")
        sm = tokens.summary()
        self.assertEqual(sm["today"]["calls"], 1)
        self.assertEqual(sm["today"]["errors"], 1)
        self.assertEqual(sm["today"]["total_tokens"], 0)
        self.assertEqual(sm["today"]["cost_usd"], 0.0)
        self.assertEqual(sm["recent"][0]["error"], "HTTP 401")

    def test_price_override_can_be_set_and_removed(self):
        tokens.meter("deepseek", "deepseek-chat", 1_000_000, 0, meta={"kind": "decision"})
        self.assertAlmostEqual(tokens.summary()["today"]["cost_usd"], 0.27, places=4)
        r = tokens.set_price({"key": "deepseek/deepseek-chat", "in": 2.0, "out": 4.0})
        self.assertTrue(r["ok"])
        self.assertAlmostEqual(tokens.price_for("deepseek", "deepseek-chat")["in"], 2.0)
        tokens.clear_ledger()
        tokens.meter("deepseek", "deepseek-chat", 1_000_000, 0, meta={"kind": "decision"})
        self.assertAlmostEqual(tokens.summary()["today"]["cost_usd"], 2.0, places=4)
        tokens.set_price({"key": "deepseek/deepseek-chat", "remove": True})
        self.assertAlmostEqual(tokens.price_for("deepseek", "deepseek-chat")["in"], 0.27)
        self.assertFalse(tokens.set_price({"key": "", "in": 1, "out": 1})["ok"])

    def test_estimate_tokens_heuristic(self):
        self.assertEqual(tokens.estimate_tokens(""), 0)
        self.assertEqual(tokens.estimate_tokens("a" * 400), 100)
        self.assertEqual(tokens.estimate_tokens("abc"), 1)


# ---------------------------------------------------------------------------
class TokenBudgetTest(_LedgerCase):
    def _spend(self, prompt_tokens=1000, n=1):
        for _ in range(n):
            tokens.meter("deepseek", "deepseek-chat", prompt_tokens, 0, meta={"kind": "decision"})

    def test_no_budget_means_always_allowed(self):
        tokens.set_budget({"daily_token_budget": 0, "daily_usd_budget": 0, "monthly_usd_budget": 0})
        self._spend(500_000)
        g = tokens.gate()
        self.assertTrue(g["allowed"])
        self.assertEqual(g["state"], "ok")

    def test_warn_state_at_the_warn_threshold(self):
        tokens.set_budget({"daily_token_budget": 10_000, "daily_usd_budget": 0,
                           "monthly_usd_budget": 0, "warn_pct": 80, "on_limit": "quant"})
        self._spend(8500)
        st = tokens.status()
        self.assertEqual(st["state"], "warn")
        self.assertTrue(tokens.gate()["allowed"])
        self.assertEqual(tokens.gate()["state"], "warn")

    def test_quant_on_limit_blocks_the_llm(self):
        tokens.set_budget({"daily_token_budget": 10_000, "daily_usd_budget": 0,
                           "monthly_usd_budget": 0, "on_limit": "quant"})
        self._spend(10_500)
        st = tokens.status()
        self.assertEqual(st["state"], "hit")
        g = tokens.gate(None, "decision")
        self.assertFalse(g["allowed"])
        self.assertEqual(g["state"], "blocked")
        self.assertIn("quant", g["reason"])

    def test_warn_on_limit_keeps_spending(self):
        tokens.set_budget({"daily_token_budget": 10_000, "daily_usd_budget": 0,
                           "monthly_usd_budget": 0, "on_limit": "warn"})
        self._spend(12_000)
        g = tokens.gate()
        self.assertTrue(g["allowed"])
        self.assertEqual(g["state"], "warn")

    def test_slow_on_limit_blocks_research_but_allows_decisions(self):
        tokens.set_budget({"daily_token_budget": 10_000, "daily_usd_budget": 0,
                           "monthly_usd_budget": 0, "on_limit": "slow"})
        self._spend(12_000)
        self.assertEqual(tokens.gate(None, "decision")["state"], "slow")
        self.assertTrue(tokens.gate(None, "decision")["allowed"])
        self.assertFalse(tokens.gate(None, "research")["allowed"])

    def test_daily_usd_budget_and_monthly_budget_trigger_too(self):
        # 1M prompt tokens at $0.27 = $0.27
        tokens.set_budget({"daily_token_budget": 0, "daily_usd_budget": 0.10,
                           "monthly_usd_budget": 0, "on_limit": "quant"})
        self._spend(1_000_000, 1)
        self.assertEqual(tokens.status()["state"], "hit")
        # now a monthly cap alone
        tokens.set_budget({"daily_token_budget": 0, "daily_usd_budget": 0,
                           "monthly_usd_budget": 0.05, "on_limit": "quant"})
        st = tokens.status()
        self.assertEqual(st["state"], "hit")
        self.assertFalse(tokens.gate()["allowed"])

    def test_status_reports_burn_rate_and_eta(self):
        tokens.set_budget({"daily_token_budget": 100_000, "daily_usd_budget": 0, "monthly_usd_budget": 0})
        self._spend(20_000)
        st = tokens.status()
        self.assertAlmostEqual(st["burn_tokens_per_min"], 2000.0, delta=1.0)   # 20k in the last 10 min
        self.assertIsNotNone(st["eta_minutes"])
        self.assertGreater(st["eta_minutes"], 0)
        self.assertEqual(st["remaining_tokens"], 80_000)
        self.assertGreaterEqual(st["projected_tokens_today"], 20_000)

    def test_bad_budget_input_is_rejected(self):
        self.assertFalse(tokens.set_budget({"daily_token_budget": "abc"})["ok"])
        self.assertFalse(tokens.set_budget({"on_limit": "explode"})["ok"])
        self.assertFalse(tokens.set_budget({})["ok"])


# ---------------------------------------------------------------------------
class TokenProfilesTest(_LedgerCase):
    def test_the_three_profiles_exist_in_order(self):
        self.assertEqual(tokens.PROFILE_ORDER, ["low", "medium", "high"])
        for k in tokens.PROFILE_ORDER:
            p = tokens.PROFILES[k]
            for field in ("label", "icon", "max_candidates", "scan_interval_mult", "review_mult",
                          "max_llm_calls_per_min", "decide_max_tokens", "review_max_tokens",
                          "daily_token_budget", "daily_usd_budget", "on_limit"):
                self.assertIn(field, p, f"{k} missing {field}")
        # more aggressive profile = more burn
        self.assertLess(tokens.PROFILES["low"]["daily_token_budget"], tokens.PROFILES["medium"]["daily_token_budget"])
        self.assertLess(tokens.PROFILES["medium"]["daily_token_budget"], tokens.PROFILES["high"]["daily_token_budget"])
        self.assertLessEqual(tokens.PROFILES["low"]["max_candidates"], tokens.PROFILES["high"]["max_candidates"])

    def test_default_profile_is_medium(self):
        eff = tokens.effective()
        self.assertEqual(eff["profile"], "medium")
        self.assertEqual(eff["max_candidates"], 2)
        self.assertIsNone(eff["mind"])            # medium leaves mind to the Agent O setting

    def test_switching_profile_changes_knobs_and_budgets(self):
        r = tokens.apply_profile("low")
        self.assertTrue(r["ok"])
        eff = tokens.effective()
        self.assertEqual(eff["profile"], "low")
        self.assertEqual(eff["max_candidates"], 1)
        self.assertEqual(eff["mind"], "fast")
        self.assertEqual(eff["max_llm_calls_per_min"], 4)
        self.assertEqual(eff["decide_max_tokens"], 700)
        self.assertEqual(eff["daily_token_budget"], tokens.PROFILES["low"]["daily_token_budget"])
        r = tokens.apply_profile("high")
        eff = tokens.effective()
        self.assertEqual(eff["profile"], "high")
        self.assertEqual(eff["mind"], "deep")
        self.assertEqual(eff["max_candidates"], 3)
        self.assertEqual(eff["decide_max_tokens"], 4000)

    def test_unknown_profile_is_rejected(self):
        r = tokens.apply_profile("turbo")
        self.assertFalse(r["ok"])
        self.assertEqual(tokens.effective()["profile"], "medium")

    def test_custom_knobs_are_applied_and_clamped(self):
        r = tokens.apply_profile("custom", {"max_candidates": 4, "decide_max_tokens": 2500,
                                            "mind": "deep", "scan_interval_mult": 1.25})
        self.assertTrue(r["ok"])
        eff = tokens.effective()
        self.assertEqual(eff["profile"], "custom")
        self.assertEqual(eff["max_candidates"], 4)
        self.assertEqual(eff["decide_max_tokens"], 2500)
        self.assertEqual(eff["mind"], "deep")
        self.assertEqual(eff["scan_interval_mult"], 1.25)
        # absurd values are clamped, not trusted
        tokens.apply_profile("custom", {"max_candidates": 999, "decide_max_tokens": 999999,
                                        "max_llm_calls_per_min": 5000, "mind": "warp"})
        eff = tokens.effective()
        self.assertEqual(eff["max_candidates"], 10)
        self.assertEqual(eff["decide_max_tokens"], 8000)
        self.assertEqual(eff["max_llm_calls_per_min"], 60)
        self.assertIsNone(eff["mind"])            # invalid mind falls back to the Agent O setting

    def test_budget_fields_override_the_profile_suggestion(self):
        tokens.apply_profile("low")
        tokens.set_budget({"daily_token_budget": 123456})
        eff = tokens.effective()
        self.assertEqual(eff["daily_token_budget"], 123456)
        self.assertEqual(eff["max_candidates"], 1)      # the rest of the low profile is intact


# ---------------------------------------------------------------------------
class TokenAgentOWiringTest(_LedgerCase):
    def _s(self, profile="medium", **llm_extra):
        _clean_settings()
        s = config.settings()
        s["llm"].update({"enabled": True, "provider": "deepseek", "model": "deepseek-chat",
                         "api_key": "sk-test", **llm_extra})
        config.save_settings(s)
        tokens.apply_profile(profile)
        return config.settings()

    def test_llm_cfg_applies_profile_mind_and_token_caps(self):
        s = self._s("low")
        cfg = AGENT_O._llm_cfg(s)
        self.assertEqual(cfg["llm"]["max_tokens"], 700)                 # low cap
        self.assertEqual(cfg["llm"].get("extra_body"), {"thinking": {"type": "disabled"}})
        s = self._s("high")
        cfg = AGENT_O._llm_cfg(s)
        self.assertEqual(cfg["llm"]["max_tokens"], 4000)                # high cap
        self.assertEqual(cfg["llm"].get("reasoning_effort"), "high")
        cfg_rev = AGENT_O._llm_cfg(s, purpose="review")
        self.assertEqual(cfg_rev["llm"]["max_tokens"], 800)

    def test_rate_limit_is_capped_by_the_profile(self):
        s = self._s("low")
        s["agent_o"]["max_llm_calls_per_min"] = 10
        AGENT_O._llm_times.clear()
        now = time.time()
        for _ in range(4):
            AGENT_O._llm_times.append(now)
        self.assertFalse(AGENT_O._can_llm(s))          # low profile allows 4/min
        AGENT_O._llm_times.clear()
        self.assertTrue(AGENT_O._can_llm(s))
        s2 = self._s("high")
        s2["agent_o"]["max_llm_calls_per_min"] = 10
        AGENT_O._llm_times.clear()
        for _ in range(4):
            AGENT_O._llm_times.append(now)
        self.assertTrue(AGENT_O._can_llm(s2))          # high allows 15/min

    def test_budget_hit_blocks_llm_decide_before_any_prompt_is_built(self):
        s = self._s("medium")
        tokens.set_budget({"daily_token_budget": 1000, "daily_usd_budget": 0,
                           "monthly_usd_budget": 0, "on_limit": "quant"})
        s = config.settings()                       # re-read: the budget just changed
        tokens.meter("deepseek", "deepseek-chat", 1500, 0, meta={"kind": "decision"})
        called = {"n": 0}
        real_chat = llm.chat

        def spy(*a, **k):
            called["n"] += 1
            return real_chat(*a, **k)

        llm.chat = spy
        try:
            # ctx={} would explode inside build_prompt — the gate must stop it first
            out = AGENT_O.llm_decide({}, PERSONAS["scalper"], s, {})
        finally:
            llm.chat = real_chat
        self.assertIsNone(out)
        self.assertEqual(called["n"], 0)
        self.assertGreaterEqual(AGENT_O.counters.get("budget_blocks", 0), 1)

    def test_review_positions_stops_when_the_budget_is_hit(self):
        s = self._s("medium")
        tokens.set_budget({"daily_token_budget": 1000, "daily_usd_budget": 0,
                           "monthly_usd_budget": 0, "on_limit": "quant"})
        tokens.meter("deepseek", "deepseek-chat", 1500, 0, meta={"kind": "review"})
        s = config.settings()                       # re-read: the budget just changed
        out = AGENT_O.review_positions(s)
        self.assertTrue(out.get("blocked"))
        self.assertEqual(out["reviews"], 0)

    def test_snapshot_carries_the_token_brief(self):
        s = self._s("low")
        tokens.meter("deepseek", "deepseek-chat", 2000, 200, meta={"kind": "decision"})
        snap = AGENT_O.snapshot()
        self.assertIn("tokens", snap)
        self.assertEqual(snap["tokens"]["profile"], "low")
        self.assertEqual(snap["tokens"]["tokens_today"], 2200)
        self.assertGreater(snap["tokens"]["budget_tokens"], 0)


# ---------------------------------------------------------------------------
class TokenEstimatorTest(_LedgerCase):
    def test_estimate_is_internally_consistent_and_ordered(self):
        e = tokens.estimate(config.settings(), {"persona": "intraday"})
        self.assertEqual(e["persona"], "intraday")
        self.assertGreater(e["calls_per_day"], 0)
        self.assertGreater(e["tokens_per_day"], 0)
        self.assertAlmostEqual(e["tokens_per_day"], e["calls_per_day"] * e["per_call"]["total_tokens"],
                               delta=max(50, 0.001 * e["tokens_per_day"]))
        self.assertAlmostEqual(e["usd_per_month"], e["usd_per_day"] * 30, places=1)
        rows = {r["profile"]: r for r in e["rows"]}
        self.assertIn("low", rows)
        self.assertIn("medium", rows)
        self.assertIn("high", rows)
        self.assertLess(rows["low"]["tokens_per_day"], rows["medium"]["tokens_per_day"])
        self.assertLess(rows["medium"]["tokens_per_day"], rows["high"]["tokens_per_day"])
        self.assertLess(rows["low"]["usd_per_day"], rows["high"]["usd_per_day"])
        self.assertTrue(e["notes"])

    def test_hours_and_price_move_the_result(self):
        import copy
        s = config.settings()
        a = tokens.estimate(s, {"persona": "intraday", "hours_per_day": 4})
        b = tokens.estimate(s, {"persona": "intraday", "hours_per_day": 8})
        self.assertAlmostEqual(b["tokens_per_day"], 2 * a["tokens_per_day"], delta=20)
        c = tokens.estimate(s, {"persona": "intraday", "hours_per_day": 4, "price_in": 2.0, "price_out": 8.0})
        self.assertGreater(c["usd_per_day"], a["usd_per_day"] * 5)

    def test_cadence_overrides_are_honoured(self):
        s = config.settings()
        a = tokens.estimate(s, {"persona": "intraday", "scans_per_hour": 10, "candidates_per_scan": 1,
                                "reviews_per_hour": 0, "hours_per_day": 1})
        self.assertAlmostEqual(a["calls_per_day"], 10, delta=0.5)
        self.assertFalse(a["capped_by_rate_limit"])

    def test_fits_flags_turn_red_when_over_budget(self):
        tokens.apply_profile("low")
        s = config.settings()
        e = tokens.estimate(s, {"persona": "scalper", "hours_per_day": 24, "profile": "low"})
        self.assertIs(e["fits"]["tokens"], False, "fits must be a real False (not 0) or the UI/notes miss it")
        self.assertTrue(any("⚠" in n for n in e["notes"]))

    def test_observed_averages_replace_the_profile_estimates(self):
        for _ in range(4):
            tokens.meter("deepseek", "deepseek-chat", 5000, 500, meta={"kind": "decision"})
            tokens.meter("deepseek", "deepseek-chat", 3000, 200, meta={"kind": "review"})
        e = tokens.estimate(config.settings(), {"persona": "intraday"})
        self.assertTrue(e["assumptions"]["data_source"].startswith("observed"))
        self.assertGreater(e["assumptions"]["prompt_tokens"], 4000)

    def test_no_model_configured_falls_back_to_a_reference_price(self):
        _clean_settings()
        e = tokens.estimate(config.settings(), {"persona": "intraday"})
        self.assertTrue(e.get("reference_model"))
        self.assertEqual(e["model"], "deepseek/deepseek-chat")
        self.assertGreater(e["usd_per_day"], 0)
        self.assertTrue(any("reference model" in n for n in e["notes"]))

    def test_dashboard_payload_is_complete(self):
        d = tokens.dashboard()
        for key in ("profile", "profiles", "effective", "status", "summary", "recent", "prices", "calc", "ledger_file"):
            self.assertIn(key, d)
        self.assertEqual(len([p for p in d["profiles"] if p["key"] in tokens.PROFILE_ORDER]), 3)
        self.assertTrue(any(p["key"] == "deepseek/deepseek-chat" for p in d["prices"]))
        json.dumps(d, default=str)          # must be serialisable for the API


# ---------------------------------------------------------------------------
class _StubLLM(http.server.BaseHTTPRequestHandler):
    """A tiny local 'provider' so llm.chat() can be tested end-to-end offline."""
    mode = "ok"

    def log_message(self, *a):  # keep the test output clean
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
        if self.mode == "fail":
            self.send_response(500)
            self.send_header("Content-Type", "application/json")
            body = b'{"error":{"message":"stub says no"}}'
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.endswith("/messages"):                      # anthropic dialect
            payload = {"content": [{"type": "text", "text": "pong"}], "stop_reason": "end_turn",
                       "usage": {"input_tokens": 321, "output_tokens": 12}}
        elif ":generateContent" in self.path:                     # gemini dialect
            payload = {"candidates": [{"content": {"parts": [{"text": "pong"}]}, "finishReason": "STOP"}],
                       "usageMetadata": {"promptTokenCount": 111, "candidatesTokenCount": 22}}
        else:                                                     # openai-compatible
            payload = {"choices": [{"message": {"content": "pong"}, "finish_reason": "stop"}],
                       "usage": {"prompt_tokens": 1234, "completion_tokens": 56, "total_tokens": 1290}}
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class LlmDialectUsageTest(_LedgerCase):
    """llm.chat() must return + meter real usage for every wire dialect."""

    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _StubLLM)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        super().setUp()
        _StubLLM.mode = "ok"

    def _cfg(self, provider, base, model="stub-model"):
        return {"llm": {"enabled": True, "provider": provider, "model": model, "api_key": "sk-stub",
                        "base_url": base, "max_tokens": 64, "temperature": 0}}

    def test_openai_compatible_usage_is_captured_and_priced(self):
        r = llm.chat(self._cfg("custom", f"http://127.0.0.1:{self.port}/v1"),
                     [{"role": "user", "content": "hello"}], system="be terse",
                     meta={"kind": "decision", "symbol": "Volatility 75 Index"})
        self.assertTrue(r["ok"], r.get("error"))
        self.assertEqual(r["text"], "pong")
        self.assertEqual(r["prompt_tokens"], 1234)
        self.assertEqual(r["completion_tokens"], 56)
        self.assertEqual(r["total_tokens"], 1290)
        self.assertFalse(r["usage_estimated"])
        self.assertGreater(r["cost_usd"], 0)
        sm = tokens.summary()
        self.assertEqual(sm["today"]["total_tokens"], 1290)
        self.assertEqual(sm["by_kind"]["decision"]["calls"], 1)
        self.assertEqual(sm["recent"][0]["symbol"], "Volatility 75 Index")

    def test_anthropic_dialect_usage_is_captured(self):
        # this dialect crashed with UnboundLocalError before 2.1.0 (usage/finish
        # were only defined in the openai branch)
        r = llm.chat(self._cfg("anthropic", f"http://127.0.0.1:{self.port}/v1", "claude-sonnet-4-5-20250929"),
                     [{"role": "user", "content": "hello"}], system="be terse", meta={"kind": "review"})
        self.assertTrue(r["ok"], r.get("error"))
        self.assertEqual(r["text"], "pong")
        self.assertEqual(r["prompt_tokens"], 321)
        self.assertEqual(r["completion_tokens"], 12)
        self.assertFalse(r["usage_estimated"])
        self.assertEqual(r["finish"], "end_turn")
        self.assertGreater(r["cost_usd"], 0)               # 321/1e6*3 + 12/1e6*15

    def test_gemini_dialect_usage_is_captured(self):
        r = llm.chat(self._cfg("gemini", f"http://127.0.0.1:{self.port}/v1beta", "gemini-2.5-flash"),
                     [{"role": "user", "content": "hello"}], system="be terse", meta={"kind": "research"})
        self.assertTrue(r["ok"], r.get("error"))
        self.assertEqual(r["text"], "pong")
        self.assertEqual(r["prompt_tokens"], 111)
        self.assertEqual(r["completion_tokens"], 22)
        self.assertEqual(r["finish"], "STOP")

    def test_provider_error_is_metered_as_a_failed_call_with_zero_tokens(self):
        _StubLLM.mode = "fail"
        r = llm.chat(self._cfg("custom", f"http://127.0.0.1:{self.port}/v1"),
                     [{"role": "user", "content": "hello"}], meta={"kind": "decision"})
        self.assertFalse(r["ok"])
        self.assertIn("HTTP 500", r["error"])
        sm = tokens.summary()
        self.assertEqual(sm["today"]["errors"], 1)
        self.assertEqual(sm["today"]["total_tokens"], 0)
        self.assertEqual(sm["today"]["cost_usd"], 0.0)

    def test_usage_missing_from_reply_is_estimated(self):
        global _StubLLM
        orig = _StubLLM.do_POST

        def no_usage(self):
            body = json.dumps({"choices": [{"message": {"content": "pong"}, "finish_reason": "stop"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        _StubLLM.do_POST = no_usage
        try:
            r = llm.chat(self._cfg("custom", f"http://127.0.0.1:{self.port}/v1"),
                         [{"role": "user", "content": "x" * 400}], system="s" * 400, meta={"kind": "decision"})
        finally:
            _StubLLM.do_POST = orig
        self.assertTrue(r["ok"])
        self.assertTrue(r["usage_estimated"])
        self.assertEqual(r["prompt_tokens"], 201)          # ceil((400 + 400 + "\n") / 4)
        self.assertEqual(tokens.summary()["today"]["estimated_calls"], 1)


# ---------------------------------------------------------------------------
class TokenHttpTest(_LedgerCase):
    @classmethod
    def setUpClass(cls):
        from aytalgo import server as srv
        cls._log_dir = config.LOG_DIR
        cls._tmp_logs = tempfile.mkdtemp(prefix="aytatm_tok_logs_")
        config.LOG_DIR = cls._tmp_logs
        cls.httpd = srv.serve(0, "127.0.0.1")
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        config.LOG_DIR = cls._log_dir

    def _get(self, path):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=10) as r:
            return json.loads(r.read().decode())

    def _post(self, path, body):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}",
                                     data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode())

    def test_get_tokens_dashboard(self):
        d = self._get("/api/tokens")
        self.assertTrue(d["ok"])
        self.assertIn(d["profile"], ("low", "medium", "high", "custom"))
        self.assertIn("status", d)
        self.assertIn("calc", d)

    def test_profile_endpoint_switches_and_persists(self):
        r = self._post("/api/tokens/profile", {"profile": "low"})
        self.assertTrue(r["ok"])
        self.assertEqual(r["effective"]["max_candidates"], 1)
        self.assertEqual(config.settings()["tokens"]["profile"], "low")
        d = self._get("/api/tokens")
        self.assertEqual(d["profile"], "low")
        r = self._post("/api/tokens/profile", {"profile": "custom", "custom": {"max_candidates": 3}})
        self.assertTrue(r["ok"])
        self.assertEqual(r["effective"]["max_candidates"], 3)
        self.assertFalse(self._post("/api/tokens/profile", {"profile": "nope"})["ok"])
        self._post("/api/tokens/profile", {"profile": "medium"})

    def test_budget_endpoint_updates_and_gates(self):
        r = self._post("/api/tokens/budget", {"daily_token_budget": 5000, "daily_usd_budget": 0,
                                              "monthly_usd_budget": 0, "warn_pct": 80, "on_limit": "quant"})
        self.assertTrue(r["ok"])
        self.assertEqual(r["status"]["budget_tokens"], 5000)
        tokens.meter("deepseek", "deepseek-chat", 6000, 0, meta={"kind": "decision"})
        st = self._get("/api/tokens")["status"]
        self.assertEqual(st["state"], "hit")
        self.assertEqual(st["today"]["total_tokens"], 6000)
        self._post("/api/tokens/budget", {"daily_token_budget": 12000000, "daily_usd_budget": 5,
                                          "monthly_usd_budget": 120, "on_limit": "quant"})

    def test_calc_endpoint(self):
        r = self._post("/api/tokens/calc", {"persona": "swing", "profile": "low", "hours_per_day": 6})
        self.assertTrue(r["ok"])
        self.assertEqual(r["persona"], "swing")
        self.assertGreater(r["tokens_per_day"], 0)
        self.assertTrue(any(row["profile"] == "high" for row in r["rows"]))

    def test_price_endpoint_and_reset(self):
        r = self._post("/api/tokens/prices", {"key": "deepseek/deepseek-chat", "in": 1.5, "out": 3.0})
        self.assertTrue(r["ok"])
        self.assertAlmostEqual(tokens.price_for("deepseek", "deepseek-chat")["out"], 3.0)
        self._post("/api/tokens/prices", {"key": "deepseek/deepseek-chat", "remove": True})
        self.assertAlmostEqual(tokens.price_for("deepseek", "deepseek-chat")["out"], 1.10)
        tokens.meter("deepseek", "deepseek-chat", 1000, 100, meta={"kind": "decision"})
        self.assertFalse(self._post("/api/tokens/reset", {})["ok"])      # needs confirm
        r = self._post("/api/tokens/reset", {"confirm": True})
        self.assertTrue(r["ok"])
        self.assertEqual(self._get("/api/tokens")["status"]["today"]["total_tokens"], 0)

    def test_state_carries_the_token_block(self):
        st = self._get("/api/state")
        self.assertIn("tokens", st)
        self.assertIn("token_vault", st)
        self.assertIn("status", st["token_vault"])
        self.assertIn("summary", st["token_vault"])

    def test_llm_chat_meters_without_a_provider(self):
        # no provider → no network, no ledger row, clean error dict
        r = llm.chat({"llm": {"provider": "none"}}, [{"role": "user", "content": "hi"}])
        self.assertFalse(r["ok"])
        self.assertEqual(r["error"], "no provider configured")


if __name__ == "__main__":
    unittest.main(verbosity=2)
