"""
agents.py — the four AYTalgo subagents.

    Researcher    scans the watchlist, builds the market brief
    Analyst       runs the strategy ensemble on HTF (M15) + LTF (M1)
    RiskManager   sizes the trade, sets SL/TP, enforces the guard rails
    Supervisor    final confirmation gate, executes, then manages the position

Every step is emitted to the event bus (activity feed) and written to the
audit journal, so the dashboard shows exactly what each agent did and why.
"""
from __future__ import annotations

import json
import math
import threading
import time

from . import config, indicators as ind, llm, risk, strategies, symbols
from .mt5link import LINK, MT5Error, TF_SECONDS
from .store import STORE


# mode display names (used in veto reasons / activity lines)
MODE_NAMES = {"strategy": "Strategy Mode", "grind": "Grind Mode", "agent_o": "Agent Mode",
              "agent": "Agent Mode", "auto": "Desk"}


# ---------------------------------------------------------------------------
# base agent
# ---------------------------------------------------------------------------
class Agent:
    key = "agent"
    name = "Agent"
    icon = "🤖"
    role = ""

    def __init__(self):
        self.status = "idle"
        self.last_message = "waiting"
        self.last_ts = 0.0
        self.last_data = {}
        self.runs = 0
        self.errors = 0
        self.last_latency = 0.0

    def say(self, msg: str, level: str = "info", kind: str = "system", data: dict | None = None):
        self.last_message = msg
        self.last_ts = time.time()
        STORE.emit(kind=kind, msg=msg, agent=self.key, level=level, data=data or {})
        return msg

    def snapshot(self) -> dict:
        return {"key": self.key, "name": self.name, "icon": self.icon, "role": self.role,
                "status": self.status, "last_message": self.last_message,
                "last_ts": self.last_ts, "runs": self.runs, "errors": self.errors,
                "latency": self.last_latency, "last_data": self.last_data}


# ---------------------------------------------------------------------------
# market feed with a short TTL cache (protects the MCP pipe)
# ---------------------------------------------------------------------------
class MarketFeed:
    def __init__(self):
        self._lock = threading.RLock()
        self._candles: dict[str, tuple] = {}
        self._prices: dict[str, tuple] = {}
        self.ttl_candles = 6.0
        self.ttl_price = 1.0

    def candles(self, symbol: str, tf: str, count: int) -> list[dict]:
        key = f"{symbol}|{tf}|{count}"
        now = time.time()
        with self._lock:
            hit = self._candles.get(key)
            if hit and now - hit[0] < self.ttl_candles:
                return hit[1]
        data = LINK.candles(symbol, tf, count)
        with self._lock:
            self._candles[key] = (now, data)
        return data

    def price(self, symbol: str) -> dict:
        now = time.time()
        with self._lock:
            hit = self._prices.get(symbol)
            if hit and now - hit[0] < self.ttl_price:
                return hit[1]
        p = LINK.price(symbol)
        with self._lock:
            self._prices[symbol] = (now, p)
        return p

    def invalidate(self) -> None:
        with self._lock:
            self._candles.clear()
            self._prices.clear()


FEED = MarketFeed()


def session_now() -> str:
    h = time.gmtime().tm_hour
    if 0 <= h < 7:
        return "asia"
    if 7 <= h < 12:
        return "london"
    if 12 <= h < 16:
        return "london_ny"
    if 16 <= h < 21:
        return "newyork"
    return "late"


SESSION_LABEL = {"asia": "Asia", "london": "London", "london_ny": "London/NY overlap",
                 "newyork": "New York", "late": "Late / rollover"}


def _stale_seconds(candle_time: str) -> float:
    """Age of the last candle in seconds (best effort, tolerant of formats)."""
    try:
        import datetime as _dt
        s = str(candle_time).replace("+00:00", "").replace("Z", "").strip()
        dt = _dt.datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S")
        epoch = dt.replace(tzinfo=_dt.timezone.utc).timestamp()
        return max(0.0, time.time() - epoch)
    except Exception:
        return 0.0


