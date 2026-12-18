"""
grindlib.py — the Grind Mode strategy library (2.3.0).

Grind Mode used to run the same free-form ensemble as everything else: the
"strategy" was whatever the analyst liked that minute.  2.3.0 gives Grind Mode a
library of 20 complete, mechanically defined strategies.  The trader:

    * browses the 20 strategies,
    * BACK-TESTS any of them on their own broker data (playbook replay, no
      look-ahead, stop-first fills),
    * picks ONE — and Grind Mode trades nothing but that strategy, sized with the
      grind risk block, logged in data/grind_journal.jsonl.

Every strategy is a step-gated playbook (see playbook.py), so "no step aligned"
always means "no trade".
"""
from __future__ import annotations

import math
import time

from . import config, playbook, risk
from .mt5link import TF_SECONDS


# ---------------------------------------------------------------------------
# helpers to declare a strategy compactly
# ---------------------------------------------------------------------------
def _s(*items) -> list[dict]:
    out = []
    for k, it in enumerate(items):
        tf, cond = it[0], it[1]
        params = dict(it[2]) if len(it) > 2 else {}
        out.append({"id": f"s{k + 1}", "tf": tf, "condition": cond, "params": params,
                    "name": "", "max_bars": 0, "note": ""})
    return out


def _strat(sid, name, blurb, tags, entry_tf, steps, tp_rr=1.5, sl=1.5,
           expiry=8, timeout=120, speed="medium"):
    return {
        "id": sid, "name": name, "blurb": blurb, "tags": list(tags),
        "entry_tf": entry_tf, "tp_rr": float(tp_rr), "sl_atr": float(sl),
        "step_expiry_bars": int(expiry), "sequence_timeout_min": int(timeout),
        "speed": speed, "steps": steps,
    }


