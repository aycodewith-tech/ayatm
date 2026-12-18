"""
agentmode.py — AGENT MODE (2.3.0).  Replaces the removed "Auto" mode.

The old Auto Mode dropped the analyst ensemble on the watchlist and took
whatever the ensemble liked, as often as it liked.  Agent Mode replaces that
with a short, explicit contract:

    1. the trader picks a TRADER TYPE
       scalper · intraday · day trader · swing trader
    2. the desk asks a handful of QUESTIONS (market, entry style, side,
       session, risk appetite, trades per day)
    3. the curator turns those answers into several fully specified
       STRATEGIES — each one a step-gated playbook plus its own risk block
    4. the trader picks ONE.  That strategy is persisted and becomes the hard
       gate: Agent O may only trade a setup that completes every step of it,
       and it is sized with that strategy's risk settings.

Nothing here is random: the curation is a deterministic scoring of the
strategy library against the answers, and the same answers always produce the
same candidates.
"""
from __future__ import annotations

import copy
import time

from . import config, playbook

MODE = "agent_o"

# ---------------------------------------------------------------------------
# 1. the four trader types
# ---------------------------------------------------------------------------
TRADER_TYPES = [
    {"key": "scalper", "label": "Scalper", "icon": "⚡",
     "tagline": "Seconds to minutes · tight stops · many small wins",
     "entry_tf": "M1", "confirm_tf": "M5", "context_tf": "M15",
     "min_rr": 1.5, "cooldown_min": 5, "max_open": 1,
     "trades": [("few", 5), ("moderate", 12), ("many", 25)],
     "risk": [0.25, 0.5, 0.75], "hold": "minutes"},
    {"key": "intraday", "label": "Intraday Trader", "icon": "🕐",
     "tagline": "Minutes to hours · M5 entries · structured pullbacks",
     "entry_tf": "M5", "confirm_tf": "M15", "context_tf": "H1",
     "min_rr": 2.0, "cooldown_min": 20, "max_open": 1,
     "trades": [("few", 3), ("moderate", 8), ("many", 15)],
     "risk": [0.25, 0.5, 0.75], "hold": "hours"},
    {"key": "daytrader", "label": "Day Trader", "icon": "📅",
     "tagline": "A few high-quality trades per day · H1/H4 bias",
     "entry_tf": "M15", "confirm_tf": "H1", "context_tf": "H4",
     "min_rr": 2.5, "cooldown_min": 60, "max_open": 1,
     "trades": [("few", 1), ("moderate", 3), ("many", 5)],
     "risk": [0.25, 0.5, 0.75], "hold": "hours"},
    {"key": "swing", "label": "Swing Trader", "icon": "🌊",
     "tagline": "Days in a trade · H4/D1 bias · big R multiples",
     "entry_tf": "H1", "confirm_tf": "H4", "context_tf": "D1",
     "min_rr": 3.0, "cooldown_min": 240, "max_open": 1,
     "trades": [("few", 1), ("moderate", 2), ("many", 3)],
     "risk": [0.25, 0.5, 0.75], "hold": "days"},
]
TRADER_TYPES_BY_KEY = {t["key"]: t for t in TRADER_TYPES}
TRADER_ORDER = [t["key"] for t in TRADER_TYPES]

# ---------------------------------------------------------------------------
# 2. the interview — a different question set per trader type
# ---------------------------------------------------------------------------
_MARKET_OPTIONS = [
    ["volatility", "Volatility indices (Deriv synthetic)"],
    ["forex", "Forex majors"],
    ["metals", "Gold / metals"],
    ["crypto", "Crypto (BTC/ETH)"],
    ["any", "Anything on my watchlist"],
]
_SIDE_OPTIONS = [
    ["long", "Long only (buy setups)"],
    ["short", "Short only (sell setups)"],
    ["both", "Both directions"],
]
_SESSION_OPTIONS = [
    ["any", "Any time"],
    ["london", "London"],
    ["newyork", "New York"],
    ["london_ny", "London / New York overlap"],
    ["asia", "Asia"],
]
_RISK_OPTIONS = [
    ["conservative", "Conservative — 0.25% per trade"],
    ["standard", "Standard — 0.5% per trade"],
    ["assertive", "Assertive — 0.75% per trade"],
]