# ---------------------------------------------------------------------------
# 1. RESEARCHER
# ---------------------------------------------------------------------------
class Researcher(Agent):
    key = "researcher"
    name = "Researcher"
    icon = "🔭"
    role = "Market scan · spread & volatility · session context"

    def scan(self, symbols: list[str], htf: str = "M15", ltf: str = "M1",
             n_htf: int = 300, n_ltf: int = 180) -> dict:
        t0 = time.time()
        self.status = "working"
        self.runs += 1
        self.say(f"Scanning {len(symbols)} symbol(s) on {htf}/{ltf}…", "info", "research")
        market, candles, snaps = {}, {}, {}
        ok = 0
        for sym in symbols:
            try:
                ch = FEED.candles(sym, htf, n_htf)
                cl = FEED.candles(sym, ltf, n_ltf)
                px = FEED.price(sym)
                if len(ch) < 60 or len(cl) < 40:
                    market[sym] = {"symbol": sym, "status": "insufficient",
                                   "note": f"only {len(ch)} {htf} / {len(cl)} {ltf} candles"}
                    continue
                sh, sl = ind.snapshot(ch), ind.snapshot(cl)
                bid, ask = float(px.get("bid") or 0), float(px.get("ask") or 0)
                spread = max(0.0, ask - bid)
                atr_v = sh.get("atr") or 0.0
                age = _stale_seconds(ch[-1].get("time"))
                tf_sec = TF_SECONDS.get(str(htf).upper(), 900)
                status = "ok"
                if age > tf_sec * 4 and age < 86400 * 365:
                    status = "stale"
                market[sym] = {
                    "symbol": sym, "status": status, "bid": bid, "ask": ask, "price": (bid + ask) / 2 or sh["price"],
                    "spread": round(spread, 6),
                    "spread_pct": round(spread / ask * 100, 4) if ask else 0.0,
                    "spread_atr": round(spread / atr_v, 3) if atr_v else None,
                    "atr": atr_v, "atr_pct": round(sh.get("atr_pct") or 0.0, 4),
                    "volatility": sh.get("vol_regime"),
                    "trend_htf": sh["structure"]["trend"], "trend_ltf": sl["structure"]["trend"],
                    "rsi_htf": round(sh["rsi"], 1) if sh.get("rsi") else None,
                    "rsi_ltf": round(sl["rsi"], 1) if sl.get("rsi") else None,
                    "adx_htf": round(sh["adx"], 1) if sh.get("adx") else None,
                    "adx_ltf": round(sl["adx"], 1) if sl.get("adx") else None,
                    "ema_stack_htf": ("bull" if sh.get("stack_bull") else "bear" if sh.get("stack_bear") else "mixed"),
                    "last_candle_age_s": round(age, 1),
                    "session": session_now(),
                }
                candles[sym] = {"htf": ch, "ltf": cl}
                snaps[sym] = {"htf": sh, "ltf": sl}
                ok += 1
            except Exception as exc:
                self.errors += 1
                market[sym] = {"symbol": sym, "status": "error", "note": str(exc)[:160]}
        ranked = sorted([m for m in market.values() if m.get("status") == "ok"],
                        key=lambda m: -(m.get("atr_pct") or 0))
        brief = {
            "ts": time.time(), "session": session_now(), "session_label": SESSION_LABEL[session_now()],
            "htf": htf, "ltf": ltf, "scanned": len(symbols), "ok": ok,
            "market": market, "candles": candles, "snapshots": snaps,
            "ranking": [m["symbol"] for m in ranked],
            "breadth": {
                "bullish": sum(1 for m in market.values() if m.get("trend_htf") == "bullish"),
                "bearish": sum(1 for m in market.values() if m.get("trend_htf") == "bearish"),
                "ranging": sum(1 for m in market.values() if m.get("trend_htf") == "ranging"),
            },
            "best_volatility": ranked[0]["symbol"] if ranked else None,
            "best_spread": min([m for m in market.values() if m.get("status") == "ok"],
                               key=lambda m: m.get("spread_atr") or 9).get("symbol") if ok else None,
        }
        for sym, m in market.items():
            if m.get("status") != "ok":
                self.say(f"{sym}: skipped — {m.get('note') or m.get('status')}", "warn", "research")
        self.status = "done"
        self.last_latency = round(time.time() - t0, 2)
        self.last_data = {"ok": ok, "scanned": len(symbols), "session": brief["session_label"],
                          "breadth": brief["breadth"], "best_volatility": brief["best_volatility"]}
        self.say(f"Research complete: {ok}/{len(symbols)} symbols tradable · "
                 f"{brief['session_label']} · breadth {brief['breadth']['bullish']}↑/"
                 f"{brief['breadth']['bearish']}↓/{brief['breadth']['ranging']}↔ · best vol {brief['best_volatility']}",
                 "success", "research", {"brief": {k: v for k, v in brief.items() if k not in ("candles", "snapshots")}})
        return brief

    def deep_note(self, brief: dict, settings: dict) -> dict:
        """Optional LLM macro note on top of the quant brief."""
        if not llm.is_enabled(settings):
            return {"ok": False, "note": "LLM not configured — quant brief only"}
        rows = []
        for sym in brief.get("ranking", [])[:12]:
            m = brief["market"][sym]
            rows.append(f"{sym}: px {m['price']:.5f} trend {m['trend_htf']} ADX {m['adx_htf']} "
                        f"RSI {m['rsi_htf']} ATR% {m['atr_pct']} spread/ATR {m['spread_atr']}")
        prompt = ("You are the market researcher of a professional trading desk. "
                  "Below is live MT5 data. Write 3-4 tight bullet points on market condition, "
                  "which symbols have clean tradeable conditions, and which to avoid. No financial advice disclaimers.\n"
                  + "\n".join(rows))
        r = llm.chat(settings, [{"role": "user", "content": prompt}], max_tokens=300, temperature=0.3,
                     meta={"kind": "research", "agent": "researcher"})
        if r.get("ok"):
            self.say("LLM research note generated", "success", "research")
            return {"ok": True, "note": r["text"], "model": r.get("model"), "provider": r.get("provider")}
        return {"ok": False, "note": r.get("error", "llm error")}


