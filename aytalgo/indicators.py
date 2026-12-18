"""
indicators.py — pure-python technical analysis core for AYTalgo.

No numpy / pandas: the same code runs on macOS and Windows with zero deps.
All functions take candles in ASCENDING time order:
    [{"time","open","high","low","close","volume"}, ...]
"""
from __future__ import annotations

import math


# ---------------------------------------------------------------------------
# primitive series helpers
# ---------------------------------------------------------------------------
def closes(candles): return [float(c["close"]) for c in candles]
def highs(candles): return [float(c["high"]) for c in candles]
def lows(candles): return [float(c["low"]) for c in candles]
def opens(candles): return [float(c["open"]) for c in candles]
def vols(candles): return [float(c.get("volume", 0) or 0) for c in candles]


def sma(values: list[float], n: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if n <= 0 or len(values) < n:
        return out
    run = sum(values[:n])
    out[n - 1] = run / n
    for i in range(n, len(values)):
        run += values[i] - values[i - n]
        out[i] = run / n
    return out


def ema(values: list[float], n: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if n <= 0 or len(values) < n:
        return out
    k = 2.0 / (n + 1.0)
    seed = sum(values[:n]) / n
    out[n - 1] = seed
    prev = seed
    for i in range(n, len(values)):
        prev = values[i] * k + prev * (1.0 - k)
        out[i] = prev
    return out


def rsi(values: list[float], n: int = 14) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if len(values) < n + 1:
        return out
    gains, losses = 0.0, 0.0
    for i in range(1, n + 1):
        d = values[i] - values[i - 1]
        gains += max(d, 0.0)
        losses += max(-d, 0.0)
    ag, al = gains / n, losses / n
    out[n] = 100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al)
    for i in range(n + 1, len(values)):
        d = values[i] - values[i - 1]
        ag = (ag * (n - 1) + max(d, 0.0)) / n
        al = (al * (n - 1) + max(-d, 0.0)) / n
        out[i] = 100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al)
    return out


def true_ranges(candles: list[dict]) -> list[float]:
    tr = [0.0]
    for i in range(1, len(candles)):
        h, l, pc = float(candles[i]["high"]), float(candles[i]["low"]), float(candles[i - 1]["close"])
        tr.append(max(h - l, abs(h - pc), abs(l - pc)))
    return tr


def atr(candles: list[dict], n: int = 14) -> list[float | None]:
    tr = true_ranges(candles)
    out: list[float | None] = [None] * len(tr)
    if len(tr) < n + 1:
        return out
    seed = sum(tr[1:n + 1]) / n
    out[n] = seed
    prev = seed
    for i in range(n + 1, len(tr)):
        prev = (prev * (n - 1) + tr[i]) / n
        out[i] = prev
    return out


def macd(values: list[float], fast: int = 12, slow: int = 26, signal: int = 9):
    ef, es = ema(values, fast), ema(values, slow)
    line = [None if (ef[i] is None or es[i] is None) else ef[i] - es[i] for i in range(len(values))]
    valid = [x for x in line if x is not None]
    sig_valid = ema(valid, signal) if len(valid) >= signal else [None] * len(valid)
    sig = [None] * len(values)
    j = 0
    for i in range(len(values)):
        if line[i] is not None:
            sig[i] = sig_valid[j] if j < len(sig_valid) else None
            j += 1
    hist = [None if (line[i] is None or sig[i] is None) else line[i] - sig[i] for i in range(len(values))]
    return line, sig, hist


def bollinger(values: list[float], n: int = 20, mult: float = 2.0):
    mid = sma(values, n)
    upper: list[float | None] = [None] * len(values)
    lower: list[float | None] = [None] * len(values)
    width: list[float | None] = [None] * len(values)
    for i in range(n - 1, len(values)):
        window = values[i - n + 1:i + 1]
        m = mid[i]
        var = sum((x - m) ** 2 for x in window) / n
        sd = math.sqrt(var)
        upper[i] = m + mult * sd
        lower[i] = m - mult * sd
        width[i] = (upper[i] - lower[i]) / m if m else None
    return upper, mid, lower, width


