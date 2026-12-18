"""
engine.py — the AYTalgo orchestration loop.

One Engine, three modes — and each of them has its OWN settings, its OWN risk
block and its OWN workflow (2.3.0):

    strategy  : the user's own STEP-GATED PLAYBOOK (playbook.py).  A trade can
                only be sent when every step of the playbook has been satisfied,
                in order.  Risk comes from ``strategy.risk``; the book of record
                is data/strategy_journal.jsonl.
    grind     : one of the 20 pre-built Grind strategies (grindlib.py) the user
                picked after back-testing it.  Risk comes from the ``grind``
                block; journal: data/grind_journal.jsonl.
    agent_o   : AGENT MODE — the trader type (scalper / intraday / day trader /
                swing), the interview, the curated strategies and the ONE the
                user chose (agentmode.py).  Agent O runs its own threads and its
                own management loop, gated by the curated strategy.

The old "auto" mode (free-form ensemble that traded whatever it liked) was
REMOVED in 2.3.0 — it is what took trades nobody asked for.
"""
from __future__ import annotations

import threading
import time

from . import config, playbook, risk, strategies
from .agents import ANALYST, FEED, RESEARCHER, RISK_MANAGER, SUPERVISOR, session_now
from .agento import AGENT_O
from .mt5link import LINK
from .store import STORE

IDLE, RUNNING, STOPPING = "idle", "running", "stopping"

MODES = ("agent_o", "strategy", "grind")
MODE_LABEL = {"agent_o": "Agent Mode", "strategy": "Strategy Mode", "grind": "Grind Mode"}

# how many candles each timeframe needs for the playbook indicators
PLAYBOOK_CANDLES = {"M1": 240, "M5": 300, "M15": 320, "M30": 320, "H1": 320,
                    "H4": 260, "D1": 240, "W1": 200}


class ModeError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# per-mode configuration helpers
# ---------------------------------------------------------------------------
def playbook_for_mode(s: dict, mode: str) -> dict:
    """The playbook that drives ``mode`` — the ONLY source of trades for it."""
    if mode == "strategy":
        pb = dict((s.get("strategy") or {}).get("playbook") or {})
        pb["id"] = "strategy"
        return playbook.normalise_playbook(pb, "strategy")
    if mode == "grind":
        from . import grindlib
        return grindlib.playbook_for(s)
    if mode == "agent_o":
        from . import agentmode
        return agentmode.playbook_for(s)
    raise ModeError(f"unknown mode '{mode}'")


def symbols_for_mode(s: dict, mode: str) -> list[str]:
    wl = [w for w in ((s.get("market") or {}).get("watchlist") or []) if w]
    if mode == "strategy":
        own = (s.get("strategy") or {}).get("symbols") or []
    elif mode == "grind":
        own = (s.get("grind") or {}).get("symbols") or []
    elif mode == "agent_o":
        own = (s.get("agent_mode") or {}).get("symbols") or []
    else:
        own = []
    return [x for x in own if x] or wl


def with_paper_positions(positions: list[dict] | None) -> list[dict]:
    """Broker positions + the desk's own open PAPER trades.

    Paper trades never exist at the broker, so before 2.2.0 the risk caps
    (risk.max_open_trades, risk.max_positions_per_symbol, grind.max_concurrent)
    silently did nothing in paper mode — the engine could open unlimited paper
    trades.  Counting them here makes the caps mode-independent.
    """
    out = list(positions or [])
    for t in STORE.open_trades():
        if t.get("paper") and t.get("owner") != "agent_o":
            out.append({"id": t.get("id"), "symbol": t.get("symbol"), "type": t.get("side"),
                        "volume": t.get("volume"), "open": t.get("entry"), "sl": t.get("sl"),
                        "tp": t.get("tp"), "profit": t.get("pnl") or 0.0, "paper": True})
    return out