# ---------------------------------------------------------------------------
# THE 20 STRATEGIES
# ---------------------------------------------------------------------------
GRIND_STRATEGIES: list[dict] = [
    _strat("grind_volatility_surge", "Volatility Surge",
           "M5 trend up → M1 EMA 9/21 crosses up → a strong M1 expansion candle closes it in. "
           "Built for the Deriv volatility indices: fast, frequent, tight.",
           ["momentum", "synthetic", "fast"], "M1",
           _s(("M5", "trend_up", {}),
              ("M1", "ema_cross_bull", {"fast": 9, "slow": 21, "within": 3}),
              ("M1", "strong_bull_close", {"min_body_atr": 0.8, "ema": 0})),
           tp_rr=1.5, sl=1.2, expiry=8, timeout=90, speed="fast"),

    _strat("grind_trend_pullback", "Trend Pullback (EMA20)",
           "M15 trend up → M1 pulls back into the EMA20 → bullish engulfing candle above the EMA.",
           ["trend", "pullback"], "M1",
           _s(("M15", "trend_up", {}),
              ("M1", "pullback_to_ema", {"ema": 20, "max_atr": 0.45}),
              ("M1", "engulfing_bull", {"ema": 20})),
           tp_rr=1.5, sl=1.5),

    _strat("grind_breakout_bos", "Break of Structure",
           "M15 ADX trending → M5 breaks structure → M1 retests EMA20 and closes bullish.",
           ["breakout", "structure"], "M1",
           _s(("M15", "adx_above", {"value": 22}),
              ("M5", "bos_bull", {"within": 3}),
              ("M1", "pullback_to_ema", {"ema": 20, "max_atr": 0.6}),
              ("M1", "bull_candle", {"ema": 20})),
           tp_rr=1.6, sl=1.5),

    _strat("grind_liquidity_sweep", "Stop-Hunt Reclaim",
           "M5 sweeps a swing low (stops hunted) and reclaims → M1 closes above the previous high.",
           ["liquidity", "reversal"], "M1",
           _s(("M15", "trend_up", {}),
              ("M5", "sweep_bull", {"within": 3}),
              ("M1", "close_above_prev_high", {"ema": 0})),
           tp_rr=1.5, sl=1.4),

    _strat("grind_fvg_retest", "FVG Retest",
           "M15 prints a bullish fair-value gap after displacement → the M5 retest into the gap is the entry.",
           ["smc", "imbalance"], "M5",
           _s(("H1", "trend_up", {}),
              ("M15", "fvg_bull_formed", {"min_atr": 0.15, "within": 4}),
              ("M5", "fvg_bull_retest", {"tolerance_atr": 0.25, "look": 60})),
           tp_rr=1.8, sl=1.4),

    _strat("grind_orderblock_retest", "Order-Block Retest",
           "M15 returns to the last bullish order block → M5 engulfing candle confirms the hold.",
           ["smc", "order-block"], "M5",
           _s(("H1", "trend_up", {}),
              ("M15", "ob_bull_retest", {"tolerance_atr": 0.25, "look": 60}),
              ("M5", "engulfing_bull", {"ema": 0})),
           tp_rr=1.8, sl=1.5),

    _strat("grind_ema_stack_momentum", "EMA Stack Momentum",
           "M5 EMA 9 > 20 > 50 stacked → M1 MACD crosses up → close takes out the previous high.",
           ["momentum", "trend"], "M1",
           _s(("M5", "ema_stack_bull", {"fast": 9, "mid": 20, "slow": 50}),
              ("M1", "macd_cross_bull", {"within": 3}),
              ("M1", "close_above_prev_high", {"ema": 20})),
           tp_rr=1.6, sl=1.4),

    _strat("grind_bollinger_fade", "Bollinger Range Fade",
           "M15 is ranging (ADX < 22) → M1 tags the lower Bollinger band → bullish engulfing reversal.",
           ["range", "mean-reversion"], "M1",
           _s(("M15", "adx_below", {"value": 22}),
              ("M1", "bb_lower_touch", {"within": 2}),
              ("M1", "engulfing_bull", {"ema": 0})),
           tp_rr=1.3, sl=1.4),

    _strat("grind_session_open", "London/NY Open Momentum",
           "Only inside the London/New York overlap: M15 trend up → M1 strong expansion candle.",
           ["session", "momentum"], "M1",
           _s(("M1", "session_in", {"sessions": ["london_ny"]}),
              ("M15", "trend_up", {}),
              ("M1", "strong_bull_close", {"min_body_atr": 1.0, "ema": 20})),
           tp_rr=1.6, sl=1.4),

    _strat("grind_engulf_fvg", "H1 Engulf → M15 FVG Retest",
           "The classic multi-timeframe plan: H1 bullish engulfing above the 20 EMA → a 15m FVG "
           "forms after that close → entry on the 15m retest of the gap.",
           ["multi-tf", "smc", "engulfing"], "M15",
           _s(("H1", "engulfing_bull", {"ema": 20}),
              ("M15", "fvg_bull_formed", {"min_atr": 0.15, "within": 3}),
              ("M15", "fvg_bull_retest", {"tolerance_atr": 0.25, "look": 60})),
           tp_rr=2.0, sl=1.5, expiry=12, timeout=240, speed="slow"),

    _strat("grind_rsi_reversal", "RSI Exhaustion Bounce",
           "M15 RSI drops under 30 → M5 prints a bullish engulfing candle → trade the snap-back.",
           ["reversal", "oscillator"], "M5",
           _s(("H1", "trend_up", {}),
              ("M15", "rsi_below", {"value": 30, "period": 14}),
              ("M5", "engulfing_bull", {"ema": 0})),
           tp_rr=1.5, sl=1.5),

    _strat("grind_inside_bar_break", "Inside-Bar Breakout",
           "M15 prints an inside bar → M5 closes above the previous high → M1 continues.",
           ["breakout", "candle"], "M5",
           _s(("M15", "inside_bar", {}),
              ("M5", "close_above_prev_high", {"ema": 20}),
              ("M1", "bull_candle", {"ema": 20})),
           tp_rr=1.5, sl=1.4),

    _strat("grind_macd_momentum", "MACD Momentum",
           "M15 MACD histogram positive → M5 EMA 9/21 crosses up → close takes out the prior high.",
           ["momentum", "indicator"], "M5",
           _s(("M15", "macd_hist_pos", {}),
              ("M5", "ema_cross_bull", {"fast": 9, "slow": 21, "within": 3}),
              ("M5", "close_above_prev_high", {"ema": 20})),
           tp_rr=1.7, sl=1.5),

    _strat("grind_choch_reversal", "Sweep + Change of Character",
           "M15 sweeps a low → M5 prints a bullish CHoCH → M1 engulfing confirms the reversal.",
           ["smc", "reversal"], "M1",
           _s(("M15", "sweep_bull", {"within": 4}),
              ("M5", "choch_bull", {"within": 4}),
              ("M1", "engulfing_bull", {"ema": 0})),
           tp_rr=1.8, sl=1.5),

    _strat("grind_breaker_retest", "Breaker-Block Retest",
           "A bearish order block was broken to the upside → M15 retests it as support → M5 engulfing entry.",
           ["smc", "breaker"], "M5",
           _s(("H1", "trend_up", {}),
              ("M15", "breaker_bull_retest", {"tolerance_atr": 0.25, "look": 80}),
              ("M5", "engulfing_bull", {"ema": 0})),
           tp_rr=1.9, sl=1.5),

    _strat("grind_discount_pd_array", "Discount PD Array",
           "H1 trend up → price reacts inside the discount half of the H1 dealing range → M5 engulfing entry.",
           ["pd-array", "smc"], "M5",
           _s(("H1", "trend_up", {}),
              ("M15", "reaction_in_discount", {"look": 60, "level": 50}),
              ("M5", "engulfing_bull", {"ema": 20})),
           tp_rr=1.9, sl=1.6),

    _strat("grind_vwap_reclaim", "VWAP Reclaim",
           "M5 holds above the session VWAP → M1 pulls back into EMA20 → bullish close resumes.",
           ["vwap", "intraday"], "M1",
           _s(("M15", "price_above_vwap", {}),
              ("M5", "price_above_vwap", {}),
              ("M1", "pullback_to_ema", {"ema": 20, "max_atr": 0.5}),
              ("M1", "bull_candle", {"ema": 20})),
           tp_rr=1.4, sl=1.3),

    _strat("grind_atr_expansion", "ATR Expansion Breakout",
           "Volatility is expanding (ATR% above the floor) → M15 breaks structure → M1 strong close follows through.",
           ["volatility", "breakout"], "M1",
           _s(("M5", "atr_above_pct", {"pct": 0.05}),
              ("M15", "bos_bull", {"within": 3}),
              ("M1", "strong_bull_close", {"min_body_atr": 0.8, "ema": 20})),
           tp_rr=1.7, sl=1.5),

    _strat("grind_resistance_reject", "Resistance Rejection (Short)",
           "SHORT: H1 trend down → M15 retests resistance → M5 shooting star rejects the level.",
           ["short", "reversal"], "M5",
           _s(("H1", "trend_down", {}),
              ("M15", "resistance_retest", {"tolerance_atr": 0.3}),
              ("M5", "pin_shooting_star", {"ema": 20})),
           tp_rr=1.6, sl=1.5),

    _strat("grind_double_trend_confluence", "H4 + H1 Confluence (Short)",
           "SHORT: H4 and H1 both trend down → M15 pulls back into EMA20 → M5 bearish engulfing entry.",
           ["short", "multi-tf", "trend"], "M5",
           _s(("H4", "trend_down", {}),
              ("H1", "trend_down", {}),
              ("M15", "pullback_to_ema", {"ema": 20, "max_atr": 0.5}),
              ("M5", "engulfing_bear", {"ema": 20})),
           tp_rr=2.0, sl=1.6),
]
GRIND_BY_ID = {s["id"]: s for s in GRIND_STRATEGIES}