# ---------------------------------------------------------------------------
# 2. ANALYST
# ---------------------------------------------------------------------------
class Analyst(Agent):
    key = "analyst"
    name = "Analyst"
    icon = "🧠"
    role = "HTF/LTF confluence · strategy ensemble · setup scoring"

    def analyse(self, brief: dict, settings: dict, rules: dict | None = None,
                active: list[str] | None = None) -> list[dict]:
        t0 = time.time()
        self.status = "working"
        self.runs += 1
        mcfg = settings.get("market", {})
        min_conf = float(mcfg.get("min_confidence", 62))
        max_spread_atr = float(mcfg.get("max_spread_atr", 0.35))
        min_atr_pct = float(mcfg.get("min_atr_pct", 0.02))
        sessions = mcfg.get("sessions") or ["any"]
        asset_classes = (rules.get("asset_classes") or mcfg.get("asset_classes") or ["any"])
        cur_session = brief.get("session", session_now())
        active = active or settings.get("strategy", {}).get("active") or list(strategies.ENGINE_FUNCS)
        rules = rules if rules is not None else settings.get("strategy", {}).get("custom_rules") or {}

        setups: list[dict] = []
        for sym in brief.get("ranking", []):
            m = brief["market"].get(sym) or {}
            if m.get("status") != "ok":
                continue
            snap = brief["snapshots"].get(sym)
            if not snap:
                continue
            # --- hard market filters (protect against trading a dead/expensive tape)
            rat = m.get("spread_atr")
            if rat is not None and rat > max_spread_atr:
                self.say(f"{sym}: spread is {rat:.2f}× ATR (max {max_spread_atr}) — skipped", "warn", "analysis")
                continue
            if (m.get("atr_pct") or 0) < min_atr_pct:
                self.say(f"{sym}: ATR {m.get('atr_pct')}% below the {min_atr_pct}% dead-market floor — skipped",
                         "warn", "analysis")
                continue
            if "any" not in sessions and cur_session not in sessions:
                continue
            if "any" not in asset_classes:
                cls = (symbols.CATALOG.spec(sym) or {}).get("cls")
                if cls not in asset_classes:
                    continue
            res = strategies.evaluate(sym, snap["htf"], snap["ltf"],
                                      brief["candles"][sym]["htf"], brief["candles"][sym]["ltf"],
                                      active=active, rules=rules)
            if not res.get("side"):
                continue
            if res["confidence"] < min_conf:
                self.say(f"{sym}: best setup {res['side']} scored {res['confidence']} < {min_conf} threshold — passed",
                         "info", "analysis")
                continue
            best = res["best"]
            entry = m["ask"] if res["side"] == "BUY" else m["bid"]
            sl_dist = best["sl_distance"]
            sl_price = entry - sl_dist if res["side"] == "BUY" else entry + sl_dist
            setup = {
                "symbol": sym, "side": res["side"], "confidence": res["confidence"],
                "strategy": best["strategy"], "strategy_label": strategies.STRATEGIES.get(best["strategy"], {}).get("label", best["strategy"]),
                "entry": entry, "sl": sl_price, "sl_distance": sl_dist,
                "atr": m.get("atr"), "spread": m.get("spread"),
                "reasons": res["reasons"][:8],
                "votes": res["votes"], "signals": [
                    {"strategy": s["strategy"], "side": s["side"], "confidence": s["confidence"]}
                    for s in res["signals"]],
                "conflict": res.get("conflict", False),
                "htf_trend": m.get("trend_htf"), "ltf_trend": m.get("trend_ltf"),
                "rsi": m.get("rsi_ltf"), "adx": m.get("adx_htf"),
                "session": cur_session, "ts": time.time(),
                "meta": best.get("meta") or {},
            }
            setups.append(setup)
            self.say(f"{sym} {res['side']} @ {entry:.5f} · {setup['strategy_label']} · "
                     f"confidence {res['confidence']}% · SL {sl_dist:.5f} ({'%.2f' % (sl_dist / m['atr'] if m['atr'] else 0)}×ATR)",
                     "success", "analysis", {"setup": {k: v for k, v in setup.items() if k != "signals"}})

        setups.sort(key=lambda s: -s["confidence"])

        # optional LLM overlay on the top candidate(s)
        if setups and llm.is_enabled(settings):
            for s in setups[:2]:
                adj = self._llm_overlay(s, brief, settings)
                if adj is not None:
                    s["llm_verdict"] = adj.get("verdict")
                    s["llm_note"] = adj.get("note", "")
                    if adj.get("verdict") == "REJECT":
                        s["confidence"] = max(0.0, s["confidence"] - 15)
                        s["reasons"].append("LLM overlay: REJECT — " + adj.get("note", "")[:120])
                    elif adj.get("verdict") == "BOOST":
                        s["confidence"] = min(100.0, s["confidence"] + 5)
                        s["reasons"].append("LLM overlay: BOOST — " + adj.get("note", "")[:120])
            setups.sort(key=lambda s: -s["confidence"])

        self.status = "done"
        self.last_latency = round(time.time() - t0, 2)
        self.last_data = {"setups": len(setups), "top": setups[0]["symbol"] if setups else None}
        if not setups:
            self.say("No setup cleared the confluence threshold on this scan", "info", "analysis")
        else:
            self.say(f"{len(setups)} setup(s) qualified — top: {setups[0]['symbol']} {setups[0]['side']} "
                     f"{setups[0]['confidence']}%", "success", "analysis")
        return setups

    def _llm_overlay(self, setup: dict, brief: dict, settings: dict) -> dict | None:
        m = brief["market"][setup["symbol"]]
        prompt = (
            "You are a risk-averse institutional trader reviewing a mechanical setup. Reply ONLY with JSON: "
            '{"verdict":"APPROVE|BOOST|REJECT","note":"<=25 words"}\n'
            f"Symbol {setup['symbol']} side {setup['side']} strategy {setup['strategy']}\n"
            f"HTF trend {m['trend_htf']} ADX {m['adx_htf']} RSI {m['rsi_htf']} ATR% {m['atr_pct']}\n"
            f"LTF trend {m['trend_ltf']} RSI {m['rsi_ltf']} spread/ATR {m['spread_atr']}\n"
            f"Reasons: {'; '.join(setup['reasons'][:5])}\n"
            f"Session: {brief.get('session_label')}. Confidence {setup['confidence']}."
        )
        r = llm.chat(settings, [{"role": "user", "content": prompt}], max_tokens=120, temperature=0.1,
                     meta={"kind": "research", "agent": "analyst", "symbol": setup.get("symbol")})
        if not r.get("ok"):
            return None
        data = llm.parse_json_block(r.get("text", ""))
        if not data or "verdict" not in data:
            return None
        self.say(f"LLM overlay on {setup['symbol']}: {data.get('verdict')} — {str(data.get('note',''))[:90]}",
                 "info", "analysis")
        return data