class Engine:
    def __init__(self):
        self._lock = threading.RLock()
        self.status = IDLE
        self.mode = "idle"
        self.thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.started_at = 0.0
        self.scans = 0
        self.last_scan_at = 0.0
        self.last_scan_ms = 0
        self.last_brief: dict | None = None
        self.last_setups: list[dict] = []
        self.last_plans: list[dict] = []
        self.last_playbook: dict | None = None
        self.pending_approval: list[dict] = []
        self.grind = {}
        self.last_error = ""
        self.scan_now_flag = False

    # ------------------------------------------------------------------ start
    def start(self, mode: str = "strategy") -> dict:
        mode = str(mode or "").strip().lower()
        if mode == "auto":
            return {"ok": False, "message": "Auto Mode was removed in 2.3.0 — use Agent Mode, "
                                            "Strategy Mode or Grind Mode"}
        if mode not in MODES:
            return {"ok": False, "message": f"unknown mode '{mode}' — choose {', '.join(MODES)}"}
        with self._lock:
            if self.status == RUNNING:
                return {"ok": False, "message": f"already running in {self.mode} mode"}
            s = config.settings()
            if mode == "agent_o":
                from . import agentmode
                chk = agentmode.can_run(s)
                if not chk.get("ok"):
                    return {"ok": False, "message": chk.get("message", "Agent Mode is not ready")}
            if mode == "strategy":
                pb = playbook_for_mode(s, mode)
                if not [x for x in pb["steps"] if x.get("enabled", True)]:
                    return {"ok": False, "message": "Strategy Mode needs at least one enabled step — "
                                                    "add your entry steps in Strategy Mode first"}
            if mode == "grind":
                from . import grindlib
                chk = grindlib.can_run(s)
                if not chk.get("ok"):
                    return {"ok": False, "message": chk.get("message", "pick a Grind strategy first")}
            if not LINK.connected:
                st = LINK.connect()
                if not st.get("connected"):
                    return {"ok": False, "message": f"MT5 not connected: {st.get('error')}"}

            if mode == "agent_o":
                res = AGENT_O.activate()
                if not res.get("ok"):
                    return res
                self.mode = mode
                self.status = RUNNING
                self.started_at = time.time()
                self._stop.clear()
                self.scans = 0
                self.last_error = ""
                self.thread = threading.Thread(target=self._loop, name="aytatm-engine", daemon=True)
                self.thread.start()
                STORE.emit("system", f"Engine started in AGENT MODE ({AGENT_O.persona(s)['label']}, "
                                     f"{'PAPER' if AGENT_O.cfg(s).get('paper', True) else 'LIVE'})",
                           "engine", "success")
                config.journal({"event": "engine_start", "mode": mode, "persona": AGENT_O.persona(s)["key"]})
                config.mode_journal("agent", {"event": "engine_start", "persona": AGENT_O.persona(s)["key"]})
                return {"ok": True, "message": f"Agent Mode running as {AGENT_O.persona(s)['label']}",
                        "mode": mode}

            self.mode = mode
            self.status = RUNNING
            self.started_at = time.time()
            self._stop.clear()
            self.scans = 0
            self.last_error = ""
            if mode == "grind":
                acc = self._safe_account()
                g = s.get("grind", {})
                start_eq = float(acc.get("equity") or 0)
                target = float(g.get("profit_target_usd") or 0)
                if g.get("profit_target_pct"):
                    target = start_eq * float(g["profit_target_pct"]) / 100.0
                self.grind = {"start_equity": start_eq, "target_usd": target, "started_at": time.time(),
                              "realised": 0.0, "hit": False, "stopped_reason": "",
                              "strategy_id": g.get("strategy_id", "")}
                config.patch_settings({"grind": {"enabled": True}})
            self.thread = threading.Thread(target=self._loop, name="aytalgo-engine", daemon=True)
            self.thread.start()
            STORE.emit("system", f"Engine started in {MODE_LABEL[mode].upper()} "
                                 f"({'PAPER' if s.get('engine', {}).get('paper', True) else 'LIVE'})",
                       "engine", "success")
            config.journal({"event": "engine_start", "mode": mode})
            config.mode_journal(mode, {"event": "engine_start"})
            return {"ok": True, "message": f"{MODE_LABEL[mode]} running", "mode": mode}

    def stop(self, reason: str = "user") -> dict:
        with self._lock:
            if self.status != RUNNING:
                return {"ok": True, "message": "already idle"}
            self._stop.set()
            self.status = STOPPING
            if self.mode == "agent_o":
                AGENT_O.deactivate(reason)
            STORE.emit("system", f"Engine stopping ({reason})…", "engine", "warn")
            return {"ok": True, "message": "stopping"}

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                s = config.settings()
                self._tick(s)
            except Exception as exc:
                self.last_error = str(exc)[:300]
                STORE.emit("error", f"Engine loop error: {self.last_error}", "engine", "error")
            iv = max(2, int(config.settings().get("engine", {}).get("scan_interval", 12)))
            self._stop.wait(iv)
        with self._lock:
            self.status = IDLE
            self.mode = "idle"
            STORE.emit("system", "Engine stopped", "engine", "info")
            config.journal({"event": "engine_stop"})

    # ------------------------------------------------------------------ tick
    def _tick(self, s: dict) -> None:
        now = time.time()
        e = s.get("engine", {})
        manage_iv = max(2, int(e.get("manage_interval", 5)))
        scan_iv = max(3, int(e.get("scan_interval", 12)))
        if not LINK.connected:
            st = LINK.connect()
            if not st.get("connected"):
                STORE.emit("error", f"MT5 reconnect failed: {st.get('error')}", "engine", "error")
                return
        if self.mode == "agent_o":
            # Agent O runs its own manage + scan threads; the engine just supervises
            if not AGENT_O.running:
                AGENT_O.activate()
            self.scans = AGENT_O.counters.get("scans", 0)
            self.last_scan_at = AGENT_O.counters.get("last_scan_at", 0.0)
            return
        # risk management runs more often than the scan
        if not hasattr(self, "_last_manage") or now - self._last_manage >= manage_iv:
            self._last_manage = now
            try:
                SUPERVISOR.manage(s, mode=self.mode)
            except Exception as exc:
                STORE.emit("error", f"manage loop error: {exc}", "supervisor", "error")
        if self.scan_now_flag or now - self.last_scan_at >= scan_iv:
            self.scan_now_flag = False
            self.scan_once(self.mode)
        if self.mode == "grind":
            self._grind_check(s)

    # ------------------------------------------------------------------ scan
    def strategy_rules(self, s: dict | None = None) -> dict:
        """Legacy: the plain-English strategy text parsed into rules."""
        s = s or config.settings()
        st = s.get("strategy", {}) or {}
        rules = dict(st.get("custom_rules") or {})
        text = (st.get("custom_text") or "").strip()
        if text and not rules:
            parsed = strategies.parse_strategy_text(text)
            for k, v in parsed.items():
                rules.setdefault(k, v)
        return rules

    def scan_once(self, mode: str = "strategy", force: bool = True) -> dict:
        mode = str(mode or "").strip().lower()
        if mode == "agent_o":
            return AGENT_O.force_scan()
        if mode == "auto":
            return {"ok": False, "message": "Auto Mode was removed in 2.3.0 — nothing to scan"}
        if mode not in MODES:
            return {"ok": False, "message": f"unknown mode '{mode}'"}
        with self._lock:
            t0 = time.time()
            s = config.settings()
            if not LINK.connected:
                st = LINK.connect()
                if not st.get("connected"):
                    return {"ok": False, "message": f"MT5 not connected: {st.get('error')}"}
            pb = playbook_for_mode(s, mode)
            syms = symbols_for_mode(s, mode)
            if not syms:
                return {"ok": False, "message": "watchlist is empty"}
            self.scans += 1
            setups = self._playbook_setups(mode, s, pb, syms)
            return self._pipeline(mode, s, setups, t0)

    # ---- the playbook scan (the only trade source for strategy / grind) ----
    def _playbook_setups(self, mode: str, s: dict, pb: dict, symbols: list[str]) -> list[dict]:
        steps = [x for x in pb.get("steps", []) if x.get("enabled", True)]
        if not steps:
            self.last_playbook = {"playbook": pb, "traces": [], "ts": time.time(),
                                  "note": "no enabled steps — the desk will not trade"}
            return []
        max_syms = int((s.get("market") or {}).get("max_scan_symbols", 24) or 24)
        res = playbook.scan_symbols(pb, symbols, mode=mode, max_symbols=max_syms,
                                    feed=FEED.candles, price_fn=FEED.price,
                                    session=session_now(), log=True)
        setups = list(res.get("signals") or [])
        for sig in setups:
            STORE.emit("signal", f"✅ {pb.get('name')} — all {len(steps)} step(s) aligned on "
                                 f"{sig['symbol']} {sig['side']} @ {sig['entry']:.5f} "
                                 f"(SL {sig['sl']:.5f})", "analyst", "success", {"signal": sig})
        self.last_playbook = {"playbook": {"id": pb.get("id"), "name": pb.get("name"),
                                           "steps": [playbook.step_label(x) for x in steps],
                                           "entry_tf": pb.get("entry_tf")},
                              "traces": res.get("traces") or [], "ts": time.time(),
                              "note": res.get("message", "")}
        traces = res.get("traces") or []
        if not setups and traces:
            waiting = [t for t in traces if t.get("status") in ("waiting", "advanced")]
            if waiting:
                t = waiting[0]
                STORE.emit("analysis", f"{pb.get('name')}: {len(waiting)} symbol(s) tracking — "
                                       f"{t['symbol']} at step {t['step']}/{t['steps_total']} "
                                       f"({str(t.get('detail', ''))[:90]})", "analyst", "info")
        return setups

    # ---- shared risk → supervisor → execution pipeline --------------------
    def _pipeline(self, mode: str, s: dict, setups: list[dict], t0: float) -> dict:
        self.last_setups = setups or self.last_setups
        if not setups:
            self.last_scan_at = time.time()
            self.last_scan_ms = int((time.time() - t0) * 1000)
            return {"ok": True, "setups": 0, "plans": 0, "executed": 0, "mode": mode,
                    "message": "no playbook completed on this scan",
                    "playbook": self.last_playbook, "ms": self.last_scan_ms}

        account = LINK.account()
        positions = with_paper_positions(LINK.positions())
        counts = self._trade_counts()
        plans = RISK_MANAGER.plan(setups, account, positions, s, mode=mode, trade_counts=counts,
                                  grind_state=self.grind if mode == "grind" else None)
        self.last_plans = plans
        confirmed = SUPERVISOR.confirm(plans, s, mode=mode, positions=positions)
        executed = []
        paper = bool(s.get("engine", {}).get("paper", True))
        auto_exec = bool(s.get("engine", {}).get("auto_execute", True))
        if auto_exec:
            for p in confirmed:
                if p.get("approved"):
                    res = SUPERVISOR.execute(p, s, mode=mode, paper=paper)
                    executed.append({"plan": p, "result": res})
        else:
            self.pending_approval = [p for p in confirmed if p.get("approved")]
            if self.pending_approval:
                SUPERVISOR.say(f"{len(self.pending_approval)} trade plan(s) awaiting your confirmation",
                               "warn", "signal")
        self.last_scan_at = time.time()
        self.last_scan_ms = int((time.time() - t0) * 1000)
        return {"ok": True, "setups": len(setups), "plans": len(plans),
                "executed": len([e for e in executed if e['result'].get('ok')]),
                "pending_approval": len(self.pending_approval), "mode": mode,
                "playbook": self.last_playbook, "ms": self.last_scan_ms}

    # ------------------------------------------------------------------ helpers
    def _safe_account(self) -> dict:
        try:
            return LINK.account()
        except Exception:
            return {}

    def _trade_counts(self) -> dict:
        now = time.time()
        opened = sorted([float(t.get("opened_at") or 0) for t in STORE.trades])
        return {
            "per_minute": sum(1 for x in opened if now - x <= 60),
            "per_hour": sum(1 for x in opened if now - x <= 3600),
            "per_day": sum(1 for x in opened if now - x <= 86400),
            "total": len(opened),
            "last_age_s": (now - opened[-1]) if opened else 1e9,
        }

    def _grind_check(self, s: dict) -> None:
        g = s.get("grind", {})
        if not self.grind:
            return
        acc = self._safe_account()
        eq = float(acc.get("equity") or 0)
        start = float(self.grind.get("start_equity") or 0)
        if start <= 0:
            return
        gain = eq - start
        self.grind["equity"] = eq
        self.grind["gain_usd"] = round(gain, 2)
        self.grind["gain_pct"] = round(gain / start * 100.0, 3)
        self.grind["realised"] = STORE.trade_stats().get("net_pnl", 0.0)
        target = float(self.grind.get("target_usd") or 0)
        self.grind["progress_pct"] = round(min(100.0, max(0.0, gain / target * 100.0)), 1) if target > 0 else 0.0
        if target > 0 and gain >= target and g.get("stop_on_target", True) and not self.grind.get("hit"):
            self.grind["hit"] = True
            self.grind["stopped_reason"] = f"profit target reached (+${gain:.2f})"
            STORE.emit("system", f"🎯 GRIND TARGET HIT: +${gain:.2f} ({self.grind['gain_pct']}%) — stopping the engine",
                       "engine", "success")
            config.journal({"event": "grind_target", "gain": gain, "target": target})
            config.mode_journal("grind", {"event": "target_hit", "gain": round(gain, 2), "target": target})
            self.stop("grind target reached")
            return
        loss_limit = float(g.get("daily_loss_limit_pct", 5.0))
        if self.grind.get("gain_pct", 0) <= -abs(loss_limit):
            self.grind["stopped_reason"] = f"grind loss limit hit ({self.grind['gain_pct']}%)"
            STORE.emit("system", f"🛑 GRIND LOSS LIMIT: {self.grind['gain_pct']}% — stopping the engine",
                       "engine", "warn")
            config.mode_journal("grind", {"event": "loss_limit_hit", "gain_pct": self.grind["gain_pct"]})
            self.stop("grind loss limit")

    def approve(self, plan_index: int) -> dict:
        with self._lock:
            if plan_index < 0 or plan_index >= len(self.pending_approval):
                return {"ok": False, "message": "no such plan"}
            p = self.pending_approval.pop(plan_index)
            s = config.settings()
            res = SUPERVISOR.execute(p, s, mode=self.mode or "strategy",
                                     paper=bool(s.get("engine", {}).get("paper", True)))
            return {"ok": res.get("ok", False), "result": res}

    def reject(self, plan_index: int) -> dict:
        with self._lock:
            if 0 <= plan_index < len(self.pending_approval):
                p = self.pending_approval.pop(plan_index)
                SUPERVISOR.say(f"Plan rejected by user: {p['symbol']} {p['side']}", "info", "signal")
                return {"ok": True}
            return {"ok": False, "message": "no such plan"}

    def snapshot(self) -> dict:
        return {
            "status": self.status, "mode": self.mode, "scans": self.scans,
            "modes": [{"id": m, "label": MODE_LABEL[m]} for m in MODES],
            "started_at": self.started_at, "last_scan_at": self.last_scan_at,
            "last_scan_ms": self.last_scan_ms, "last_error": self.last_error,
            "grind": self.grind, "pending_approval": self.pending_approval,
            "last_setups": self.last_setups[-6:], "last_plans": self.last_plans[-6:],
            "trade_counts": self._trade_counts(),
            "playbook": self.last_playbook,
            "last_brief": {k: v for k, v in (self.last_brief or {}).items() if k != "market"},
            "last_market": (self.last_brief or {}).get("market", {}),
            "agent_o": AGENT_O.snapshot(),
        }


ENGINE = Engine()