_STYLE_OPTIONS = {
    "scalper": [
        ["momentum_burst", "Momentum burst — ride the first expansion candle"],
        ["ema_pullback", "EMA pullback — buy the dip into EMA20 and reject"],
        ["liquidity_sweep", "Stop-hunt reclaim — wick out the lows, then buy"],
        ["breakout_retest", "Break + retest — break structure, enter the retest"],
        ["range_fade", "Range fade — Bollinger exhaustion in a quiet market"],
    ],
    "intraday": [
        ["trend_pullback", "Trend pullback — H1 trend, M15 pullback, M5 confirmation"],
        ["fvg_retest", "FVG retest — imbalance left behind, enter the fill"],
        ["sweep_reclaim", "Sweep & reclaim — liquidity taken, then reversal"],
        ["breakout_retest", "Breakout + retest — structure break then hold"],
        ["ob_retest", "Order-block retest — enter from the origin of the move"],
    ],
    "daytrader": [
        ["htf_continuation", "H4 trend continuation with an H1 pullback"],
        ["h1_fvg_retest", "H1 fair-value gap, entered on the M15 retest"],
        ["sweep_reversal", "Liquidity sweep + change of character"],
        ["range_breakout", "Range break with H1 confirmation"],
        ["ob_retest", "H1 order-block retest"],
    ],
    "swing": [
        ["d1_trend_pullback", "D1 trend, H4 pullback, H1 confirmation"],
        ["h4_fvg_retest", "H4 fair-value gap, entered on the H1 retest"],
        ["level_sweep", "Multi-day level sweep + reversal"],
        ["h4_breakout", "H4 range break with the D1 trend"],
        ["ob_retest", "H4 order-block retest"],
    ],
}


def questions(persona: str) -> list[dict]:
    """The interview for one trader type (JSON-safe, for the dashboard)."""
    p = TRADER_TYPES_BY_KEY.get(persona or "")
    if not p:
        return []
    return [
        {"id": "market", "label": "Which market should the desk focus on?",
         "help": "The strategy is only allowed to trade this universe.",
         "options": [{"id": a, "label": b} for a, b in _MARKET_OPTIONS]},
        {"id": "style", "label": f"How should a {p['label'].lower()} entry trigger?",
         "help": "This is the pattern the step sequence is built around.",
         "options": [{"id": a, "label": b} for a, b in _STYLE_OPTIONS.get(persona, [])]},
        {"id": "sides", "label": "Long, short, or both directions?",
         "help": "Short variants are the mirror image of the long plan.",
         "options": [{"id": a, "label": b} for a, b in _SIDE_OPTIONS]},
        {"id": "session", "label": "Which session should it trade?",
         "help": "A session filter becomes the first step of the playbook.",
         "options": [{"id": a, "label": b} for a, b in _SESSION_OPTIONS]},
        {"id": "risk_appetite", "label": "How much should it risk per trade?",
         "help": "Scales the strategy's own risk block.",
         "options": [{"id": a, "label": b} for a, b in _RISK_OPTIONS]},
        {"id": "trades_per_day", "label": "How many trades per day, at most?",
         "help": "A hard cap — the desk refuses anything above it.",
         "options": [{"id": k, "label": f"{n} trade(s) per day"} for k, n in p["trades"]]},
    ]


def default_answers(persona: str) -> dict:
    return {"market": "any", "style": _STYLE_OPTIONS.get(persona, [["trend_pullback"]])[0][0],
            "sides": "long", "session": "any", "risk_appetite": "standard",
            "trades_per_day": "moderate"}