# ---------------------------------------------------------------------------
# 3. RISK MANAGER
# ---------------------------------------------------------------------------
class RiskManager(Agent):
    key = "risk_manager"
    name = "Risk Manager"
    icon = "🛡️"
    role = "Position sizing · SL/TP geometry · exposure guard rails"

    def __init__(self):
        super().__init__()
        self.tracker = risk.DailyTracker()
        self._fx_cache: dict[str, tuple] = {}

    def _quote_rate(self, symbol: str) -> float | None:
        """USD value of the quote currency, for cross pairs like EURJPY."""
        s = symbol.upper()
        if len(s) != 6 or not s.isalpha():
            return None
        quote = s[3:]
        if quote == "USD":
            return None
        for cand, invert in ((quote + "USD", True), ("USD" + quote, False)):
            try:
                now = time.time()
                hit = self._fx_cache.get(cand)
                if hit and now - hit[0] < 30:
                    px = hit[1]
                else:
                    p = FEED.price(cand)
                    px = float(p.get("bid") or p.get("ask") or 0)
                    self._fx_cache[cand] = (now, px)
                if px:
                    # risk.unit_value() wants "quote units per 1 USD":
                    #   USDJPY -> 161.47         (direct)
                    #   JPYUSD -> needs 1 / px
                    return (1.0 / px) if invert else px
            except Exception:
                continue
        return None

    def plan(self, setups: list[dict], account: dict, positions: list[dict], settings: dict,
             mode: str = "auto", trade_counts: dict | None = None, spread_override: dict | None = None,
             grind_state: dict | None = None) -> list[dict]:
        t0 = time.time()
        self.status = "working"
        self.runs += 1
        # 2.3.0 — every mode has its own risk block (strategy.risk / agent_mode.risk /
        # grind.*); the global `risk` block only fills the gaps.
        rcfg = config.risk_cfg_for_mode(settings, mode)
        gcfg = settings.get("grind", {})
        equity = float(account.get("equity") or 0)
        leverage = int(account.get("leverage") or 100)
        self.tracker.roll(equity)
        loss_pct = self.tracker.loss_pct(equity)
        dd_pct = self.tracker.drawdown_pct(equity)

        risk_pct = float(rcfg.get("risk_per_trade_pct", 1.0))
        agg_mult = 1.0
        tp_rr = 2.0
        if mode == "grind":
            risk_pct = float(gcfg.get("risk_per_trade_pct", risk_pct))
            agg_mult = risk.aggression_multiplier(gcfg.get("aggression", 5))
            tp_rr = float(gcfg.get("target_rr", 1.5))
        elif mode in ("strategy", "agent_o", "agent"):
            # Strategy / Agent Mode take their target from their OWN minimum R:R
            tp_rr = max(float(rcfg.get("min_rr") or 2.0), 1.2)
            if mode == "strategy":
                st_cfg = settings.get("strategy", {}) or {}
                rules = st_cfg.get("custom_rules") or {}
                if st_cfg.get("engine") == "ensemble" and rules.get("risk_pct"):
                    risk_pct = float(rules["risk_pct"])
        else:
            tp_rr = float(rcfg.get("target_rr", 2.0))
        tp_rr = min(max(tp_rr, 0.8), 5.0)

        # Equity compounds: risk is always % of *current* equity.
        # Grind Mode's "Compound equity" switch turns that off: the stake is then
        # computed once, off the equity the grind started with (fixed stake).
        risk_equity = equity
        if mode == "grind" and not gcfg.get("compound", True):
            start_eq = float((grind_state or {}).get("start_equity") or 0.0)
            if start_eq > 0:
                risk_equity = start_eq
        risk_amount = risk_equity * risk_pct / 100.0 * agg_mult
        # never risk more than 25% of free margin as loss
        free_margin = float(account.get("free_margin") or equity)
        risk_amount = min(risk_amount, max(free_margin * 0.25, 0.0))

        plans = []
        for s in setups:
            sym = s["symbol"]
            entry = float(s["entry"])
            sl_dist = abs(entry - float(s["sl"]))
            if sl_dist <= 0:
                continue
            spread_v = float(s.get("spread") or 0.0)
            if spread_v > 0 and sl_dist < 1.8 * spread_v:
                plans.append(dict(s, approved=False, volume=0.0, tp=float(s["sl"]), risk_amount=0.0,
                                  veto_reasons=[f"stop distance {sl_dist:.5f} is < 1.8x the spread "
                                                f"({spread_v:.5f}) — not tradable"], margin_estimate=0.0,
                                  risk_pct=0.0, rr=0.0, value_per_unit=0.0))
                self.say(f"{sym} {s['side']} VETOED — stop {sl_dist:.5f} is < 1.8x spread {spread_v:.5f}",
                         "warn", "risk")
                continue
            # ---- broker-spec sizing: works for Volatility 75, Step Index,
            #      Boom/Crash, forex, metals … identical code path for all ----
            spec = risk.spec_of(sym)
            digits = int(spec.get("digits") or 5)
            entry = round(entry, digits)
            geo = risk.geometry_from_spec(sym, s["side"], entry, float(s["sl"]), spec)
            sl = geo["sl"]
            sl_dist = geo["sl_distance"]
            if geo.get("widened_to_broker_min"):
                self.say(f"{sym}: stop widened to the broker minimum "
                         f"({geo['min_stop_distance']} ≈ {spec.get('min_stop')} price units)", "info", "risk")
            sizing = risk.size_by_spec(sym, entry, sl, risk_amount, spec=spec, leverage=leverage,
                                       free_margin=free_margin)
            if not sizing.get("ok"):
                plans.append(dict(s, approved=False, volume=0.0, tp=entry, risk_amount=0.0,
                                  veto_reasons=[sizing.get("reason", "untradable size")],
                                  margin_estimate=0.0, risk_pct=0.0, rr=0.0, value_per_unit=0.0,
                                  entry=entry, sl=sl))
                self.say(f"{sym} {s['side']} VETOED — {sizing.get('reason')}", "warn", "risk")
                continue
            vol = sizing["volume"]
            vpu = sizing["value_per_unit"]
            margin = sizing.get("margin_estimate", 0.0)
            tp = risk.tp_from_rr(s["side"], entry, sl, tp_rr, digits)
            # break-even 1R level (used by the supervisor's management loop)
            be = round(entry + sl_dist * 1.0 if s["side"] == "BUY" else entry - sl_dist * 1.0, digits)
            plan = dict(s)
            plan.update({
                "entry": entry, "sl": sl, "volume": vol, "tp": tp, "tp_rr": tp_rr,
                "breakeven_price": be,
                "risk_amount": round(sizing["risk_amount"], 2),
                "risk_pct": round(sizing["risk_amount"] / equity * 100, 3) if equity else 0.0,
                "risk_equity": round(risk_equity, 2),
                "compound": bool(gcfg.get("compound", True)) if mode == "grind" else True,
                "value_per_unit": vpu, "margin_estimate": round(margin, 2),
                "rr": tp_rr, "leverage_used": round(margin / equity * leverage, 2) if equity else 0,
                "risk_pct_setting": risk_pct, "aggression_multiplier": agg_mult,
                "min_lot": sizing.get("min_lot"), "lot_step": sizing.get("lot_step"),
                "sl_distance": sl_dist, "digits": digits,
            })
            verdict = risk.validate_signal(
                plan, account, positions, rcfg,
                daily_loss_pct=loss_pct, drawdown_pct=dd_pct,
                spread=float(s.get("spread") or 0.0), atr=float(s.get("atr") or 0.0))
            # Grind-mode bankroll/trade-rate guards
            extra = []
            if mode == "grind" and trade_counts:
                if trade_counts.get("per_minute", 0) >= int(gcfg.get("max_trades_per_minute", 1)):
                    extra.append(f"Grind: max trades/minute reached ({trade_counts['per_minute']})")
                if trade_counts.get("per_hour", 0) >= int(gcfg.get("max_trades_per_hour", 6)):
                    extra.append(f"Grind: max trades/hour reached ({trade_counts['per_hour']})")
                if trade_counts.get("per_day", 0) >= int(gcfg.get("max_trades_per_day", 20)):
                    extra.append(f"Grind: max trades/day reached ({trade_counts['per_day']})")
                if len(positions) >= int(gcfg.get("max_concurrent", 4)):
                    extra.append(f"Grind: max concurrent positions reached ({len(positions)})")
                if loss_pct >= float(gcfg.get("daily_loss_limit_pct", 5.0)):
                    extra.append(f"Grind: daily loss limit hit ({loss_pct:.2f}%)")
            elif trade_counts:
                # 2.3.0 — Strategy / Agent Mode enforce THEIR OWN cadence caps
                label = MODE_NAMES.get(mode, mode)
                max_day = int(rcfg.get("max_trades_per_day") or 0)
                if max_day and trade_counts.get("per_day", 0) >= max_day:
                    extra.append(f"{label}: max trades/day reached "
                                 f"({trade_counts['per_day']}/{max_day})")
                max_hour = int(rcfg.get("max_trades_per_hour") or 0)
                if max_hour and trade_counts.get("per_hour", 0) >= max_hour:
                    extra.append(f"{label}: max trades/hour reached "
                                 f"({trade_counts['per_hour']}/{max_hour})")
                cool_min = float(rcfg.get("cooldown_minutes") or 0)
                age = float(trade_counts.get("last_age_s") or 0.0)
                if cool_min > 0 and age < cool_min * 60:
                    extra.append(f"{label}: cooldown active — last trade {age / 60.0:.1f} min ago "
                                 f"(minimum {cool_min:.0f} min between trades)")
            approved = verdict["approved"] and not extra
            vlist = list(verdict["reasons"]) + extra
            plan["approved"] = approved
            plan["veto_reasons"] = vlist
            plans.append(plan)
            if approved:
                self.say(f"{sym} {s['side']}: {vol} lot · risk ${plan['risk_amount']} ({plan['risk_pct']}% equity) · "
                         f"SL {plan['sl']:.5f} · TP {tp:.5f} ({tp_rr:.1f}R) · margin ${plan['margin_estimate']} — APPROVED",
                         "success", "risk", {"plan": plan})
            else:
                self.say(f"{sym} {s['side']} VETOED — {'; '.join(vlist)}", "warn", "risk", {"plan": plan})

        self.status = "done"
        self.last_latency = round(time.time() - t0, 2)
        self.last_data = {"plans": len(plans), "approved": sum(1 for p in plans if p["approved"]),
                          "equity": equity, "risk_pct": risk_pct, "daily_loss_pct": round(loss_pct, 2)}
        return plans


