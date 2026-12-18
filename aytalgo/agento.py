"""
agento.py — AGENT O: the AI trader.

Agent O is not a rule list with an LLM sticker on it.  It is a full trading
process built around four professional *personas*, each with its own
timeframes, risk budget, stop logic, targets and holding horizon:

    ⚡ The Scalper      M1 entries, M5/M15 context, seconds→minutes, tight stops
    🕐 The Intraday     M5 entries, M15/H1 context, minutes→hours, flat-ish
    📅 The Day Trader   M15 entries, H1/H4 bias, a few trades per day
    🌊 The Swing Trader H1 entries, H4/D1 bias, days, wide stops, big R

For every candidate symbol Agent O:

  1. READS THE CHART — pulls 3 timeframes from MetaTrader, computes the full
     indicator set (EMA stack, RSI, ADX/DI, ATR, MACD, Bollinger, Stochastic,
     VWAP), market structure (HH/HL/LH/LL, BOS, CHoCH), support/resistance
     clusters, fair-value gaps, order blocks, liquidity sweeps, candle
     patterns and RSI divergence — and renders a compact, readable brief with
     the raw candles, exactly what a trader would look at on a chart.
  2. THINKS — sends that brief to the LLM (DeepSeek/OpenAI/Claude/…) with the
     persona's mandate and a strict JSON contract, so the model must commit to
     a decision, a stop, a target, a thesis and an invalidation.  The
     mechanical quant ensemble, the user's Strategy-Mode mandate and Agent O's
     own recent results are included as context (the AI self-corrects).
  3. VALIDATES — every AI idea goes through hard house rules: stop must sit
     beyond structure, respect the broker's minimum stop distance, stay inside
     the persona's ATR envelope; target must pay at least the persona R:R;
     conviction must clear the threshold; the idea must be executable at
     market right now.  The AI can never bypass risk.
  4. SIZES — from the broker's real contract spec (lot step / min lot / value
     per price unit) so it works the same on Volatility 75, Step Index, Boom
     1000 or EURUSD.
  5. EXECUTES — paper or straight to MetaTrader 5 (market order + SL/TP),
     verified against the broker's open positions.
  6. MANAGES — deterministic protection (break-even, ATR trailing, time stop,
     hard SL/TP, broker reconciliation) plus an AI re-read of the chart: the
     model can say HOLD, TIGHTEN (new stop) or CLOSE when the thesis is dead.

Everything is journaled and streamed to the dashboard (Agent O pane).
"""
from __future__ import annotations

import collections
import datetime as _dt
import json
import math
import os
import threading
import time

from . import config, indicators as ind, llm, risk, strategies, symbols, tokens
from .agents import FEED, SUPERVISOR, SESSION_LABEL, session_now
from .mt5link import LINK, MT5Error
from .store import STORE

# ---------------------------------------------------------------------------
# the four personas
# ---------------------------------------------------------------------------
PERSONAS: dict[str, dict] = {
    "scalper": {
        "key": "scalper", "label": "The Scalper", "icon": "⚡",
        "tagline": "Seconds to minutes · tight stops · high cadence",
        "entry_tf": "M1", "confirm_tf": "M5", "context_tf": "M15",
        "candles": {"M1": 120, "M5": 120, "M15": 150},
        "risk_pct": 0.5, "max_open": 3, "max_trades_day": 40, "max_trades_hour": 15,
        "min_conviction": 68, "min_rr": 1.3, "tp_rr": 1.6,
        "sl_atr": 1.1, "max_sl_atr": 2.4,
        "breakeven_r": 0.6, "trail_after_r": 0.8, "trail_atr": 0.9,
        "time_stop_min": 25, "max_hold_min": 45,
        "scan_interval": 15, "ai_review_sec": 35, "max_candidates": 3,
        "min_atr_pct": 0.03, "max_spread_atr": 0.30, "cooldown_sec": 180,
        "style": ("You scalp momentum and liquidity on M1. You only take trades where "
                  "the M1 order flow is aligned with M5 structure, the spread is a small "
                  "fraction of the candle range, and there is a clear level to lean your "
                  "stop against. You take profit fast, you never widen a stop, and you "
                  "never hold through a losing structure."),
        "rules": [
            "Trade M1 setups that agree with the M5 structure — never fight the M5 swing.",
            "Stop goes just beyond the M1 structure/swing that invalidates the idea (ATR-scaled).",
            "Target at least 1.3R; take the money early if momentum stalls.",
            "Skip illiquid / wide-spread moments: if spread > 30% of the entry-TF ATR, WAIT.",
        ],
    },
    "intraday": {
        "key": "intraday", "label": "The Intraday", "icon": "🕐",
        "tagline": "Minutes to hours · M5 entries · structured pullbacks",
        "entry_tf": "M5", "confirm_tf": "M15", "context_tf": "H1",
        "candles": {"M5": 200, "M15": 200, "H1": 200},
        "risk_pct": 0.75, "max_open": 3, "max_trades_day": 14, "max_trades_hour": 6,
        "min_conviction": 65, "min_rr": 1.7, "tp_rr": 2.0,
        "sl_atr": 1.4, "max_sl_atr": 3.0,
        "breakeven_r": 0.9, "trail_after_r": 1.0, "trail_atr": 1.2,
        "time_stop_min": 150, "max_hold_min": 480,
        "scan_interval": 25, "ai_review_sec": 75, "max_candidates": 3,
        "min_atr_pct": 0.03, "max_spread_atr": 0.28, "cooldown_sec": 180,
        "style": ("You trade the intraday swing: the M15 trend and the M5 pullback. "
                  "You wait for price to come to a level (EMA20/50, prior structure, "
                  "fair-value gap) and for a rejection candle before you commit. You "
                  "let winners run to 2R while trailing behind structure."),
        "rules": [
            "Bias comes from the M15/H1 structure; the M5 chart gives you the entry.",
            "Buy pullbacks into support in an uptrend, sell rallies into resistance in a downtrend.",
            "Stop beyond the pullback swing (ATR-scaled); target at least 1.7R.",
            "No fresh entry in the last hour of a thin session or when ATR collapses.",
        ],
    },
    "daytrader": {
        "key": "daytrader", "label": "The Day Trader", "icon": "📅",
        "tagline": "A few high-quality trades per day · H1/H4 bias",
        "entry_tf": "M15", "confirm_tf": "H1", "context_tf": "H4",
        "candles": {"M15": 220, "H1": 220, "H4": 200},
        "risk_pct": 1.0, "max_open": 2, "max_trades_day": 5, "max_trades_hour": 2,
        "min_conviction": 66, "min_rr": 2.0, "tp_rr": 2.4,
        "sl_atr": 1.8, "max_sl_atr": 3.5,
        "breakeven_r": 1.0, "trail_after_r": 1.2, "trail_atr": 1.6,
        "time_stop_min": 420, "max_hold_min": 1080,
        "scan_interval": 45, "ai_review_sec": 150, "max_candidates": 3,
        "min_atr_pct": 0.04, "max_spread_atr": 0.25, "cooldown_sec": 300,
        "style": ("You are selective. You look for the day's real narrative: a clean H1 "
                  "trend, a key H4 level, a liquidity event at the open or a breakout "
                  "that holds its retest. Two good trades a day is a great day — you "
                  "do not force setups."),
        "rules": [
            "Only trade when H1 and H4 agree, or when price is at a major H4 level reacting.",
            "Entry on M15 confirmation (break-retest, sweep-reclaim, or trend continuation).",
            "Stop beyond the M15/H1 swing; target at least 2R.",
            "Max two new trades a day; never revenge-trade after a loss.",
        ],
    },
    "swing": {
        "key": "swing", "label": "The Swing Trader", "icon": "🌊",
        "tagline": "Days in a trade · H4/D1 bias · big R multiples",
        "entry_tf": "H1", "confirm_tf": "H4", "context_tf": "D1",
        "candles": {"H1": 240, "H4": 240, "D1": 200},
        "risk_pct": 1.25, "max_open": 2, "max_trades_day": 2, "max_trades_hour": 1,
        "min_conviction": 63, "min_rr": 2.5, "tp_rr": 3.0,
        "sl_atr": 2.2, "max_sl_atr": 4.5,
        "breakeven_r": 1.0, "trail_after_r": 1.5, "trail_atr": 2.2,
        "time_stop_min": 0, "max_hold_min": 10080,
        "scan_interval": 60, "ai_review_sec": 300, "max_candidates": 2,
        "min_atr_pct": 0.05, "max_spread_atr": 0.22, "cooldown_sec": 600,
        "style": ("You think in weeks. You want the H4/D1 picture: a dominant trend, a "
                  "big range edge, or a completed liquidity sweep of a multi-day level. "
                  "You accept drawdown inside the trade because your stop is wide and "
                  "your target is 3R or more."),
        "rules": [
            "Bias strictly from H4/D1 structure; the H1 chart times the entry.",
            "Enter on H1 confirmation at a major level (S/R, FVG, order block, sweep).",
            "Stop beyond the H4 swing; target at least 2.5R.",
            "Ignore intraday noise; once a day is enough.",
        ],
    },
}
PERSONA_ORDER = ["scalper", "intraday", "daytrader", "swing"]

# ---------------------------------------------------------------------------
# LLM contracts
# ---------------------------------------------------------------------------
DECISION_SCHEMA = """{
  "analysis": "<= 45 words: what price is doing right now and why",
  "bias": "bullish | bearish | neutral",
  "decision": "BUY | SELL | WAIT",
  "conviction": 0-100,
  "setup": "pullback | breakout-retest | sweep-reclaim | trend-continuation | momentum | range-fade | other",
  "entry": number,
  "stop_loss": number,
  "take_profit": number,
  "rr": number,
  "thesis": "<= 25 words",
  "invalidation": "<= 20 words: the exact condition that kills this idea",
  "manage": "<= 20 words: how to trail this position",
  "key_levels": {"resistance": [numbers], "support": [numbers]}
}"""

MANAGE_SCHEMA = """{
  "action": "HOLD | TIGHTEN | CLOSE",
  "new_sl": number,
  "reason": "<= 25 words",
  "confidence": 0-100
}"""


def _f(x, default=None):
    try:
        if x is None or x == "" or (isinstance(x, str) and x.strip().lower() in ("null", "none", "nan")):
            return default
        return float(x)
    except (TypeError, ValueError):
        return default


def _now_iso() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _tf_seconds(tf: str) -> int:
    return {"M1": 60, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400,
            "D1": 86400}.get(str(tf).upper(), 900)