# ---------------------------------------------------------------------------
# 3. mirror (short-side) mapping for the templates
# ---------------------------------------------------------------------------
_MIRROR = {
    "engulfing_bull": "engulfing_bear", "engulfing_bear": "engulfing_bull",
    "pin_hammer": "pin_shooting_star", "pin_shooting_star": "pin_hammer",
    "strong_bull_close": "strong_bear_close", "strong_bear_close": "strong_bull_close",
    "close_above_prev_high": "close_below_prev_low", "close_below_prev_low": "close_above_prev_high",
    "bull_candle": "bear_candle", "bear_candle": "bull_candle",
    "three_bull_candles": "three_bear_candles", "three_bear_candles": "three_bull_candles",
    "price_above_ema": "price_below_ema", "price_below_ema": "price_above_ema",
    "ema_stack_bull": "ema_stack_bear", "ema_stack_bear": "ema_stack_bull",
    "ema_cross_bull": "ema_cross_bear", "ema_cross_bear": "ema_cross_bull",
    "macd_hist_pos": "macd_hist_neg", "macd_hist_neg": "macd_hist_pos",
    "macd_cross_bull": "macd_cross_bear", "macd_cross_bear": "macd_cross_bull",
    "bb_lower_touch": "bb_upper_touch", "bb_upper_touch": "bb_lower_touch",
    "stoch_oversold": "stoch_overbought", "stoch_overbought": "stoch_oversold",
    "price_above_vwap": "price_below_vwap", "price_below_vwap": "price_above_vwap",
    "fvg_bull_formed": "fvg_bear_formed", "fvg_bear_formed": "fvg_bull_formed",
    "fvg_bull_retest": "fvg_bear_retest", "fvg_bear_retest": "fvg_bull_retest",
    "ob_bull_retest": "ob_bear_retest", "ob_bear_retest": "ob_bull_retest",
    "bos_bull": "bos_bear", "bos_bear": "bos_bull",
    "sweep_bull": "sweep_bear", "sweep_bear": "sweep_bull",
    "support_retest": "resistance_retest", "resistance_retest": "support_retest",
    "premium_zone": "discount_zone", "discount_zone": "premium_zone",
    "reaction_in_discount": "reaction_in_premium", "reaction_in_premium": "reaction_in_discount",
    "breaker_bull_retest": "breaker_bear_retest", "breaker_bear_retest": "breaker_bull_retest",
    "choch_bull": "choch_bear", "choch_bear": "choch_bull",
    "inducement_sweep_bull": "inducement_sweep_bear", "inducement_sweep_bear": "inducement_sweep_bull",
    "trend_up": "trend_down", "trend_down": "trend_up",
    "htf_structure_bull": "htf_structure_bear", "htf_structure_bear": "htf_structure_bull",
    "rsi_below": "rsi_above", "rsi_above": "rsi_below",
}
# oscillators flip their level around 50 when mirrored
_FLIP_LEVEL = {"rsi_below": ("value", 100.0), "rsi_above": ("value", 100.0),
               "stoch_oversold": ("value", 100.0), "stoch_overbought": ("value", 100.0)}


def mirror_steps(steps: list[dict]) -> list[dict]:
    """Turn a long playbook into its short twin (same logic, opposite side)."""
    out = []
    for st in steps:
        st = copy.deepcopy(st)
        cid = st.get("condition")
        new = _MIRROR.get(cid, cid)
        st["condition"] = new
        flip = _FLIP_LEVEL.get(cid)
        if flip:
            key, total = flip
            v = (st.get("params") or {}).get(key)
            if isinstance(v, (int, float)):
                st.setdefault("params", {})[key] = round(total - float(v), 2)
        st["name"] = _rename_side(st.get("name", ""), new)
        out.append(st)
    return out


_SIDE_WORDS = [("bullish", "bearish"), ("Bullish", "Bearish"), ("up", "down"),
               ("above", "below"), ("higher", "lower"), ("support", "resistance"),
               ("discount", "premium"), ("demand", "supply")]


def _rename_side(name: str, mirrored_condition: str) -> str:
    out = name or ""
    low = out.lower()
    if any(w in low for w in ("bullish", "above", "up", "support", "discount", "higher")):
        for a, b in _SIDE_WORDS:
            out = out.replace(a, b)
    return out


# ---------------------------------------------------------------------------
# 4. the strategy library (5 styles per trader type, long form)
# ---------------------------------------------------------------------------
def _s(*items) -> list[dict]:
    """_s(("M15","trend_up",{}), ...) → normalised playbook steps."""
    out = []
    for k, it in enumerate(items):
        tf, cond = it[0], it[1]
        params = dict(it[2]) if len(it) > 2 else {}
        out.append({"id": f"s{k + 1}", "tf": tf, "condition": cond, "params": params,
                    "name": "", "max_bars": 0, "note": ""})
    return out