# ---------------------------------------------------------------------------
# playbook / config glue
# ---------------------------------------------------------------------------
def playbook_for_strategy(sid: str) -> dict:
    st = GRIND_BY_ID.get(str(sid or ""))
    if not st:
        return playbook.normalise_playbook({"id": "grind", "name": "no strategy", "steps": []}, "grind")
    pb = {
        "id": f"grind:{st['id']}", "name": f"Grind · {st['name']}",
        "direction": "BOTH", "entry_tf": st["entry_tf"],
        "step_expiry_bars": st["step_expiry_bars"],
        "sequence_timeout_min": st["sequence_timeout_min"],
        "invalidate_break": True,
        "sl": {"mode": "atr", "value": st["sl_atr"]},
        "steps": st["steps"],
    }
    return playbook.normalise_playbook(pb, "grind")


def playbook_for(s: dict | None = None) -> dict:
    """The playbook Grind Mode is allowed to trade right now."""
    s = s or config.settings()
    sid = ((s.get("grind") or {}).get("strategy_id") or "")
    return playbook_for_strategy(sid)


def selected(s: dict | None = None) -> dict | None:
    s = s or config.settings()
    return GRIND_BY_ID.get(((s.get("grind") or {}).get("strategy_id") or ""))


def catalog(s: dict | None = None) -> list[dict]:
    """Every Grind strategy with its last backtest (for the dashboard)."""
    s = s or config.settings()
    g = s.get("grind") or {}
    bts = g.get("backtests") or {}
    chosen = g.get("strategy_id") or ""
    out = []
    for st in GRIND_STRATEGIES:
        pb = playbook_for_strategy(st["id"])
        row = dict(st)
        row.pop("steps", None)
        row["steps_preview"] = [playbook.step_label(x) for x in pb["steps"]]
        row["step_count"] = len(pb["steps"])
        row["backtest"] = bts.get(st["id"]) or {}
        row["selected"] = (st["id"] == chosen)
        out.append(row)
    return out


