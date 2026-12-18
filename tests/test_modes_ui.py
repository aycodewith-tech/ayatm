"""tests/test_modes_ui.py — wiring between index.html and modes.js.

Why this file exists
--------------------
The 2.3.0 backend was fine while the Strategy Mode pane did nothing: the JS
rendered controls whose events were never observed. The specific defect was a
step card that listened to `input` only — a <select> (timeframe, condition,
dropdown params) fires `change`, so the pick was silently dropped and the
trader reported "i cant set the timeframe, there is no place to input the
steps strategy".

These tests are static on purpose (no browser, no network): they fail the
moment a control exists in one file and its handler, or its container id,
stops existing in the other. That is exactly the failure the user hit.
"""
from __future__ import annotations

import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
WEB = os.path.join(ROOT, "aytalgo", "web")


def _read(name):
    with open(os.path.join(WEB, name), encoding="utf-8") as fh:
        return fh.read()


class StrategyModeWiringTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = _read("index.html")
        cls.js = _read("modes.js")

    # -- the controls the trader uses ------------------------------------
    def test_pane_has_every_container_modes_js_renders_into(self):
        """Every #id modes.js queries for Strategy Mode must exist in index.html."""
        # ids modes.js itself creates (so they legitimately are not in index.html)
        created = {"strat-steps"} | set(re.findall(r'id="([a-z0-9\-]+)"', self.js))
        wanted = set(re.findall(r"q\(['\"]#([a-z0-9\-]+)", self.js))
        wanted |= set(re.findall(r"qa\(['\"]#([a-z0-9\-]+)", self.js))
        missing = sorted(w for w in wanted
                         if w not in created and f'id="{w}"' not in self.html)
        self.assertEqual(missing, [],
                         "modes.js renders into ids index.html does not contain: "
                         f"{missing} — the pane would come up empty")

    def test_there_is_a_place_to_add_and_save_steps(self):
        for needed in ('id="strat-add"', 'id="strat-save"', 'id="strat-steps"',
                       'id="strat-steps-empty"', 'id="strat-chain"'):
            self.assertIn(needed, self.html, f"missing {needed} in index.html")
        self.assertIn("strat-add", self.js, "the ➕ Add step button is never bound")
        self.assertIn("/api/strategy/save", self.js, "steps are never saved to the backend")

    def test_entry_timeframe_is_settable(self):
        """The playbook-level entry timeframe: select in the meta form, read + sent."""
        self.assertIn("entry_tf", self.js)
        self.assertIn('id="strat-meta-form"', self.html,
                      "no container for the entry-timeframe / direction / SL settings")
        self.assertIn('id="strat-meta-save"', self.html)
        # it must be a <select> populated from the backend's timeframe list
        self.assertRegex(self.js, r"<select data-pbk=\"entry_tf\">")
        self.assertIn("ST.tfs", self.js, "timeframes must come from /api/strategy/state")

    def test_each_step_carries_its_own_timeframe_and_condition(self):
        self.assertRegex(self.js, r'<select data-k="tf">',
                         "step card lost its Timeframe dropdown")
        self.assertRegex(self.js, r'<select data-k="condition">',
                         "step card lost its Condition dropdown")
        # the TF list is built from the backend's timeframes, not hard-coded empty
        self.assertIn("ST.tfs.map", self.js)

    # -- the regression that broke it ------------------------------------
    def test_step_card_listens_to_change_not_only_input(self):
        """A <select> fires `change`. Listening to `input` alone drops the pick.

        This is the exact 2.3.1 defect: the timeframe/condition selects appeared
        to do nothing because the listener never saw their event.
        """
        self.assertIn("card.addEventListener('input'", self.js,
                      "text fields need the `input` event")
        self.assertIn("card.addEventListener('change'", self.js,
                      "selects fire `change` — without it timeframe/params are "
                      "silently dropped (the reported bug)")

    def test_meta_form_selects_are_read_back(self):
        """readMeta() must read the selects the meta form renders."""
        self.assertIn("function readMeta", self.js)
        for key in ("entry_tf", "direction", "sl_mode", "sl_value"):
            self.assertIn(f"v('{key}')", self.js, f"readMeta never reads {key}")
        self.assertRegex(self.js, r'<select data-pbk="direction">')
        self.assertRegex(self.js, r'<select data-pbk="sl_mode">')

    # -- unsaved typing must survive an unrelated refresh ----------------
    def test_meta_and_risk_forms_mark_themselves_dirty(self):
        """Saving one form must never wipe what is typed in the other.

        2.3.2 bug: only step cards set ST.dirty, so a refresh that followed the
        risk-block save re-rendered the settings form from disk and reverted a
        half-typed strategy name / direction to the old value.
        """
        self.assertIn("riskDirty", self.js,
                      "the risk block needs its own unsaved-edit flag")
        # typing in the settings form marks the steps+settings dirty
        self.assertRegex(self.js, r"mf\.addEventListener\('input', markMeta\)")
        self.assertRegex(self.js, r"mf\.addEventListener\('change', markMeta\)")
        # typing in the risk form marks the risk block dirty
        self.assertRegex(self.js, r"rf\.addEventListener\('input', markRisk\)")
        self.assertRegex(self.js, r"rf\.addEventListener\('change', markRisk\)")

    def test_refresh_guards_each_form_separately(self):
        """The risk form is only re-rendered when it has no unsaved edits."""
        self.assertIn("if (!ST.riskDirty) renderRiskForm('#strat-risk-form', ST.risk)", self.js)
        # and saving the risk block clears only its own flag
        self.assertIn("ST.riskDirty = false", self.js)

    # -- the mode keeps its own risk block + journal ---------------------
    def test_risk_and_journal_are_separate_for_strategy_mode(self):
        self.assertIn('id="strat-risk-form"', self.html)
        self.assertIn('id="strat-risk-save"', self.html)
        # risk goes through /api/strategy/save with a {risk} key (server.py
        # do_strategy_save) — not a separate endpoint
        self.assertIn("function saveStrategyRisk", self.js)
        self.assertRegex(self.js, r"req\('/api/strategy/save', \{ risk \}\)")
        self.assertIn("readRiskForm('#strat-risk-form')", self.js)
        self.assertIn('id="strat-journal"', self.html)
        self.assertIn('id="strat-journal-empty"', self.html)
        self.assertIn("renderJournal('#strat-journal'", self.js)

    # -- all three panes surface a failed load ---------------------------
    def test_modes_js_is_actually_loaded_by_the_page(self):
        self.assertIn('<script src="/modes.js"></script>', self.html)