TEMPLATES: list[dict] = [
    # ---------------------------------------------------------------- SCALPER (M1 / M5 / M15)
    {"id": "scalp_momentum_burst", "persona": "scalper", "style": "momentum_burst",
     "name": "M1 Momentum Burst", "tags": ["momentum", "fast"],
     "summary": "M5 trend up → M1 EMA 9/21 crosses up → a strong M1 expansion candle closes the trade in.",
     "steps": _s(("M5", "trend_up", {}), ("M1", "ema_cross_bull", {"fast": 9, "slow": 21, "within": 3}),
                 ("M1", "strong_bull_close", {"min_body_atr": 0.8, "ema": 0}))},
    {"id": "scalp_ema_pullback", "persona": "scalper", "style": "ema_pullback",
     "name": "M1 EMA-20 Pullback", "tags": ["trend", "pullback"],
     "summary": "M5 trend up → M1 pulls back into EMA20 → bullish engulfing candle above the EMA20.",
     "steps": _s(("M5", "trend_up", {}), ("M1", "pullback_to_ema", {"ema": 20, "max_atr": 0.45}),
                 ("M1", "engulfing_bull", {"ema": 20}))},
    {"id": "scalp_stophunt_reclaim", "persona": "scalper", "style": "liquidity_sweep",
     "name": "M1 Stop-Hunt Reclaim", "tags": ["liquidity", "reversal"],
     "summary": "M15 trend up → M1 sweeps a swing low and reclaims it → close above the previous high.",
     "steps": _s(("M15", "trend_up", {}), ("M1", "sweep_bull", {"within": 3}),
                 ("M1", "close_above_prev_high", {"ema": 0}))},
    {"id": "scalp_break_retest", "persona": "scalper", "style": "breakout_retest",
     "name": "M5 Break → M1 Retest", "tags": ["breakout", "retest"],
     "summary": "M15 ADX trending → M5 breaks structure → M1 pulls back to EMA20 and prints a bullish close.",
     "steps": _s(("M15", "adx_above", {"value": 22}), ("M5", "bos_bull", {"within": 3}),
                 ("M1", "pullback_to_ema", {"ema": 20, "max_atr": 0.6}),
                 ("M1", "bull_candle", {"ema": 20}))},
    {"id": "scalp_range_fade", "persona": "scalper", "style": "range_fade",
     "name": "M1 Bollinger Range Fade", "tags": ["range", "mean-reversion"],
     "summary": "M15 is ranging (ADX < 22) → M1 tags the lower Bollinger band → bullish engulfing reversal.",
     "steps": _s(("M15", "adx_below", {"value": 22}), ("M1", "bb_lower_touch", {"within": 2}),
                 ("M1", "engulfing_bull", {"ema": 0}))},

    # ---------------------------------------------------------------- INTRADAY (M5 / M15 / H1)
    {"id": "intraday_trend_pullback", "persona": "intraday", "style": "trend_pullback",
     "name": "H1 Trend Pullback", "tags": ["trend", "pullback"],
     "summary": "H1 trend up → M15 pulls back into EMA20 → M5 bullish engulfing closes above EMA20.",
     "steps": _s(("H1", "trend_up", {}), ("M15", "pullback_to_ema", {"ema": 20, "max_atr": 0.5}),
                 ("M5", "engulfing_bull", {"ema": 20}))},
    {"id": "intraday_fvg_retest", "persona": "intraday", "style": "fvg_retest",
     "name": "M15 FVG Retest", "tags": ["smc", "imbalance"],
     "summary": "H1 trend up → a bullish FVG prints on M15 → the M5 retest into the gap is the entry.",
     "steps": _s(("H1", "trend_up", {}), ("M15", "fvg_bull_formed", {"min_atr": 0.15, "within": 4}),
                 ("M5", "fvg_bull_retest", {"tolerance_atr": 0.25, "look": 60}))},
    {"id": "intraday_sweep_reclaim", "persona": "intraday", "style": "sweep_reclaim",
     "name": "M15 Sweep & Reclaim", "tags": ["liquidity", "reversal"],
     "summary": "H1 trend up → M15 sweeps a swing low and reclaims → M5 closes above the previous high.",
     "steps": _s(("H1", "trend_up", {}), ("M15", "sweep_bull", {"within": 3}),
                 ("M5", "close_above_prev_high", {"ema": 0}))},
    {"id": "intraday_breakout_retest", "persona": "intraday", "style": "breakout_retest",
     "name": "M15 Breakout + Retest", "tags": ["breakout", "retest"],
     "summary": "H1 trend up and ADX > 22 → M15 breaks structure → M5 retests EMA20 and closes bullish.",
     "steps": _s(("H1", "trend_up", {}), ("H1", "adx_above", {"value": 22}),
                 ("M15", "bos_bull", {"within": 3}),
                 ("M5", "pullback_to_ema", {"ema": 20, "max_atr": 0.6}),
                 ("M5", "bull_candle", {"ema": 20}))},
    {"id": "intraday_ob_retest", "persona": "intraday", "style": "ob_retest",
     "name": "M15 Order-Block Retest", "tags": ["smc", "order-block"],
     "summary": "H1 trend up → M15 returns to a bullish order block → M5 engulfing confirms the hold.",
     "steps": _s(("H1", "trend_up", {}), ("M15", "ob_bull_retest", {"tolerance_atr": 0.25, "look": 60}),
                 ("M5", "engulfing_bull", {"ema": 0}))},

    # ---------------------------------------------------------------- DAY TRADER (M15 / H1 / H4)
    {"id": "day_htf_continuation", "persona": "daytrader", "style": "htf_continuation",
     "name": "H4 Continuation, H1 Pullback", "tags": ["trend", "continuation"],
     "summary": "H4 trend up → H1 pulls back into EMA20 → the M15 engulfing candle confirms the resume.",
     "steps": _s(("H4", "trend_up", {}), ("H1", "pullback_to_ema", {"ema": 20, "max_atr": 0.5}),
                 ("M15", "engulfing_bull", {"ema": 20}))},
    {"id": "day_h1_fvg_retest", "persona": "daytrader", "style": "h1_fvg_retest",
     "name": "H1 FVG → M15 Retest", "tags": ["smc", "imbalance"],
     "summary": "H4 trend up → a bullish FVG prints on H1 → the M15 retest into that gap is the entry.",
     "steps": _s(("H4", "trend_up", {}), ("H1", "fvg_bull_formed", {"min_atr": 0.15, "within": 4}),
                 ("M15", "fvg_bull_retest", {"tolerance_atr": 0.25, "look": 60}))},
    {"id": "day_sweep_reversal", "persona": "daytrader", "style": "sweep_reversal",
     "name": "H4 Sweep + CHoCH", "tags": ["liquidity", "reversal"],
     "summary": "H4 sweeps a major low → H1 prints a bullish change of character → M15 engulfing entry.",
     "steps": _s(("H4", "sweep_bull", {"within": 4}), ("H1", "choch_bull", {"within": 4}),
                 ("M15", "engulfing_bull", {"ema": 0}))},
    {"id": "day_range_breakout", "persona": "daytrader", "style": "range_breakout",
     "name": "H1 Range Break", "tags": ["breakout"],
     "summary": "H4 ADX > 22 → H1 breaks structure → M15 retests EMA20 and closes with a strong body.",
     "steps": _s(("H4", "adx_above", {"value": 22}), ("H1", "bos_bull", {"within": 3}),
                 ("M15", "pullback_to_ema", {"ema": 20, "max_atr": 0.6}),
                 ("M15", "strong_bull_close", {"min_body_atr": 0.6, "ema": 20}))},
    {"id": "day_ob_retest", "persona": "daytrader", "style": "ob_retest",
     "name": "H1 Order-Block Retest", "tags": ["smc", "order-block"],
     "summary": "H4 trend up → H1 returns to a bullish order block → M15 bullish engulfing confirms.",
     "steps": _s(("H4", "trend_up", {}), ("H1", "ob_bull_retest", {"tolerance_atr": 0.25, "look": 60}),
                 ("M15", "engulfing_bull", {"ema": 0}))},

    # ---------------------------------------------------------------- SWING (H1 / H4 / D1)
    {"id": "swing_d1_trend_pullback", "persona": "swing", "style": "d1_trend_pullback",
     "name": "D1 Trend, H4 Pullback", "tags": ["trend", "pullback"],
     "summary": "D1 trend up → H4 pulls back into EMA20 → H1 engulfing closes the entry.",
     "steps": _s(("D1", "trend_up", {}), ("H4", "pullback_to_ema", {"ema": 20, "max_atr": 0.6}),
                 ("H1", "engulfing_bull", {"ema": 20}))},
    {"id": "swing_h4_fvg_retest", "persona": "swing", "style": "h4_fvg_retest",
     "name": "H4 FVG → H1 Retest", "tags": ["smc", "imbalance"],
     "summary": "D1 trend up → a bullish FVG prints on H4 → the H1 retest into that gap is the entry.",
     "steps": _s(("D1", "trend_up", {}), ("H4", "fvg_bull_formed", {"min_atr": 0.15, "within": 4}),
                 ("H1", "fvg_bull_retest", {"tolerance_atr": 0.25, "look": 60}))},
    {"id": "swing_level_sweep", "persona": "swing", "style": "level_sweep",
     "name": "D1 Level Sweep", "tags": ["liquidity", "reversal"],
     "summary": "D1 sweeps a multi-day low → H4 change of character → H1 strong bullish candle.",
     "steps": _s(("D1", "sweep_bull", {"within": 4}), ("H4", "choch_bull", {"within": 4}),
                 ("H1", "strong_bull_close", {"min_body_atr": 0.7, "ema": 0}))},
    {"id": "swing_h4_breakout", "persona": "swing", "style": "h4_breakout",
     "name": "H4 Range Break", "tags": ["breakout"],
     "summary": "D1 trend up → H4 breaks structure → H1 retests EMA20 and closes bullish.",
     "steps": _s(("D1", "trend_up", {}), ("H4", "bos_bull", {"within": 3}),
                 ("H1", "pullback_to_ema", {"ema": 20, "max_atr": 0.6}),
                 ("H1", "bull_candle", {"ema": 20}))},
    {"id": "swing_ob_retest", "persona": "swing", "style": "ob_retest",
     "name": "H4 Order-Block Retest", "tags": ["smc", "order-block"],
     "summary": "D1 trend up → H4 returns to a bullish order block → H1 engulfing confirms the hold.",
     "steps": _s(("D1", "trend_up", {}), ("H4", "ob_bull_retest", {"tolerance_atr": 0.25, "look": 60}),
                 ("H1", "engulfing_bull", {"ema": 0}))},
]
TEMPLATES_BY_ID = {t["id"]: t for t in TEMPLATES}