def select(sid: str) -> dict:
    st = GRIND_BY_ID.get(str(sid or ""))
    if not st:
        return {"ok": False, "message": f"unknown Grind strategy '{sid}'"}
    config.patch_settings({"grind": {"strategy_id": st["id"], "target_rr": st["tp_rr"]}})
    config.mode_journal("grind", {"event": "strategy_selected", "strategy": st["id"],
                                  "name": st["name"], "target_rr": st["tp_rr"]})
    return {"ok": True, "strategy_id": st["id"], "name": st["name"],
            "message": f"Grind Mode will trade only '{st['name']}'"}


def can_run(s: dict | None = None) -> dict:
    s = s or config.settings()
    g = s.get("grind") or {}
    st = GRIND_BY_ID.get(g.get("strategy_id") or "")
    if not st:
        return {"ok": False, "message": "pick one of the Grind strategies before starting"}
    if g.get("require_backtest"):
        bt = (g.get("backtests") or {}).get(st["id"]) or {}
        if not bt:
            return {"ok": False, "message": f"'{st['name']}' has not been back-tested yet "
                                            f"(grind.require_backtest is on)"}
        min_trades = int(g.get("min_backtest_trades") or 0)
        min_pf = float(g.get("min_backtest_pf") or 0.0)
        if bt.get("trades", 0) < min_trades:
            return {"ok": False, "message": f"backtest too thin: {bt.get('trades', 0)} trades "
                                            f"< {min_trades}"}
        if float(bt.get("profit_factor") or 0.0) < min_pf:
            return {"ok": False, "message": f"backtest profit factor {bt.get('profit_factor')} "
                                            f"< {min_pf}"}
    return {"ok": True, "strategy_id": st["id"], "name": st["name"]}


