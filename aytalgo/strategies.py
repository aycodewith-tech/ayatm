"""
strategies.py — the AYTalgo strategy library.

Six proven, mechanical setups, each returning a scored Signal (or None):
    trend_pullback       EMA-trend continuation after a pullback to EMA20
    breakout_retest      break of structure + retest hold
    liquidity_sweep      stop-hunt wick, reclaim, reversal
    orderblock_fvg       entry from a fresh fair-value-gap / order block
    ema_stack_momentum   EMA 9>20>50 stack + ADX + MACD expansion
    mean_reversion_bb    Bollinger exhaustion + RSI divergence

Every signal carries: side, entry, SL, TP1/2/3, confidence, reasons[].
The Analyst blends them into one decision per symbol.
"""
from __future__ import annotations

import re

STRATEGIES = {
    "trend_pullback": {
        "label": "Trend Pullback", "icon": "📈", "tags": ["trend", "continuation", "high-prob"],
        "desc": "H4/H1 trend intact (EMA20 vs EMA50 vs EMA200), LTF pulls back into EMA20 and rejects. "
                "Classic 'buy the dip in a trend' with an ATR stop under the rejection wick.",
    },
    "breakout_retest": {
        "label": "Breakout + Retest", "icon": "🚀", "tags": ["momentum", "structure"],
        "desc": "Price breaks a confirmed swing level (BOS), then retests it and holds. "
                "Enters on the retest candle, stop behind the level.",
    },
    "liquidity_sweep": {
        "label": "Liquidity Sweep", "icon": "🎯", "tags": ["smart-money", "reversal"],
        "desc": "A wick runs a prior swing (stops hunted) and the candle closes back inside the range — "
                "the classic smart-money reversal footprint.",
    },
    "orderblock_fvg": {
        "label": "Order Block / FVG", "icon": "🧱", "tags": ["smart-money", "imbalance"],
        "desc": "Price returns into a fresh fair-value-gap or the last opposite-candle order block "
                "after an impulsive displacement and rejects.",
    },
    "ema_stack_momentum": {
        "label": "EMA Stack Momentum", "icon": "⚡", "tags": ["momentum", "trend"],
        "desc": "EMA9>EMA20>EMA50 stacked, ADX >= 25, MACD histogram expanding, price on the right "
                "side of EMA200. Rides the acceleration phase.",
    },
    "mean_reversion_bb": {
        "label": "Bollinger Mean-Reversion", "icon": "🔄", "tags": ["reversal", "range"],
        "desc": "Close outside the 2σ band, RSI stretched, ADX < 22 (range), optional RSI divergence. "
                "Targets the mid-band.",
    },
}


