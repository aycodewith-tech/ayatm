"""tests/test_agentmode.py — FIX 2: Auto Mode is gone, Agent Mode replaces it.

The contract the user asked for:

    pick a trader type  →  answer a few questions  →  the desk curates several
    fully-specified strategies  →  the user picks ONE  →  that one becomes the
    hard gate (playbook + its own risk block)

These tests pin:
  * the four trader types exist and each has its own timeframes / risk ladder
  * the interview is per-trader-type and every option is answerable
  * curation is DETERMINISTIC — same answers always give the same candidates
  * the curated strategy is the trader's own (correct persona, correct entry TF)
  * every candidate is a real step-gated playbook with >= 2 steps + a risk block
  * the answers actually drive the result (style match ranks first, risk appetite
    and trades/day land in the risk block, a session answer adds a session step)
  * nothing can run until a strategy is selected, and "auto" is no longer a mode
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

if "AYTATM_DATA_DIR" not in os.environ:
    os.environ["AYTATM_DATA_DIR"] = tempfile.mkdtemp(prefix="aytatm_agentmode_")

from aytalgo import agentmode as am  # noqa: E402
from aytalgo import config, engine, playbook  # noqa: E402


def fresh_settings():
    """A clean settings dict so one test cannot leak into the next."""
    return {
        "agent_mode": {"persona": "", "answers": {}, "candidates": [],
                       "selected_id": "", "selected": {}, "interview_done": False},
        "agent_o": {},
    }


def answers(**over):
    base = {"market": "volatility", "sides": "both", "session": "any",
            "risk_appetite": "standard", "trades_per_day": "moderate"}
    base.update(over)
    return base


# ---------------------------------------------------------------------------
# 1. the trader types
# ---------------------------------------------------------------------------
class TraderTypesTest(unittest.TestCase):
    def test_the_four_trader_types_exist(self):
        self.assertEqual(am.TRADER_ORDER, ["scalper", "intraday", "daytrader", "swing"])

    def test_every_type_declares_a_complete_persona(self):
        for key in am.TRADER_ORDER:
            t = am.TRADER_TYPES_BY_KEY[key]
            for field in ("key", "label", "icon", "tagline", "entry_tf", "confirm_tf",
                          "context_tf", "min_rr", "cooldown_min", "max_open", "trades",
                          "risk", "hold"):
                self.assertIn(field, t, f"{key} is missing {field}")
            self.assertIn(t["entry_tf"], playbook.TIMEFRAMES, f"{key} entry tf invalid")
            self.assertTrue(t["trades"] and t["risk"], f"{key} has no trades/risk ladder")

    def test_the_types_have_genuinely_different_timeframes(self):
        """A scalper must not be a swing trader with a different label."""
        tfs = {am.TRADER_TYPES_BY_KEY[k]["entry_tf"] for k in am.TRADER_ORDER}
        self.assertGreaterEqual(len(tfs), 3, "trader types share the same entry timeframe")

    def test_risk_ladders_are_mild(self):
        """The ladder must never let an 'assertive' user blow the account."""
        for key in am.TRADER_ORDER:
            ladder = am.TRADER_TYPES_BY_KEY[key]["risk"]
            self.assertTrue(all(0 < r <= 1.5 for r in ladder), f"{key} ladder too hot: {ladder}")


# ---------------------------------------------------------------------------
# 2. the interview
# ---------------------------------------------------------------------------
class QuestionsTest(unittest.TestCase):
    def test_every_trader_type_gets_a_six_question_interview(self):
        for key in am.TRADER_ORDER:
            qs = am.questions(key)
            self.assertEqual([q["id"] for q in qs],
                             ["market", "style", "sides", "session",
                              "risk_appetite", "trades_per_day"], key)

    def test_every_question_is_answerable(self):
        for key in am.TRADER_ORDER:
            for q in am.questions(key):
                self.assertTrue(q["options"], f"{key}/{q['id']} has no options")
                for o in q["options"]:
                    self.assertIn("id", o)
                    self.assertIn("label", o)

    def test_the_entry_style_question_is_tailored_to_the_trader_type(self):
        styles = {k: [o["id"] for o in am.questions(k)[1]["options"]]
                  for k in am.TRADER_ORDER}
        for k, v in styles.items():
            self.assertTrue(v, f"{k} has no entry styles")
        self.assertNotEqual(styles["scalper"], styles["swing"])

    def test_an_unknown_trader_type_has_no_interview(self):
        self.assertEqual(am.questions(""), [])
        self.assertEqual(am.questions("day_scalper_9000"), [])

    def test_default_answers_are_themselves_valid(self):
        for key in am.TRADER_ORDER:
            d = am.default_answers(key)
            qs = {q["id"]: [o["id"] for o in q["options"]] for q in am.questions(key)}
            for k, allowed in qs.items():
                self.assertIn(d[k], allowed, f"{key} default {k}={d[k]} is not an option")


# ---------------------------------------------------------------------------
# 3. curation — deterministic, multiple, fully specified
# ---------------------------------------------------------------------------
class CurationTest(unittest.TestCase):
    def _curate(self, persona="scalper", **over):
        ans = answers(**over)
        ans.setdefault("style", am.questions(persona)[1]["options"][0]["id"])
        return am.curate(persona, ans)

    def test_curate_rejects_an_unknown_trader_type(self):
        r = am.curate("nope", {})
        self.assertFalse(r["ok"])
        self.assertIn("unknown trader type", r["message"])

    def test_the_same_answers_always_give_the_same_candidates(self):
        for key in am.TRADER_ORDER:
            a = am.curate(key, answers(style=am.questions(key)[1]["options"][0]["id"]))
            b = am.curate(key, answers(style=am.questions(key)[1]["options"][0]["id"]))
            self.assertEqual([c["id"] for c in a["candidates"]],
                             [c["id"] for c in b["candidates"]], f"{key} curation is not stable")
            self.assertEqual([c["match_score"] for c in a["candidates"]],
                             [c["match_score"] for c in b["candidates"]])

    def test_curation_offers_multiple_strategies_to_choose_from(self):
        for key in am.TRADER_ORDER:
            r = am.curate(key, answers(style=am.questions(key)[1]["options"][0]["id"]))
            self.assertTrue(r["ok"])
            self.assertGreaterEqual(len(r["candidates"]), 2,
                                    f"{key} curator returned too few choices")

    def test_every_candidate_is_a_step_gated_playbook_with_its_own_risk(self):
        for key in am.TRADER_ORDER:
            for style in [o["id"] for o in am.questions(key)[1]["options"]]:
                r = am.curate(key, answers(style=style))
                for c in r["candidates"]:
                    pb = c["playbook"]
                    steps = [s for s in pb["steps"] if s.get("enabled", True)]
                    self.assertGreaterEqual(len(steps), 2,
                                            f"{c['id']} has fewer than 2 active steps")
                    self.assertTrue(pb.get("direction") in ("BUY", "SELL"))
                    self.assertTrue(c.get("risk"), f"{c['id']} has no risk block")
                    self.assertIn("risk_per_trade_pct", c["risk"])
                    self.assertIn("max_trades_per_day", c["risk"])
                    self.assertIn("max_open_trades", c["risk"])

    def test_candidates_are_ordered_by_fit_and_ranked_from_one(self):
        r = am.curate("scalper", answers(style="ema_pullback"))
        scores = [c["match_score"] for c in r["candidates"]]
        self.assertEqual(scores, sorted(scores, reverse=True), "candidates are not ranked by fit")
        self.assertEqual([c["rank"] for c in r["candidates"]],
                         list(range(1, len(r["candidates"]) + 1)))

    def test_the_style_the_user_picked_ranks_first(self):
        for key in am.TRADER_ORDER:
            for style in [o["id"] for o in am.questions(key)[1]["options"]]:
                r = am.curate(key, answers(style=style))
                top = r["candidates"][0]
                self.assertEqual(top.get("template") and
                                 am.TEMPLATES_BY_ID[top["template"]]["style"], style,
                                 f"{key}: picking style {style} did not rank it first")

    def test_every_candidate_belongs_to_the_chosen_trader_type(self):
        for key in am.TRADER_ORDER:
            r = am.curate(key, answers(style=am.questions(key)[1]["options"][0]["id"]))
            for c in r["candidates"]:
                self.assertEqual(c["persona"], key)
                self.assertEqual(c["entry_tf"], am.TRADER_TYPES_BY_KEY[key]["entry_tf"])

    def test_both_sides_curates_long_and_short_variants(self):
        r = am.curate("scalper", answers(style="ema_pullback", sides="both"))
        sides = {c["side"] for c in r["candidates"]}
        self.assertEqual(sides, {"long", "short"})
        directions = {c["playbook"]["direction"] for c in r["candidates"]}
        self.assertEqual(directions, {"BUY", "SELL"})

    def test_long_only_curates_no_short_variant(self):
        r = am.curate("scalper", answers(style="ema_pullback", sides="long"))
        self.assertTrue(all(c["side"] == "long" for c in r["candidates"]))
        self.assertTrue(all(c["playbook"]["direction"] == "BUY" for c in r["candidates"]))

    def test_the_short_variant_really_is_the_mirror(self):
        r = am.curate("scalper", answers(style="ema_pullback", sides="both"))
        longs = [c for c in r["candidates"] if c["side"] == "long"]
        shorts = [c for c in r["candidates"] if c["side"] == "short"]
        self.assertTrue(longs and shorts)
        lp, sp = longs[0]["playbook"], shorts[0]["playbook"]
        self.assertNotEqual([s["condition"] for s in lp["steps"]],
                            [s["condition"] for s in sp["steps"]],
                            "the short plan is a copy of the long plan, not a mirror")

    def test_a_session_answer_becomes_the_first_step(self):
        r = am.curate("intraday", answers(style=am.questions("intraday")[1]["options"][0]["id"],
                                         session="london"))
        pb = r["candidates"][0]["playbook"]
        self.assertEqual(pb["steps"][0]["condition"], "session_in")
        self.assertEqual(pb["steps"][0]["params"]["sessions"], ["london"])

    def test_no_session_answer_adds_no_session_step(self):
        r = am.curate("intraday", answers(style=am.questions("intraday")[1]["options"][0]["id"],
                                         session="any"))
        pb = r["candidates"][0]["playbook"]
        self.assertNotEqual(pb["steps"][0]["condition"], "session_in")

    def test_risk_appetite_moves_the_risk_block(self):
        lo = am.curate("scalper", answers(style="ema_pullback",
                                         risk_appetite="conservative"))["candidates"][0]["risk"]
        hi = am.curate("scalper", answers(style="ema_pullback",
                                         risk_appetite="assertive"))["candidates"][0]["risk"]
        self.assertLess(lo["risk_per_trade_pct"], hi["risk_per_trade_pct"])
        self.assertLessEqual(hi["risk_per_trade_pct"], 1.5, "assertive risk is unbounded")

    def test_trades_per_day_moves_the_caps(self):
        few = am.curate("scalper", answers(style="ema_pullback",
                                           trades_per_day="few"))["candidates"][0]["risk"]
        many = am.curate("scalper", answers(style="ema_pullback",
                                            trades_per_day="many"))["candidates"][0]["risk"]
        self.assertLess(few["max_trades_per_day"], many["max_trades_per_day"])
        self.assertLess(few["max_trades_per_hour"], many["max_trades_per_hour"])

    def test_a_nonsense_answer_falls_back_instead_of_crashing(self):
        r = am.curate("scalper", answers(style="quantum_teleport", market="jupiter",
                                         risk_appetite="yolo", trades_per_day="9999"))
        self.assertTrue(r["ok"])
        self.assertTrue(r["candidates"])


# ---------------------------------------------------------------------------
# 4. choosing one — and it becomes the gate
# ---------------------------------------------------------------------------
class SelectionTest(unittest.TestCase):
    def setUp(self):
        config.save_settings(fresh_settings())

    def test_agent_mode_cannot_run_before_a_strategy_is_chosen(self):
        st = am.can_run(config.settings())
        self.assertFalse(st["ok"])
        self.assertIn("needs a strategy", st["message"])

    def test_selecting_an_unknown_strategy_is_refused(self):
        r = am.select("not_a_real_id")
        self.assertFalse(r["ok"])
        self.assertIn("no curated strategy", r["message"])

    def test_selecting_locks_the_strategy_in_as_the_gate(self):
        res = am.curate("intraday",
                        answers(style=am.questions("intraday")[1]["options"][0]["id"]))
        am.save_curation(res["persona"], res["answers"], res["candidates"])
        pick = res["candidates"][0]

        out = am.select(pick["id"])
        self.assertTrue(out["ok"], out.get("message"))

        s = config.settings()
        self.assertEqual(s["agent_mode"]["selected_id"], pick["id"])
        self.assertEqual(s["agent_o"]["persona"], "intraday")

        st = am.can_run(s)
        self.assertTrue(st["ok"], st.get("message"))

        pb = am.playbook_for(s)
        self.assertEqual(pb["id"], "agent_o")
        self.assertGreaterEqual(len([x for x in pb["steps"] if x.get("enabled", True)]), 2)

    def test_the_selected_strategy_keeps_its_own_risk_block(self):
        res = am.curate("swing",
                        answers(style=am.questions("swing")[1]["options"][0]["id"],
                                risk_appetite="conservative", trades_per_day="few"))
        am.save_curation(res["persona"], res["answers"], res["candidates"])
        pick = res["candidates"][0]
        am.select(pick["id"])
        s = config.settings()
        self.assertEqual(s["agent_mode"]["risk"]["risk_per_trade_pct"],
                         pick["risk"]["risk_per_trade_pct"])
        # and the engine's per-mode risk summary reads the same number
        self.assertEqual(
            config.mode_risk_summary(s, "agent_o")["risk_per_trade_pct"],
            pick["risk"]["risk_per_trade_pct"])

    def test_state_reports_the_persona_interview_and_candidates(self):
        res = am.curate("daytrader",
                        answers(style=am.questions("daytrader")[1]["options"][0]["id"]))
        am.save_curation(res["persona"], res["answers"], res["candidates"])
        st = am.state(config.settings())
        self.assertEqual(st["persona"], "daytrader")
        self.assertTrue(st["interview_done"])
        self.assertEqual(len(st["candidates"]), len(res["candidates"]))
        # the dashboard payload must be JSON-safe: playbooks are only sent on select
        self.assertTrue(all("playbook" not in c for c in st["candidates"]))


# ---------------------------------------------------------------------------
# 5. Auto Mode really is gone
# ---------------------------------------------------------------------------
class AutoModeRemovedTest(unittest.TestCase):
    def test_auto_is_not_an_engine_mode(self):
        self.assertEqual(engine.MODES, ("agent_o", "strategy", "grind"))
        self.assertNotIn("auto", engine.MODES)

    def test_every_mode_has_a_label(self):
        self.assertEqual(engine.MODE_LABEL["agent_o"], "Agent Mode")

    def test_a_start_request_for_auto_is_refused(self):
        out = engine.ENGINE.start("auto")
        self.assertFalse(out["ok"])
        self.assertIn("removed", out["message"].lower())

    def test_the_default_settings_have_no_auto_block(self):
        self.assertNotIn("auto", config.DEFAULT_SETTINGS)


if __name__ == "__main__":
    unittest.main(verbosity=2)