# ---------------------------------------------------------------------------
# backtesting a Grind strategy (no look-ahead, stop-first fills)
# ---------------------------------------------------------------------------
def _candles_for(pb: dict, symbol: str, bars: int, feed) -> dict[str, list[dict]]:
    base_tf = pb.get("entry_tf") or "M15"
    base_sec = TF_SECONDS.get(base_tf, 900)
    out = {}
    for tf in playbook.required_timeframes(pb):
        sec = TF_SECONDS.get(tf, 900)
        need = bars if sec >= base_sec else int(bars * base_sec / sec) + 50
        need = int(min(3000, max(120, need)))
        out[tf] = feed(symbol, tf, need)
    return out


def backtest_strategy(sid: str, symbol: str, bars: int = 1200, tp_rr: float | None = None,
                      risk_pct: float = 1.0, start_equity: float = 10000.0,
                      spread: float | None = None, feed=None, price_fn=None) -> dict:
    """Replay one Grind strategy on the broker's history and return honest stats."""
    from .agents import FEED
    from .mt5link import LINK
    st = GRIND_BY_ID.get(str(sid or ""))
    if not st:
        return {"ok": False, "error": f"unknown strategy '{sid}'"}
    feed = feed or FEED.candles
    price_fn = price_fn or FEED.price
    pb = playbook_for_strategy(sid)
    try:
        candles = _candles_for(pb, symbol, int(bars), feed)
    except Exception as exc:
        return {"ok": False, "error": f"could not load candles: {exc}"}
    base = candles.get(pb["entry_tf"]) or []
    if len(base) < 140:
        return {"ok": False, "error": f"not enough {pb['entry_tf']} candles ({len(base)})"}
    replay = playbook.backtest(pb, symbol, candles, warmup=60)
    if not replay.get("ok"):
        return {"ok": False, "error": replay.get("error", "backtest failed")}
    signals = replay.get("signals") or []

    if spread is None:
        try:
            px = price_fn(symbol) or {}
            spread = max(0.0, float(px.get("ask") or 0) - float(px.get("bid") or 0))
        except Exception:
            spread = 0.0
    if not spread:
        spread = max(base[-1]["close"] * 0.00002, 1e-9)

    rr = float(tp_rr or st["tp_rr"] or 1.5)
    equity = float(start_equity)
    peak, max_dd = equity, 0.0
    trades = []
    open_until = -1
    for sig in signals:
        bi = int(sig["bar"])
        if bi <= open_until:
            continue                                   # one trade at a time
        side = sig["side"]
        entry = float(sig["entry"]) + (spread / 2.0 if side == "BUY" else -spread / 2.0)
        sl_dist = abs(float(sig["sl"]) - float(sig["entry"]))
        if sl_dist <= 0 or sl_dist < 1.5 * spread:
            continue
        sl = entry - sl_dist if side == "BUY" else entry + sl_dist
        tp = entry + sl_dist * rr if side == "BUY" else entry - sl_dist * rr
        result, exit_px, exit_i = "OPEN", None, len(base) - 1
        for j in range(bi + 1, len(base)):
            bar = base[j]
            hi, lo = float(bar["high"]), float(bar["low"])
            hit_sl = lo <= sl if side == "BUY" else hi >= sl
            hit_tp = hi >= tp if side == "BUY" else lo <= tp
            if hit_sl or hit_tp:
                result = "SL" if hit_sl else "TP"        # conservative: stop first
                exit_px = sl if hit_sl else tp
                exit_i = j
                break
        if exit_px is None:
            exit_px = float(base[-1]["close"])
            result = "OPEN"
        r_mult = ((exit_px - entry) if side == "BUY" else (entry - exit_px)) / sl_dist
        risk_amount = equity * float(risk_pct) / 100.0
        pnl = risk_amount * r_mult
        equity += pnl
        peak = max(peak, equity)
        max_dd = max(max_dd, ((peak - equity) / peak * 100.0) if peak else 0.0)
        trades.append({"entry_i": bi, "exit_i": exit_i, "entry_time": sig.get("time"),
                       "side": side, "entry": round(entry, 8), "sl": round(sl, 8),
                       "tp": round(tp, 8), "exit": round(exit_px, 8), "result": result,
                       "r": round(r_mult, 2), "pnl": round(pnl, 2),
                       "equity_after": round(equity, 2)})
        open_until = exit_i

    wins = [t for t in trades if t["pnl"] > 0]
    losses = [t for t in trades if t["pnl"] <= 0]
    gw = sum(t["pnl"] for t in wins)
    gl = abs(sum(t["pnl"] for t in losses))
    rs = [t["r"] for t in trades]
    bars_span = max(1, len(base) - 60)
    days = bars_span * TF_SECONDS.get(pb["entry_tf"], 900) / 86400.0
    return {
        "ok": True, "strategy_id": sid, "strategy": st["name"], "symbol": symbol,
        "entry_tf": pb["entry_tf"], "bars": len(base), "tp_rr": rr,
        "from": base[0].get("time"), "to": base[-1].get("time"),
        "signals": len(signals), "trades": len(trades),
        "wins": len(wins), "losses": len(losses),
        "win_rate": round(100.0 * len(wins) / len(trades), 1) if trades else 0.0,
        "profit_factor": round(gw / gl, 2) if gl > 0 else (round(gw, 2) if gw else 0.0),
        "expectancy_r": round(sum(rs) / len(rs), 2) if rs else 0.0,
        "net_pnl": round(equity - start_equity, 2),
        "return_pct": round((equity - start_equity) / start_equity * 100.0, 2),
        "max_drawdown_pct": round(max_dd, 2),
        "trades_per_day": round(len(trades) / days, 2) if days > 0 else 0.0,
        "avg_r": round(sum(rs) / len(rs), 2) if rs else 0.0,
        "best_r": round(max(rs), 2) if rs else 0.0,
        "worst_r": round(min(rs), 2) if rs else 0.0,
        "equity_curve": [{"i": t["exit_i"], "eq": t["equity_after"]} for t in trades][-200:],
        "trade_log": trades[-60:],
        "risk_pct": risk_pct, "start_equity": start_equity,
        "elapsed_s": 0.0, "ts": time.time(),
    }