# ---------------------------------------------------------------------------
# Agent O
# ---------------------------------------------------------------------------
class AgentO:
    key = "agent_o"
    name = "Agent O"
    icon = "🧠"
    role = "AI trader · reads the chart · decides · executes · manages"

    def __init__(self):
        self.status = "idle"
        self.last_message = "ready"
        self.last_ts = 0.0
        self.runs = 0
        self.errors = 0
        self.last_latency = 0.0

        self._manage_thread: threading.Thread | None = None
        self._scan_thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self._scan_busy = False

        self.decisions: collections.deque = collections.deque(maxlen=140)
        self.market: dict[str, dict] = {}
        self.last_thought = ""
        self.counters = {"scans": 0, "llm_calls": 0, "llm_errors": 0, "trades_today": 0,
                         "vetoed": 0, "waits": 0, "reviews": 0, "last_scan_at": 0.0,
                         "last_llm_at": 0.0, "last_manage_at": 0.0,
                         "llm_skipped": 0, "budget_blocks": 0}
        self._budget_said_at = 0.0
        self._llm_times: collections.deque = collections.deque(maxlen=200)
        self._review_due: dict[str, float] = {}
        self._cooldown: dict[str, float] = {}
        self._day = time.strftime("%Y-%m-%d")
        self._trades_today = 0
        self._decisions_file = os.path.join(config.DATA_DIR, "agent_o_decisions.jsonl")

    # ------------------------------------------------------------------ state
    def cfg(self, settings: dict | None = None) -> dict:
        s = settings or config.settings()
        return dict(s.get("agent_o", {}) or {})

    def persona(self, settings: dict | None = None, key: str | None = None) -> dict:
        s = settings or config.settings()
        c = self.cfg(s)
        pkey = key or c.get("persona") or "scalper"
        base = dict(PERSONAS.get(pkey, PERSONAS["scalper"]))
        over = (c.get("persona_overrides") or {}).get(pkey) or {}
        for k, v in over.items():
            if v not in (None, ""):
                base[k] = v
        return base

    @property
    def running(self) -> bool:
        return bool(self._manage_thread and self._manage_thread.is_alive())

    def say(self, msg: str, level: str = "info", kind: str = "agent_o", data: dict | None = None):
        self.last_message = msg
        self.last_ts = time.time()
        STORE.emit(kind=kind, msg=msg, agent=self.key, level=level, data=data or {})
        return msg

    def snapshot(self) -> dict:
        s = config.settings()
        c = self.cfg(s)
        p = self.persona(s)
        open_trades = [t for t in STORE.open_trades() if t.get("owner") == "agent_o"]
        return {
            "key": self.key, "name": self.name, "icon": self.icon, "role": self.role,
            "status": "working" if self.running else "idle", "running": self.running,
            "last_message": self.last_message, "last_ts": self.last_ts, "runs": self.runs,
            "errors": self.errors, "latency": self.last_latency,
            "persona": p["key"], "persona_meta": {k: v for k, v in p.items() if k not in ("style", "rules")},
            "personas": [{k: v for k, v in PERSONAS[k].items() if k not in ("candles",)} for k in PERSONA_ORDER],
            "config": c, "thought": self.last_thought,
            "decisions": list(self.decisions)[-60:],
            "counters": dict(self.counters),
            "positions": [self._decorate_open(t) for t in open_trades],
            "market": self.market,
            "stats": self.stats(),
            "governor": self.governor(s),
            "brain": self.brain_info(s),
            "tokens": tokens.brief(s),
            "strategy": {k: v for k, v in (((s.get("agent_mode") or {}).get("selected") or {})).items()
                         if k != "playbook"},
            "strategy_mode": "curated" if (s.get("agent_mode") or {}).get("selected_id") else "free",
        }

    def stats(self) -> dict:
        """Agent O performance, overall and per persona."""
        closed = [t for t in STORE.closed_trades() if t.get("owner") == "agent_o"]
        open_t = [t for t in STORE.open_trades() if t.get("owner") == "agent_o"]

        def agg(rows):
            wins = [t for t in rows if float(t.get("pnl") or 0) > 0]
            losses = [t for t in rows if float(t.get("pnl") or 0) <= 0]
            gw = sum(float(t.get("pnl") or 0) for t in wins)
            gl = abs(sum(float(t.get("pnl") or 0) for t in losses))
            n = len(rows)
            rs = [float(t.get("r_multiple") or 0) for t in rows]
            return {"trades": n, "wins": len(wins), "losses": len(losses),
                    "win_rate": round(100.0 * len(wins) / n, 1) if n else 0.0,
                    "net_pnl": round(gw - gl, 2), "profit_factor": round(gw / gl, 2) if gl else (round(gw, 2) if gw else 0.0),
                    "avg_r": round(sum(rs) / n, 2) if n else 0.0,
                    "expectancy_r": round(sum(rs) / n, 2) if n else 0.0,
                    "best": round(max([float(t.get("pnl") or 0) for t in rows]), 2) if rows else 0.0,
                    "worst": round(min([float(t.get("pnl") or 0) for t in rows]), 2) if rows else 0.0}

        by_p = {}
        for t in closed:
            by_p.setdefault(t.get("persona") or "unknown", []).append(t)
        out = agg(closed)
        out["open"] = len(open_t)
        out["floating"] = round(sum(float(t.get("pnl") or 0) for t in open_t), 2)
        out["by_persona"] = {k: agg(v) for k, v in by_p.items()}
        out["by_source"] = {}
        for src in ("llm", "quant"):
            rows = [t for t in closed if (t.get("ai") or {}).get("source", "llm") == src]
            if rows:
                out["by_source"][src] = agg(rows)
        return out

    def brain_info(self, s: dict | None = None) -> dict:
        s = s or config.settings()
        c = self.cfg(s)
        l = s.get("llm", {}) or {}
        enabled = llm.is_enabled(s)
        model = c.get("model") or llm._model(s)  # noqa: SLF001
        if c.get("brain") == "quant":
            state = "quant"
        elif enabled:
            state = "llm"
        else:
            state = "quant (no LLM configured)"
        return {"state": state, "llm_enabled": enabled, "provider": l.get("provider"),
                "model": model, "base_model": llm._model(s),  # noqa: SLF001
                "calls_min": len([t for t in self._llm_times if time.time() - t < 60])}

    # ------------------------------------------------------------------ lifecycle
    def activate(self) -> dict:
        with self._lock:
            if self.running:
                return {"ok": True, "message": "Agent O already running"}
            self._stop.clear()
            self._day = time.strftime("%Y-%m-%d")
            self._trades_today = 0
            self._manage_thread = threading.Thread(target=self._manage_loop, name="agent-o-manage", daemon=True)
            self._scan_thread = threading.Thread(target=self._scan_loop, name="agent-o-scan", daemon=True)
            self._manage_thread.start()
            self._scan_thread.start()
            config.patch_settings({"agent_o": {"enabled": True}})
            p = self.persona()
            self.say(f"🧠 Agent O online — {p['icon']} {p['label']} · {p['entry_tf']} entries / "
                     f"{p['confirm_tf']} confirmation · risk {p['risk_pct']}% per trade · "
                     f"brain: {self.brain_info()['state']}", "success", "agent_o")
            config.journal({"event": "agent_o_start", "persona": p["key"]})
            return {"ok": True, "message": f"Agent O running as {p['label']}", "persona": p["key"]}

    def deactivate(self, reason: str = "user") -> dict:
        with self._lock:
            self._stop.set()
            config.patch_settings({"agent_o": {"enabled": False}})
            self._manage_thread = None
            self._scan_thread = None
            self.say(f"Agent O stopped ({reason}) — open trades are left untouched on the broker",
                     "warn", "agent_o")
            config.journal({"event": "agent_o_stop", "reason": reason})
            return {"ok": True, "message": "Agent O stopped"}

    def _manage_loop(self) -> None:
        while not self._stop.is_set():
            try:
                s = config.settings()
                c = self.cfg(s)
                iv = max(2, int(c.get("manage_interval", 6)))
                if not LINK.connected:
                    st = LINK.connect()
                    if not st.get("connected"):
                        self.say(f"MT5 reconnect failed: {st.get('error')}", "error", "error")
                        self._stop.wait(iv)
                        continue
                self.manage_pass(s)
                self.counters["last_manage_at"] = time.time()
                self.status = "working"
            except Exception as exc:  # noqa: BLE001
                self.errors += 1
                self.say(f"manage loop error: {str(exc)[:200]}", "error", "error")
            self._stop.wait(max(2, int(self.cfg().get("manage_interval", 6))))

    def _scan_loop(self) -> None:
        while not self._stop.is_set():
            try:
                s = config.settings()
                c = self.cfg(s)
                eff = tokens.effective(s)
                iv = max(5, int(round(int(c.get("scan_interval", 20)) * float(eff.get("scan_interval_mult") or 1.0))))
                g = tokens.gate(s, "decision")
                if g.get("state") == "slow":
                    iv = max(5, iv * 2)          # on_limit=slow → halve the cadence
                if not g.get("allowed"):
                    self._note_budget(g.get("reason", "token budget reached"))
                if LINK.connected:
                    # 1) let the AI re-read the chart of every open trade (rate limited
                    #    per trade by persona.ai_review_sec) -> HOLD / TIGHTEN / CLOSE
                    try:
                        if c.get("review_open_positions", True) and llm.is_enabled(s) \
                                and c.get("brain", "llm") != "quant":
                            self.review_positions(s)
                    except Exception as exc:  # noqa: BLE001
                        self.say(f"review loop error: {str(exc)[:160]}", "warn", "error")
                    # 2) look for new setups
                    self.scan(s)
                    self.counters["last_scan_at"] = time.time()
                self._stop.wait(iv)
            except Exception as exc:  # noqa: BLE001
                self.errors += 1
                self.say(f"scan loop error: {str(exc)[:200]}", "error", "error")
                self._stop.wait(8)

    # ====================================================================
    # 1. READING THE CHART
    # ====================================================================
    def _tf_block(self, symbol: str, tf: str, count: int) -> dict | None:
        try:
            candles = FEED.candles(symbol, tf, count)
        except Exception:
            return None
        if not candles or len(candles) < 40:
            return None
        snap = ind.snapshot(candles)
        if not snap.get("ok"):
            return None
        return {"tf": tf, "candles": candles, "snap": snap}

    def read_chart(self, symbol: str, persona: dict) -> dict | None:
        """Multi-timeframe read of a symbol: candles + indicators + structure."""
        blocks = {}
        for tf, n in (persona.get("candles") or {"M1": 120, "M5": 120, "M15": 150}).items():
            b = self._tf_block(symbol, tf, int(n))
            if b:
                blocks[tf] = b
        entry_tf = persona.get("entry_tf", "M1")
        confirm_tf = persona.get("confirm_tf", "M5")
        if entry_tf not in blocks or confirm_tf not in blocks:
            return None
        try:
            px = FEED.price(symbol)
        except Exception:
            px = {}
        bid, ask = _f(px.get("bid"), 0.0), _f(px.get("ask"), 0.0)
        if not bid or not ask:
            return None
        spec = symbols.CATALOG.spec(symbol)
        e = blocks[entry_tf]
        c = blocks[confirm_tf]
        atr_e = float(e["snap"].get("atr") or 0.0)
        spread = max(0.0, ask - bid) or risk.spread_cost(symbol, bid, spec)
        return {
            "symbol": symbol, "spec": spec, "bid": bid, "ask": ask, "mid": (bid + ask) / 2,
            "spread": spread, "spread_atr": (spread / atr_e) if atr_e else None,
            "spread_pct": (spread / ask * 100.0) if ask else 0.0,
            "blocks": blocks, "entry_tf": entry_tf, "confirm_tf": confirm_tf,
            "context_tf": persona.get("context_tf", "M15"),
            "atr": atr_e, "min_stop": risk.min_stop_distance(symbol, bid, spec),
            "ts": time.time(),
        }

    # ---- market context -------------------------------------------------
    @staticmethod
    def _stack(snap: dict) -> str:
        e9, e20, e50, e200 = snap.get("ema9"), snap.get("ema20"), snap.get("ema50"), snap.get("ema200")
        if not (e9 and e20 and e50):
            return "n/a"
        if e9 > e20 > e50:
            s = "bullish stack (9>20>50)"
        elif e9 < e20 < e50:
            s = "bearish stack (9<20<50)"
        elif e9 > e20:
            s = "short-term up, mixed"
        else:
            s = "short-term down, mixed"
        if e200:
            s += ", above EMA200" if snap["price"] > e200 else ", below EMA200"
        return s

    def _tf_line(self, tf: str, b: dict) -> str:
        s = b["snap"]
        st = s.get("structure") or {}
        price = float(s.get("price") or 0.0)
        digits = 2 if abs(price) >= 1000 else (3 if abs(price) >= 10 else 5)
        rsi = s.get("rsi") or 50.0
        adx = s.get("adx") or 0.0
        atr = s.get("atr") or 0.0
        mid = s.get("bb_mid") or price
        up, lo = s.get("bb_upper") or mid, s.get("bb_lower") or mid
        pb = ((price - lo) / (up - lo) * 100.0) if up > lo else 50.0
        hist = s.get("macd_hist") or 0.0
        candles = b["candles"]
        vols = [float(x.get("volume") or 0) for x in candles[-20:]]
        avg_v = sum(vols[:-1]) / max(1, len(vols) - 1)
        vratio = (vols[-1] / avg_v) if avg_v else 0.0
        hi = max(float(x["high"]) for x in candles[-60:])
        lov = min(float(x["low"]) for x in candles[-60:])
        rpos = ((price - lov) / (hi - lov) * 100.0) if hi > lov else 50.0
        highs = "/".join(st.get("high_labels") or []) or "-"
        lows = "/".join(st.get("low_labels") or []) or "-"
        parts = [
            f"{tf:<3}",
            f"close {price:.{digits}f}",
            f"trend {st.get('trend', 'n/a')} (highs {highs} lows {lows})",
        ]
        if st.get("bos"):
            parts.append(f"BOS {st.get('bos')}")
        if st.get("choch"):
            parts.append(f"CHoCH {st.get('choch')}")
        parts += [
            f"EMA {self._stack(s)}",
            f"RSI {rsi:.1f}",
            f"ADX {adx:.1f} (+DI {s.get('plus_di', 0):.1f}/-DI {s.get('minus_di', 0):.1f})",
            f"ATR {atr:.6g} ({s.get('atr_pct', 0):.2f}%)",
            f"MACD hist {hist:+.6g}",
            f"BB %B {pb:.0f}% (width {s.get('bb_width', 0):.6g})",
            f"Stoch {s.get('stoch_k', 0):.0f}/{s.get('stoch_d', 0):.0f}",
            f"vol {vratio:.2f}x avg(20)",
            f"range pos {rpos:.0f}% of last 60",
        ]
        return " | ".join(parts)

    @staticmethod
    def _digits_hint(price: float) -> float:
        p = abs(float(price or 0))
        if p >= 1000:
            return 0.01
        if p >= 10:
            return 0.001
        return 0.00001

    @staticmethod
    def _fmt_levels(levels: list, n: int = 3) -> str:
        out = []
        for lv in (levels or [])[:n]:
            if isinstance(lv, dict):
                out.append(f"{lv.get('price'):.6g} ({lv.get('touches', 0)} touches)")
            else:
                out.append(f"{lv:.6g}")
        return ", ".join(out) or "none"

    def _structure_lines(self, ctx: dict) -> list[str]:
        b = ctx["blocks"][ctx["entry_tf"]]
        s = b["snap"]
        st = s.get("structure") or {}
        sr = s.get("sr") or {}
        lines = []
        lines.append(f"last swing high {self._g(st.get('last_swing_high'))} · last swing low {self._g(st.get('last_swing_low'))}"
                     f" · bull/bear points {st.get('bull_points', 0)}/{st.get('bear_points', 0)}")
        lines.append(f"resistance: {self._fmt_levels(sr.get('resistance'))}")
        lines.append(f"support:    {self._fmt_levels(sr.get('support'))}")
        fvg = s.get("fvg") or []
        if fvg:
            lines.append("fair-value gaps: " + "; ".join(
                f"{g['kind']} {g['bottom']:.6g}–{g['top']:.6g} ({len(b['candles']) - 1 - g['i']} bars old)"
                for g in fvg[-4:]))
        ob = s.get("order_blocks") or []
        if ob:
            lines.append("order blocks: " + "; ".join(
                f"{o['kind']} {o['bottom']:.6g}–{o['top']:.6g} ({len(b['candles']) - 1 - o['i']} bars old)"
                for o in ob[-3:]))
        sw = s.get("sweep") or {}
        if sw.get("bullish") or sw.get("bearish"):
            lines.append(f"liquidity sweep: {'bullish (wick below prior low, reclaimed)' if sw.get('bullish') else ''}"
                         f"{' ' if sw.get('bullish') and sw.get('bearish') else ''}"
                         f"{'bearish (wick above prior high, rejected)' if sw.get('bearish') else ''}")
        pat = s.get("patterns") or {}
        pats = [p for p in (pat.get("last"), pat.get("engulfing") and pat.get("engulfing") + " engulfing",
                            pat.get("pin"), "inside bar" if pat.get("inside_bar") else None) if p and p != "none"]
        if pats:
            lines.append("candle patterns: " + ", ".join(str(p) for p in pats) + f" (body {pat.get('body_frac', 0) * 100:.0f}%)")
        if s.get("divergence"):
            lines.append(f"RSI divergence: {s['divergence']}")
        vwap = s.get("vwap")
        if vwap:
            lines.append(f"session VWAP {vwap:.6g} — price {'above' if s['price'] > vwap else 'below'} it")
        return lines

    @staticmethod
    def _g(v) -> str:
        return "n/a" if v is None else f"{float(v):.6g}"

    @staticmethod
    def _ohlc_table(candles: list[dict], n: int = 30) -> str:
        rows = ["time,open,high,low,close,volume"]
        for c in candles[-n:]:
            t = str(c.get("time", ""))
            hhmm = t[11:16] if len(t) >= 16 else t
            digits = max(0, min(6, len(str(c.get("close", 0)).split(".")[-1]) if "." in str(c.get("close", 0)) else 2))
            rows.append(f"{hhmm},{c['open']:.{digits}f},{c['high']:.{digits}f},{c['low']:.{digits}f},"
                        f"{c['close']:.{digits}f},{int(float(c.get('volume') or 0))}")
        return "\n".join(rows)

    # ====================================================================
    # 2. DECIDING
    # ====================================================================
    def _note_budget(self, reason: str) -> None:
        """Say it once every few minutes, not on every scan."""
        now = time.time()
        if now - float(self._budget_said_at or 0) < 240:
            return
        self._budget_said_at = now
        self.say(f"🪙 Token Vault: {reason}", "warn", "risk")

    def _can_llm(self, s: dict) -> bool:
        c = self.cfg(s)
        eff = tokens.effective(s)
        # the consumption profile may pace the AI harder than the Agent O setting
        limit = min(int(c.get("max_llm_calls_per_min", 10) or 10),
                    int(eff.get("max_llm_calls_per_min") or 10))
        now = time.time()
        while self._llm_times and now - self._llm_times[0] > 60:
            self._llm_times.popleft()
        return len(self._llm_times) < max(1, limit)

    def _llm_cfg(self, s: dict, fast: bool | None = None, purpose: str = "decide") -> dict:
        """The LLM settings Agent O thinks with (persona model override applied).

        `mind` = "fast"  → reasoning models (DeepSeek v4 / R1) get their internal
                           thinking switched off: ~1-3 s per decision, plenty for
                           a structured chart brief.  Default for scalping.
        `mind` = "deep"  → full chain-of-thought, big token budget, slower and
                           more expensive — for swing / day-trade decisions.
        """
        llm_cfg = dict(s.get("llm", {}) or {})
        c = self.cfg(s)
        if c.get("model"):
            # the per-provider override wins inside llm.py, so set both
            llm_cfg["model"] = c["model"]
            provs = dict(llm_cfg.get("providers") or {})
            per = dict(provs.get(llm_cfg.get("provider")) or {})
            per["model"] = c["model"]
            provs[llm_cfg.get("provider")] = per
            llm_cfg["providers"] = provs
        eff = tokens.effective(s)
        # the Token Vault profile may force fast (low) or deep (high) thinking
        mind = (eff.get("mind") or c.get("mind") or "fast").lower()
        provider = (llm_cfg.get("provider") or "").lower()
        if fast is None:
            fast = mind != "deep"
        if provider == "deepseek":
            if fast:
                llm_cfg["extra_body"] = {"thinking": {"type": "disabled"}}
                llm_cfg.pop("reasoning_effort", None)
            else:
                llm_cfg.pop("extra_body", None)
                llm_cfg["reasoning_effort"] = "high"
        base_mt = int(c.get("max_tokens") or 0) or (1300 if fast else 6000)
        if not fast and base_mt < 4000:
            base_mt = 6000
        # ... and the profile caps the completion budget (the real token bill driver)
        cap = int(eff.get("review_max_tokens" if purpose == "review" else "decide_max_tokens") or 0)
        llm_cfg["max_tokens"] = min(base_mt, cap) if cap else base_mt
        llm_cfg["temperature"] = float(c.get("temperature") if c.get("temperature") is not None else 0.25)
        return {"llm": llm_cfg}

    def _quant_view(self, ctx: dict, s: dict) -> dict:
        blocks = ctx["blocks"]
        e, cf = blocks[ctx["entry_tf"]], blocks[ctx["confirm_tf"]]
        active = s.get("strategy", {}).get("active") or list(strategies.ENGINE_FUNCS)
        rules = dict(s.get("strategy", {}).get("custom_rules") or {})
        try:
            res = strategies.evaluate(ctx["symbol"], cf["snap"], e["snap"], cf["candles"], e["candles"],
                                      active=active, rules=rules)
        except Exception as exc:  # noqa: BLE001
            res = {"side": None, "confidence": 0.0, "reasons": [f"ensemble error: {exc}"], "signals": [], "best": None}
        return res

    def build_prompt(self, ctx: dict, persona: dict, s: dict, quant: dict) -> tuple[str, str]:
        sym = ctx["symbol"]
        spec = ctx["spec"]
        acc = {}
        try:
            acc = LINK.account()
        except Exception:
            acc = {}
        equity = _f(acc.get("equity"), 0.0) or 0.0
        c = self.cfg(s)
        risk_pct = float(c.get("risk_per_trade_pct") or persona.get("risk_pct") or 1.0)
        budget = equity * risk_pct / 100.0
        session = session_now()
        d = spec.get("digits", 2)
        # account kind is normalised in mt5link.resolve_account_type(); tell the
        # model the truth — a demo book still deserves real-money discipline.
        acct_kind = str(acc.get("account_type") or "demo").strip().lower()
        acct_desc = {
            "demo": "DEMO account (broker practice funds — trade it with the exact discipline you would use on real capital)",
            "contest": "CONTEST account (virtual funds)",
        }.get(acct_kind, "REAL-MONEY account (real capital at risk — protect it above every setup)")
        system = (
            f"You are AGENT O — a professional {persona['label']} on a MetaTrader 5 desk, "
            f"trading a {acct_desc} in {acc.get('currency', 'USD')}.\n"
            f"PERSONA: {persona['label']} — {persona['tagline']}.\n{persona['style']}\n"
            f"HOUSE RULES:\n- " + "\n- ".join(persona["rules"]) + "\n"
            f"- Risk per trade is {risk_pct:.2f}% of equity (~{budget:,.2f}). Proposal must respect it.\n"
            f"- The stop MUST sit beyond real structure and at least {ctx['min_stop']:.{d + 2}g} away from entry.\n"
            f"- The target must pay at least {persona['min_rr']}R. Recommended target: {persona['tp_rr']}R.\n"
            f"- Conviction below {max(float(c.get('min_conviction', 0) or 0), float(persona.get('min_conviction', 60)))} means WAIT.\n"
            f"- Entries must be executable at market NOW (BUY at the ask, SELL at the bid). If you need a "
            f"better price, choose WAIT.\n"
            f"- Protecting capital beats being in a trade. WAIT is a professional answer.\n"
            f"Reply with ONE JSON object matching this schema and nothing else:\n{DECISION_SCHEMA}"
        )
        lines = []
        lines.append(f"=== SYMBOL ===\n{sym} · {spec.get('path', '') or spec.get('cls')} · class {spec.get('cls')}"
                     f"{' (synthetic index — trades 24/7)' if spec.get('cls') in symbols.SYNTHETIC_CLASSES else ''}")
        lines.append(f"bid {ctx['bid']:.{d}f} / ask {ctx['ask']:.{d}f} · spread {ctx['spread']:.{d}f} "
                     f"({ctx['spread_pct']:.3f}% of price, {('%.2f' % ctx['spread_atr']) if ctx['spread_atr'] is not None else 'n/a'}× entry-TF ATR)")
        lines.append(f"digits {d} · min lot {spec.get('vol_min')} · lot step {spec.get('vol_step')} · "
                     f"max lot {spec.get('vol_max')} · $ per 1.0 price move per lot {spec.get('value_per_unit')} · "
                     f"broker min stop {ctx['min_stop']:.{d + 2}g}")
        lines.append(f"session {session} ({SESSION_LABEL.get(session, '')}) · {time.strftime('%H:%M')} UTC · "
                     f"account equity {equity:,.2f} {acc.get('currency', 'USD')} · leverage 1:{acc.get('leverage', '?')} · "
                     f"free margin {_f(acc.get('free_margin'), 0):,.2f}")
        lines.append("")
        lines.append(f"=== MULTI-TIMEFRAME READ ({persona['entry_tf']} entry · {persona['confirm_tf']} confirmation · "
                     f"{persona['context_tf']} context) ===")
        for tf in (persona["entry_tf"], persona["confirm_tf"], persona["context_tf"]):
            if tf in ctx["blocks"]:
                lines.append(self._tf_line(tf, ctx["blocks"][tf]))
        lines.append("")
        lines.append(f"=== STRUCTURE & LEVELS ({ctx['entry_tf']}) ===")
        lines.extend(self._structure_lines(ctx))
        lines.append("")
        lines.append(f"=== LAST 30 {ctx['entry_tf']} CANDLES (oldest → newest) ===")
        lines.append(self._ohlc_table(ctx["blocks"][ctx["entry_tf"]]["candles"], 30))
        lines.append("")
        lines.append("=== QUANT DESK VIEW (mechanical ensemble, for reference) ===")
        if quant.get("side"):
            lines.append(f"ensemble: {quant['side']} at {quant['confidence']}% · best engine {quant.get('best', {}).get('strategy') if quant.get('best') else 'n/a'}")
            for r in (quant.get("reasons") or [])[:5]:
                lines.append(f"  · {r}")
            sigs = ", ".join(f"{x['strategy']} {x['side']} {x['confidence']}" for x in (quant.get("signals") or [])[:4])
            if sigs:
                lines.append(f"  votes: {sigs}")
        else:
            lines.append("ensemble: no mechanical setup qualified — you may still find a discretionary setup, or WAIT.")
        mandate = (c.get("mandate") or s.get("strategy", {}).get("custom_text") or "").strip()
        if mandate:
            lines.append("")
            lines.append("=== TRADER'S MANDATE (the account owner's strategy — follow it strictly) ===")
            lines.append(mandate[:1200])
            interp = (s.get("strategy", {}).get("interpretation") or "").strip()
            if interp:
                lines.append(f"(desk interpretation: {interp[:400]})")
        fb = self._feedback_block(persona["key"])
        if fb:
            lines.append("")
            lines.append("=== YOUR OWN RECENT RESULTS (learn from them) ===")
            lines.extend(fb)
        lines.append("")
        lines.append(f"=== TASK ===\nDecide {sym} now as {persona['label']}. Return ONLY the JSON object.")
        return system, "\n".join(lines)

    def _feedback_block(self, persona_key: str) -> list[str]:
        rows = [t for t in STORE.closed_trades() if t.get("owner") == "agent_o" and t.get("persona") == persona_key][-6:]
        if not rows:
            return []
        out = []
        for t in rows:
            out.append(f"  {t.get('symbol')} {t.get('side')} → {(t.get('close_reason') or 'closed')} "
                       f"{(t.get('r_multiple') or 0):+.2f}R (${float(t.get('pnl') or 0):+.2f}) · "
                       f"thesis: {(t.get('thesis') or '')[:80]}")
        st = self.stats().get("by_persona", {}).get(persona_key, {})
        if st.get("trades"):
            out.append(f"  totals: {st['trades']} trades · {st['win_rate']}% win · {st['avg_r']:+.2f}R avg · PF {st['profit_factor']}")
        return out

    # ---- the LLM call ----------------------------------------------------
    def llm_decide(self, ctx: dict, persona: dict, s: dict, quant: dict) -> dict | None:
        if not llm.is_enabled(s) or self.cfg(s).get("brain") == "quant":
            return None
        g = tokens.gate(s, "decision")
        if not g.get("allowed"):
            self.counters["budget_blocks"] = self.counters.get("budget_blocks", 0) + 1
            self._note_budget(g.get("reason", "token budget reached"))
            return None
        if not self._can_llm(s):
            self.counters["llm_errors"] += 1
            return None
        system, user = self.build_prompt(ctx, persona, s, quant)
        t0 = time.time()
        self._llm_times.append(t0)
        self.counters["llm_calls"] += 1
        self.counters["last_llm_at"] = t0
        meta = {"kind": "decision", "symbol": ctx.get("symbol"), "persona": persona.get("key")}
        r = llm.chat(self._llm_cfg(s), [{"role": "user", "content": user}], system=system, meta=meta)
        if r.get("ok") and not (r.get("text") or "").strip():
            # reasoning models can burn the whole budget thinking -> retry fast
            r = llm.chat(self._llm_cfg(s, fast=True), [{"role": "user", "content": user}],
                         system=system, meta={**meta, "retry": True})
        if not r.get("ok"):
            self.counters["llm_errors"] += 1
            self.say(f"LLM error: {str(r.get('error'))[:180]}", "warn", "agent_o")
            return None
        data = llm.parse_json_block(r.get("text", ""))
        if not isinstance(data, dict):
            self.counters["llm_errors"] += 1
            self.say(f"LLM reply was not JSON (finish={r.get('finish')}): {str(r.get('text'))[:120]}",
                     "warn", "agent_o")
            return None
        data["_model"] = r.get("model")
        data["_latency"] = round(time.time() - t0, 2)
        data["_tokens"] = r.get("total_tokens")
        data["_cost_usd"] = r.get("cost_usd")
        return data

    # ---- the quant fallback ----------------------------------------------
    def quant_decide(self, ctx: dict, persona: dict, s: dict, quant: dict) -> dict | None:
        if not quant.get("side") or not quant.get("best"):
            return None
        side = quant["side"]
        best = quant["best"]
        entry = ctx["ask"] if side == "BUY" else ctx["bid"]
        atr = ctx["atr"] or 0.0
        sl_dist = max(float(best.get("sl_distance") or 0.0), atr * persona["sl_atr"] * 0.8, ctx["min_stop"])
        sl = entry - sl_dist if side == "BUY" else entry + sl_dist
        tp = risk.tp_from_rr(side, entry, sl, persona["tp_rr"], int(ctx["spec"].get("digits", 2)))
        return {
            "analysis": "Mechanical ensemble: " + "; ".join((quant.get("reasons") or [])[:3]),
            "bias": "bullish" if side == "BUY" else "bearish",
            "decision": side, "conviction": float(quant["confidence"]),
            "setup": best.get("strategy"), "entry": entry, "stop_loss": sl, "take_profit": tp,
            "rr": persona["tp_rr"], "thesis": (quant.get("reasons") or ["ensemble setup"])[0][:120],
            "invalidation": "ensemble signal invalidated if the setup's swing breaks",
            "manage": "trail behind structure; break-even at 1R", "_model": "quant", "_latency": 0.0,
        }

    # ---- the risk governor (equity-curve trading) ------------------------
    def governor(self, s: dict | None = None) -> dict:
        """Adaptive risk: a losing streak must shrink risk, not repeat itself.

        Professionals trade the equity curve.  After consecutive losses Agent O
        halving its risk, demanding more conviction and — on a real losing
        streak — pausing for a cooling-off window is worth more than any signal.
        """
        closed = [t for t in STORE.closed_trades() if t.get("owner") == "agent_o"]
        closed.sort(key=lambda t: float(t.get("closed_at") or 0))
        recent = closed[-10:]
        rs = [float(t.get("r_multiple") or 0.0) for t in recent]
        streak = 0
        for r in reversed(rs):
            if r <= 0:
                streak += 1
            else:
                break
        roll_r = round(sum(rs), 2)
        factor, boost, pause_min, note = 1.0, 0.0, 0, ""
        if streak >= 3:
            factor, boost, pause_min = 0.5, 8.0, 15
            note = f"{streak} losses in a row → risk ×0.5, conviction +8, {pause_min} min pause"
        elif roll_r <= -4.0:
            factor, boost = 0.5, 6.0
            note = f"last {len(recent)} trades net {roll_r:+.2f}R → risk ×0.5, conviction +6"
        elif roll_r >= 4.0:
            note = f"last {len(recent)} trades net {roll_r:+.2f}R → full risk"
        elif recent:
            note = f"last {len(recent)} trades net {roll_r:+.2f}R → normal risk"
        paused_until = 0.0
        if pause_min and closed:
            paused_until = float(closed[-1].get("closed_at") or 0.0) + pause_min * 60.0
        return {"factor": factor, "conviction_boost": boost, "roll_r": roll_r,
                "recent": len(recent), "streak": streak, "paused": time.time() < paused_until,
                "paused_until": paused_until, "pause_minutes": pause_min, "note": note}

    # ====================================================================
    # 3. VALIDATING THE AI'S IDEA
    # ====================================================================
    def validate(self, raw: dict, ctx: dict, persona: dict, s: dict, source: str) -> dict:
        """Turn the model's JSON into a tradable plan, or refuse it with a reason."""
        c = self.cfg(s)
        sym = ctx["symbol"]
        spec = ctx["spec"]
        digits = int(spec.get("digits", 2))
        dec = str(raw.get("decision") or raw.get("action") or "WAIT").strip().upper()
        if dec not in ("BUY", "SELL"):
            return {"ok": False, "decision": "WAIT", "reason": (raw.get("analysis") or raw.get("thesis") or "no edge")[:160],
                    "conviction": _f(raw.get("conviction"), 0.0)}
        side = dec
        entry = ctx["ask"] if side == "BUY" else ctx["bid"]
        conv = _f(raw.get("conviction"), 0.0) or 0.0
        gov = self.governor(s)
        min_conv = (max(float(c.get("min_conviction") or 0), float(persona.get("min_conviction") or 60))
                    + float(gov.get("conviction_boost") or 0.0))
        if conv < min_conv:
            return {"ok": False, "decision": "WAIT", "conviction": conv,
                    "reason": f"conviction {conv:.0f} < {min_conv:.0f} threshold"}
        atr = float(ctx["atr"] or 0.0)
        sl_in = _f(raw.get("stop_loss") if raw.get("stop_loss") is not None else raw.get("sl"))
        if not sl_in:
            return {"ok": False, "decision": "WAIT", "conviction": conv, "reason": "no stop loss given — refusing an unprotected idea"}
        sl_dist = abs(entry - sl_in)
        # side sanity
        if side == "BUY" and sl_in >= entry:
            return {"ok": False, "decision": "WAIT", "conviction": conv, "reason": "stop above entry on a BUY — invalid geometry"}
        if side == "SELL" and sl_in <= entry:
            return {"ok": False, "decision": "WAIT", "conviction": conv, "reason": "stop below entry on a SELL — invalid geometry"}
        min_stop = float(ctx["min_stop"])
        # house rule: the stop may never be tighter than the persona's ATR envelope
        # (a 1.0 price-unit stop on Volatility 25 is noise, not a stop) …
        atr_floor = atr * float(persona.get("sl_atr", 1.0)) * 0.8 if atr else 0.0
        floor = max(min_stop, atr_floor)
        widened = False
        if sl_dist < floor:
            sl_dist = floor
            widened = True
        max_sl = atr * float(persona.get("max_sl_atr", 3.0)) if atr else 0.0
        if max_sl and sl_dist > max_sl:
            return {"ok": False, "decision": "WAIT", "conviction": conv,
                    "reason": f"stop {sl_dist:.{digits}f} is {sl_dist / atr:.1f}×ATR — wider than the "
                              f"{persona['label']} limit of {persona.get('max_sl_atr')}×ATR"}
        # target
        min_rr = float(persona.get("min_rr", 1.5))
        tp_in = _f(raw.get("take_profit"))
        rr = 0.0
        if tp_in:
            tp_dist = (tp_in - entry) if side == "BUY" else (entry - tp_in)
            if tp_dist <= 0:
                return {"ok": False, "decision": "WAIT", "conviction": conv, "reason": "target on the wrong side of entry"}
            rr = tp_dist / sl_dist
        if rr < min_rr:
            rr = min_rr
            tp_in = None  # recompute below to guarantee the minimum reward
        sl = round(entry - sl_dist if side == "BUY" else entry + sl_dist, digits)
        tp = round(tp_in, digits) if tp_in else risk.tp_from_rr(side, entry, sl, rr, digits)
        # does the current price still allow this trade? (analysed price drift)
        try:
            px = FEED.price(sym)
            now_px = _f(px.get("ask" if side == "BUY" else "bid"), entry)
            if atr and abs(now_px - entry) > 0.45 * atr:
                return {"ok": False, "decision": "WAIT", "conviction": conv,
                        "reason": "price moved away from the analysed entry (>0.45×ATR) — skipping"}
            entry = round(now_px, digits)
            sl = round(entry - sl_dist if side == "BUY" else entry + sl_dist, digits)
            tp = round(tp_in, digits) if tp_in else risk.tp_from_rr(side, entry, sl, rr, digits)
        except Exception:
            pass
        return {
            "ok": True, "decision": side, "side": side, "conviction": conv, "entry": entry,
            "sl": sl, "tp": tp, "sl_distance": sl_dist, "rr": rr, "min_rr": min_rr,
            "setup": str(raw.get("setup") or "other")[:40],
            "thesis": str(raw.get("thesis") or "")[:300],
            "analysis": str(raw.get("analysis") or "")[:400],
            "invalidation": str(raw.get("invalidation") or "")[:200],
            "manage_plan": str(raw.get("manage") or "")[:200],
            "bias": str(raw.get("bias") or ""),
            "widened_to_broker_min": widened, "source": source,
            "model": raw.get("_model") or "", "latency": raw.get("_latency"),
            "key_levels": raw.get("key_levels") or {},
        }

    # ====================================================================
    # 4. SIZING + EXECUTION
    # ====================================================================
    def size_plan(self, plan: dict, ctx: dict, persona: dict, s: dict) -> dict:
        acc = {}
        try:
            acc = LINK.account()
        except Exception:
            acc = {}
        equity = _f(acc.get("equity"), 0.0) or 0.0
        c = self.cfg(s)
        # 2.3.0 — Agent Mode has its own risk block (agent_mode.risk)
        rcfg = config.risk_cfg_for_mode(s, "agent_o")
        risk_pct = float(rcfg.get("risk_per_trade_pct") or c.get("risk_per_trade_pct")
                         or persona.get("risk_pct") or 0.75)
        gov = self.governor(s)
        factor = float(gov.get("factor") or 1.0)
        risk_amount = equity * risk_pct / 100.0 * factor
        plan["governor"] = {"factor": factor, "note": gov.get("note", "")}
        spec = ctx["spec"]
        sizing = risk.size_by_spec(plan["symbol"], plan["entry"], plan["sl"], risk_amount, spec=spec,
                                   leverage=int(acc.get("leverage") or 100),
                                   free_margin=_f(acc.get("free_margin"), equity),
                                   margin_buffer_pct=float(s.get("risk", {}).get("margin_buffer_pct", 25.0)))
        plan["sizing"] = sizing
        plan["risk_pct"] = round(risk_pct, 2)
        plan["value_per_unit"] = sizing.get("value_per_unit")
        plan["risk_amount"] = sizing.get("risk_amount", 0.0)
        plan["volume"] = sizing.get("volume", 0.0)
        plan["margin_estimate"] = sizing.get("margin_estimate", 0.0)
        plan["digits"] = int(spec.get("digits", 2))
        return plan

    def guard(self, plan: dict, s: dict) -> tuple[bool, str]:
        """Portfolio-level guard rails (open trades, per-symbol, daily caps, loss limit)."""
        c = self.cfg(s)
        persona = self.persona(s)
        rcfg = config.risk_cfg_for_mode(s, "agent_o")
        gov = self.governor(s)
        if gov.get("paused"):
            until = time.strftime("%H:%M", time.localtime(gov["paused_until"]))
            return False, f"risk governor pause until {until} — {gov.get('note')}"
        open_t = [t for t in STORE.open_trades() if t.get("owner") == "agent_o"]
        max_open = int(rcfg.get("max_open_trades") or c.get("max_open") or persona.get("max_open") or 3)
        # per-symbol duplicate first: a second position on the same symbol is always refused
        if any(t["symbol"] == plan["symbol"] for t in open_t):
            return False, f"already in a position on {plan['symbol']}"
        if len(open_t) >= max_open:
            return False, f"max open Agent O trades reached ({len(open_t)}/{max_open})"
        now = time.time()
        day_start = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
        todays = [t for t in STORE.trades if t.get("owner") == "agent_o" and float(t.get("opened_at") or 0) >= day_start]
        max_day = int(rcfg.get("max_trades_per_day") or c.get("max_trades_per_day")
                      or persona.get("max_trades_day") or 10)
        if len(todays) >= max_day:
            return False, f"daily trade cap reached ({len(todays)}/{max_day})"
        max_hour = int(rcfg.get("max_trades_per_hour") or c.get("max_trades_per_hour")
                       or persona.get("max_trades_hour") or 6)
        last_hour = [t for t in todays if now - float(t.get("opened_at") or 0) <= 3600]
        if len(last_hour) >= max_hour:
            return False, f"hourly trade cap reached ({len(last_hour)}/{max_hour})"
        # daily loss guard (closed today + floating)
        closed_today = [t for t in STORE.closed_trades() if t.get("owner") == "agent_o" and float(t.get("closed_at") or 0) >= day_start]
        realised = sum(float(t.get("pnl") or 0) for t in closed_today)
        floating = sum(float(t.get("pnl") or 0) for t in open_t)
        try:
            acc = LINK.account()
        except Exception:
            acc = {}
        equity = _f(acc.get("equity"), 0.0) or 0.0
        max_loss_pct = float(s.get("risk", {}).get("max_daily_loss_pct", 3.0))
        if equity > 0 and (realised + floating) < 0 and abs(realised + floating) / equity * 100.0 >= max_loss_pct:
            return False, (f"daily loss limit hit (${realised + floating:,.2f} = "
                           f"{abs(realised + floating) / equity * 100:.2f}% of equity ≥ {max_loss_pct}%) — no new risk today")
        return True, ""

    def execute(self, plan: dict, s: dict, persona: dict) -> dict:
        c = self.cfg(s)
        paper = bool(c.get("paper", True))
        if not c.get("auto_execute", True):
            SUPERVISOR.say(f"Agent O proposal awaiting approval: {plan['side']} {plan['symbol']} "
                           f"@ {plan['entry']} SL {plan['sl']} TP {plan['tp']} ({plan['conviction']}%)",
                           "info", "signal", {"plan": plan})
            return {"ok": False, "message": "auto-execute is off — proposal logged only"}
        sup_plan = {
            "symbol": plan["symbol"], "side": plan["side"], "volume": plan["volume"],
            "entry": plan["entry"], "sl": plan["sl"], "tp": plan["tp"], "tp_rr": plan["rr"],
            "confidence": plan["conviction"], "strategy": f"agent_o:{persona['key']}:{plan.get('setup', 'setup')}",
            "risk_amount": plan["risk_amount"], "value_per_unit": plan["value_per_unit"],
            "reasons": [plan.get("thesis", ""), plan.get("analysis", "")][:2],
            "breakeven_price": None, "owner": "agent_o",
        }
        extra = {
            "owner": "agent_o", "persona": persona["key"], "entry_tf": persona["entry_tf"],
            "ai": {"source": plan.get("source"), "model": plan.get("model"), "conviction": plan["conviction"],
                   "setup": plan.get("setup"), "thesis": plan.get("thesis"), "analysis": plan.get("analysis"),
                   "invalidation": plan.get("invalidation"), "manage_plan": plan.get("manage_plan"),
                   "key_levels": plan.get("key_levels"), "latency": plan.get("latency")},
            "thesis": plan.get("thesis", ""), "invalidation": plan.get("invalidation", ""),
            "manage_plan": plan.get("manage_plan", ""),
            "plan": {"sl_atr": persona.get("sl_atr"), "tp_rr": persona.get("tp_rr"),
                     "breakeven_r": persona.get("breakeven_r"), "trail_after_r": persona.get("trail_after_r"),
                     "trail_atr": persona.get("trail_atr"), "time_stop_min": persona.get("time_stop_min"),
                     "max_hold_min": persona.get("max_hold_min")},
            "sl_distance": plan.get("sl_distance"),
            "peak_r": 0.0, "be_moved": False, "ai_reviews": [],
        }
        res = SUPERVISOR.execute(sup_plan, s, mode="agent_o", paper=paper, extra=extra)
        if res.get("ok"):
            self._trades_today += 1
            self._cooldown[plan["symbol"]] = time.time()
            config.journal({"event": "agent_o_order", "paper": paper, "plan": plan, "result": res})
        return res

    # ====================================================================
    # 5. SCANNING
    # ====================================================================
    def candidates(self, s: dict) -> list[str]:
        c = self.cfg(s)
        am_syms = [x for x in ((s.get("agent_mode") or {}).get("symbols") or []) if x]
        wl = list(s.get("market", {}).get("watchlist") or [])
        if am_syms:
            wl = list(am_syms)
        if not c.get("use_watchlist", True) and c.get("symbols"):
            wl = list(c.get("symbols") or [])
        elif c.get("symbols"):
            wl = list(dict.fromkeys(wl + list(c["symbols"])))
        cap = int(s.get("market", {}).get("max_scan_symbols", 24) or 24)
        open_syms = {t["symbol"] for t in STORE.open_trades() if t.get("owner") == "agent_o"}
        out = []
        for sym in wl:
            if sym in open_syms:
                continue
            if time.time() - self._cooldown.get(sym, 0) < float(self.persona(s).get("cooldown_sec", 120)):
                continue
            out.append(sym)
        return out[:cap]

    def prefilter(self, ctx: dict, persona: dict) -> tuple[bool, str]:
        atr_pct = float(ctx["blocks"][ctx["entry_tf"]]["snap"].get("atr_pct") or 0.0)
        min_atr = float(persona.get("min_atr_pct", 0.02))
        if atr_pct < min_atr:
            return False, f"ATR {atr_pct:.3f}% below the {min_atr}% dead-market floor"
        satr = ctx.get("spread_atr")
        max_satr = float(persona.get("max_spread_atr", 0.30))
        if satr is not None and satr > max_satr:
            return False, f"spread {satr:.2f}× ATR > {max_satr} — too expensive for this persona"
        return True, ""

    def scan(self, s: dict | None = None) -> dict:
        """One Agent O scan: read → think → validate → size → execute."""
        s = s or config.settings()
        if self._scan_busy:
            return {"ok": False, "message": "scan already running"}
        self._scan_busy = True
        t0 = time.time()
        try:
            return self._scan_inner(s, t0)
        finally:
            self._scan_busy = False

    def _scan_inner(self, s: dict, t0: float) -> dict:
        persona = self.persona(s)
        c = self.cfg(s)
        self.runs += 1
        self.counters["scans"] += 1
        # 2.3.0 — AGENT MODE.  When the trader has picked a curated strategy, that
        # strategy is the hard gate: Agent O may only act on setups that complete
        # every step of it.  The free-form AI scan only runs when no strategy is
        # selected (e.g. a bare, un-curated Agent O session).
        from . import agentmode
        sel = agentmode.selected_strategy(s)
        if sel and (sel.get("playbook") or sel.get("id")):
            return self._scan_curated(s, persona, c, t0, sel)
        syms = self.candidates(s)
        out = {"ok": True, "scanned": 0, "decisions": [], "executed": 0}
        if not syms:
            return out
        # 1) read + prefilter + rank (no LLM yet)
        reads = []
        for sym in syms:
            try:
                ctx = self.read_chart(sym, persona)
            except Exception as exc:  # noqa: BLE001
                ctx = None
                self.market[sym] = {"symbol": sym, "status": "error", "note": str(exc)[:120]}
            if not ctx:
                continue
            ok, why = self.prefilter(ctx, persona)
            quant = self._quant_view(ctx, s)
            score = float(quant.get("confidence") or 0) + min(30.0, float(ctx["blocks"][ctx["entry_tf"]]["snap"].get("atr_pct") or 0) * 5)
            self.market[sym] = {
                "symbol": sym, "status": "ok" if ok else "filtered", "note": why,
                "price": ctx["mid"], "spread": ctx["spread"], "spread_atr": ctx["spread_atr"],
                "atr_pct": ctx["blocks"][ctx["entry_tf"]]["snap"].get("atr_pct"),
                "trend": ctx["blocks"][ctx["confirm_tf"]]["snap"].get("structure", {}).get("trend"),
                "quant_side": quant.get("side"), "quant_conf": quant.get("confidence"),
                "rsi": ctx["blocks"][ctx["entry_tf"]]["snap"].get("rsi"),
                "adx": ctx["blocks"][ctx["entry_tf"]]["snap"].get("adx"),
                "tf": ctx["entry_tf"], "ts": time.time(), "spec": {
                    "min_lot": ctx["spec"].get("vol_min"), "min_stop": ctx["min_stop"],
                    "digits": ctx["spec"].get("digits")},
            }
            reads.append({"ctx": ctx, "quant": quant, "score": score, "ok": ok, "why": why})
        out["scanned"] = len(reads)
        # 2) rank, keep the best N
        pool = [r for r in reads if r["ok"]]
        pool.sort(key=lambda r: -r["score"])
        eff = tokens.effective(s)
        # the Token Vault profile decides how many charts get an LLM read
        max_c = min(int(persona.get("max_candidates", 3)), int(eff.get("max_candidates") or 3))
        pool = pool[:max_c]
        llm_min_quant = float(eff.get("llm_min_quant") or 0.0)

        for item in pool:
            ctx, quant = item["ctx"], item["quant"]
            sym = ctx["symbol"]
            raw, source = None, "quant"
            if c.get("brain", "llm") != "quant" and llm.is_enabled(s):
                if llm_min_quant > 0 and (_f(quant.get("confidence"), 0.0) or 0.0) < llm_min_quant:
                    # lean profile: the quant ensemble has no setup here, so do not
                    # spend a chart read on it — go straight to the mechanical view
                    self.counters["llm_skipped"] = self.counters.get("llm_skipped", 0) + 1
                else:
                    raw = self.llm_decide(ctx, persona, s, quant)
                    if raw is not None:
                        source = "llm"
            if raw is None:
                raw = self.quant_decide(ctx, persona, s, quant)
                source = "quant"
            if raw is None:
                rec = self._record(ctx, {"decision": "WAIT", "conviction": 0.0}, persona, source,
                                   "no LLM reply and no mechanical setup", status="wait")
                out["decisions"].append(rec)
                self.counters["waits"] += 1
                continue
            plan = self.validate(raw, ctx, persona, s, source)
            if not plan.get("ok"):
                rec = self._record(ctx, {**raw, **plan}, persona, source, plan.get("reason", "no edge"), status="wait")
                out["decisions"].append(rec)
                self.counters["waits"] += 1
                continue
            plan["symbol"] = sym
            plan = self.size_plan(plan, ctx, persona, s)
            if not plan["volume"]:
                rec = self._record(ctx, plan, persona, source, plan["sizing"].get("reason", "cannot size"), status="rejected")
                out["decisions"].append(rec)
                self.counters["vetoed"] += 1
                continue
            ok, why = self.guard(plan, s)
            if not ok:
                rec = self._record(ctx, plan, persona, source, why, status="skipped")
                out["decisions"].append(rec)
                self.counters["vetoed"] += 1
                continue
            res = self.execute(plan, s, persona)
            status = "executed" if res.get("ok") else "error"
            rec = self._record(ctx, plan, persona, source, res.get("message", ""), status=status,
                               trade_id=res.get("trade_id"))
            out["decisions"].append(rec)
            out["executed"] += 1 if res.get("ok") else 0
        self.last_latency = round(time.time() - t0, 2)
        self.status = "done"
        return out

    # ---- Agent Mode: the curated strategy is the only source of trades -----
    def _scan_curated(self, s: dict, persona: dict, c: dict, t0: float, strat: dict) -> dict:
        """Every trade must come from a completed playbook — never from a hunch."""
        from . import agentmode
        out = {"ok": True, "scanned": 0, "decisions": [], "executed": 0,
               "strategy": strat.get("id"), "strategy_name": strat.get("name")}
        res = agentmode.scan(s)
        traces = res.get("traces") or []
        out["scanned"] = len(traces)
        rcfg = config.risk_cfg_for_mode(s, "agent_o")
        rr_target = float(rcfg.get("min_rr") or persona.get("min_rr") or 2.0)
        if not res.get("ok"):
            self.last_thought = res.get("message") or "no strategy selected"
            return out
        for sig in res.get("signals") or []:
            sym = sig["symbol"]
            try:
                ctx = self.read_chart(sym, persona)
            except Exception:
                ctx = None
            if not ctx:
                self._record({"symbol": sym}, {"decision": sig["side"], "conviction": 100.0},
                             persona, "strategy", "chart unreadable — cannot size the trade",
                             status="wait")
                self.counters["waits"] += 1
                continue
            digits = int((ctx.get("spec") or {}).get("digits", 2))
            tp = risk.tp_from_rr(sig["side"], sig["entry"], sig["sl"], rr_target, digits)
            raw = {
                "decision": sig["side"], "conviction": 100.0, "entry": sig["entry"],
                "stop_loss": sig["sl"], "take_profit": tp,
                "setup": (strat.get("name") or "playbook")[:40],
                "thesis": f"{strat.get('name')} — {sig.get('steps_completed', 0)} step(s) completed",
                "analysis": "; ".join(sig.get("reasons") or [])[:380],
                "invalidation": "the entry-timeframe candle closes back through the playbook trigger",
                "manage": f"stop to breakeven at {rcfg.get('breakeven_at_r', 1.0)}R, then trail",
                "bias": "bullish" if sig["side"] == "BUY" else "bearish",
            }
            plan = self.validate(raw, ctx, persona, s, "strategy")
            if not plan.get("ok"):
                self._record(ctx, {**raw, **plan}, persona, "strategy",
                             plan.get("reason", "refused"), status="wait")
                self.counters["waits"] += 1
                continue
            plan["symbol"] = sym
            plan["strategy"] = strat.get("id")
            plan = self.size_plan(plan, ctx, persona, s)
            if not plan.get("volume"):
                self._record(ctx, plan, persona, "strategy",
                             (plan.get("sizing") or {}).get("reason", "cannot size"), status="rejected")
                self.counters["vetoed"] += 1
                continue
            ok, why = self.guard(plan, s)
            if not ok:
                self._record(ctx, plan, persona, "strategy", why, status="skipped")
                self.counters["vetoed"] += 1
                continue
            res2 = self.execute(plan, s, persona)
            status = "executed" if res2.get("ok") else "error"
            rec = self._record(ctx, plan, persona, "strategy", res2.get("message", ""),
                               status=status, trade_id=res2.get("trade_id"))
            out["decisions"].append(rec)
            out["executed"] += 1 if res2.get("ok") else 0
        self.last_latency = round(time.time() - t0, 2)
        self.status = "done"
        return out

    # ---- decision log ----------------------------------------------------
    def _record(self, ctx: dict, data: dict, persona: dict, source: str, reason: str,
                status: str, trade_id: str | None = None) -> dict:
        dec = {
            "ts": time.time(), "time": time.strftime("%H:%M:%S"),
            "symbol": ctx.get("symbol"), "persona": persona["key"],
            "decision": data.get("decision", "WAIT"), "conviction": _f(data.get("conviction"), 0.0),
            "setup": data.get("setup"), "entry": data.get("entry"), "sl": data.get("sl") or data.get("stop_loss"),
            "tp": data.get("tp") or data.get("take_profit"), "rr": _f(data.get("rr"), 0.0),
            "volume": data.get("volume"), "risk_amount": data.get("risk_amount"),
            "thesis": (data.get("thesis") or "")[:280], "analysis": (data.get("analysis") or "")[:400],
            "invalidation": (data.get("invalidation") or "")[:200], "manage_plan": data.get("manage_plan") or data.get("manage"),
            "source": source, "model": data.get("model") or data.get("_model"),
            "latency": data.get("latency"), "status": status, "reason": (reason or "")[:240],
            "trade_id": trade_id, "price": ctx.get("mid"),
            "ai_tokens": data.get("_tokens"), "ai_cost_usd": data.get("_cost_usd"),
        }
        self.decisions.append(dec)
        try:
            with open(self._decisions_file, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(dec, default=str) + "\n")
        except Exception:
            pass
        sym = dec["symbol"]
        if status == "executed":
            self.last_thought = f"{dec['decision']} {sym} @ {dec['entry']} · {dec['conviction']:.0f}% · {dec['thesis'][:120]}"
            self.say(f"🧠 {persona['icon']} {dec['decision']} {sym} · conviction {dec['conviction']:.0f}% · "
                     f"{dec['volume']} lot @ {dec['entry']} · SL {dec['sl']} · TP {dec['tp']} ({dec['rr']:.1f}R) · "
                     f"risk ${dec['risk_amount']} · {source.upper()} — {dec['thesis'][:140]}",
                     "success", "order", {"decision": dec})
        elif dec["decision"] == "WAIT":
            if dec["analysis"] or reason:
                self.last_thought = f"WAIT {sym} — {reason or dec['analysis'][:120]}"
            self.say(f"🧠 {sym}: WAIT — {reason or (dec['analysis'] or '')[:140]}", "info", "agent_o", {"decision": dec})
        else:
            self.last_thought = f"{dec['decision']} {sym} skipped — {reason}"
            self.say(f"🧠 {sym}: {dec['decision']} idea refused — {reason}", "warn", "risk", {"decision": dec})
        return dec

    # ====================================================================
    # 6. MANAGING OPEN TRADES
    # ====================================================================
    def _decorate_open(self, t: dict) -> dict:
        d = dict(t)
        try:
            px = FEED.price(t["symbol"])
            cur = float(px.get("ask" if t["side"] == "BUY" else "bid") or 0)
            if cur:
                d["current_price"] = cur
                d["r_now"] = round(risk.r_multiple(float(t["entry"]), float(t["sl"]), cur, t["side"]), 2)
                d["floating_pnl"] = round((cur - float(t["entry"])) * (1 if t["side"] == "BUY" else -1)
                                          * float(t.get("value_per_unit") or 1.0) * float(t["volume"]), 2)
        except Exception:
            pass
        d["age_min"] = round((time.time() - float(t.get("opened_at") or time.time())) / 60.0, 1)
        return d

    def manage_pass(self, s: dict | None = None) -> dict:
        """Deterministic protection for Agent O's open trades (no LLM here)."""
        s = s or config.settings()
        actions = []
        open_t = [t for t in STORE.open_trades() if t.get("owner") == "agent_o"]
        if not open_t:
            return {"actions": actions, "open": 0}
        try:
            live = {int(p.get("id") or 0): p for p in LINK.positions()}
        except Exception:
            live = {}
        for t in open_t:
            try:
                a = self._manage_one(t, s, live)
                if a:
                    actions.extend(a)
            except Exception as exc:  # noqa: BLE001
                self.say(f"manage {t.get('symbol')}: {str(exc)[:160]}", "warn", "error")
        return {"actions": actions, "open": len(open_t)}

    def _manage_one(self, t: dict, s: dict, live: dict) -> list[str]:
        actions: list[str] = []
        sym, side = t["symbol"], t["side"]
        entry = float(t["entry"])
        sl = float(t["sl"])
        tp = float(t["tp"])
        vol = float(t["volume"])
        vpu = float(t.get("value_per_unit") or 1.0)
        plan = t.get("plan") or {}
        spec = symbols.CATALOG.spec(sym)
        digits = int(spec.get("digits", 2))
        try:
            px = FEED.price(sym)
        except Exception:
            return actions
        bid, ask = _f(px.get("bid"), 0.0), _f(px.get("ask"), 0.0)
        cur = ask if side == "BUY" else bid
        if not cur:
            return actions
        r_now = risk.r_multiple(entry, sl, cur, side)
        floating = (cur - entry) * (1 if side == "BUY" else -1) * vpu * vol
        age_min = (time.time() - float(t.get("opened_at") or time.time())) / 60.0
        peak_r = max(float(t.get("peak_r") or 0.0), r_now)

        # ---- broker reconciliation / paper fills -------------------------
        if t.get("paper"):
            hit_sl = (cur <= sl) if side == "BUY" else (cur >= sl)
            hit_tp = (cur >= tp) if side == "BUY" else (cur <= tp)
            if hit_sl or hit_tp:
                exit_px = sl if hit_sl else tp
                pnl = (exit_px - entry) * (1 if side == "BUY" else -1) * vpu * vol
                STORE.update_trade(t["id"], status="closed", pnl=round(pnl, 2), exit=exit_px,
                                   closed_at=time.time(), close_reason="SL hit" if hit_sl else "TP hit",
                                   r_multiple=round(risk.r_multiple(entry, sl, exit_px, side), 2),
                                   peak_r=round(peak_r, 2))
                self.say(f"{'⛔ Stop' if hit_sl else '🎯 Target'} hit on paper {sym} — "
                         f"${pnl:+.2f} ({'−1R' if hit_sl else '+' + str(round(abs(tp - entry) / max(1e-9, abs(entry - sl)), 1)) + 'R'})",
                         "warn" if hit_sl else "success", "order")
                actions.append("close_paper")
                return actions
            STORE.update_trade(t["id"], pnl=round(floating, 2), r_now=round(r_now, 2), peak_r=round(peak_r, 2))
        else:
            pid = int(t.get("broker_position_id") or 0)
            live_pos = live.get(pid)
            if pid and live_pos is None:
                # closed by the broker (SL/TP/manual) — realise from the deal history
                res = None
                try:
                    res = LINK.position_result(pid)
                except Exception:
                    res = None
                if res:
                    pnl = float(res.get("profit") or 0.0)
                    exit_px = float(res.get("exit") or cur)
                    reason = res.get("reason") or "closed at broker"
                    risk_amt = float(t.get("risk_amount") or 0.0)
                    r_final = (pnl / risk_amt) if risk_amt else risk.r_multiple(entry, sl, exit_px, side)
                else:
                    pnl, exit_px, reason = floating, cur, "closed at broker"
                    r_final = r_now
                STORE.update_trade(t["id"], status="closed", pnl=round(pnl, 2), closed_at=time.time(),
                                   close_reason=reason, exit=exit_px,
                                   r_multiple=round(r_final, 2), peak_r=round(peak_r, 2))
                self.say(f"Broker closed {sym} (id {pid}) — {reason} · realised ${pnl:+.2f} ({r_final:+.2f}R)",
                         "success" if pnl > 0 else "warn", "order")
                actions.append("closed_at_broker")
                return actions
            if live_pos is not None:
                bsl = _f(live_pos.get("sl"), 0.0) or 0.0
                if not bsl:
                    # NAKED POSITION on the broker -> re-attach the stop right now
                    ref_px = ask if side == "SELL" else bid     # broker measures against this side
                    rep = None
                    for pad in (1.05, 1.15, 1.3):
                        min_d_rep = risk.min_stop_distance(sym, ref_px, spec, include_spread=False) * pad
                        safe_sl = sl
                        if side == "SELL" and safe_sl < ref_px + min_d_rep:
                            safe_sl = round(ref_px + min_d_rep, digits)
                        if side == "BUY" and safe_sl > ref_px - min_d_rep:
                            safe_sl = round(ref_px - min_d_rep, digits)
                        rep = LINK.modify_position(pid, sl=safe_sl, tp=tp)
                        if isinstance(rep, dict) and rep.get("ok"):
                            break
                    if isinstance(rep, dict) and rep.get("ok"):
                        self.say(f"🛡 {sym}: broker had no stop on position {pid} — re-attached SL {rep.get('sl')} "
                                 f"TP {rep.get('tp')}", "success", "risk")
                        bsl = float(rep.get("sl") or sl)
                    else:
                        cur_now = ask if side == "BUY" else bid
                        f_now = (cur_now - entry) * (1 if side == "BUY" else -1) * vpu * vol
                        if self._close_trade(t, cur_now, "closed: the broker would not accept a stop",
                                             f_now, r_now):
                            self.say(f"⛔ {sym}: could not attach a stop — position closed for safety",
                                     "warn", "order")
                        return actions
                # keep our SL/TP in sync with the broker's view
                if bsl and abs(bsl - sl) > (spec.get("point") or 0.01):
                    STORE.update_trade(t["id"], sl=bsl, r_now=round(r_now, 2), peak_r=round(peak_r, 2),
                                       pnl=round(float(live_pos.get("profit") or floating), 2))
                    sl = bsl
                else:
                    STORE.update_trade(t["id"], r_now=round(r_now, 2), peak_r=round(peak_r, 2),
                                       pnl=round(float(live_pos.get("profit") or floating), 2))

        # ---- break-even ---------------------------------------------------
        be_r = float(plan.get("breakeven_r") or 0)
        min_d = risk.min_stop_distance(sym, cur, spec)
        if be_r and r_now >= be_r and not t.get("be_moved"):
            new_sl = round(entry + (0.1 * abs(entry - sl)) * (1 if side == "BUY" else -1), digits)
            if abs(cur - new_sl) >= min_d and self._move_sl(t, new_sl, tp, reason=f"break-even at +{r_now:.2f}R"):
                actions.append("breakeven")
                sl = new_sl
                STORE.update_trade(t["id"], be_moved=True)

        # ---- ATR trailing ---------------------------------------------------
        trail_after = float(plan.get("trail_after_r") or 0)
        trail_mult = float(plan.get("trail_atr") or 1.0)
        if trail_after and r_now >= trail_after:
            try:
                candles = FEED.candles(sym, t.get("entry_tf") or "M1", 60)
                atr_now = float((ind.snapshot(candles) or {}).get("atr") or 0.0)
            except Exception:
                atr_now = 0.0
            if atr_now > 0:
                cand_sl = cur - trail_mult * atr_now if side == "BUY" else cur + trail_mult * atr_now
                better = cand_sl > sl if side == "BUY" else cand_sl < sl
                if better and abs(cur - cand_sl) >= min_d:
                    cand_sl = round(cand_sl, digits)
                    if self._move_sl(t, cand_sl, tp, reason=f"ATR trail {trail_mult}×ATR at +{r_now:.2f}R"):
                        actions.append("trail")
                        sl = cand_sl

        # ---- time stops ------------------------------------------------------
        tstop = float(plan.get("time_stop_min") or 0)
        if tstop and age_min >= tstop and r_now < 0.25:
            if self._close_trade(t, cur, reason=f"time stop ({int(age_min)}m, {r_now:+.2f}R)", floating=floating, r_now=r_now):
                actions.append("time_stop")
                return actions
        max_hold = float(plan.get("max_hold_min") or 0)
        if max_hold and age_min >= max_hold:
            if self._close_trade(t, cur, reason=f"max hold {int(max_hold)}m reached ({r_now:+.2f}R)", floating=floating, r_now=r_now):
                actions.append("max_hold")
                return actions
        return actions

    def _move_sl(self, t: dict, new_sl: float, tp: float, reason: str) -> bool:
        sym = t["symbol"]
        try:
            if t.get("paper"):
                STORE.update_trade(t["id"], sl=new_sl)
            else:
                r = LINK.modify_position(int(t.get("broker_position_id")), sl=new_sl, tp=tp)
                if not (isinstance(r, dict) and r.get("ok")):
                    self.say(f"SL move refused by broker on {sym}: {str((r or {}).get('message'))[:140]}",
                             "warn", "order")
                    return False
                STORE.update_trade(t["id"], sl=float(r.get("sl", new_sl)))
            self.say(f"🔒 {sym}: stop moved to {new_sl} ({reason})", "success", "risk")
            return True
        except Exception as exc:  # noqa: BLE001
            self.say(f"SL move failed on {sym}: {str(exc)[:120]}", "warn", "error")
            return False

    def _close_trade(self, t: dict, cur: float, reason: str, floating: float, r_now: float) -> bool:
        sym = t["symbol"]
        try:
            if not t.get("paper"):
                r = LINK.close_position(int(t.get("broker_position_id")))
                if isinstance(r, dict) and r.get("error"):
                    self.say(f"close refused on {sym}: {str(r.get('message'))[:140]}", "warn", "order")
                    return False
            STORE.update_trade(t["id"], status="closed", pnl=round(floating, 2), exit=cur,
                               closed_at=time.time(), close_reason=reason,
                               r_multiple=round(r_now, 2), closed_by="agent_o")
            config.journal({"event": "agent_o_close", "symbol": sym, "reason": reason, "pnl": round(floating, 2)})
            self.say(f"{'📝 PAPER ' if t.get('paper') else ''}CLOSED {sym} {t['side']} @ {cur} — {reason} · "
                     f"${floating:+.2f} ({r_now:+.2f}R)", "success" if floating > 0 else "warn", "order")
            return True
        except MT5Error as exc:
            self.say(f"close error on {sym}: {exc}", "error", "order")
            return False
        except Exception as exc:  # noqa: BLE001
            self.say(f"close error on {sym}: {exc}", "error", "order")
            return False

    # ====================================================================
    # 7. AI REVIEW OF OPEN TRADES  (called from the scan worker)
    # ====================================================================
    def review_positions(self, s: dict | None = None) -> dict:
        s = s or config.settings()
        c = self.cfg(s)
        if not c.get("review_open_positions", True) or c.get("brain") == "quant" or not llm.is_enabled(s):
            return {"ok": True, "reviews": 0}
        persona = self.persona(s)
        eff = tokens.effective(s)
        g = tokens.gate(s, "review")
        if not g.get("allowed"):
            self._note_budget(g.get("reason", "token budget reached"))
            return {"ok": True, "reviews": 0, "blocked": True}
        rev_sec = float(persona.get("ai_review_sec", 60)) * float(eff.get("review_mult") or 1.0)
        done = 0
        now = time.time()
        for t in [x for x in STORE.open_trades() if x.get("owner") == "agent_o"]:
            tid = t["id"]
            if now - float(self._review_due.get(tid, 0)) < rev_sec:
                continue
            try:
                review = self.ai_review(t, s, persona)
                self._review_due[tid] = now
                if review:
                    done += 1
            except Exception as exc:  # noqa: BLE001
                self.say(f"AI review error on {t.get('symbol')}: {str(exc)[:140]}", "warn", "error")
        return {"ok": True, "reviews": done}

    def ai_review(self, t: dict, s: dict, persona: dict) -> dict | None:
        sym, side = t["symbol"], t["side"]
        if t.get("persona") != persona["key"]:
            persona = self.persona(s, t.get("persona") or persona["key"])
        ctx = self.read_chart(sym, persona)
        if not ctx:
            return None
        g = tokens.gate(s, "review")
        if not g.get("allowed"):
            self.counters["budget_blocks"] = self.counters.get("budget_blocks", 0) + 1
            self._note_budget(g.get("reason", "token budget reached"))
            return None
        if not self._can_llm(s):
            return None
        entry, sl, tp = float(t["entry"]), float(t["sl"]), float(t["tp"])
        cur = ctx["ask"] if side == "BUY" else ctx["bid"]
        r_now = risk.r_multiple(entry, sl, cur, side)
        vpu = float(t.get("value_per_unit") or 1.0)
        floating = (cur - entry) * (1 if side == "BUY" else -1) * vpu * float(t["volume"])
        age_min = (time.time() - float(t.get("opened_at") or time.time())) / 60.0
        d = int(ctx["spec"].get("digits", 2))
        lines = [f"=== OPEN TRADE (Agent O · {persona['label']}) ===",
                 f"{side} {t['volume']} lot {sym} @ {entry:.{d}f} · SL {sl:.{d}f} · TP {tp:.{d}f}",
                 f"now {cur:.{d}f} · {r_now:+.2f}R · floating ${floating:+.2f} · age {age_min:.0f} min · "
                 f"entry TF {t.get('entry_tf', persona['entry_tf'])} · conviction {(t.get('ai') or {}).get('conviction', 0)}%",
                 f"original thesis: {t.get('thesis', 'n/a')}",
                 f"invalidation: {t.get('invalidation', 'n/a')}",
                 f"manage plan: {t.get('manage_plan', 'n/a')}",
                 f"broker min stop distance: {ctx['min_stop']:.{d + 2}g} · spread {ctx['spread']:.{d}f}",
                 "", "=== FRESH READ ==="]
        for tf in (persona["entry_tf"], persona["confirm_tf"]):
            if tf in ctx["blocks"]:
                lines.append(self._tf_line(tf, ctx["blocks"][tf]))
        lines.append("")
        lines.append(f"=== STRUCTURE ({ctx['entry_tf']}) ===")
        lines.extend(self._structure_lines(ctx))
        lines.append("")
        lines.append(f"=== LAST 20 {ctx['entry_tf']} CANDLES (oldest → newest) ===")
        lines.append(self._ohlc_table(ctx["blocks"][ctx["entry_tf"]]["candles"], 20))
        lines.append("")
        lines.append("=== TASK ===\nRe-read the chart for this OPEN trade. Decide:\n"
                     "- HOLD    keep the trade as it is (the thesis is intact)\n"
                     "- TIGHTEN move the stop closer (give new_sl) — must stay at least the broker minimum "
                     "stop distance away from the current price\n"
                     "- CLOSE   exit now (the reason you entered is gone, momentum flipped, or the target is spent)\n"
                     f"Reply ONLY with JSON: {MANAGE_SCHEMA}")
        system = (f"You are AGENT O managing an open {persona['label']} position. {persona['style']} "
                  "You protect profit and cut dead trades fast. You never widen a stop. "
                  "Answer with one JSON object only.")
        t0 = time.time()
        self._llm_times.append(t0)
        self.counters["llm_calls"] += 1
        self.counters["reviews"] += 1
        meta = {"kind": "review", "symbol": sym, "persona": persona.get("key")}
        r = llm.chat(self._llm_cfg(s, purpose="review"), [{"role": "user", "content": "\n".join(lines)}],
                     system=system, meta=meta)
        if r.get("ok") and not (r.get("text") or "").strip():
            r = llm.chat(self._llm_cfg(s, fast=True, purpose="review"),
                         [{"role": "user", "content": "\n".join(lines)}], system=system,
                         meta={**meta, "retry": True})
        if not r.get("ok"):
            self.counters["llm_errors"] += 1
            return None
        data = llm.parse_json_block(r.get("text", ""))
        if not isinstance(data, dict):
            return None
        action = str(data.get("action") or "HOLD").upper()
        reason = str(data.get("reason") or "")[:200]
        conf = _f(data.get("confidence"), 0.0) or 0.0
        rec = {"ts": time.time(), "time": time.strftime("%H:%M:%S"), "action": action,
               "reason": reason, "confidence": conf, "r": round(r_now, 2),
               "new_sl": _f(data.get("new_sl"))}
        revs = list(t.get("ai_reviews") or [])[-9:] + [rec]
        STORE.update_trade(t["id"], ai_reviews=revs, last_ai_action=action, last_ai_reason=reason)

        if action == "CLOSE":
            if self.cfg(s).get("close_on_invalidation", True):
                if self._close_trade(t, cur, f"AI close: {reason or 'thesis dead'}", floating, r_now):
                    self.say(f"🧠 AI closed {sym}: {reason} (at {r_now:+.2f}R)", "success" if floating > 0 else "warn", "order")
            else:
                self.say(f"🧠 AI wanted to close {sym} but close_on_invalidation is off — holding", "info", "agent_o")
        elif action == "TIGHTEN" and rec["new_sl"]:
            new_sl = round(float(rec["new_sl"]), d)
            min_d = ctx["min_stop"]
            valid_side = (new_sl < cur - min_d) if side == "BUY" else (new_sl > cur + min_d)
            better = (new_sl > sl) if side == "BUY" else (new_sl < sl)
            if valid_side and better:
                if self._move_sl(t, new_sl, tp, reason=f"AI tighten ({reason[:60]})"):
                    self.say(f"🧠 AI tightened {sym} stop to {new_sl}: {reason}", "success", "risk")
            else:
                self.say(f"🧠 AI tighten for {sym} rejected — new_sl {new_sl} is "
                         f"{'too close to price' if not valid_side else 'not better than the current stop'}",
                         "warn", "risk")
        else:
            self.say(f"🧠 AI holds {sym} at {r_now:+.2f}R — {reason or 'thesis intact'}", "info", "agent_o")
        return rec

    # ====================================================================
    # 8. MANUAL CONTROLS (dashboard buttons)
    # ====================================================================
    def force_scan(self) -> dict:
        if not LINK.connected:
            st = LINK.connect()
            if not st.get("connected"):
                return {"ok": False, "message": f"MT5 not connected: {st.get('error')}"}
        self.review_positions(config.settings())
        res = self.scan(config.settings())
        self.counters["last_scan_at"] = time.time()
        res["message"] = (f"scanned {res.get('scanned', 0)} · executed {res.get('executed', 0)} · "
                          f"{len(res.get('decisions') or [])} decisions")
        return res

    def force_review(self) -> dict:
        return self.review_positions(config.settings())

    def close_trade(self, trade_id: str) -> dict:
        for t in STORE.open_trades():
            if t["id"] == trade_id and t.get("owner") == "agent_o":
                sym, side = t["symbol"], t["side"]
                try:
                    px = FEED.price(sym)
                    cur = float(px.get("ask" if side == "BUY" else "bid") or 0)
                except Exception:
                    cur = float(t["entry"])
                r_now = risk.r_multiple(float(t["entry"]), float(t["sl"]), cur, side)
                vpu = float(t.get("value_per_unit") or 1.0)
                floating = (cur - float(t["entry"])) * (1 if side == "BUY" else -1) * vpu * float(t["volume"])
                ok = self._close_trade(t, cur, "closed by user", floating, r_now)
                return {"ok": ok, "message": "closed" if ok else "close failed"}
        return {"ok": False, "message": "no such open Agent O trade"}

    def set_persona(self, key: str) -> dict:
        if key not in PERSONAS:
            return {"ok": False, "message": f"unknown persona {key}"}
        config.patch_settings({"agent_o": {"persona": key}})
        p = PERSONAS[key]
        self.say(f"🧠 Agent O persona → {p['icon']} {p['label']} ({p['entry_tf']} entries, "
                 f"{p['risk_pct']}% risk, {p['min_rr']}R minimum)", "info", "agent_o")
        self._cooldown.clear()
        return {"ok": True, "persona": key}


AGENT_O = AgentO()