# ---------------------------------------------------------------------------
# 4. SUPERVISOR
# ---------------------------------------------------------------------------
class Supervisor(Agent):
    key = "supervisor"
    name = "Supervisor"
    icon = "⚖️"
    role = "Final confirmation gate · execution · position management"

    def __init__(self):
        super().__init__()
        self.last_executed: list[dict] = []

    # ---- confirmation -----------------------------------------------------
    def confirm(self, plans: list[dict], settings: dict, mode: str = "auto",
                positions: list[dict] | None = None) -> list[dict]:
        ecfg = settings.get("engine", {})
        rcfg = config.risk_cfg_for_mode(settings, mode)
        max_n = int(ecfg.get("max_signals_per_scan", 2))
        # 2.3.0 — the mode's OWN exposure cap decides how many orders may leave in
        # one scan: never more than the free slots left under max_open_trades.
        # (Before, a single scan could open max_signals_per_scan trades at once,
        # which is how accounts ended up with several positions nobody asked for.)
        if positions is not None:
            room = int(rcfg.get("max_open_trades") or 1) - len(positions)
            max_n = max(0, min(max_n, room))
            if max_n == 0:
                self.say(f"{MODE_NAMES.get(mode, mode)}: open-trade limit reached "
                         f"({len(positions)}/{rcfg.get('max_open_trades')}) — no order sent",
                         "warn", "signal")
        per_sym = int(rcfg.get("max_positions_per_symbol") or 1)
        approved = [p for p in plans if p.get("approved")]
        approved.sort(key=lambda p: -p["confidence"])
        out = []
        for p in approved[:max_n]:
            # fresh-price sanity: has the market run away since the analyst measured it?
            try:
                px = FEED.price(p["symbol"])
                cur = float(px["ask"] if p["side"] == "BUY" else px["bid"])
                drift = abs(cur - p["entry"]) / max(p["sl_distance"], 1e-12)
                if drift > 0.35:
                    self.say(f"{p['symbol']}: price moved {drift:.2f}R from the analysed entry — order skipped",
                             "warn", "signal", {"plan": p})
                    p["approved"] = False
                    p["veto_reasons"] = p.get("veto_reasons", []) + [f"price drift {drift:.2f}R > 0.35R"]
                    out.append(p)
                    continue
            except Exception:
                pass
            out.append(p)
        return out

    # ---- execution --------------------------------------------------------
    def execute(self, plan: dict, settings: dict, mode: str = "auto", paper: bool = True,
                extra: dict | None = None) -> dict:
        """Send the order (paper or broker) and record it on the desk.

        `extra` lets a caller (Agent O) attach its own metadata — persona, AI
        conviction, thesis, invalidation, trailing plan… — to the trade record.
        """
        t0 = time.time()
        self.status = "working"
        self.runs += 1
        sym, side, vol = plan["symbol"], plan["side"], float(plan["volume"])
        res = {"ok": False, "message": "", "paper": paper}
        extra = dict(extra or {})
        extra.setdefault("owner", plan.get("owner") or "engine")
        if paper:
            entry = float(plan["entry"])
            tid = f"P{int(time.time() * 1000)}{sym[:3]}"
            trade = STORE.add_trade({
                "id": tid, "symbol": sym, "side": side, "volume": vol, "entry": entry,
                "sl": plan["sl"], "tp": plan["tp"], "tp_rr": plan["tp_rr"],
                "confidence": plan["confidence"], "strategy": plan["strategy"],
                "mode": mode, "paper": True, "status": "open", "pnl": 0.0,
                "risk_amount": plan["risk_amount"], "value_per_unit": plan["value_per_unit"],
                "reasons": plan["reasons"][:5], "breakeven_price": plan.get("breakeven_price"),
                "be_moved": False, "opened_at": time.time(),
                "open_price": entry, "broker_position_id": None,
                **extra,
            })
            res = {"ok": True, "message": f"PAPER {side} {sym} {vol} lot @ {entry:.5f} (id {tid})",
                   "trade_id": tid, "position_id": None}
        else:
            try:
                r = LINK.market_order(sym, side, vol, sl=plan["sl"], tp=plan["tp"],
                                      entry=plan["entry"])
                if r.get("ok"):
                    pid = r.get("position_id")
                    tid = f"L{pid or int(time.time() * 1000)}"
                    # trust the BROKER's fill + stop, not the plan's numbers
                    fill_px = float(r.get("fill_price") or plan["entry"])
                    sl_act = float(r.get("sl") or plan["sl"])
                    tp_act = float(r.get("tp") or plan["tp"])
                    vpu = float(plan.get("value_per_unit") or 1.0)
                    risk_act = abs(fill_px - sl_act) * vpu * vol
                    trade = STORE.add_trade({
                        "id": tid, "symbol": sym, "side": side, "volume": vol,
                        "entry": fill_px, "sl": sl_act, "tp": tp_act, "tp_rr": plan["tp_rr"],
                        "confidence": plan["confidence"], "strategy": plan["strategy"],
                        "mode": mode, "paper": False, "status": "open", "pnl": 0.0,
                        "risk_amount": round(risk_act, 2), "value_per_unit": vpu,
                        "reasons": plan["reasons"][:5], "breakeven_price": plan.get("breakeven_price"),
                        "be_moved": False, "opened_at": time.time(),
                        "broker_position_id": pid, "broker_message": r.get("message", ""),
                        "planned_entry": float(plan["entry"]), "sl_distance": abs(fill_px - sl_act),
                        "sl_tp_attached": r.get("sl_tp_attached", True),
                        **extra,
                    })
                    res = {"ok": True, "message": r.get("message", "order placed"), "trade_id": tid,
                           "position_id": pid, "paper": False, "fill_price": fill_px,
                           "sl": sl_act, "tp": tp_act, "verified_on_broker": r.get("verified", True),
                           "sl_tp_attached": r.get("sl_tp_attached", True)}
                    if r.get("sl_tp_attached") is False:
                        self.say(f"⚠ {sym}: position {pid} opened but the broker refused the stop — "
                                 f"{'it was closed again' if r.get('emergency_close') else 'CHECK IT NOW'}",
                                 "error", "order")
                else:
                    res = {"ok": False, "message": r.get("message", "order rejected"),
                           "order_placed": r.get("order_placed", False),
                           "emergency_close": r.get("emergency_close")}
            except MT5Error as exc:
                res = {"ok": False, "message": f"MT5 error: {exc}"}
            except Exception as exc:
                res = {"ok": False, "message": f"execution error: {exc}"}

        self.status = "done" if res["ok"] else "error"
        self.last_latency = round(time.time() - t0, 2)
        if res["ok"]:
            self.last_executed.append({"ts": time.time(), "symbol": sym, "side": side, "volume": vol,
                                       "paper": paper, "trade_id": res.get("trade_id")})
            self.last_executed = self.last_executed[-50:]
            self.last_data = {"last": f"{side} {sym} {vol}", "paper": paper}
            self.say(f"{'📝 PAPER' if paper else '✅ LIVE'} EXECUTED — {side} {sym} {vol} lot @ {plan['entry']:.5f} · "
                     f"SL {plan['sl']:.5f} · TP {plan['tp']:.5f} · {plan['confidence']}% confidence",
                     "success", "order", {"plan": plan, "result": res})
            config.journal({"event": "order_executed", "paper": paper, "mode": mode, "plan": plan, "result": res})
        else:
            self.errors += 1
            self.say(f"Order FAILED for {sym}: {res['message']}", "error", "order", {"plan": plan})
            config.journal({"event": "order_failed", "mode": mode, "plan": plan, "result": res})
        return res

    # ---- management loop --------------------------------------------------
    def manage(self, settings: dict, mode: str = "") -> dict:
        """Breakeven moves, time stops, paper SL/TP fills, broker reconciliation.

        `mode` is the engine's current mode: in Grind Mode the "Trail to
        breakeven at 1R" switch (grind.trail_to_breakeven) decides whether the
        stop is moved to breakeven; every other mode always does it.
        """
        rcfg = config.risk_cfg_for_mode(settings, mode or "auto")
        gcfg = settings.get("grind", {})
        be_at = float(rcfg.get("breakeven_at_r", 1.0))
        if mode == "grind" and not gcfg.get("trail_to_breakeven", True):
            be_at = 0.0
        # the grind time stop belongs to Grind Mode only; other modes use their own
        time_stop = (int(gcfg.get("time_stop_minutes", 0) or 0) if mode == "grind"
                     else int(rcfg.get("time_stop_minutes", 0) or 0))
        actions = []
        try:
            live_positions = LINK.positions()
        except Exception:
            live_positions = []
        live_by_id = {int(p.get("id") or 0): p for p in live_positions}

        for t in STORE.open_trades():
            if t.get("owner") == "agent_o":
                continue          # Agent O runs its own AI position management
            sym, side = t["symbol"], t["side"]
            try:
                px = FEED.price(sym)
            except Exception:
                continue
            bid, ask = float(px.get("bid") or 0), float(px.get("ask") or 0)
            cur = ask if side == "BUY" else bid
            if not cur:
                continue
            vpu = float(t.get("value_per_unit") or 1.0)
            entry = float(t["entry"])
            sl, tp = float(t["sl"]), float(t["tp"])
            r_now = risk.r_multiple(entry, sl, cur, side)
            floating = (cur - entry) * (1 if side == "BUY" else -1) * vpu * float(t["volume"])

            if t.get("paper"):
                hit_sl = (cur <= sl) if side == "BUY" else (cur >= sl)
                hit_tp = (cur >= tp) if side == "BUY" else (cur <= tp)
                if hit_sl or hit_tp:
                    exit_px = sl if hit_sl else tp
                    pnl = (exit_px - entry) * (1 if side == "BUY" else -1) * vpu * float(t["volume"])
                    STORE.update_trade(t["id"], status="closed", pnl=round(pnl, 2), exit=exit_px,
                                       closed_at=time.time(), close_reason="SL" if hit_sl else "TP",
                                       r_multiple=round(r_now, 2))
                    self.say(f"{'⛔ SL' if hit_sl else '🎯 TP'} hit on paper trade {sym} — PnL ${pnl:+.2f}",
                             "success" if pnl > 0 else "warn", "order", {"trade": t["id"]})
                    actions.append({"action": "close_paper", "symbol": sym, "pnl": round(pnl, 2)})
                    continue
                STORE.update_trade(t["id"], pnl=round(floating, 2), r_now=round(r_now, 2))
            else:
                pid = int(t.get("broker_position_id") or 0)
                live = live_by_id.get(pid)
                if pid and live is None:
                    res = None
                    try:
                        res = LINK.position_result(pid)
                    except Exception:
                        res = None
                    if res:
                        pnl = float(res.get("profit") or 0.0)
                        reason = res.get("reason") or "closed-on-broker"
                        exit_px = float(res.get("exit") or cur)
                        risk_amt = float(t.get("risk_amount") or 0.0)
                        r_fin = (pnl / risk_amt) if risk_amt else r_now
                        STORE.update_trade(t["id"], status="closed", pnl=round(pnl, 2), exit=exit_px,
                                           closed_at=time.time(), close_reason=reason,
                                           r_multiple=round(r_fin, 2))
                    else:
                        pnl = float(t.get("pnl") or 0.0)
                        STORE.update_trade(t["id"], status="closed", pnl=round(pnl, 2), closed_at=time.time(),
                                           close_reason="closed-on-broker", r_multiple=round(r_now, 2))
                    self.say(f"Broker closed {sym} (id {pid}) — realised ${pnl:+.2f}",
                             "success" if pnl > 0 else "warn", "order")
                    continue
                if live:
                    STORE.update_trade(t["id"], pnl=round(float(live.get("profit") or 0), 2),
                                       r_now=round(r_now, 2))

            # breakeven move once +1R
            if be_at > 0 and r_now >= be_at and not t.get("be_moved"):
                new_sl = entry + (0.02 * abs(entry - sl)) * (1 if side == "BUY" else -1)
                try:
                    if t.get("paper"):
                        STORE.update_trade(t["id"], sl=new_sl, be_moved=True)
                    else:
                        LINK.call("modify_position", id=int(t["broker_position_id"]),
                                  stop_loss=float(new_sl), take_profit=float(tp))
                        STORE.update_trade(t["id"], sl=new_sl, be_moved=True)
                    self.say(f"🔒 {sym}: moved stop to breakeven {new_sl:.5f} at +{r_now:.2f}R", "success", "risk")
                    actions.append({"action": "breakeven", "symbol": sym})
                except Exception as exc:
                    self.say(f"breakeven move failed for {sym}: {exc}", "warn", "risk")

            # time stop
            if time_stop > 0 and (time.time() - float(t.get("opened_at") or time.time())) > time_stop * 60 and r_now < 0.25:
                try:
                    if t.get("paper"):
                        STORE.update_trade(t["id"], status="closed", pnl=round(floating, 2), exit=cur,
                                           closed_at=time.time(), close_reason="time-stop")
                    else:
                        LINK.close_position(int(t["broker_position_id"]))
                        STORE.update_trade(t["id"], status="closed", pnl=round(floating, 2), exit=cur,
                                           closed_at=time.time(), close_reason="time-stop")
                    self.say(f"⏱ Time stop: {sym} closed after {time_stop}m with {r_now:.2f}R", "warn", "order")
                    actions.append({"action": "time_stop", "symbol": sym})
                except Exception as exc:
                    self.say(f"time stop failed for {sym}: {exc}", "warn", "order")
        return {"actions": actions, "open": len(STORE.open_trades())}


RESEARCHER = Researcher()
ANALYST = Analyst()
RISK_MANAGER = RiskManager()
SUPERVISOR = Supervisor()
ALL_AGENTS = [RESEARCHER, ANALYST, RISK_MANAGER, SUPERVISOR]


def agents_snapshot() -> list[dict]:
    return [a.snapshot() for a in ALL_AGENTS]