def stochastic(candles: list[dict], k: int = 14, smooth: int = 3, d: int = 3):
    hs, ls, cs = highs(candles), lows(candles), closes(candles)
    raw: list[float | None] = [None] * len(cs)
    for i in range(k - 1, len(cs)):
        hh = max(hs[i - k + 1:i + 1])
        ll = min(ls[i - k + 1:i + 1])
        raw[i] = 50.0 if hh == ll else (cs[i] - ll) / (hh - ll) * 100.0
    valid = [x for x in raw if x is not None]
    k_sm_valid = sma(valid, smooth) if len(valid) >= smooth else [None] * len(valid)
    kk = [None] * len(cs)
    j = 0
    for i in range(len(cs)):
        if raw[i] is not None:
            kk[i] = k_sm_valid[j] if j < len(k_sm_valid) else None
            j += 1
    k_valid = [x for x in kk if x is not None]
    d_valid = sma(k_valid, d) if len(k_valid) >= d else [None] * len(k_valid)
    dd = [None] * len(cs)
    j = 0
    for i in range(len(cs)):
        if kk[i] is not None:
            dd[i] = d_valid[j] if j < len(d_valid) else None
            j += 1
    return kk, dd


def adx(candles: list[dict], n: int = 14):
    """Wilder ADX. Returns (adx, plus_di, minus_di) aligned lists."""
    L = len(candles)
    adx_out: list[float | None] = [None] * L
    pdi: list[float | None] = [None] * L
    mdi: list[float | None] = [None] * L
    if L < 2 * n + 1:
        return adx_out, pdi, mdi
    tr = true_ranges(candles)
    plus_dm, minus_dm = [0.0] * L, [0.0] * L
    for i in range(1, L):
        up = float(candles[i]["high"]) - float(candles[i - 1]["high"])
        dn = float(candles[i - 1]["low"]) - float(candles[i]["low"])
        plus_dm[i] = up if (up > dn and up > 0) else 0.0
        minus_dm[i] = dn if (dn > up and dn > 0) else 0.0
    atr_s = sum(tr[1:n + 1])
    p_s = sum(plus_dm[1:n + 1])
    m_s = sum(minus_dm[1:n + 1])
    dxs: list[tuple[int, float]] = []
    for i in range(n + 1, L):
        atr_s = atr_s - atr_s / n + tr[i]
        p_s = p_s - p_s / n + plus_dm[i]
        m_s = m_s - m_s / n + minus_dm[i]
        if atr_s <= 0:
            continue
        p = 100.0 * p_s / atr_s
        m = 100.0 * m_s / atr_s
        pdi[i], mdi[i] = p, m
        dxs.append((i, 100.0 * abs(p - m) / (p + m) if (p + m) else 0.0))
    if len(dxs) < n:
        return adx_out, pdi, mdi
    first = sum(d for _, d in dxs[:n]) / n
    adx_out[dxs[n - 1][0]] = first
    prev = first
    for i, dx in dxs[n:]:
        prev = (prev * (n - 1) + dx) / n
        adx_out[i] = prev
    return adx_out, pdi, mdi


def vwap_session(candles: list[dict]) -> list[float | None]:
    """VWAP anchored to the UTC day of each candle."""
    out: list[float | None] = [None] * len(candles)
    day = None
    pv = 0.0
    vv = 0.0
    for i, c in enumerate(candles):
        d = str(c.get("time", ""))[:10]
        if d != day:
            day, pv, vv = d, 0.0, 0.0
        tp = (float(c["high"]) + float(c["low"]) + float(c["close"])) / 3.0
        v = float(c.get("volume", 0) or 1.0)
        pv += tp * v
        vv += v
        out[i] = pv / vv if vv else None
    return out


# ---------------------------------------------------------------------------
# market structure
# ---------------------------------------------------------------------------
def swings(candles: list[dict], left: int = 2, right: int = 2) -> list[dict]:
    """Confirmed swing highs/lows (fractal). Returns list of {i, price, kind}."""
    hs, ls = highs(candles), lows(candles)
    out = []
    for i in range(left, len(candles) - right):
        win_h = hs[i - left:i + right + 1]
        win_l = ls[i - left:i + right + 1]
        if hs[i] == max(win_h) and win_h.count(hs[i]) == 1:
            out.append({"i": i, "price": hs[i], "kind": "H", "time": candles[i].get("time")})
        if ls[i] == min(win_l) and win_l.count(ls[i]) == 1:
            out.append({"i": i, "price": ls[i], "kind": "L", "time": candles[i].get("time")})
    out.sort(key=lambda x: x["i"])
    return out


