"""In-memory event bus + persistent trade/activity store for AYTalgo."""
from __future__ import annotations

import collections
import json
import os
import queue
import threading
import time

from . import config

MAX_EVENTS = 600
MAX_TRADES = 2000


class Store:
    """Thread-safe event bus shared by agents, engine and the SSE stream."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.events = collections.deque(maxlen=MAX_EVENTS)
        self.trades = []
        self._subs = []
        self._seq = 0
        self._log_fh = None
        self._load_trades()

    # ------------------------------------------------------------------ events
    def emit(self, kind: str, msg: str, agent: str = "system", level: str = "info",
             data: dict | None = None) -> dict:
        with self._lock:
            self._seq += 1
            ev = {
                "id": self._seq,
                "ts": time.time(),
                "time": time.strftime("%H:%M:%S", time.localtime()),
                "kind": kind,          # signal | order | risk | research | analysis | system | error
                "agent": agent,        # researcher | analyst | risk_manager | supervisor | engine
                "level": level,        # info | success | warn | error
                "msg": msg,
                "data": data or {},
            }
            self.events.append(ev)
            subs = list(self._subs)
            try:
                with open(config.AGENT_LOG_FILE, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(ev, default=str) + "\n")
            except Exception:
                pass
        for q in subs:
            try:
                q.put_nowait(ev)
            except Exception:
                pass
        return ev

    def subscribe(self):
        q: queue.Queue = queue.Queue(maxsize=500)
        with self._lock:
            self._subs.append(q)
        return q

    def unsubscribe(self, q) -> None:
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)

    def recent(self, limit: int = 120) -> list:
        with self._lock:
            return list(self.events)[-limit:]

    # ------------------------------------------------------------------ trades
    def _load_trades(self) -> None:
        if not os.path.exists(config.TRADES_FILE):
            return
        try:
            with open(config.TRADES_FILE, "r", encoding="utf-8") as fh:
                self.trades = json.load(fh)[-MAX_TRADES:]
        except Exception:
            self.trades = []

    def _save_trades(self) -> None:
        try:
            tmp = config.TRADES_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self.trades[-MAX_TRADES:], fh, indent=1, default=str)
            os.replace(tmp, config.TRADES_FILE)
        except Exception:
            pass

    def add_trade(self, trade: dict) -> dict:
        with self._lock:
            trade = dict(trade)
            trade.setdefault("id", f"T{int(time.time() * 1000)}")
            trade.setdefault("opened_at", time.time())
            trade.setdefault("status", "open")
            self.trades.append(trade)
            self._save_trades()
            return trade

    def update_trade(self, trade_id: str, **fields) -> dict | None:
        with self._lock:
            for t in self.trades:
                if t.get("id") == trade_id:
                    t.update(fields)
                    self._save_trades()
                    return t
        return None

    def open_trades(self) -> list:
        with self._lock:
            return [t for t in self.trades if t.get("status") == "open"]

    def closed_trades(self) -> list:
        with self._lock:
            return [t for t in self.trades if t.get("status") == "closed"]

    def trade_stats(self) -> dict:
        with self._lock:
            closed = [t for t in self.trades if t.get("status") == "closed"]
        wins = [t for t in closed if float(t.get("pnl") or 0) > 0]
        losses = [t for t in closed if float(t.get("pnl") or 0) <= 0]
        gross_win = sum(float(t.get("pnl") or 0) for t in wins)
        gross_loss = abs(sum(float(t.get("pnl") or 0) for t in losses))
        n = len(closed)
        net = gross_win - gross_loss
        return {
            "trades": n,
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": round(100.0 * len(wins) / n, 1) if n else 0.0,
            "net_pnl": round(net, 2),
            "gross_win": round(gross_win, 2),
            "gross_loss": round(gross_loss, 2),
            "profit_factor": round(gross_win / gross_loss, 2) if gross_loss > 0 else (round(gross_win, 2) if gross_win else 0.0),
            "avg_win": round(gross_win / len(wins), 2) if wins else 0.0,
            "avg_loss": round(-gross_loss / len(losses), 2) if losses else 0.0,
            "best": round(max([float(t.get("pnl") or 0) for t in closed]), 2) if closed else 0.0,
            "worst": round(min([float(t.get("pnl") or 0) for t in closed]), 2) if closed else 0.0,
        }


STORE = Store()