# ---------------------------------------------------------------------------
# 5. curation
# ---------------------------------------------------------------------------
def _risk_for(trader: dict, answers: dict) -> dict:
    appetite = {"conservative": 0, "standard": 1, "assertive": 2}.get(
        str(answers.get("risk_appetite") or "standard"), 1)
    risk_pct = float(trader.get("risk", [0.25, 0.5, 0.75])[appetite])
    style_mult = {"scalper": 1.0, "intraday": 1.0, "daytrader": 1.0, "swing": 1.0}
    risk_pct = round(min(1.5, risk_pct * style_mult.get(trader["key"], 1.0)), 2)
    per_day = dict(trader.get("trades") or [("moderate", 5)]).get(
        str(answers.get("trades_per_day") or "moderate"), 5)
    per_hour = max(1, int(round(per_day / 6.0))) if per_day else 1
    cooldown = int(trader.get("cooldown_min", 15))
    return {
        "risk_per_trade_pct": risk_pct,
        "max_daily_loss_pct": round(max(1.5, risk_pct * 3.0), 2),
        "max_drawdown_pct": round(max(5.0, risk_pct * 10.0), 1),
        "max_open_trades": int(trader.get("max_open", 1)),
        "max_positions_per_symbol": 1,
        "min_rr": float(trader.get("min_rr", 2.0)),
        "max_trades_per_day": int(per_day),
        "max_trades_per_hour": int(per_hour),
        "cooldown_minutes": cooldown,
        "max_spread_multiple": 0.45,
        "breakeven_at_r": 1.0,
    }