def structure(candles: list[dict], look: int = 90) -> dict:
    """Classify swings into HH/HL/LH/LL, detect BOS + CHoCH + trend label."""
    sub = candles[-look:] if len(candles) > look else candles
    sw = swings(sub, 2, 2)
    sh = [s for s in sw if s["kind"] == "H"]
    sl = [s for s in sw if s["kind"] == "L"]

    def label(points, is_high):
        out = []
        for a, b in zip(points, points[1:]):
            if is_high:
                out.append("HH" if b["price"] > a["price"] else "LH")
            else:
                out.append("HL" if b["price"] > a["price"] else "LL")
        return out

    hl, ll = label(sh, True), label(sl, False)
    last_close = float(sub[-1]["close"])
    bos = None
    choch = None
    if sh and last_close > sh[-1]["price"]:
        bos = "BULLISH_BOS"
    if sl and last_close < sl[-1]["price"]:
        bos = "BEARISH_BOS"
    # CHoCH: last two highs flipped from HH->LH while lows flipped LL->HL etc.
    if len(hl) >= 2 and hl[-1] != hl[-2]:
        choch = "BEARISH_CHOCH" if hl[-1] == "LH" else "BULLISH_CHOCH"
    if len(ll) >= 2 and ll[-1] != ll[-2]:
        choch = (choch + "/" if choch else "") + ("BULLISH_CHOCH_L" if ll[-1] == "HL" else "BEARISH_CHOCH_L")

    bull_pts = hl.count("HH") + ll.count("HL")
    bear_pts = hl.count("LH") + ll.count("LL")
    if bull_pts > bear_pts + 1:
        trend = "bullish"
    elif bear_pts > bull_pts + 1:
        trend = "bearish"
    else:
        trend = "ranging"
    return {
        "swings": sw[-8:], "high_labels": hl[-4:], "low_labels": ll[-4:],
        "last_swing_high": sh[-1]["price"] if sh else None,
        "last_swing_low": sl[-1]["price"] if sl else None,
        "bos": bos, "choch": choch, "trend": trend,
        "bull_points": bull_pts, "bear_points": bear_pts,
    }


def support_resistance(candles: list[dict], look: int = 120, tol_pct: float = 0.0012) -> dict:
    """Cluster swing prices into the nearest support/resistance levels."""
    sub = candles[-look:] if len(candles) > look else candles
    sw = swings(sub, 2, 2)
    price = float(sub[-1]["close"])
    levels: list[dict] = []
    for s in sw:
        merged = False
        for lv in levels:
            if abs(lv["price"] - s["price"]) / max(price, 1e-9) < tol_pct:
                lv["touches"] += 1
                lv["price"] = (lv["price"] * (lv["touches"] - 1) + s["price"]) / lv["touches"]
                merged = True
                break
        if not merged:
            levels.append({"price": s["price"], "touches": 1, "kind": s["kind"]})
    sup = sorted([l for l in levels if l["price"] < price], key=lambda x: -x["price"])[:4]
    res = sorted([l for l in levels if l["price"] > price], key=lambda x: x["price"])[:4]
    return {"support": sup, "resistance": res}


def fair_value_gaps(candles: list[dict], look: int = 60, min_atr_frac: float = 0.15) -> list[dict]:
    """3-candle imbalance: candle[i-2].high < candle[i].low (bullish) etc."""
    L = len(candles)
    start = max(2, L - look)
    a = atr(candles, 14)
    out = []
    for i in range(start, L):
        cur_atr = a[i] or 0.0
        if cur_atr <= 0:
            continue
        h2, l2 = float(candles[i - 2]["high"]), float(candles[i - 2]["low"])
        l0, h0 = float(candles[i]["low"]), float(candles[i]["high"])
        if l0 > h2 and (l0 - h2) >= min_atr_frac * cur_atr:
            out.append({"i": i, "kind": "bullish", "top": l0, "bottom": h2, "size": l0 - h2})
        if h0 < l2 and (l2 - h0) >= min_atr_frac * cur_atr:
            out.append({"i": i, "kind": "bearish", "top": l2, "bottom": h0, "size": l2 - h0})
    return out