def run_backtest(sid: str, symbol: str, bars: int = 1200, tp_rr: float | None = None,
                 risk_pct: float | None = None) -> dict:
    """Backtest + persist the result so the picker can show it."""
    s = config.settings()
    t0 = time.time()
    res = backtest_strategy(sid, symbol, bars=bars, tp_rr=tp_rr,
                            risk_pct=float(risk_pct or (s.get("grind") or {}).get(
                                "risk_per_trade_pct", 1.0) or 1.0))
    res["elapsed_s"] = round(time.time() - t0, 2)
    if res.get("ok"):
        config.patch_settings({"grind": {"backtests": {sid: {
            k: res[k] for k in ("strategy_id", "strategy", "symbol", "entry_tf", "bars", "trades",
                                "wins", "losses", "win_rate", "profit_factor", "expectancy_r",
                                "net_pnl", "return_pct", "max_drawdown_pct", "trades_per_day",
                                "tp_rr", "from", "to", "ts") if k in res}}}})
        config.mode_journal("grind", {"event": "backtest", "strategy": sid, "symbol": symbol,
                                      "trades": res.get("trades"), "win_rate": res.get("win_rate"),
                                      "profit_factor": res.get("profit_factor"),
                                      "return_pct": res.get("return_pct")})
    return res


def state(s: dict | None = None) -> dict:
    s = s or config.settings()
    g = s.get("grind") or {}
    chosen = GRIND_BY_ID.get(g.get("strategy_id") or "")
    return {"strategies": catalog(s), "count": len(GRIND_STRATEGIES),
            "strategy_id": g.get("strategy_id") or "",
            "selected": {"id": chosen["id"], "name": chosen["name"], "blurb": chosen["blurb"],
                         "tp_rr": chosen["tp_rr"], "entry_tf": chosen["entry_tf"],
                         "steps": [playbook.step_label(x) for x in playbook_for(s)["steps"]]}
                        if chosen else {},
            "risk": config.mode_risk_summary(s, "grind"),
            "ready": can_run(s)}