def _score(tpl: dict, answers: dict) -> tuple[float, list[str]]:
    """Deterministic fit score of a template against the interview answers."""
    score, why = 50.0, []
    if str(answers.get("style") or "") == tpl["style"]:
        score += 45.0
        why.append("matches the entry style you picked")
    else:
        score += 8.0
        why.append("alternative entry style")
    tags = set(tpl.get("tags") or [])
    market = str(answers.get("market") or "any")
    if market in ("any", ""):
        score += 10.0
        why.append("works on any liquid symbol")
    elif market in ("volatility", "crypto", "forex") and "range" in tags and market == "volatility":
        score += 6.0
    else:
        score += 12.0
        why.append(f"fits {market} instruments")
    if answers.get("session") not in (None, "", "any"):
        score += 4.0
    if str(answers.get("sides") or "long") in ("both", "short") and "reversal" in tags:
        score += 3.0
    return score, why


def _materialise(tpl: dict, trader: dict, answers: dict, side: str,
                 score: float, why: list[str]) -> dict:
    steps = copy.deepcopy(tpl["steps"])
    for k, st in enumerate(steps):
        st["id"] = f"s{k + 1}"
    session = str(answers.get("session") or "any")
    if session not in ("any", ""):
        steps = [{"id": "s0", "tf": trader["entry_tf"], "condition": "session_in",
                  "params": {"sessions": [session]},
                  "name": f"Only trade in the {session.replace('_', '/')} session",
                  "max_bars": 0, "note": ""}] + steps
    if side == "short":
        steps = mirror_steps(steps)
    for k, st in enumerate(steps):
        st["id"] = f"s{k + 1}"
    pb = playbook.normalise_playbook({
        "id": tpl["id"], "name": tpl["name"],
        "direction": "BUY" if side == "long" else "SELL",
        "entry_tf": trader["entry_tf"],
        "step_expiry_bars": {"M1": 10, "M5": 8, "M15": 8, "M30": 8, "H1": 6, "H4": 6, "D1": 5}.get(
            trader["entry_tf"], 8),
        "sequence_timeout_min": {"scalper": 60, "intraday": 240, "daytrader": 480,
                                 "swing": 2880}.get(trader["key"], 240),
        "invalidate_break": True,
        "sl": {"mode": "atr", "value": 1.5 if trader["key"] in ("scalper", "intraday") else 2.0},
        "steps": steps,
    }, tpl["id"])
    risk = _risk_for(trader, answers)
    name = tpl["name"] + (" (Short)" if side == "short" else "")
    return {
        "id": f"{tpl['id']}_{side}", "template": tpl["id"], "persona": trader["key"],
        "side": side, "name": name, "summary": tpl["summary"],
        "tags": list(tpl.get("tags") or []),
        "why": why, "match_score": round(min(100.0, score), 1),
        "entry_tf": trader["entry_tf"], "confirm_tf": trader["confirm_tf"],
        "context_tf": trader["context_tf"],
        "playbook": pb, "risk": risk,
        "steps_preview": [playbook.step_label(s) for s in pb["steps"]],
        "expected_trades_per_day": risk["max_trades_per_day"],
    }


