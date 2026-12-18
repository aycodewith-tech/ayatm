"""
backtest.py — event-driven backtester for the AYTalgo strategy library.

It rebuilds the exact HTF/LTF context the live Analyst sees (the HTF series is
resampled from the LTF candles with a proper OHLC aggregation), walks the
history bar by bar and fills SL/TP conservatively (stop first inside a bar).
"""
from __future__ import annotations

import math
import time

from . import indicators as ind, strategies
from .mt5link import TF_SECONDS, LINK


def resample(candles: list[dict], factor: int) -> list[dict]:
    if factor <= 1:
        return list(candles)
    out = []
    for i in range(0, len(candles) - factor + 1, factor):
        chunk = candles[i:i + factor]
        out.append({
            "time": chunk[0]["time"], "open": chunk[0]["open"],
            "high": max(c["high"] for c in chunk), "low": min(c["low"] for c in chunk),
            "close": chunk[-1]["close"], "volume": sum(c.get("volume", 0) for c in chunk),
        })
    return out


def htf_factor(ltf: str, htf: str) -> int:
    a = TF_SECONDS.get(ltf.upper(), 60)
    b = TF_SECONDS.get(htf.upper(), 900)
    f = int(round(b / a))
    return max(1, f)


def run(symbol: str, ltf: str = "M1", htf: str = "M15", candles: int = 1500,
        engines: list[str] | None = None, rules: dict | None = None,
        min_confidence: float = 60.0, tp_rr: float = 2.0, risk_pct: float = 1.0,
        start_equity: float = 10000.0, spread: float | None = None,
        htf_candles: list[dict] | None = None, ltf_candles: list[dict] | None = None,
        window_ltf: int = 130, window_htf: int = 110, progress=None) -> dict:
    """Run the backtest. Candles may be injected (tests) or pulled from MT5."""
    t0 = time.time()
    if ltf_candles is None:
        ltf_candles = LINK.candles(symbol, ltf, int(candles))
    data = [c for c in ltf_candles if c.get("close")]
    if len(data) < 200:
        return {"ok": False, "error": f"not enough candles ({len(data)})"}

    factor = htf_factor(ltf, htf)
    htf_series = resample(data, factor)
    if htf_candles is not None:
        htf_series = list(htf_candles)

    engines = engines or list(strategies.ENGINE_FUNCS.keys())
    rules = dict(rules or {})
    rules["min_confidence"] = float(rules.get("min_confidence", min_confidence))
    rr_target = float(rules.get("min_rr") or tp_rr)

    if spread is None:
        try:
            px = LINK.price(symbol)
            spread = max(0.0, float(px.get("ask") or 0) - float(px.get("bid") or 0))
        except Exception:
            spread = 0.0
    if not spread:
        spread = max(data[-1]["close"] * 0.00002, 1e-9)

    equity = float(start_equity)
    peak = equity
    max_dd = 0.0
    curve = [{"i": 0, "t": data[0]["time"], "equity": round(equity, 2)}]
    trades = []
    open_trade = None
    skipped_no_room = 0
    warm = max(window_ltf, 45 * factor)   # need >=45 HTF bars for structure/EMA200-free context
    n = len(data)

    for i in range(warm, n):
        bar = data[i]

        # ---- manage an open backtest position on this bar -----------------
        if open_trade:
            side = open_trade["side"]
            sl, tp = open_trade["sl"], open_trade["tp"]
            hit_sl = (bar["low"] <= sl) if side == "BUY" else (bar["high"] >= sl)
            hit_tp = (bar["high"] >= tp) if side == "BUY" else (bar["low"] <= tp)
            if hit_sl or hit_tp:
                # conservative: if both touched in the same bar, assume the stop
                exit_px = sl if hit_sl else tp
                r_mult = ((exit_px - open_trade["entry"]) if side == "BUY"
                          else (open_trade["entry"] - exit_px)) / open_trade["risk_dist"]
                pnl = open_trade["risk_amount"] * r_mult
                equity += pnl
                peak = max(peak, equity)
                max_dd = max(max_dd, (peak - equity) / peak * 100.0 if peak else 0.0)
                tr = dict(open_trade)
                tr.update({"exit": exit_px, "exit_i": i, "exit_time": bar["time"],
                           "pnl": round(pnl, 2), "r": round(r_mult, 2),
                           "result": "TP" if not hit_sl else "SL",
                           "equity_after": round(equity, 2)})
                trades.append(tr)
                curve.append({"i": i, "t": bar["time"], "equity": round(equity, 2)})
                open_trade = None
                if equity <= start_equity * 0.2:
                    break

        if open_trade:
            continue

        # ---- build the snapshot context -----------------------------------
        ltf_slice = data[max(0, i - window_ltf + 1):i + 1]
        h_idx = i // factor
        h_slice = htf_series[max(0, h_idx - window_htf + 1):h_idx + 1]
        if len(h_slice) < 40:
            continue
        try:
            sl_snap = ind.snapshot(ltf_slice)
            sh_snap = ind.snapshot(h_slice)
        except Exception:
            continue
        if not sl_snap.get("ok") or not sh_snap.get("ok"):
            continue

        res = strategies.evaluate(symbol, sh_snap, sl_snap, h_slice, ltf_slice,
                                  active=engines, rules=rules)
        side = res.get("side")
        if not side or res["confidence"] < rules["min_confidence"]:
            continue
        best = res.get("best")
        if not best:
            continue
        sl_distance = abs(best["sl_distance"])
        if spread > 0 and sl_distance < 1.8 * spread:
            skipped_no_room += 1          # mirrors the live RiskManager veto
            continue
        risk_dist = sl_distance
        entry = bar["close"] + (spread / 2.0 if side == "BUY" else -spread / 2.0)
        sl = entry - risk_dist if side == "BUY" else entry + risk_dist
        tp = entry + risk_dist * rr_target if side == "BUY" else entry - risk_dist * rr_target
        risk_amount = equity * risk_pct / 100.0
        open_trade = {
            "entry_i": i, "entry_time": bar["time"], "side": side, "entry": round(entry, 8),
            "sl": round(sl, 8), "tp": round(tp, 8), "risk_dist": risk_dist,
            "risk_amount": round(risk_amount, 2), "strategy": best["strategy"],
            "confidence": res["confidence"], "reasons": res["reasons"][:3],
        }
        if progress and i % 200 == 0:
            progress(i, n)

    # close any trade still open at the end of the data
    if open_trade:
        last = data[-1]
        r_mult = ((last["close"] - open_trade["entry"]) if open_trade["side"] == "BUY"
                  else (open_trade["entry"] - last["close"])) / open_trade["risk_dist"]
        pnl = open_trade["risk_amount"] * r_mult
        equity += pnl
        tr = dict(open_trade)
        tr.update({"exit": last["close"], "exit_i": n - 1, "exit_time": last["time"],
                   "pnl": round(pnl, 2), "r": round(r_mult, 2), "result": "OPEN_CLOSED",
                   "equity_after": round(equity, 2)})
        trades.append(tr)
        curve.append({"i": n - 1, "t": last["time"], "equity": round(equity, 2)})

    wins = [t for t in trades if t["pnl"] > 0]
    losses = [t for t in trades if t["pnl"] <= 0]
    gw = sum(t["pnl"] for t in wins)
    gl = abs(sum(t["pnl"] for t in losses))
    rs = [t["r"] for t in trades]
    avg_r = sum(rs) / len(rs) if rs else 0.0
    # per-strategy breakdown
    by_strat: dict[str, dict] = {}
    for t in trades:
        b = by_strat.setdefault(t["strategy"], {"trades": 0, "wins": 0, "pnl": 0.0})
        b["trades"] += 1
        b["wins"] += 1 if t["pnl"] > 0 else 0
        b["pnl"] += t["pnl"]
    for b in by_strat.values():
        b["win_rate"] = round(100.0 * b["wins"] / b["trades"], 1) if b["trades"] else 0.0
        b["pnl"] = round(b["pnl"], 2)

    eq_curve = [c["equity"] for c in curve]
    # simple Sharpe on per-trade returns
    rets = [t["pnl"] / max(start_equity, 1) for t in trades]
    mean = sum(rets) / len(rets) if rets else 0.0
    var = sum((x - mean) ** 2 for x in rets) / len(rets) if rets else 0.0
    sharpe = (mean / math.sqrt(var) * math.sqrt(len(rets))) if var > 0 else 0.0

    return {
        "ok": True, "symbol": symbol, "ltf": ltf, "htf": htf, "bars": n,
        "from": data[0]["time"], "to": data[-1]["time"],
        "spread": round(spread, 6), "tp_rr": rr_target, "risk_pct": risk_pct,
        "start_equity": start_equity, "end_equity": round(equity, 2),
        "net_pnl": round(equity - start_equity, 2),
        "return_pct": round((equity - start_equity) / start_equity * 100.0, 2),
        "trades": len(trades), "wins": len(wins), "losses": len(losses),
        "skipped_no_room": skipped_no_room,
        "win_rate": round(100.0 * len(wins) / len(trades), 1) if trades else 0.0,
        "profit_factor": round(gw / gl, 2) if gl > 0 else (round(gw, 2) if gw else 0.0),
        "expectancy_r": round(avg_r, 2),
        "max_drawdown_pct": round(max_dd, 2),
        "sharpe": round(sharpe, 2),
        "avg_win": round(gw / len(wins), 2) if wins else 0.0,
        "avg_loss": round(-gl / len(losses), 2) if losses else 0.0,
        "by_strategy": by_strat,
        "equity_curve": [{"i": c["i"], "t": c["t"], "eq": c["equity"]} for c in curve][-400:],
        "trade_log": trades[-150:],
        "elapsed_s": round(time.time() - t0, 2),
        "engines": engines, "rules": rules,
    }