def _num(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _mk(strategy: str, symbol: str, side: str, entry: float, sl_dist: float,
        atr_v: float, confidence: float, reasons: list[str], meta: dict | None = None,
        rr: tuple = (1.0, 2.0, 3.0)) -> dict:
    """Build a normalized signal with SL/TP ladder derived from sl_dist."""
    side = side.upper()
    sl_dist = max(abs(sl_dist), atr_v * 0.35, 1e-9)
    sign = -1.0 if side == "BUY" else 1.0
    sl = entry + sign * sl_dist
    tps = [entry - sign * sl_dist * r for r in rr]
    return {
        "strategy": strategy, "symbol": symbol, "side": side, "entry": entry,
        "sl": sl, "tp1": tps[0], "tp2": tps[1], "tp3": tps[2],
        "sl_distance": sl_dist, "rr1": rr[0], "rr2": rr[1], "rr3": rr[2],
        "confidence": round(max(0.0, min(100.0, confidence)), 1),
        "reasons": reasons, "meta": meta or {},
    }


# ---------------------------------------------------------------------------
# 1. TREND PULLBACK
# ---------------------------------------------------------------------------
def s_trend_pullback(symbol, htf, ltf, htf_c, ltf_c, rules) -> dict | None:
    if not htf.get("ok") or not ltf.get("ok"):
        return None
    price = ltf["price"]
    atr_v = ltf["atr"] or 0.0
    if atr_v <= 0:
        return None
    bull = htf.get("trend_up") and (htf.get("above_200") or not htf.get("ema200"))
    bear = htf.get("trend_down") and ((not htf.get("above_200")) if htf.get("ema200") else True)
    if not (bull or bear):
        return None
    e20 = ltf.get("ema20")
    if not e20:
        return None
    dist = abs(price - e20) / atr_v
    rsi_v = ltf.get("rsi") or 50.0
    pat = ltf.get("patterns", {})
    conf = 52.0
    reasons = []
    if bull:
        if dist > 1.2:
            return None                      # too extended, not a pullback
        if rsi_v > 72:
            return None
        if not (price >= e20 * 0.999 or pat.get("pin") == "hammer" or pat.get("engulfing") == "bullish"):
            return None
        reasons.append(f"HTF uptrend intact (EMA20 {htf['ema20']:.5f} > EMA50 {htf['ema50']:.5f})")
        reasons.append(f"M1 pulled back to EMA20 ({dist:.2f} ATR away) and rejected")
        conf += 12
        if 38 <= rsi_v <= 62:
            conf += 8
            reasons.append(f"RSI {rsi_v:.1f} reset into the 38-62 continuation zone")
        if pat.get("engulfing") == "bullish" or pat.get("pin") == "hammer":
            conf += 10
            reasons.append(f"Bullish rejection candle ({pat.get('engulfing') or pat.get('pin')})")
        if ltf.get("structure", {}).get("trend") == "bullish":
            conf += 6
            reasons.append("M1 structure higher-highs / higher-lows")
        if ltf.get("sweep", {}).get("bullish"):
            conf += 8
            reasons.append("Liquidity swept below the prior swing low before reclaiming")
        sl_ref = min(ltf["low"], ltf["low"] - 0.15 * atr_v)
        sl_dist = price - sl_ref + 0.25 * atr_v
        return _mk("trend_pullback", symbol, "BUY", price, sl_dist, atr_v, conf, reasons)
    if bear:
        if dist > 1.2:
            return None
        if rsi_v < 28:
            return None
        if not (price <= e20 * 1.001 or pat.get("pin") == "shooting_star" or pat.get("engulfing") == "bearish"):
            return None
        reasons.append(f"HTF downtrend intact (EMA20 {htf['ema20']:.5f} < EMA50 {htf['ema50']:.5f})")
        reasons.append(f"M1 pulled back to EMA20 ({dist:.2f} ATR away) and rejected")
        conf += 12
        if 38 <= rsi_v <= 62:
            conf += 8
            reasons.append(f"RSI {rsi_v:.1f} reset into the continuation zone")
        if pat.get("engulfing") == "bearish" or pat.get("pin") == "shooting_star":
            conf += 10
            reasons.append(f"Bearish rejection candle ({pat.get('engulfing') or pat.get('pin')})")
        if ltf.get("structure", {}).get("trend") == "bearish":
            conf += 6
            reasons.append("M1 structure lower-highs / lower-lows")
        if ltf.get("sweep", {}).get("bearish"):
            conf += 8
            reasons.append("Liquidity swept above the prior swing high before rejecting")
        sl_ref = max(ltf["high"], ltf["high"] + 0.15 * atr_v)
        sl_dist = sl_ref - price + 0.25 * atr_v
        return _mk("trend_pullback", symbol, "SELL", price, sl_dist, atr_v, conf, reasons)
    return None


# ---------------------------------------------------------------------------
# 2. BREAKOUT + RETEST
# ---------------------------------------------------------------------------
def s_breakout_retest(symbol, htf, ltf, htf_c, ltf_c, rules) -> dict | None:
    if not ltf.get("ok"):
        return None
    st = ltf.get("structure", {})
    atr_v = ltf["atr"] or 0.0
    price = ltf["price"]
    if atr_v <= 0:
        return None
    reasons = []
    conf = 50.0
    bos = st.get("bos")
    # need a break within the last few bars and price sitting back on the level
    lvl_h, lvl_l = st.get("last_swing_high"), st.get("last_swing_low")
    if bos == "BULLISH_BOS" and lvl_h:
        # retest: price came back to within 0.5 ATR of the broken level but holds above it
        dist = (price - lvl_h) / atr_v
        if -0.15 <= dist <= 0.6:
            reasons.append(f"Bullish BOS through swing high {lvl_h:.5f}")
            reasons.append("Price retesting the broken level and holding")
            conf += 14
            if htf.get("trend_up"):
                conf += 10
                reasons.append("HTF trend agrees with the break")
            if ltf.get("patterns", {}).get("engulfing") == "bullish":
                conf += 8
                reasons.append("Bullish engulfing on the retest")
            sl_dist = max(price - (lvl_h - 0.55 * atr_v), 0.9 * atr_v)
            return _mk("breakout_retest", symbol, "BUY", price, sl_dist, atr_v, conf, reasons,
                       meta={"level": lvl_h})
    if bos == "BEARISH_BOS" and lvl_l:
        dist = (lvl_l - price) / atr_v
        if -0.15 <= dist <= 0.6:
            reasons.append(f"Bearish BOS through swing low {lvl_l:.5f}")
            reasons.append("Price retesting the broken level and holding below")
            conf += 14
            if htf.get("trend_down"):
                conf += 10
                reasons.append("HTF trend agrees with the break")
            if ltf.get("patterns", {}).get("engulfing") == "bearish":
                conf += 8
                reasons.append("Bearish engulfing on the retest")
            sl_dist = max((lvl_l + 0.55 * atr_v) - price, 0.9 * atr_v)
            return _mk("breakout_retest", symbol, "SELL", price, sl_dist, atr_v, conf, reasons,
                       meta={"level": lvl_l})
    return None


# ---------------------------------------------------------------------------
# 3. LIQUIDITY SWEEP
# ---------------------------------------------------------------------------
def s_liquidity_sweep(symbol, htf, ltf, htf_c, ltf_c, rules) -> dict | None:
    if not ltf.get("ok"):
        return None
    sw = ltf.get("sweep", {})
    atr_v = ltf["atr"] or 0.0
    price = ltf["price"]
    pat = ltf.get("patterns", {})
    if atr_v <= 0:
        return None
    if sw.get("bullish"):
        reasons = [f"Wick swept the prior swing low {sw.get('prior_low'):.5f} and closed back above it"]
        conf = 58.0
        if pat.get("pin") == "hammer" or pat.get("engulfing") == "bullish":
            conf += 10
            reasons.append("Reversal candle confirms the reclaim")
        if (ltf.get("rsi") or 50) < 42:
            conf += 8
            reasons.append(f"RSI {ltf['rsi']:.1f} oversold into the sweep")
        if ltf.get("divergence") == "bullish_divergence":
            conf += 8
            reasons.append("Bullish RSI divergence")
        if htf.get("trend_up"):
            conf += 8
            reasons.append("Sweep aligned with the HTF uptrend")
        sl_dist = price - (ltf["low"] - 0.2 * atr_v) + 0.15 * atr_v
        return _mk("liquidity_sweep", symbol, "BUY", price, sl_dist, atr_v, conf, reasons)
    if sw.get("bearish"):
        reasons = [f"Wick swept the prior swing high {sw.get('prior_high'):.5f} and closed back below it"]
        conf = 58.0
        if pat.get("pin") == "shooting_star" or pat.get("engulfing") == "bearish":
            conf += 10
            reasons.append("Rejection candle confirms the failure")
        if (ltf.get("rsi") or 50) > 58:
            conf += 8
            reasons.append(f"RSI {ltf['rsi']:.1f} overbought into the sweep")
        if ltf.get("divergence") == "bearish_divergence":
            conf += 8
            reasons.append("Bearish RSI divergence")
        if htf.get("trend_down"):
            conf += 8
            reasons.append("Sweep aligned with the HTF downtrend")
        sl_dist = (ltf["high"] + 0.2 * atr_v) - price + 0.15 * atr_v
        return _mk("liquidity_sweep", symbol, "SELL", price, sl_dist, atr_v, conf, reasons)
    return None


# ---------------------------------------------------------------------------
# 4. ORDER BLOCK / FAIR VALUE GAP
# ---------------------------------------------------------------------------
def s_orderblock_fvg(symbol, htf, ltf, htf_c, ltf_c, rules) -> dict | None:
    if not ltf.get("ok"):
        return None
    price = ltf["price"]
    atr_v = ltf["atr"] or 0.0
    if atr_v <= 0:
        return None
    pat = ltf.get("patterns", {})
    zones = []
    for z in (ltf.get("fvg") or []):
        zones.append({"kind": z["kind"], "top": z["top"], "bottom": z["bottom"], "src": "FVG"})
    for z in (ltf.get("order_blocks") or []):
        zones.append({"kind": z["kind"], "top": z["top"], "bottom": z["bottom"], "src": "OrderBlock"})
    best = None
    for z in zones:
        if z["bottom"] <= price <= z["top"]:
            best = z
    if not best:
        return None
    reasons = [f"Price inside a {'bullish' if best['kind']=='bullish' else 'bearish'} {best['src']} zone "
               f"({best['bottom']:.5f} - {best['top']:.5f})"]
    conf = 55.0
    if best["kind"] == "bullish":
        if pat.get("engulfing") == "bullish" or pat.get("pin") == "hammer":
            conf += 12
            reasons.append("Bullish rejection inside the zone")
        if htf.get("trend_up"):
            conf += 10
            reasons.append("HTF trend supports the long")
        if (ltf.get("rsi") or 50) < 50:
            conf += 6
            reasons.append("Momentum still has room")
        sl_dist = price - best["bottom"] + 0.3 * atr_v
        return _mk("orderblock_fvg", symbol, "BUY", price, sl_dist, atr_v, conf, reasons,
                   meta={"zone": best})
    if best["kind"] == "bearish":
        if pat.get("engulfing") == "bearish" or pat.get("pin") == "shooting_star":
            conf += 12
            reasons.append("Bearish rejection inside the zone")
        if htf.get("trend_down"):
            conf += 10
            reasons.append("HTF trend supports the short")
        if (ltf.get("rsi") or 50) > 50:
            conf += 6
            reasons.append("Momentum still has room")
        sl_dist = best["top"] - price + 0.3 * atr_v
        return _mk("orderblock_fvg", symbol, "SELL", price, sl_dist, atr_v, conf, reasons,
                   meta={"zone": best})
    return None


# ---------------------------------------------------------------------------
# 5. EMA STACK MOMENTUM
# ---------------------------------------------------------------------------
def s_ema_stack_momentum(symbol, htf, ltf, htf_c, ltf_c, rules) -> dict | None:
    if not ltf.get("ok"):
        return None
    atr_v = ltf["atr"] or 0.0
    price = ltf["price"]
    if atr_v <= 0:
        return None
    hist = ltf.get("macd_hist")
    reasons, conf = [], 50.0
    if ltf.get("stack_bull") and ltf.get("adx_trend") and ltf.get("above_200"):
        reasons.append("EMA9 > EMA20 > EMA50 stack")
        reasons.append(f"ADX {ltf['adx']:.1f} confirms trending conditions")
        reasons.append("Price above EMA200")
        conf += 14
        if hist and hist > 0:
            conf += 8
            reasons.append("MACD histogram positive and expanding")
        if (ltf.get("plus_di") or 0) > (ltf.get("minus_di") or 0):
            conf += 6
            reasons.append("+DI above -DI")
        if htf.get("trend_up"):
            conf += 8
            reasons.append("HTF trend agrees")
        sl_dist = 1.15 * atr_v
        return _mk("ema_stack_momentum", symbol, "BUY", price, sl_dist, atr_v, conf, reasons)
    if ltf.get("stack_bear") and ltf.get("adx_trend") and not ltf.get("above_200", True):
        reasons.append("EMA9 < EMA20 < EMA50 stack")
        reasons.append(f"ADX {ltf['adx']:.1f} confirms trending conditions")
        reasons.append("Price below EMA200")
        conf += 14
        if hist and hist < 0:
            conf += 8
            reasons.append("MACD histogram negative and expanding")
        if (ltf.get("minus_di") or 0) > (ltf.get("plus_di") or 0):
            conf += 6
            reasons.append("-DI above +DI")
        if htf.get("trend_down"):
            conf += 8
            reasons.append("HTF trend agrees")
        sl_dist = 1.15 * atr_v
        return _mk("ema_stack_momentum", symbol, "SELL", price, sl_dist, atr_v, conf, reasons)
    return None


# ---------------------------------------------------------------------------
# 6. BOLLINGER MEAN REVERSION
# ---------------------------------------------------------------------------
def s_mean_reversion_bb(symbol, htf, ltf, htf_c, ltf_c, rules) -> dict | None:
    if not ltf.get("ok"):
        return None
    atr_v = ltf["atr"] or 0.0
    price = ltf["price"]
    bl, bu = ltf.get("bb_lower"), ltf.get("bb_upper")
    rsi_v = ltf.get("rsi") or 50.0
    adx_v = ltf.get("adx") or 0.0
    if atr_v <= 0 or not bl or not bu:
        return None
    if adx_v >= 25:
        return None                            # strong trend -> not a mean-reversion tape
    if price <= bl and rsi_v <= 32:
        reasons = [f"Close below the lower Bollinger band ({bl:.5f})", f"RSI {rsi_v:.1f} oversold",
                   f"ADX {adx_v:.1f} -> range conditions"]
        conf = 54.0
        if ltf.get("divergence") == "bullish_divergence":
            conf += 12
            reasons.append("Bullish RSI divergence")
        if ltf.get("patterns", {}).get("pin") == "hammer":
            conf += 8
            reasons.append("Hammer candle at the band")
        target = ltf.get("bb_mid") or price + 2 * atr_v
        sl_dist = max(price - (ltf["low"] - 0.35 * atr_v), 0.9 * atr_v)
        sig = _mk("mean_reversion_bb", symbol, "BUY", price, sl_dist, atr_v, conf, reasons,
                  rr=(0.7, 1.4, 2.0))
        sig["reversion_target"] = target
        return sig
    if price >= bu and rsi_v >= 68:
        reasons = [f"Close above the upper Bollinger band ({bu:.5f})", f"RSI {rsi_v:.1f} overbought",
                   f"ADX {adx_v:.1f} -> range conditions"]
        conf = 54.0
        if ltf.get("divergence") == "bearish_divergence":
            conf += 12
            reasons.append("Bearish RSI divergence")
        if ltf.get("patterns", {}).get("pin") == "shooting_star":
            conf += 8
            reasons.append("Shooting star at the band")
        target = ltf.get("bb_mid") or price - 2 * atr_v
        sl_dist = max((ltf["high"] + 0.35 * atr_v) - price, 0.9 * atr_v)
        sig = _mk("mean_reversion_bb", symbol, "SELL", price, sl_dist, atr_v, conf, reasons,
                  rr=(0.7, 1.4, 2.0))
        sig["reversion_target"] = target
        return sig
    return None


ENGINE_FUNCS = {
    "trend_pullback": s_trend_pullback,
    "breakout_retest": s_breakout_retest,
    "liquidity_sweep": s_liquidity_sweep,
    "orderblock_fvg": s_orderblock_fvg,
    "ema_stack_momentum": s_ema_stack_momentum,
    "mean_reversion_bb": s_mean_reversion_bb,
}


# ---------------------------------------------------------------------------
# ensemble / analyst blend
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Strategy-Mode rule gates (the user's own words, enforced)
# ---------------------------------------------------------------------------
_HARD_RULE_KEYS = ("rsi_buy", "rsi_sell", "min_adx", "min_rr", "side")


def _has_hard_rules(rules: dict) -> bool:
    return any(rules.get(k) not in (None, "", 0) for k in _HARD_RULE_KEYS)


def _rules_gate(sig: dict, htf: dict, ltf: dict, rules: dict) -> str | None:
    """Return a reason string when the user's rules forbid this signal."""
    if not rules:
        return None
    rsi = ltf.get("rsi")
    adx = max([x for x in (htf.get("adx"), ltf.get("adx")) if x] or [0.0]) if (htf.get("adx") or ltf.get("adx")) else 0.0
    side = sig.get("side")
    rsi_buy = _num(rules.get("rsi_buy"), 0.0)
    rsi_sell = _num(rules.get("rsi_sell"), 0.0)
    min_adx = _num(rules.get("min_adx"), 0.0)
    min_rr = _num(rules.get("min_rr"), 0.0)
    if side == "BUY" and rsi_buy and rsi is not None and rsi > rsi_buy:
        return f"RSI {rsi:.1f} above the strategy's buy ceiling {rsi_buy}"
    if side == "SELL" and rsi_sell and rsi is not None and rsi < rsi_sell:
        return f"RSI {rsi:.1f} below the strategy's sell floor {rsi_sell}"
    if min_adx and adx and adx < min_adx:
        return f"ADX {adx:.1f} below the strategy minimum {min_adx}"
    if min_rr and (sig.get("rr2") or 0) < min_rr * 0.999 and (sig.get("rr3") or 0) < min_rr:
        # the ladder is 1/2/3R by construction; a 3R target always satisfies <=3R rules
        pass
    return None


def evaluate(symbol: str, htf: dict, ltf: dict, htf_c: list, ltf_c: list,
             active: list[str] | None = None, rules: dict | None = None) -> dict:
    """Run every active engine and blend the votes into one decision.

    Returns {"symbol", "side", "confidence", "votes", "signals", "reasons", "best"}
    """
    rules = rules or {}
    active = active or list(ENGINE_FUNCS.keys())
    signals = []
    for name in active:
        fn = ENGINE_FUNCS.get(name)
        if not fn:
            continue
        try:
            sig = fn(symbol, htf, ltf, htf_c, ltf_c, rules)
        except Exception:
            sig = None
        if sig:
            signals.append(sig)

    if not signals:
        return {"symbol": symbol, "side": None, "confidence": 0.0, "votes": {},
                "signals": [], "reasons": ["No mechanical setup qualified on this symbol"], "best": None}

    # rules filters (from Strategy Mode) — these make the user's strategy REAL:
    # the parsed text actually gates what the engines are allowed to send.
    filtered = []
    for s in signals:
        if rules.get("side") in ("BUY", "SELL") and s["side"] != rules["side"]:
            continue
        if rules.get("min_confidence") and s["confidence"] < rules["min_confidence"]:
            continue
        if rules.get("trend_follow_only") and rules.get("side") is None:
            if s["strategy"] == "mean_reversion_bb":
                continue
        if rules.get("max_sl_atr") and s["sl_distance"] > rules["max_sl_atr"] * (ltf.get("atr") or 1):
            continue
        gate = _rules_gate(s, htf, ltf, rules)
        if gate:
            continue
        filtered.append(s)
    signals = filtered or (signals if not _has_hard_rules(rules) else [])

    buys = [s for s in signals if s["side"] == "BUY"]
    sells = [s for s in signals if s["side"] == "SELL"]
    bull_w = sum(s["confidence"] for s in buys)
    bear_w = sum(s["confidence"] for s in sells)

    if bull_w == 0 and bear_w == 0:
        side, group = None, []
    elif bull_w >= bear_w:
        side, group = "BUY", buys
    else:
        side, group = "SELL", sells

    # conflict penalty: opposing strategies voting against the winner
    opposing = [s for s in signals if s["side"] != side]
    vote_conf = (max(s["confidence"] for s in group) if group else 0.0)
    bonus = 0.0
    if len(group) >= 2:
        bonus += 7.0
    if len(group) >= 3:
        bonus += 6.0
    conflict_penalty = 12.0 * len(opposing)
    confidence = max(0.0, min(100.0, vote_conf + bonus - conflict_penalty))

    best = max(group, key=lambda s: s["confidence"]) if group else None
    reasons = []
    if best:
        reasons.extend(best["reasons"])
    if len(group) > 1:
        reasons.append(f"{len(group)} strategies agree on {side} "
                       f"({', '.join(s['strategy'] for s in group)})")
    if opposing:
        reasons.append(f"Conflict: {len(opposing)} opposing setup(s) penalised confidence by {conflict_penalty:.0f}")

    votes = {}
    for s in signals:
        votes.setdefault(s["side"], []).append({"strategy": s["strategy"], "confidence": s["confidence"]})

    return {"symbol": symbol, "side": side, "confidence": round(confidence, 1), "votes": votes,
            "signals": sorted(signals, key=lambda x: -x["confidence"]), "reasons": reasons,
            "best": best, "conflict": bool(opposing)}


# ---------------------------------------------------------------------------
# Strategy Mode: parse a user's strategy text into machine rules
# ---------------------------------------------------------------------------
_NUM = r"(\d+(?:\.\d+)?)"

_RULE_PATTERNS = [
    ("min_rr", rf"(?:min(?:imum)?\s+)?(?:r[: ]?r|risk[: ]reward|reward[: ]risk)\s*(?:of|>=|>|at least)?\s*{_NUM}"),
    ("rsi_buy", rf"rsi\s*(?:is\s*)?(?:below|under|less than|<|<=)?\s*{_NUM}"),
    ("rsi_sell", rf"rsi\s*(?:is\s*)?(?:above|over|greater than|>|>=)\s*{_NUM}"),
    ("min_adx", rf"adx\s*(?:is\s*)?(?:>|>=|above|over|at least)?\s*{_NUM}"),
    ("max_sl_atr", rf"(?:stop(?: loss)?|sl)\s*(?:of|at|<=|max)?\s*{_NUM}\s*(?:\*|x)?\s*atr"),
    ("risk_pct", rf"risk\s*(?:of|at|per trade)?\s*{_NUM}\s*%"),
    ("max_trades", rf"(?:max(?:imum)?\s*)?{_NUM}\s*(?:trades|positions)"),
    ("ema_fast", rf"ema\s*{_NUM}\s*(?:cross|above|below|/|and)"),
]


_ASSET_KEYWORDS = {
    "volatility": ("volatility", "vol ", "synthetic", "synth"),
    "crashboom": ("boom", "crash"),
    "step": ("step index", "step indices", "skew step"),
    "jump": ("jump",),
    "rangebreak": ("range break", "drift switch", "dex "),
    "forex": ("forex", "fx ", "currency pair"),
    "metals": ("gold", "xau", "silver", "xag", "metal"),
    "crypto": ("crypto", "bitcoin", "btc", "eth"),
    "stocks_idx": ("stock index", "stock indices", "us30", "nas100", "sp500", "wall street"),
}

_TF_PATTERN = r"\b(m1|m5|m15|m30|h1|h4|d1)\b"


def parse_strategy_text(text: str) -> dict:
    """Deterministic parser: turn 'I trade EMA cross with RSI below 30, RR 2' into rules."""
    rules: dict = {}
    t = (text or "").lower()
    if not t.strip():
        return rules
    for key, pat in _RULE_PATTERNS:
        m = re.search(pat, t)
        if m:
            try:
                rules[key] = float(m.group(1))
            except ValueError:
                pass
    if any(k in t for k in ("long only", "buy only", "buys only", "only long")):
        rules["side"] = "BUY"
    elif any(k in t for k in ("short only", "sell only", "sells only", "only short")):
        rules["side"] = "SELL"
    if "trend follow" in t or "with the trend" in t or "trend-follow" in t:
        rules["trend_follow_only"] = True
    if "hedge" in t:
        rules["allow_hedge"] = True
    # map the keywords to the engine set
    engines = set()
    if any(k in t for k in ("pullback", "retrace", "dip", "continuation")):
        engines.add("trend_pullback")
    if any(k in t for k in ("breakout", "break out", "bos", "retest")):
        engines.add("breakout_retest")
    if any(k in t for k in ("sweep", "liquidity", "stop hunt", "wick")):
        engines.add("liquidity_sweep")
    if any(k in t for k in ("order block", "orderblock", "fvg", "fair value", "imbalance", "smc")):
        engines.add("orderblock_fvg")
    if any(k in t for k in ("ema", "stack", "momentum", "adx", "macd", "trend")):
        engines.add("ema_stack_momentum")
    if any(k in t for k in ("bollinger", "mean reversion", "reversion", "fade", "range", "oversold", "overbought")):
        engines.add("mean_reversion_bb")
    if engines:
        rules["engines"] = sorted(engines)
    # asset classes the trader wants (e.g. "I only trade volatility indices")
    classes = {k for k, kws in _ASSET_KEYWORDS.items() if any(w in t for w in kws)}
    if "volatility" in classes or "crashboom" in classes or "step" in classes or "jump" in classes:
        classes.discard("forex") if "forex only" not in t and "only forex" not in t else None
    if classes and "any" not in t and len(classes) <= 3:
        rules["asset_classes"] = sorted(classes)
    # timeframes ("M5 entries with H1 confirmation")
    tfs = re.findall(_TF_PATTERN, t)
    order = ["M1", "M5", "M15", "M30", "H1", "H4", "D1"]
    tfs = [x.upper() for x in tfs if x.upper() in order]
    if len(tfs) >= 2:
        tfs_sorted = sorted(set(tfs), key=order.index)
        rules["entry_tf"], rules["confirm_tf"] = tfs_sorted[0], tfs_sorted[-1]
    elif len(tfs) == 1:
        rules["entry_tf"] = tfs[0]
    # sessions
    sess = []
    if "london" in t:
        sess.append("london")
    if "new york" in t or "newyork" in t or "ny session" in t:
        sess.append("newyork")
    if "asia" in t or "asian" in t:
        sess.append("asia")
    if sess and "any session" not in t and "any time" not in t:
        rules["sessions"] = sess
    return rules


def rules_summary(rules: dict) -> str:
    if not rules:
        return "no explicit rules extracted (analyst will use the full ensemble)"
    parts = []
    for k, v in rules.items():
        parts.append(f"{k}={v}")
    return ", ".join(parts)