def curate(persona: str, answers: dict | None = None) -> dict:
    """Turn the interview answers into a short list of concrete strategies."""
    trader = TRADER_TYPES_BY_KEY.get(str(persona or ""))
    if not trader:
        return {"ok": False, "message": f"unknown trader type '{persona}'"}
    ans = default_answers(trader["key"])
    for k, v in (answers or {}).items():
        if v not in (None, ""):
            ans[k] = v
    # validate the answers against the question set (options must exist)
    qs = {q["id"]: [o["id"] for o in q["options"]] for q in questions(trader["key"])}
    for k, allowed in qs.items():
        if k in ans and allowed and ans[k] not in allowed:
            ans[k] = allowed[0]
    scored = []
    for order, tpl in enumerate(TEMPLATES):
        if tpl["persona"] != trader["key"]:
            continue
        sc, why = _score(tpl, ans)
        scored.append((sc, order, tpl, why))
    # best fit first; ties keep the library order (stable + deterministic)
    scored.sort(key=lambda x: (-x[0], x[1]))
    scored = [(sc, tpl, why) for sc, _o, tpl, why in scored]
    sides = [{"long": ["long"], "short": ["short"], "both": ["long", "short"]}.get(
        str(ans.get("sides") or "long"), ["long"])][0]

    cands: list[dict] = []
    seen: set[str] = set()
    for sc, tpl, why in scored:
        if tpl["style"] in seen:
            continue
        seen.add(tpl["style"])
        for side in sides:
            cands.append(_materialise(tpl, trader, ans, side, sc, why))
        if len(seen) >= 3:
            break
    for i, c in enumerate(cands, start=1):
        c["rank"] = i
    return {"ok": True, "persona": trader["key"], "persona_label": trader["label"],
            "answers": ans, "candidates": cands, "curated_at": time.time()}


# ---------------------------------------------------------------------------
# 6. persistence
# ---------------------------------------------------------------------------
def _market_symbols(market: str, limit: int = 12) -> list[str]:
    """Translate the 'market' answer into a symbol universe (empty = watchlist)."""
    m = str(market or "any").lower()
    if m in ("any", ""):
        return []
    try:
        from . import symbols as sym_mod
        rows = sym_mod.CATALOG.list(cat=m, limit=limit) or []
        out = [r["symbol"] for r in rows
               if r.get("tradable", True) and "boom" not in r["symbol"].lower()
               and "crash" not in r["symbol"].lower()] or [r["symbol"] for r in rows]
        if m in ("volatility", "crypto"):
            out = [x for x in out if "boom" not in x.lower() and "crash" not in x.lower()]
        return out[:limit]
    except Exception:
        return []