class CustomConditionWiringTest(unittest.TestCase):
    """2.4.0 — the trader can write their OWN condition for a step.

    The condition dropdown used to be a closed list. These static checks fail
    the moment the dashboard stops being able to show, edit or send a rule.
    """

    @classmethod
    def setUpClass(cls):
        cls.html = _read("index.html")
        cls.js = _read("modes.js")
        cls.css = _read("styles.css")

    def test_the_catalogue_carries_the_custom_condition(self):
        import sys
        sys.path.insert(0, ROOT)
        os.environ.setdefault("AYTATM_DATA_DIR", "/tmp/aytatm_modesui_probe")
        from aytalgo import playbook as pb
        cats = {c["id"]: c for c in pb.catalog()}
        self.assertIn("custom", cats, "the condition list has no custom entry")
        prm = cats["custom"]["params"][0]
        self.assertEqual(prm["type"], "text",
                         "the custom rule must be a text parameter, not a number")

    def test_modes_js_renders_a_text_parameter_as_a_text_input(self):
        """Before 2.4.0 paramInputs() only knew select / multi / number."""
        self.assertRegex(self.js, r"if \(p\.type === 'text'\)",
                         "paramInputs() has no text branch — a rule could not be typed")
        self.assertIn('type="text" data-param=', self.js)
        self.assertIn("p.maxlen", self.js, "the rule length cap is not sent to the input")
        self.assertIn("p.hint", self.js, "the example rule is not shown as a placeholder")

    def test_a_step_can_be_created_straight_from_the_custom_rule(self):
        """params are cloned from the catalogue entry, so expr starts empty."""
        self.assertIn("(c.params || []).forEach(p => { params[p.name] = p.default; })", self.js)
        self.assertRegex(self.js, r"st\.params = \{\};\s*\n?\s*\(c && c\.params \|\| \[\]\)")

    def test_the_live_chain_shows_the_rule_itself(self):
        self.assertIn("st.condition === 'custom'", self.js)
        self.assertIn("'Custom: ' + expr", self.js)

    def test_the_direction_caveat_is_surfaced_to_the_trader(self):
        """A custom rule has no built-in side — the pane must say so."""
        self.assertIn('id="strat-custom-dir-warn"', self.html,
                      "no slot for the direction warning")
        self.assertIn("#strat-custom-dir-warn", self.js)
        self.assertIn("would default to SHORT", self.js)
        self.assertIn("Custom condition", self.html,
                      "the Entry-steps card never mentions the custom condition")

    def test_the_help_can_use_line_breaks(self):
        self.assertIn("white-space:pre-line", self.css)


if __name__ == "__main__":
    unittest.main(verbosity=2)