def order_blocks(candles: list[dict], look: int = 60, impulse_atr: float = 1.2) -> list[dict]:
    """Last opposite-colour candle before an impulsive displacement leg."""
    L = len(candles)
    a = atr(candles, 14)
    out = []
    for i in range(max(2, L - look), L - 1):
        cur_atr = a[i] or 0.0
        if cur_atr <= 0:
            continue
        body = abs(float(candles[i]["close"]) - float(candles[i]["open"]))
        if body < impulse_atr * cur_atr:
            continue
        bullish = float(candles[i]["close"]) > float(candles[i]["open"])
        prev = candles[i - 1]
        prev_bear = float(prev["close"]) < float(prev["open"])
        if bullish and prev_bear:
            out.append({"i": i - 1, "kind": "bullish", "top": float(prev["high"]), "bottom": float(prev["low"])})
        elif (not bullish) and (not prev_bear):
            out.append({"i": i - 1, "kind": "bearish", "top": float(prev["high"]), "bottom": float(prev["low"])})
    return out[-6:]


def liquidity_sweep(candles: list[dict], look: int = 80) -> dict:
    """Did the last few candles wick through a prior swing then close back inside?"""
    sub = candles[-look:] if len(candles) > look else candles
    if len(sub) < 12:
        return {"bullish": False, "bearish": False}
    sw = swings(sub[:-2], 2, 2)
    sh = [s["price"] for s in sw if s["kind"] == "H"]
    sl = [s["price"] for s in sw if s["kind"] == "L"]
    bull = bear = False
    tail = sub[-3:]
    if sl:
        prior_low = min(sl[-3:]) if len(sl) >= 3 else sl[-1]
        for c in tail:
            if float(c["low"]) < prior_low and float(c["close"]) > prior_low:
                bull = True
    if sh:
        prior_high = max(sh[-3:]) if len(sh) >= 3 else sh[-1]
        for c in tail:
            if float(c["high"]) > prior_high and float(c["close"]) < prior_high:
                bear = True
    return {"bullish": bull, "bearish": bear,
            "prior_high": sh[-1] if sh else None, "prior_low": sl[-1] if sl else None}


def candle_patterns(candles: list[dict]) -> dict:
    """Engulfing / pin bar / inside bar on the last closed candles."""
    if len(candles) < 3:
        return {"last": "none", "engulfing": None, "pin": None, "inside_bar": False}
    c1, c2 = candles[-2], candles[-1]
    o1, h1, l1, cl1 = map(float, (c1["open"], c1["high"], c1["low"], c1["close"]))
    o2, h2, l2, cl2 = map(float, (c2["open"], c2["high"], c2["low"], c2["close"]))
    rng = max(h2 - l2, 1e-12)
    body = abs(cl2 - o2)
    upper = h2 - max(o2, cl2)
    lower = min(o2, cl2) - l2
    engulf = None
    if cl2 > o2 and cl1 < o1 and cl2 >= o1 and o2 <= cl1 and body > abs(cl1 - o1):
        engulf = "bullish"
    if cl2 < o2 and cl1 > o1 and cl2 <= o1 and o2 >= cl1 and body > abs(cl1 - o1):
        engulf = "bearish"
    pin = None
    if body / rng < 0.35:
        if lower > 2 * body and upper < body:
            pin = "hammer"
        elif upper > 2 * body and lower < body:
            pin = "shooting_star"
    inside = h2 <= h1 and l2 >= l1
    name = "doji" if body / rng < 0.1 else ("bull" if cl2 > o2 else "bear")
    return {"last": name, "engulfing": engulf, "pin": pin, "inside_bar": inside,
            "body_frac": round(body / rng, 3)}


def rsi_divergence(candles: list[dict], rsi_n: int = 14, look: int = 60) -> str | None:
    sub = candles[-look:] if len(candles) > look else candles
    if len(sub) < 20:
        return None
    r = rsi(closes(sub), rsi_n)
    sw = swings(sub, 2, 2)
    lows_ = [s for s in sw if s["kind"] == "L" and r[s["i"]] is not None][-2:]
    highs_ = [s for s in sw if s["kind"] == "H" and r[s["i"]] is not None][-2:]
    if len(lows_) == 2 and lows_[1]["price"] < lows_[0]["price"] and r[lows_[1]["i"]] > r[lows_[0]["i"]]:
        return "bullish_divergence"
    if len(highs_) == 2 and highs_[1]["price"] > highs_[0]["price"] and r[highs_[1]["i"]] < r[highs_[0]["i"]]:
        return "bearish_divergence"
    return None