def save_curation(persona: str, answers: dict, candidates: list[dict]) -> dict:
    """Persist the interview + candidates (used by the dashboard endpoint)."""
    patch = {"agent_mode": {"persona": persona, "answers": answers, "candidates": candidates,
                            "curated_at": time.time(), "interview_done": True,
                            "selected_id": "", "selected": {}}}
    return config.patch_settings(patch)


def select(strategy_id: str) -> dict:
    """Lock in the strategy the trader chose — it becomes the hard gate."""
    s = config.settings()
    am = s.get("agent_mode") or {}
    cands = am.get("candidates") or []
    pick = next((c for c in cands if c.get("id") == strategy_id), None)
    if not pick:
        return {"ok": False, "message": f"no curated strategy with id '{strategy_id}' — "
                                        f"run the interview first"}
    persona = pick.get("persona") or am.get("persona") or "scalper"
    answers = am.get("answers") or {}
    risk = dict(pick.get("risk") or {})
    config.patch_settings({
        "agent_mode": {"selected_id": pick["id"], "selected": pick, "risk": risk,
                       "persona": persona, "interview_done": True,
                       "symbols": _market_symbols(answers.get("market", "any"))},
        "agent_o": {"persona": persona},
    })
    config.mode_journal("agent", {"event": "strategy_selected", "strategy": pick["id"],
                                  "name": pick.get("name"), "persona": persona,
                                  "risk": risk})
    return {"ok": True, "selected": pick, "risk": risk,
            "message": f"{pick.get('name')} is now the Agent Mode strategy"}


def state(s: dict | None = None) -> dict:
    """Everything the Agent Mode pane needs."""
    s = s or config.settings()
    am = s.get("agent_mode") or {}
    persona = am.get("persona") or "scalper"
    cands = am.get("candidates") or []
    return {
        "trader_types": TRADER_TYPES,
        "persona": persona,
        "persona_label": TRADER_TYPES_BY_KEY.get(persona, {}).get("label", persona),
        "questions": questions(persona),
        "answers": am.get("answers") or {},
        "interview_done": bool(am.get("interview_done")),
        "candidates": [{k: v for k, v in c.items() if k != "playbook"} for c in cands],
        "curated_at": am.get("curated_at") or 0,
        "selected_id": am.get("selected_id") or "",
        "selected": {k: v for k, v in (am.get("selected") or {}).items() if k != "playbook"}
                    or (am.get("selected") or {}),
        "risk": config.mode_risk_summary(s, "agent_o"),
        "symbols": am.get("symbols") or [],
        "ready": can_run(s),
    }


# ---------------------------------------------------------------------------
# 7. running it — the selected strategy is the only source of trades
# ---------------------------------------------------------------------------
def playbook_for(s: dict | None = None) -> dict:
    s = s or config.settings()
    sel = (s.get("agent_mode") or {}).get("selected") or {}
    pb = dict(sel.get("playbook") or {})
    pb["id"] = "agent_o"
    pb["name"] = sel.get("name") or "Agent Mode strategy"
    return playbook.normalise_playbook(pb, "agent_o")


def selected_strategy(s: dict | None = None) -> dict:
    s = s or config.settings()
    return (s.get("agent_mode") or {}).get("selected") or {}


def can_run(s: dict | None = None) -> dict:
    s = s or config.settings()
    sel = selected_strategy(s)
    if not sel:
        return {"ok": False, "message": "Agent Mode needs a strategy — answer the questions and "
                                        "pick one of the curated strategies first"}
    pb = playbook_for(s)
    if not [x for x in pb["steps"] if x.get("enabled", True)]:
        return {"ok": False, "message": "the selected strategy has no steps"}
    return {"ok": True, "strategy": sel.get("id"), "name": sel.get("name")}


def scan(s: dict | None = None, max_symbols: int | None = None) -> dict:
    """Run the selected playbook over the Agent Mode symbol universe."""
    s = s or config.settings()
    chk = can_run(s)
    if not chk.get("ok"):
        return {"ok": False, "message": chk["message"], "signals": [], "traces": []}
    pb = playbook_for(s)
    am = s.get("agent_mode") or {}
    wl = [x for x in (am.get("symbols") or []) if x] or \
         [w for w in ((s.get("market") or {}).get("watchlist") or []) if w]
    cap = int(max_symbols or (s.get("market") or {}).get("max_scan_symbols", 24) or 24)
    res = playbook.scan_symbols(pb, wl, mode=MODE, max_symbols=cap, log=True)
    res["strategy"] = selected_strategy(s).get("id")
    return res