# ---------------------------------------------------------------------------
# composite snapshot
# ---------------------------------------------------------------------------
def snapshot(candles: list[dict]) -> dict:
    """Full indicator read-out for the last bar of a candle list."""
    if len(candles) < 5:
        return {"ok": False, "reason": "not enough candles"}
    cs, hs, ls = closes(candles), highs(candles), lows(candles)
    i = len(cs) - 1
    e9, e20, e50, e200 = ema(cs, 9), ema(cs, 20), ema(cs, 50), ema(cs, 200)
    r14 = rsi(cs, 14)
    a14 = atr(candles, 14)
    ml, ms, mh = macd(cs)
    bu, bm, bl, bw = bollinger(cs, 20, 2.0)
    k, d = stochastic(candles, 14, 3, 3)
    ad, pdi, mdi = adx(candles, 14)
    vw = vwap_session(candles)
    st = structure(candles)
    sr = support_resistance(candles)
    price = cs[-1]

    def last(series):
        for x in reversed(series):
            if x is not None:
                return x
        return None

    atr_v = last(a14) or 0.0
    snap = {
        "ok": True, "price": price, "i": i, "n": len(candles),
        "time": candles[-1].get("time"),
        "open": float(candles[-1]["open"]), "high": float(candles[-1]["high"]),
        "low": float(candles[-1]["low"]),
        "ema9": last(e9), "ema20": last(e20), "ema50": last(e50), "ema200": last(e200),
        "rsi": last(r14), "atr": atr_v,
        "atr_pct": (atr_v / price * 100.0) if price else 0.0,
        "macd": last(ml), "macd_signal": last(ms), "macd_hist": last(mh),
        "bb_upper": last(bu), "bb_mid": last(bm), "bb_lower": last(bl), "bb_width": last(bw),
        "stoch_k": last(k), "stoch_d": last(d),
        "adx": last(ad), "plus_di": last(pdi), "minus_di": last(mdi),
        "vwap": last(vw),
        "structure": st, "sr": sr,
        "fvg": fair_value_gaps(candles)[-3:],
        "order_blocks": order_blocks(candles)[-3:],
        "sweep": liquidity_sweep(candles),
        "patterns": candle_patterns(candles),
        "divergence": rsi_divergence(candles),
        "series": {"close": cs[-120:], "ema20": [x for x in e20[-120:]],
                   "ema50": [x for x in e50[-120:]], "rsi": r14[-120:],
                   "macd_hist": mh[-120:], "atr": a14[-120:]},
        "candles_tail": [{"t": c.get("time"), "o": float(c["open"]), "h": float(c["high"]),
                          "l": float(c["low"]), "c": float(c["close"])} for c in candles[-90:]],
    }
    # derived flags
    snap["trend_up"] = bool(snap["ema20"] and snap["ema50"] and snap["ema20"] > snap["ema50"])
    snap["trend_down"] = bool(snap["ema20"] and snap["ema50"] and snap["ema20"] < snap["ema50"])
    snap["stack_bull"] = bool(snap["ema9"] and snap["ema20"] and snap["ema50"]
                              and snap["ema9"] > snap["ema20"] > snap["ema50"])
    snap["stack_bear"] = bool(snap["ema9"] and snap["ema20"] and snap["ema50"]
                              and snap["ema9"] < snap["ema20"] < snap["ema50"])
    snap["above_200"] = bool(snap["ema200"] and price > snap["ema200"])
    snap["rsi_ob"] = bool(snap["rsi"] and snap["rsi"] > 70)
    snap["rsi_os"] = bool(snap["rsi"] and snap["rsi"] < 30)
    snap["adx_trend"] = bool(snap["adx"] and snap["adx"] >= 22)
    snap["vol_regime"] = ("high" if snap["atr_pct"] > 1.2 else
                          "normal" if snap["atr_pct"] > 0.15 else "low")
    return snap
