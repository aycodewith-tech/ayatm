"""
MT5Link — one unified async-free interface to MetaTrader 5 with three backends:

    mcp     : speaks MCP JSON-RPC over stdio to `metatrader-mcp-server`
              (the exact server from ariadng/metatrader-mcp-server, 25 tools)
    direct  : imports the MetaTrader5 python package in-process (Windows native)
    sim     : built-in synthetic broker (offline demo / paper sandbox)

Everything the agents need goes through MT5Link, so swapping a backend never
touches agent code.

Wire facts learned from the server source (see README "Research notes"):
  * timeframes are "M1" .. "MN1" (case-insensitive)
  * get_candles_latest returns CSV, newest candle FIRST
  * place_market_order takes ONLY (symbol, volume, type) -> attach SL/TP with a
    follow-up modify_position(id, stop_loss, take_profit)
  * place_pending_order takes stop_loss / take_profit directly
"""
from __future__ import annotations

import csv
import glob
import io
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time

from . import config, symbols as _symbols


class MT5Error(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _to_float(x, default=0.0):
    try:
        if x in ("", None, "None", "nan"):
            return default
        return float(x)
    except (TypeError, ValueError):
        return default


def parse_csv(text: str) -> list[dict]:
    """Parse an MCP CSV payload (pandas df.to_csv) into typed dicts."""
    if not text or not text.strip():
        return []
    reader = csv.DictReader(io.StringIO(text))
    rows = []
    for raw in reader:
        row = {}
        for k, v in raw.items():
            if k is None:
                continue
            key = k.strip()
            if key == "":
                continue
            if isinstance(v, str):
                v = v.strip()
            if key in ("time", "symbol", "comment", "type", "status"):
                row[key] = v
            else:
                f = _to_float(v, None)
                row[key] = f if f is not None else v
        if row:
            rows.append(row)
    return rows


def parse_payload(text: str):
    """Payloads from FastMCP are either JSON or CSV/plain text. Return python."""
    if text is None:
        return None
    t = text.strip()
    if not t:
        return None
    if t[0] in "{[":
        try:
            return json.loads(t)
        except Exception:
            pass
    # pandas csv?
    first = t.splitlines()[0]
    if first.startswith(",") or ("," in first and ("time" in first or "ticket" in first or "volume" in first)):
        try:
            return parse_csv(t)
        except Exception:
            pass
    return t



# ---------------------------------------------------------------------------
# broker-spec helpers  (the fix that makes synthetic indices tradable)
# ---------------------------------------------------------------------------
def broker_spec(symbol: str) -> dict:
    """Contract specification for a symbol as the broker reports it."""
    return _symbols.CATALOG.spec(symbol)


def round_price(symbol: str, price) -> float:
    """Round a price to the symbol's digits."""
    try:
        p = float(price)
    except (TypeError, ValueError):
        return 0.0
    digits = int(broker_spec(symbol).get("digits", 5) or 5)
    return round(p, digits)


def round_volume(symbol: str, volume, strict: bool = True, max_overshoot: float = 2.5) -> float:
    """Snap a lot size to the broker's lot step and clamp it to [min, max].

    Volatility 100 (1s) Index has min lot 1.00 -> a 0.01 request is refused by
    the server; Step Index pays 10 USD per 1.0 move per lot.  Both are handled
    here, from the real contract spec instead of a hard-coded 0.01/100k rule.

    Returns 0.0 when the requested size is untradable: smaller than the broker
    minimum and the minimum lot would overshoot the request by more than
    `max_overshoot` (the caller then vetoes the trade instead of over-risking).
    """
    spec = broker_spec(symbol)
    step = float(spec.get("vol_step") or 0.01)
    vmin = float(spec.get("vol_min") or 0.01)
    vmax = float(spec.get("vol_max") or 100.0)
    try:
        want = float(volume or 0.0)
    except (TypeError, ValueError):
        want = 0.0
    if want <= 0:
        return 0.0
    if step <= 0:
        step = 0.01
    if want < vmin:
        if strict and want < vmin / max_overshoot:
            return 0.0
        v = vmin
    else:
        v = math.floor((want + 1e-12) / step) * step
        if v < vmin:
            v = vmin
    if v > vmax:
        v = vmax
    decimals = max(0, int(round(-math.log10(step)))) if step < 1 else 0
    return float(f"{v:.{min(8, decimals + 3)}f}")



def risk_min_stop(symbol: str, spec: dict | None = None) -> float:
    """Smallest stop distance the broker accepts for this symbol (price units)."""
    spec = spec or broker_spec(symbol)
    ms = float(spec.get("min_stop") or 0.0)
    point = float(spec.get("point") or 0.0)
    return max(ms * 1.03, ms + point * 2) if ms else max(point * 20, 0.0)


# ---------------------------------------------------------------------------
# FILLING MODES — the "unsupported filling mode" fix (retcode 10030)
# ---------------------------------------------------------------------------
# MetaTrader 5 rejects an order with retcode 10030 (TRADE_RETCODE_INVALID_FILL,
# terminal text "Unsupported filling mode") when `type_filling` is not one the
# symbol accepts.  Every symbol publishes the modes it allows as a bitmask in
# symbol_info(symbol).filling_mode:
#
#     1 -> FOK     (fill or kill)        SYMBOL_FILLING_FOK
#     2 -> IOC     (immediate or cancel) SYMBOL_FILLING_IOC
#     4 -> RETURN  (partial fills ok — what pending orders normally use)
#
# The direct (Windows, in-process MetaTrader5) adapter used to hard-code IOC for
# market orders/closes and RETURN for pending orders.  Deriv + a Windows PC
# answer that with 10030 on every market order.  Now the mode is negotiated per
# symbol from the broker's own bitmask, and if the broker still answers 10030 the
# next candidate is tried automatically before the order is declared failed.
RETCODE_DONE = 10009
RETCODE_PLACED = 10008
RETCODE_INVALID_FILL = 10030

FILL_BITS = {"FOK": 1, "IOC": 2, "RETURN": 4}
MARKET_FILL_LADDER = ("IOC", "FOK", "RETURN")     # best first for market orders / closes
PENDING_FILL_LADDER = ("RETURN", "IOC", "FOK")    # best first for pending orders

_FILL_ERROR_HINTS = ("10030", "unsupported filling", "unsupported fill",
                     "invalid filling", "invalid fill", "invalid_fill",
                     "filling mode", "filling type")


def is_fill_error(message) -> bool:
    """True when an order reply is the broker refusing the filling mode."""
    m = str(message or "").strip().lower()
    if not m:
        return False
    if m == "10030":
        return True
    return any(h in m for h in _FILL_ERROR_HINTS)


def filling_mask(symbol_info) -> int:
    """The broker's filling bitmask for a symbol (0 when unknown)."""
    try:
        return int(getattr(symbol_info, "filling_mode", 0) or 0)
    except (TypeError, ValueError):
        return 0


def filling_names_from_mask(mask: int, kind: str = "market") -> list[str]:
    """Modes the bitmask advertises, in our preferred order."""
    ladder = PENDING_FILL_LADDER if kind == "pending" else MARKET_FILL_LADDER
    return [n for n in ladder if int(mask or 0) & FILL_BITS[n]]


def filling_candidates(mt5, symbol_info, kind: str = "market") -> list[tuple[str, int]]:
    """[(name, mt5.ORDER_FILLING_*)] to try, best first, broker mask honoured.

    Modes the symbol advertises come first.  The remaining ladder entries are
    appended as a last resort: an empty or stale mask can therefore never wedge
    trading again — the broker still has the final say and a rejected mode simply
    moves us to the next candidate (see MT5Link._send_with_filling).
    """
    ladder = PENDING_FILL_LADDER if kind == "pending" else MARKET_FILL_LADDER
    mask = filling_mask(symbol_info)
    allowed = filling_names_from_mask(mask, kind)
    ordered = (allowed + [n for n in ladder if n not in allowed]) if mask else list(ladder)
    out = []
    for name in ordered:
        enum = getattr(mt5, "ORDER_FILLING_" + name, None)
        if enum is not None:
            out.append((name, enum))
    return out


def init_mt5_direct(mt5, cfg: dict | None = None):
    """mt5.initialize() that attaches to a running terminal first, then logs in.

    Order matters: attaching with no credentials keeps the session the user
    already has open (the normal case on Windows); passing login/password is the
    fallback that starts/authorises the terminal from scratch.
    """
    cfg = cfg or {}
    path = cfg.get("terminal_path") or None
    if not path:
        try:
            from . import mt5locate
            path = mt5locate.best_terminal() or None
        except Exception:
            path = None
    login = int(cfg.get("login") or 0) or None
    pwd = cfg.get("password") or None
    srv = cfg.get("server") or None
    tries: list[dict] = [{"path": path} if path else {}]
    if login:
        tries.append({"login": login, "password": pwd, "server": srv, "path": path})
    for kw in tries:
        try:
            if mt5.initialize(**kw):
                return True
        except Exception:  # noqa: BLE001 — try the next variant
            continue
    return False


# ---------------------------------------------------------------------------
# MCP stdio JSON-RPC client
# ---------------------------------------------------------------------------
class MCPStdioClient:
    def __init__(self, cmd: list[str], env: dict | None = None, name: str = "aytalgo"):
        self.cmd = list(cmd)
        self.env = env
        self.name = name
        self.proc = None
        self._id = 0
        self._lock = threading.RLock()
        self.stderr = []
        self.noise = []
        self.server_info = {}

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> None:
        if self.proc and self.proc.poll() is None:
            return
        self.proc = subprocess.Popen(
            self.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, env=self.env, text=True, bufsize=1,
        )
        threading.Thread(target=self._drain_stderr, daemon=True).start()
        r = self._rpc("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": self.name, "version": config.VERSION},
        }, timeout=180)
        self.server_info = (r or {}).get("serverInfo", {})
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})

    def _drain_stderr(self) -> None:
        try:
            for line in self.proc.stderr:
                self.stderr.append(line.rstrip())
                if len(self.stderr) > 400:
                    del self.stderr[:200]
        except Exception:
            pass

    def close(self) -> None:
        try:
            if self.proc and self.proc.stdin:
                self.proc.stdin.close()
        except Exception:
            pass
        try:
            if self.proc:
                self.proc.terminate()
                self.proc.wait(timeout=10)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass
        self.proc = None

    # -- transport ---------------------------------------------------------
    def _send(self, obj: dict) -> None:
        self.proc.stdin.write(json.dumps(obj) + "\n")
        self.proc.stdin.flush()

    def _rpc(self, method: str, params: dict, timeout: int = 120) -> dict:
        with self._lock:
            if not self.proc or self.proc.poll() is not None:
                raise MT5Error("MCP server process is not running")
            self._id += 1
            rid = self._id
            self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            box: dict = {}

            def _reader():
                while True:
                    line = self.proc.stdout.readline()
                    if not line:
                        box["eof"] = True
                        return
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                    except json.JSONDecodeError:
                        self.noise.append(line)
                        continue
                    if msg.get("id") == rid:
                        box["msg"] = msg
                        return

            t = threading.Thread(target=_reader, daemon=True)
            t.start()
            t.join(timeout)
            if t.is_alive():
                raise MT5Error(f"MCP timeout after {timeout}s on {method}")
            if "msg" not in box:
                raise MT5Error("MCP transport closed (EOF) — " + " | ".join(self.stderr[-4:]))
            msg = box["msg"]
            if "error" in msg:
                raise MT5Error(str(msg["error"].get("message", msg["error"])))
            return msg.get("result", {})

    def tools(self) -> list[dict]:
        return self._rpc("tools/list", {}, timeout=60).get("tools", [])

    def call(self, tool: str, arguments: dict | None = None, timeout: int = 120) -> str:
        res = self._rpc("tools/call", {"name": tool, "arguments": arguments or {}}, timeout=timeout)
        text = "\n".join(c.get("text", "") for c in res.get("content", []) if isinstance(c, dict))
        if res.get("isError"):
            raise MT5Error(f"{tool}: {text.strip()[:400] or 'tool error'}")
        return text


# ---------------------------------------------------------------------------
# synthetic broker (offline demo / paper sandbox)
# ---------------------------------------------------------------------------
SIM_SPECS = {
    # symbol: (price, annual_drift, daily_vol, digits, pip, contract)
    "EURUSD": (1.0725, 0.00, 0.0045, 5, 0.0001, 100000),
    "GBPUSD": (1.2650, 0.0001, 0.0055, 5, 0.0001, 100000),
    "USDJPY": (149.50, 0.02, 0.0050, 3, 0.01, 100000),
    "AUDUSD": (0.6580, 0.00, 0.0058, 5, 0.0001, 100000),
    "USDCAD": (1.3620, 0.00, 0.0040, 5, 0.0001, 100000),
    "USDCHF": (0.8820, 0.00, 0.0040, 5, 0.0001, 100000),
    "NZDUSD": (0.6120, 0.00, 0.0052, 5, 0.0001, 100000),
    "EURJPY": (160.30, 0.02, 0.0050, 3, 0.01, 100000),
    "GBPJPY": (189.10, 0.02, 0.0060, 3, 0.01, 100000),
    "XAUUSD": (4310.0, 0.05, 0.0100, 2, 0.10, 100),
    "XAGUSD": (58.0, 0.03, 0.0140, 3, 0.001, 5000),
    "BTCUSD": (45900.0, 0.10, 0.0300, 2, 1.0, 1),
    "ETHUSD": (3200.0, 0.08, 0.0350, 2, 0.1, 1),
    "US30": (43500.0, 0.06, 0.0080, 2, 1.0, 1),
    "NAS100": (20100.0, 0.08, 0.0110, 2, 1.0, 1),
    # Deriv-style synthetic indices (simulated with the same tick behaviour)
    "Volatility 75 Index": (42000.0, 0.0, 0.0520, 2, 0.01, 1),
    "Volatility 100 Index": (1500.0, 0.0, 0.0650, 2, 0.01, 1),
    "Volatility 100 (1s) Index": (2300.0, 0.0, 0.0680, 2, 0.01, 1),
    "Volatility 50 Index": (250.0, 0.0, 0.0380, 3, 0.001, 1),
    "Volatility 10 Index": (4940.0, 0.0, 0.0110, 3, 0.001, 1),
    "Boom 1000 Index": (16160.0, 0.0, 0.0100, 4, 0.0001, 1),
    "Crash 500 Index": (3000.0, 0.0, 0.0140, 3, 0.001, 1),
    "Step Index": (7256.0, 0.0001, 0.0090, 1, 0.1, 10),
}

TF_SECONDS = {"M1": 60, "M2": 120, "M3": 180, "M5": 300, "M10": 600, "M15": 900,
              "M20": 1200, "M30": 1800, "H1": 3600, "H2": 7200, "H3": 10800,
              "H4": 14400, "H6": 21600, "H8": 28800, "H12": 43200, "D1": 86400,
              "W1": 604800, "MN1": 2592000}


class SimBroker:
    """Deterministic synthetic market + paper account. No network, no MT5."""

    def __init__(self, seed: int = 7):
        self.rng = random.Random(seed)
        self.balance = 10000.0
        self.currency = "USD"
        self.leverage = 1000
        self.login = "SIM-10001"
        self.server = "AYTalgo-Sim"
        self.positions: dict[int, dict] = {}
        self.pending: dict[int, dict] = {}
        self.deals: list[dict] = []
        self._next_id = 500001
        self._px: dict[str, float] = {}
        self._last_t: dict[str, float] = {}
        self._paths: dict[str, list[float]] = {}
        self._lock = threading.RLock()
        self._spread_mult = {"XAUUSD": 2.0, "BTCUSD": 3.0, "XAGUSD": 2.5}

    # ---- price engine ----------------------------------------------------
    def _spec(self, symbol: str):
        if symbol in SIM_SPECS:
            return SIM_SPECS[symbol]
        base = 100.0 + (abs(hash(symbol)) % 400)
        return (base, 0.02, 0.0120, 2, 0.01, 1)

    def _base(self, symbol: str) -> float:
        return self._spec(symbol)[0]

    def price(self, symbol: str) -> dict:
        with self._lock:
            base, drift, vol, digits, pip, _contract = self._spec(symbol)
            now = time.time()
            if symbol not in self._px:
                # seed path from history so charts are consistent
                self._px[symbol] = base
                self._last_t[symbol] = now
                self._paths[symbol] = [base]
            dt = max(0.0, min(now - self._last_t[symbol], 5.0))
            self._last_t[symbol] = now
            sigma = vol / math.sqrt(86400.0)
            p = self._px[symbol]
            shock = self.rng.gauss(0, 1) * sigma * math.sqrt(max(dt, 1e-3))
            # gentle mean reversion around base so the sim never runs away
            pull = 0.02 * (base - p) / base
            p = p * (1.0 + shock + pull)
            self._px[symbol] = p
            self._paths[symbol].append(p)
            if len(self._paths[symbol]) > 20000:
                del self._paths[symbol][:5000]
            spread = pip * self._spread_mult.get(symbol, 1.0) * max(1.0, p / base) * 2
            r = lambda v: round(v, digits)
            return {"bid": r(p - spread / 2), "ask": r(p + spread / 2), "last": r(p),
                    "volume": self.rng.randint(1, 400), "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}

    def candles(self, symbol: str, timeframe: str, count: int = 200) -> list[dict]:
        """Synthesize OHLCV bars ending at the current sim price."""
        tf = timeframe.upper()
        sec = TF_SECONDS.get(tf, 60)
        base, drift, vol, digits, _pip, _c = self._spec(symbol)
        rng = random.Random(hash((symbol, tf)) & 0xFFFFFFFF)
        now = time.time()
        start = (now // sec) * sec - sec * count
        price = base
        bars = []
        per_bar = vol / math.sqrt(86400.0 / sec)
        trend = 0.0
        for i in range(count):
            if i % 40 == 0:
                trend = rng.choice([-1, -1, 0, 1, 1, 1]) * per_bar * 0.35
            o = price
            drift_bar = trend + rng.gauss(0, per_bar)
            c = o * (1.0 + drift_bar)
            hi = max(o, c) * (1.0 + abs(rng.gauss(0, per_bar * 0.6)))
            lo = min(o, c) * (1.0 - abs(rng.gauss(0, per_bar * 0.6)))
            bars.append({
                "time": time.strftime("%Y-%m-%d %H:%M:%S+00:00", time.gmtime(start + i * sec)),
                "open": round(o, digits), "high": round(hi, digits),
                "low": round(lo, digits), "close": round(c, digits),
                "tick_volume": rng.randint(40, 900), "spread": rng.randint(1, 25), "real_volume": 0,
            })
            price = c
        # pin the last close to the live sim price
        live = self._px.get(symbol) or base
        scale = live / bars[-1]["close"] if bars[-1]["close"] else 1.0
        for b in bars:
            for k in ("open", "high", "low", "close"):
                b[k] = round(b[k] * scale, digits)
        return bars

    # ---- account ---------------------------------------------------------
    def account(self) -> dict:
        bal, fl = self.balance, 0.0
        for p in self.positions.values():
            fl += self._float_pnl(p)
        equity = bal + fl
        margin = sum(self._margin(p) for p in self.positions.values())
        return {
            "balance": round(bal, 2), "equity": round(equity, 2), "profit": round(fl, 2),
            "margin": round(margin, 2), "free_margin": round(equity - margin, 2),
            "margin_level": round(100.0 * equity / margin, 2) if margin else 0.0,
            "leverage": self.leverage, "currency": self.currency, "account_type": "demo",
            "login": self.login, "server": self.server,
        }

    def _value_per_price_unit(self, symbol: str) -> float:
        return float(self._spec(symbol)[5])

    def _float_pnl(self, p: dict) -> float:
        px = self.price(p["symbol"])
        cur = px["bid"] if p["type"] == "BUY" else px["ask"]
        d = (cur - p["price_open"]) if p["type"] == "BUY" else (p["price_open"] - cur)
        return d * self._value_per_price_unit(p["symbol"]) * p["volume"]

    def _margin(self, p: dict) -> float:
        return p["price_open"] * self._value_per_price_unit(p["symbol"]) * p["volume"] / max(1, self.leverage)

    # ---- orders ----------------------------------------------------------
    def _fill(self, symbol: str, side: str, volume: float) -> dict:
        px = self.price(symbol)
        price = px["ask"] if side == "BUY" else px["bid"]
        self._next_id += 1
        pid = self._next_id
        pos = {"ticket": pid, "id": pid, "symbol": symbol, "type": side, "volume": volume,
               "price_open": price, "sl": 0.0, "tp": 0.0, "profit": 0.0,
               "time": time.strftime("%Y-%m-%d %H:%M:%S"), "comment": "aytalgo-sim"}
        self.positions[pid] = pos
        return pos

    def place_market_order(self, symbol: str, volume: float, type: str) -> dict:
        with self._lock:
            volume = round(float(volume), 2)
            if volume <= 0:
                return {"error": True, "message": "volume must be > 0"}
            pos = self._fill(symbol, type.upper(), volume)
            self.deals.append({"ticket": pos["ticket"], "symbol": symbol, "type": type.upper(),
                               "volume": volume, "price": pos["price_open"], "profit": 0.0,
                               "time": pos["time"], "entry": "in"})
            return {"error": False, "message": f"{type.upper()} {symbol} {volume} LOT at {pos['price_open']} success (Position ID: {pos['ticket']})",
                    "data": {"order": pos["ticket"], "price": pos["price_open"], "volume": volume}}

    def modify_position(self, id, stop_loss=None, take_profit=None) -> dict:
        with self._lock:
            p = self.positions.get(int(id))
            if not p:
                return {"error": True, "message": f"position {id} not found"}
            if stop_loss is not None:
                p["sl"] = float(stop_loss)
            if take_profit is not None:
                p["tp"] = float(take_profit)
            return {"error": False, "message": f"position {id} modified sl={p['sl']} tp={p['tp']}"}

    def close_position(self, id) -> dict:
        with self._lock:
            p = self.positions.pop(int(id), None)
            if not p:
                return {"error": True, "message": f"position {id} not found"}
            pnl = self._float_pnl(p)
            self.balance += pnl
            self.deals.append({"ticket": p["ticket"], "symbol": p["symbol"], "type": p["type"],
                               "volume": p["volume"], "price": self.price(p["symbol"])["bid"],
                               "profit": round(pnl, 2), "time": time.strftime("%Y-%m-%d %H:%M:%S"), "entry": "out"})
            return {"error": False, "message": f"position {id} closed pnl={pnl:.2f}", "data": {"profit": round(pnl, 2)}}

    def close_all(self) -> dict:
        out = []
        for pid in list(self.positions):
            out.append(self.close_position(pid))
        return {"error": False, "message": f"closed {len(out)} positions"}

    def positions_list(self) -> list[dict]:
        with self._lock:
            for p in self.positions.values():
                p["profit"] = round(self._float_pnl(p), 2)
            return list(self.positions.values())

    def manage_tick(self) -> None:
        """Hit SL/TP + intrabar sanity for the sim broker."""
        with self._lock:
            for pid, p in list(self.positions.items()):
                px = self.price(p["symbol"])
                hi, lo = max(px["bid"], px["ask"]), min(px["bid"], px["ask"])
                if p["type"] == "BUY":
                    if p["sl"] and lo <= p["sl"]:
                        self.close_position(pid)
                    elif p["tp"] and hi >= p["tp"]:
                        self.close_position(pid)
                else:
                    if p["sl"] and hi >= p["sl"]:
                        self.close_position(pid)
                    elif p["tp"] and lo <= p["tp"]:
                        self.close_position(pid)



# ---------------------------------------------------------------------------
# account-type forensics  (fix: the MCP server reports a DEMO login as "real")
# ---------------------------------------------------------------------------
# metatrader_mcp_server 0.5.x ships `metatrader_client.account.get_account_type`
# which maps MT5's trade_mode with the DEMO and REAL constants swapped:
#     trade_mode 0 = ACCOUNT_TRADE_MODE_DEMO    -> the library returns "real"
#     trade_mode 1 = ACCOUNT_TRADE_MODE_CONTEST -> "demo"
#     trade_mode 2 = ACCOUNT_TRADE_MODE_REAL    -> "contest"
# A Deriv-Demo login (5856944) therefore arrives from the MCP server as
# "account_type": "real".  The desk must never lie to its owner — or to the AI
# running the trades — about whether real money is at risk, so the type is
# re-derived here from independent, verifiable evidence:
#   1. MT5's own journal on this machine ("'5856944': trading has been enabled,
#      demo account - hedging mode") — written by the terminal itself;
#   2. the server name the user logged in to ("Deriv-Demo" -> demo);
#   3. otherwise FAIL SAFE: only an explicit "demo" report is believed, anything
#      else is treated as a real-money account.
_ACCT_TRADING_RE = re.compile(
    r"'(\d+)':\s*trading has been enabled(?:,\s*(demo|real|contest)\s+account)?", re.I)
_ACCT_BALANCE_RE = re.compile(
    r"'(\d+)':\s*balance management has been disabled\s*-\s*(demo|real|contest)\s+account", re.I)
_ACCT_LINE_RE = re.compile(r"^\S*\t\d+\t(\d{2}:\d{2}:\d{2}(?:\.\d+)?)\t([^\t]+)\t(.*)$")

_ACCT_PROBE_CACHE = {"ts": 0.0, "data": None}
_ACCT_PROBE_TTL = 30.0


def mt5_journal_dirs() -> list[str]:
    """Folders where MetaTrader 5 keeps its daily journal on this machine."""
    home = os.path.expanduser("~")
    pats = [
        os.path.join(home, "Library", "Application Support", "*wine*", "drive_c",
                     "Program Files", "MetaTrader 5", "logs"),
        os.path.join(home, ".wine", "drive_c", "Program Files", "MetaTrader 5", "logs"),
        os.path.join(home, "Library", "Application Support", "*MetaTrader*", "logs"),
        os.path.join(home, "Library", "Application Support", "MetaTrader 5", "logs"),
    ]
    appdata = os.environ.get("APPDATA") or ""
    if appdata:
        pats.append(os.path.join(appdata, "MetaQuotes", "Terminal", "*", "logs"))
    out: list[str] = []
    for pat in pats:
        try:
            out.extend(p for p in sorted(glob.glob(pat), reverse=True) if os.path.isdir(p))
        except Exception:
            continue
    return out


def _read_journal_tail(path: str, max_bytes: int = 500_000) -> str:
    """Tail of an MT5 journal (UTF-16LE on Windows/Wine, UTF-8 elsewhere)."""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
            raw = fh.read()
    except Exception:
        return ""
    for enc in ("utf-16", "utf-8"):
        try:
            text = raw.decode(enc, "ignore")
        except Exception:
            continue
        if text and "\x00" not in text:
            return text
    return ""


def _scan_journal(path: str, login: str = "") -> dict:
    """Last 'trading has been enabled, demo/real account' line for `login`."""
    text = _read_journal_tail(path)
    if not text:
        return {}
    day = os.path.splitext(os.path.basename(path))[0]
    day = f"{day[:4]}-{day[4:6]}-{day[6:8]}" if len(day) == 8 and day.isdigit() else ""
    fallback: dict = {}
    for ln in reversed(text.splitlines()):
        m = _ACCT_LINE_RE.match(ln.strip("\r"))
        if not m:
            continue
        clock, _src, msg = m.groups()
        hit = _ACCT_TRADING_RE.search(msg)
        if not hit:
            hit = _ACCT_BALANCE_RE.search(msg)
            if not hit:
                continue
        who, kind = hit.group(1), (hit.group(2) or "").lower()
        if not kind:
            continue                      # older journals omit the account kind
        if login and who != str(login):
            continue                      # a journal can hold several logins
        rec = {"kind": kind, "login": who, "when": (day + " " + clock).strip(),
               "line": msg.strip()[:200], "file": path}
        if _ACCT_TRADING_RE.search(msg):
            return rec                    # canonical line: "trading has been enabled, …"
        if not fallback:
            fallback = rec
    return fallback


def probe_terminal_account(login: str = "") -> dict:
    """Ask MT5's own journal what kind of account the terminal runs on.

    Returns {} when there is no journal evidence (Windows-native terminal,
    journal line missing …).  Cached for 30 s — it is called on every account
    refresh (≈1 s) by the dashboard.
    """
    now = time.time()
    cached = _ACCT_PROBE_CACHE["data"]
    if cached is not None and now - _ACCT_PROBE_CACHE["ts"] < _ACCT_PROBE_TTL:
        if not login or not cached or str(cached.get("login")) == str(login):
            return cached
    found: dict = {}
    for d in mt5_journal_dirs():
        try:
            files = sorted((os.path.join(d, f) for f in os.listdir(d) if f.lower().endswith(".log")),
                           key=lambda p: os.path.getmtime(p), reverse=True)[:3]
        except Exception:
            continue
        for f in files:
            try:
                found = _scan_journal(f, login)
            except Exception:
                found = {}
            if found:
                break
        if found:
            break
    _ACCT_PROBE_CACHE.update({"ts": now, "data": found})
    return found


def resolve_account_type(acc: dict, server_hint: str = "", login_hint: str = "",
                         evidence: dict | None = None, probe: bool = True) -> dict:
    """Return `acc` with a trustworthy `account_type` plus provenance fields.

    Adds: account_type (demo|real|contest), account_type_source
    (terminal-journal|server-name|mcp-reported|unverified),
    account_type_reported (what the MCP server claimed) and, when available,
    account_type_evidence (the MT5 journal line).
    """
    if not isinstance(acc, dict):
        return acc
    out = dict(acc)
    reported = str(acc.get("account_type") or "").strip().lower()
    out["account_type_reported"] = reported or None
    hint = str(server_hint or "").strip().lower()
    if evidence is None:
        evidence = probe_terminal_account(str(login_hint or acc.get("login") or "")) if probe else {}
    ev_kind = str((evidence or {}).get("kind") or "").lower()
    if ev_kind in ("demo", "real", "contest"):
        kind, source = ev_kind, "terminal-journal"
    elif "demo" in hint or "test" in hint:
        kind, source = "demo", "server-name"
    elif "real" in hint or "live" in hint:
        kind, source = "real", "server-name"
    elif reported == "demo":
        kind, source = "demo", "mcp-reported"
    else:
        kind, source = "real", "unverified"
        out["account_type_note"] = ("account type could not be confirmed locally "
                                    "— treated as REAL for safety")
    out["account_type"] = kind
    out["account_type_source"] = source
    if ev_kind in ("demo", "real", "contest"):
        out["account_type_evidence"] = str(evidence.get("line") or "")[:200]
        if evidence.get("when"):
            out["account_type_checked"] = evidence.get("when")
    if reported and reported != kind:
        out["account_type_original"] = reported
    return out


# ---------------------------------------------------------------------------
# MT5Link
# ---------------------------------------------------------------------------
class MT5Link:
    def __init__(self):
        self.mode = "disconnected"
        self.client: MCPStdioClient | None = None
        self.sim: SimBroker | None = None
        self.mt5 = None
        self.direct = None
        self._lock = threading.RLock()
        self._cred_path = ""
        self._last_error = ""
        self.connected_at = 0.0
        self.server_info = {}

    # ------------------------------------------------------------------ state
    @property
    def connected(self) -> bool:
        if self.mode == "mcp":
            return bool(self.client and self.client.proc and self.client.proc.poll() is None)
        if self.mode == "direct":
            return bool(self.mt5 is not None)
        if self.mode == "sim":
            return True
        return False

    def terminal_path(self) -> str:
        """The MetaTrader 5 terminal this link would use (auto-detected when unset)."""
        try:
            from . import mt5locate
            return mt5locate.resolve_terminal(config.settings().get("mt5", {}))
        except Exception:
            return ""

    def status(self) -> dict:
        return {
            "mode": self.mode, "connected": self.connected,
            "error": self._last_error, "connected_at": self.connected_at,
            "server_info": self.server_info, "cred_file": self._cred_path,
        }

    # ------------------------------------------------------------------ connect
    def _build_mcp_cmd(self, cfg: dict) -> tuple[list[str], dict]:
        env = dict(os.environ)
        login = cfg.get("login") or ""
        password = cfg.get("password") or ""
        server = cfg.get("server") or ""
        explicit = (cfg.get("mcp_command") or "").strip()
        if explicit:
            return explicit.split(), env
        # Prefer the ARIA Wine launcher if present (macOS)
        launcher = ""
        for cand in config.MCP_LAUNCHER_CANDIDATES:
            if os.path.exists(cand):
                launcher = cand
                break
        if launcher and sys.platform == "darwin":
            if login and password and server:
                self._cred_path = config.write_cred_file(login, password, server)
                env["MT5_CRED_FILE"] = self._cred_path
            return ["/bin/bash", launcher], env
        # Standard PyPI entry point (Windows / Linux with MT5).
        # 2.3.0 — the console script is often not on PATH on Windows, and the
        # terminal lives under a broker-named folder ("MetaTrader 5 EXNESS", …),
        # so the locator builds the command and passes --path explicitly.
        from . import mt5locate
        loc_cfg = dict(cfg)
        terminal = mt5locate.resolve_terminal(cfg)
        if terminal:
            loc_cfg["terminal_path"] = terminal
            env["MT5_PATH"] = terminal
        cmd, extra_env = mt5locate.mcp_command(loc_cfg)
        env.update(extra_env or {})
        return cmd, env

    def connect(self, cfg: dict | None = None, mode: str | None = None, force: bool = False) -> dict:
        """(Re)connect using the saved settings. Returns status()."""
        with self._lock:
            cfg = cfg or config.settings().get("mt5", {})
            want = (mode or cfg.get("mode") or "auto").lower()
            if self.connected and not force and self.mode != "disconnected":
                return self.status()
            self.disconnect()
            self._last_error = ""

            order = ["mcp", "direct", "sim"] if want == "auto" else [want]
            errors = []
            for candidate in order:
                try:
                    if candidate == "mcp":
                        cmd, env = self._build_mcp_cmd(cfg)
                        c = MCPStdioClient(cmd, env)
                        c.start()
                        self.client = c
                        self.mode = "mcp"
                        self.server_info = c.server_info
                    elif candidate == "direct":
                        import MetaTrader5 as mt5  # type: ignore
                        from . import mt5locate
                        tpath = mt5locate.resolve_terminal(cfg) or None
                        ok = mt5.initialize(
                            login=int(cfg.get("login") or 0) or None,
                            password=cfg.get("password") or None,
                            server=cfg.get("server") or None,
                            path=tpath,
                        ) or init_mt5_direct(mt5, dict(cfg, terminal_path=tpath or ""))
                        if not ok:
                            raise MT5Error(f"mt5.initialize failed: {mt5.last_error()}")
                        self.mt5 = mt5
                        self.mode = "direct"
                        self.server_info = {"name": "MetaTrader5", "version": str(mt5.version())}
                    elif candidate == "sim":
                        self.sim = SimBroker()
                        self.mode = "sim"
                        self.server_info = {"name": "AYTalgo-Sim", "version": config.VERSION}
                    # smoke test
                    acc = self.account()
                    if not acc or "balance" not in acc:
                        raise MT5Error("account probe returned no balance")
                    self.connected_at = time.time()
                    self._last_error = ""
                    return self.status()
                except Exception as exc:  # try next backend
                    errors.append(f"{candidate}: {exc}")
                    self.disconnect()
            self._last_error = " | ".join(errors) or "no backend available"
            return self.status()

    def disconnect(self) -> None:
        try:
            if self.client:
                self.client.close()
        except Exception:
            pass
        try:
            if self.mt5 is not None:
                self.mt5.shutdown()
        except Exception:
            pass
        self.client = None
        self.mt5 = None
        self.sim = None
        self.mode = "disconnected"

    # ------------------------------------------------------------------ dispatch
    def _mcp(self, tool: str, args: dict, timeout: int = 120):
        with self._lock:
            if not self.client or self.mode != "mcp":
                raise MT5Error("not connected via MCP")
            text = self.client.call(tool, args, timeout=timeout)
        return parse_payload(text)

    def call(self, tool: str, timeout: int = 120, **args):
        """Call an MCP tool name against whatever backend is active."""
        if self.mode == "mcp":
            return self._mcp(tool, args, timeout=timeout)
        if self.mode == "sim":
            return self._sim_call(tool, args)
        if self.mode == "direct":
            return self._direct_call(tool, args)
        raise MT5Error("MT5Link is not connected")

    # ---------------------------------------------------------- sim adapter
    def _sim_call(self, tool: str, args: dict):
        s = self.sim
        if tool == "get_account_info":
            return s.account()
        if tool == "get_symbol_price":
            return s.price(args["symbol_name"])
        if tool == "get_candles_latest":
            return s.candles(args["symbol_name"], args.get("timeframe", "M15"), int(args.get("count", 100)))
        if tool == "get_all_symbols":
            return list(SIM_SPECS.keys())
        if tool == "get_symbols":
            g = (args.get("group") or "").replace("*", "").upper()
            return [x for x in SIM_SPECS if g in x.upper()]
        if tool == "get_all_positions":
            return s.positions_list()
        if tool == "get_all_pending_orders":
            return list(s.pending.values())
        if tool == "place_market_order":
            return s.place_market_order(args["symbol"], float(args["volume"]), args["type"])
        if tool == "modify_position":
            return s.modify_position(args["id"], args.get("stop_loss"), args.get("take_profit"))
        if tool == "close_position":
            return s.close_position(args["id"])
        if tool in ("close_all_positions", "close_all_profitable_positions", "close_all_losing_positions"):
            return s.close_all()
        if tool == "place_pending_order":
            return {"error": True, "message": "pending orders are not simulated in sim mode"}
        if tool in ("get_deals", "get_orders"):
            return list(s.deals)
        return {"error": True, "message": f"sim: unsupported tool {tool}"}

    # ------------------------------------------------- filling-safe order send
    def _send_with_filling(self, mt5, build_req, symbol: str, kind: str = "market",
                           refresh=None):
        """Send an order and walk the filling ladder until the broker accepts it.

        build_req(filling_enum) -> request dict
        refresh()                -> called before every attempt (fresh tick price)
        Returns (result, filling_name_used, attempts).  Only retcode 10030
        (invalid fill) moves to the next mode; every other retcode is final.
        """
        info = None
        try:
            info = mt5.symbol_info(symbol)
            if info is None:
                try:
                    mt5.symbol_select(symbol, True)
                except Exception:  # noqa: BLE001
                    pass
                info = mt5.symbol_info(symbol)
        except Exception:  # noqa: BLE001
            info = None
        done = {RETCODE_DONE, RETCODE_PLACED, getattr(mt5, "TRADE_RETCODE_DONE", RETCODE_DONE)}
        attempts: list[dict] = []
        result = None
        used = ""
        for name, enum in filling_candidates(mt5, info, kind):
            try:
                if refresh:
                    refresh()
                result = mt5.order_send(build_req(enum))
            except Exception as exc:  # noqa: BLE001
                attempts.append({"filling": name, "retcode": None, "comment": str(exc)[:120]})
                continue
            rc = getattr(result, "retcode", None)
            comment = str(getattr(result, "comment", "") or "")
            attempts.append({"filling": name, "retcode": rc, "comment": comment[:120]})
            if rc in done:
                used = name
                break
            if rc == RETCODE_INVALID_FILL:
                continue                      # this symbol refuses that mode — try the next
            break                             # any other error: changing filling will not help
        return result, used, attempts

    @staticmethod
    def _fill_failure(what: str, result, attempts: list[dict]) -> str:
        rc = getattr(result, "retcode", None)
        comment = str(getattr(result, "comment", "") or "").strip()
        tried = ", ".join(f"{a.get('filling')}:{a.get('retcode')}" for a in attempts)
        if rc == RETCODE_INVALID_FILL:
            return (f"{what} refused — unsupported filling mode on this symbol "
                    f"(tried {tried or 'FOK/IOC/RETURN'})")
        return f"{what} failed retcode={rc} {comment}".strip()

    def _direct_market_order(self, mt5, sym: str, side: str, volume: float) -> dict:
        """Market order through the in-process MetaTrader5 package.

        Filling mode is negotiated from the symbol's own bitmask and retried
        across FOK / IOC / RETURN — this is the fix for "unsupported filling
        mode" on Windows.
        """
        side = side.upper()
        sym = _symbols.CATALOG.resolve(sym) or sym
        try:
            mt5.symbol_select(sym, True)
        except Exception:  # noqa: BLE001
            pass
        state = {"price": 0.0, "tick": 0}

        def refresh():
            t = mt5.symbol_info_tick(sym)
            if t is None or not (t.ask or t.bid):
                raise MT5Error(f"no tick for {sym}")
            state["price"] = float(t.ask if side == "BUY" else t.bid)
            state["tick"] = t

        def build(filling):
            return {"action": mt5.TRADE_ACTION_DEAL, "symbol": sym, "volume": float(volume),
                    "type": mt5.ORDER_TYPE_BUY if side == "BUY" else mt5.ORDER_TYPE_SELL,
                    "price": state["price"], "deviation": 20, "magic": 770077,
                    "comment": "aytalgo", "type_time": mt5.ORDER_TIME_GTC,
                    "type_filling": filling}

        r, used, attempts = self._send_with_filling(mt5, build, sym, "market", refresh)
        if r is not None and getattr(r, "retcode", None) in (RETCODE_DONE, RETCODE_PLACED):
            return {"error": False,
                    "message": f"{side} {sym} {volume} success (Position ID: {r.order})",
                    "data": {"order": r.order, "price": getattr(r, "price", state["price"]),
                             "volume": getattr(r, "volume", volume), "filling": used,
                             "attempts": attempts}}
        return {"error": True, "message": self._fill_failure(f"{side} {sym} {volume}", r, attempts),
                "data": {"attempts": attempts}}

    def _direct_pending_order(self, mt5, sym: str, side: str, volume: float, price: float,
                              sl: float = 0.0, tp: float = 0.0) -> dict:
        """Pending order (limit/stop) — RETURN first, then the rest of the ladder."""
        side = side.upper()
        sym = _symbols.CATALOG.resolve(sym) or sym
        try:
            mt5.symbol_select(sym, True)
        except Exception:  # noqa: BLE001
            pass
        state = {"otype": None, "price": float(price)}

        def refresh():
            t = mt5.symbol_info_tick(sym)
            if t is None:
                raise MT5Error(f"no tick for {sym}")
            if side == "BUY":
                state["otype"] = mt5.ORDER_TYPE_BUY_LIMIT if t.ask > price else mt5.ORDER_TYPE_BUY_STOP
            else:
                state["otype"] = mt5.ORDER_TYPE_SELL_LIMIT if t.bid < price else mt5.ORDER_TYPE_SELL_STOP

        def build(filling):
            return {"action": mt5.TRADE_ACTION_PENDING, "symbol": sym, "volume": float(volume),
                    "type": state["otype"], "price": state["price"], "sl": float(sl or 0.0),
                    "tp": float(tp or 0.0), "magic": 770077, "comment": "aytalgo",
                    "type_time": mt5.ORDER_TIME_GTC, "type_filling": filling}

        r, used, attempts = self._send_with_filling(mt5, build, sym, "pending", refresh)
        if r is not None and getattr(r, "retcode", None) in (RETCODE_DONE, RETCODE_PLACED):
            return {"error": False, "message": f"pending {sym} order {r.order} placed",
                    "data": {"order": r.order, "filling": used, "attempts": attempts}}
        return {"error": True, "message": self._fill_failure(f"pending {side} {sym} {volume}", r, attempts),
                "data": {"attempts": attempts}}

    def _direct_close(self, mt5, position_id) -> dict:
        """Close a position — same negotiated filling ladder as a market order."""
        pid = int(position_id)
        pos = mt5.positions_get(ticket=pid)
        if not pos:
            return {"error": True, "message": f"position {pid} not found"}
        p = pos[0]
        sym = p.symbol
        state = {"price": 0.0}

        def refresh():
            t = mt5.symbol_info_tick(sym)
            if t is None:
                raise MT5Error(f"no tick for {sym}")
            state["price"] = float(t.bid if p.type == 0 else t.ask)

        def build(filling):
            return {"action": mt5.TRADE_ACTION_DEAL, "position": pid, "symbol": sym,
                    "volume": p.volume, "deviation": 20, "magic": 770077,
                    "comment": "aytalgo-close",
                    "type": mt5.ORDER_TYPE_SELL if p.type == 0 else mt5.ORDER_TYPE_BUY,
                    "price": state["price"], "type_time": mt5.ORDER_TIME_GTC,
                    "type_filling": filling}

        r, used, attempts = self._send_with_filling(mt5, build, sym, "market", refresh)
        ok = r is not None and getattr(r, "retcode", None) in (RETCODE_DONE, RETCODE_PLACED)
        return {"error": not ok,
                "message": (f"close {pid} retcode={getattr(r, 'retcode', None)} filling={used}" if ok
                            else self._fill_failure(f"close {pid}", r, attempts)),
                "data": {"profit": getattr(r, "profit", 0.0), "filling": used, "attempts": attempts}}

    def _direct_oneshot(self, fn):
        """One short in-process MetaTrader5 session (Windows only), then shutdown.

        Fallback for the stdio MCP server: it picks its own filling mode, which
        some brokers refuse with "unsupported filling mode" and the MCP protocol
        gives us no way to change it.  When the MetaTrader5 package is importable
        (it always is on a Windows box that can run the MCP server) we can send
        that single order ourselves with the negotiated filling mode.
        Returns fn(mt5) or None when direct access is not available.
        """
        try:
            import MetaTrader5 as mt5  # type: ignore
        except Exception:  # noqa: BLE001 — not installed / not Windows
            return None
        cfg = (config.settings().get("mt5") or {})
        try:
            if not init_mt5_direct(mt5, cfg):
                return None
        except Exception:  # noqa: BLE001
            return None
        try:
            return fn(mt5)
        finally:
            try:
                mt5.shutdown()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------- direct adapter
    def _direct_call(self, tool: str, args: dict):
        mt5 = self.mt5
        if tool == "get_account_info":
            a = mt5.account_info()
            if a is None:
                raise MT5Error("account_info() is None")
            d = a._asdict()
            return {
                "balance": d.get("balance"), "equity": d.get("equity"), "profit": d.get("profit"),
                "margin": d.get("margin"), "free_margin": d.get("margin_free"),
                "margin_level": d.get("margin_level"), "leverage": d.get("leverage"),
                "currency": d.get("currency"), "login": d.get("login"), "server": d.get("server"),
                "account_type": "demo" if d.get("trade_mode") == 0 else "real",
            }
        if tool == "get_symbol_price":
            t = mt5.symbol_info_tick(args["symbol_name"])
            if t is None:
                raise MT5Error(f"no tick for {args['symbol_name']}")
            return {"bid": t.bid, "ask": t.ask, "last": t.last, "volume": t.volume,
                    "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t.time))}
        if tool == "get_candles_latest":
            tf = getattr(mt5, "TIMEFRAME_" + args.get("timeframe", "M15").upper(), mt5.TIMEFRAME_M15)
            rates = mt5.copy_rates_from_pos(args["symbol_name"], tf, 0, int(args.get("count", 100)))
            if rates is None:
                raise MT5Error(f"no candles for {args['symbol_name']}")
            out = []
            for r in rates:
                out.append({"time": time.strftime("%Y-%m-%d %H:%M:%S+00:00", time.gmtime(int(r["time"]))),
                            "open": float(r["open"]), "high": float(r["high"]), "low": float(r["low"]),
                            "close": float(r["close"]), "tick_volume": int(r["tick_volume"]),
                            "spread": int(r["spread"]), "real_volume": int(r["real_volume"])})
            out.reverse()
            return out
        if tool == "get_all_symbols":
            return [s.name for s in (mt5.symbols_get() or [])]
        if tool == "get_symbols":
            return [s.name for s in (mt5.symbols_get(args.get("group") or "*") or [])]
        if tool == "get_all_positions":
            return [p._asdict() for p in (mt5.positions_get() or [])]
        if tool == "get_all_pending_orders":
            return [o._asdict() for o in (mt5.orders_get() or [])]
        if tool == "place_market_order":
            return self._direct_market_order(mt5, args["symbol"], args["type"], float(args["volume"]))
        if tool == "place_pending_order":
            return self._direct_pending_order(mt5, args["symbol"], args["type"], float(args["volume"]),
                                              float(args["price"]), float(args.get("stop_loss") or 0),
                                              float(args.get("take_profit") or 0))
        if tool == "modify_position":
            pos = mt5.positions_get(ticket=int(args["id"]))
            if not pos:
                return {"error": True, "message": f"position {args['id']} not found"}
            p = pos[0]
            req = {"action": mt5.TRADE_ACTION_SLTP, "position": int(args["id"]), "symbol": p.symbol,
                   "sl": float(args.get("stop_loss") if args.get("stop_loss") is not None else p.sl),
                   "tp": float(args.get("take_profit") if args.get("take_profit") is not None else p.tp)}
            r = mt5.order_send(req)
            ok = r is not None and r.retcode == mt5.TRADE_RETCODE_DONE
            return {"error": not ok, "message": f"modify {args['id']} retcode={getattr(r, 'retcode', None)}"}
        if tool == "close_position":
            return self._direct_close(mt5, args["id"])
        if tool in ("close_all_positions", "close_all_profitable_positions", "close_all_losing_positions"):
            out = []
            for p in (mt5.positions_get() or []):
                if tool == "close_all_profitable_positions" and p.profit <= 0:
                    continue
                if tool == "close_all_losing_positions" and p.profit > 0:
                    continue
                out.append(self._direct_call("close_position", {"id": p.ticket}))
            return {"error": False, "message": f"closed {len(out)} positions"}
        if tool in ("cancel_all_pending_orders", "get_deals", "get_orders"):
            if tool == "cancel_all_pending_orders":
                for o in (mt5.orders_get() or []):
                    mt5.order_send({"action": mt5.TRADE_ACTION_REMOVE, "order": o.ticket})
                return {"error": False, "message": "pending orders cancelled"}
            if tool == "get_deals":
                frm = args.get("from_date"); to = args.get("to_date")
                d0 = time.mktime(time.strptime(frm, "%Y-%m-%d")) if frm else time.time() - 30 * 86400
                d1 = time.mktime(time.strptime(to, "%Y-%m-%d")) + 86399 if to else time.time() + 3600
                deals = mt5.history_deals_get(d0, d1) or []
                return [d._asdict() for d in deals]
            if tool == "get_orders":
                return [o._asdict() for o in (mt5.orders_get() or [])]
        raise MT5Error(f"direct: unsupported tool {tool}")

    # ------------------------------------------------------------ typed API
    def account(self) -> dict:
        out = self.call("get_account_info")
        if isinstance(out, dict) and "error" in out and out.get("error"):
            raise MT5Error(out.get("message", "account error"))
        if not isinstance(out, dict):
            return {}
        if self.mode == "mcp":
            # The MCP bridge mislabels demo accounts as "real" (see the forensics
            # block above) — re-derive the type from MT5's own journal.
            try:
                mt5cfg = config.settings().get("mt5", {}) or {}
                out = resolve_account_type(out, server_hint=mt5cfg.get("server", ""),
                                           login_hint=str(mt5cfg.get("login") or ""))
            except Exception:  # never let the probe break the account read
                pass
        return out

    def price(self, symbol: str) -> dict:
        out = self.call("get_symbol_price", symbol_name=symbol)
        return out if isinstance(out, dict) else {}

    def candles(self, symbol: str, timeframe: str = "M15", count: int = 200) -> list[dict]:
        """Return candles ASCENDING by time with numeric fields."""
        out = self.call("get_candles_latest", timeout=180, symbol_name=symbol,
                        timeframe=timeframe.upper(), count=int(count))
        rows = out if isinstance(out, list) else parse_payload(out) or []
        if not isinstance(rows, list):
            rows = []
        clean = []
        for r in rows:
            if not isinstance(r, dict) or "close" not in r:
                continue
            clean.append({
                "time": r.get("time"), "open": _to_float(r.get("open")), "high": _to_float(r.get("high")),
                "low": _to_float(r.get("low")), "close": _to_float(r.get("close")),
                "volume": _to_float(r.get("tick_volume", r.get("volume", 0))),
                "spread": _to_float(r.get("spread", 0)),
            })
        try:
            clean.sort(key=lambda c: str(c["time"]))
        except Exception:
            pass
        return clean

    def symbols(self, group: str | None = None) -> list[str]:
        """Symbol names. MCP returns newline-separated text; direct/sim return lists."""
        out = self.call("get_symbols", group=group) if group else self.call("get_all_symbols")
        if isinstance(out, dict):
            out = out.get("symbols") or out.get("data") or out.get("result") or []
        if isinstance(out, str):
            parts = [x.strip().strip("'\",") for x in out.replace(",", "\n").splitlines()]
            return [x for x in parts if x and not x.startswith("symbol")]
        return [str(s) for s in (out or [])]

    @staticmethod
    def _norm_pos(p: dict) -> dict:
        """Canonical position record across all backends."""
        t = p.get("type")
        if isinstance(t, str) and t.upper() in ("BUY", "SELL"):
            side = t.upper()
        else:
            side = "BUY" if str(t) in ("0", "0.0", "BUY", "buy") else "SELL"
        return {
            "id": int(_to_float(p.get("id", p.get("ticket", 0)))),
            "symbol": p.get("symbol", ""),
            "type": side,
            "volume": _to_float(p.get("volume", 0)),
            "open": _to_float(p.get("open", p.get("price_open", 0))),
            "sl": _to_float(p.get("stop_loss", p.get("sl", 0))),
            "tp": _to_float(p.get("take_profit", p.get("tp", 0))),
            "profit": _to_float(p.get("profit", 0)),
            "swap": _to_float(p.get("swap", 0)),
            "time": str(p.get("time", "")),
            "comment": str(p.get("comment", "")),
        }

    def positions(self) -> list[dict]:
        out = self.call("get_all_positions")
        rows = out if isinstance(out, list) else (parse_payload(out) if isinstance(out, str) else [])
        if not isinstance(rows, list):
            return []
        return [self._norm_pos(p) for p in rows if isinstance(p, dict) and (p.get("symbol") or p.get("ticket"))]

    def pending(self) -> list[dict]:
        out = self.call("get_all_pending_orders")
        rows = out if isinstance(out, list) else (parse_payload(out) if isinstance(out, str) else [])
        if not isinstance(rows, list):
            return []
        return [p for p in rows if isinstance(p, dict) and p.get("symbol")]

    # ------------------------------------------------------------ trading
    # ---------------------------------------------------------- verification
    def find_position(self, position_id=None, symbol: str | None = None,
                      exclude_ids: set | None = None, timeout: float = 2.5) -> dict | None:
        """Read the broker's positions until the expected one shows up.

        The MetaTrader MCP server reports success even when the terminal
        *rejects* a request (it never inspects the retcode), so every mutation
        in this app is verified against the broker's actual position list
        instead of trusting the reply.
        """
        deadline = time.time() + max(0.0, timeout)
        while True:
            try:
                live = self.positions()
            except Exception:
                live = []
            if position_id is not None:
                for p in live:
                    if int(p.get("id") or 0) == int(position_id):
                        return p
            elif symbol:
                cands = [p for p in live if p.get("symbol") == symbol and
                         int(p.get("id") or 0) not in (exclude_ids or set())]
                if cands:
                    return sorted(cands, key=lambda p: -int(p.get("id") or 0))[0]
            if time.time() >= deadline:
                return None
            time.sleep(0.25)

    def position_result(self, position_id, days: int = 3) -> dict | None:
        """Realised result of a closed position, straight from the deal history.

        Used to reconcile trades the broker closed on its own (SL/TP): the
        profit, the real exit price and the reason ("[sl 3027.325]").
        """
        import datetime as _dt
        try:
            pid = int(position_id)
        except (TypeError, ValueError):
            return None
        today = _dt.date.today()
        frm = (today - _dt.timedelta(days=max(1, int(days)))).isoformat()
        to = (today + _dt.timedelta(days=1)).isoformat()
        try:
            raw = self.call("get_deals", from_date=frm, to_date=to, timeout=60)
        except Exception:
            return None
        rows = raw if isinstance(raw, list) else parse_payload(raw)
        if not isinstance(rows, list):
            return None
        mine = []
        for r in rows:
            if not isinstance(r, dict):
                continue
            try:
                if int(_to_float(r.get("position_id"), 0)) == pid:
                    mine.append(r)
            except Exception:
                continue
        if not mine:
            return None
        mine.sort(key=lambda r: str(r.get("time") or ""))
        profit = 0.0
        exit_px = None
        exit_vol = 0.0
        comment = ""
        closed_at = None
        for r in mine:
            p = _to_float(r.get("profit"), 0.0) + _to_float(r.get("commission"), 0.0) + _to_float(r.get("swap"), 0.0)
            profit += p
            entry_flag = str(r.get("entry") or "").lower()
            if entry_flag in ("1", "out", "1.0") or (exit_vol and entry_flag == ""):
                v = _to_float(r.get("volume"), 0.0)
                px = _to_float(r.get("price"), 0.0)
                exit_px = ((exit_px or 0.0) * exit_vol + px * v) / (exit_vol + v) if (exit_vol + v) else px
                exit_vol += v
                c = str(r.get("comment") or "")
                if c:
                    comment = c
                closed_at = str(r.get("time") or "")
        if exit_px is None:      # single-deal netting accounts: use the last deal
            last = mine[-1]
            exit_px = _to_float(last.get("price"), 0.0)
            comment = str(last.get("comment") or comment)
            closed_at = str(last.get("time") or "")
        reason = "closed at broker"
        low = comment.lower()
        if "[sl" in low or comment.strip().lower().startswith("sl"):
            reason = "SL hit at broker"
        elif "[tp" in low or comment.strip().lower().startswith("tp"):
            reason = "TP hit at broker"
        return {"profit": round(profit, 2), "exit": exit_px, "reason": reason,
                "comment": comment, "closed_at": closed_at, "deals": len(mine)}

    # ------------------------------------------------------------ trading
    def _fill_safe_order(self, label: str, call, direct_fn) -> dict:
        """Run an order call; if the broker refuses the FILLING MODE, retry direct.

        The stdio MCP server chooses the filling mode itself and the protocol has
        no parameter to change it, so when it comes back with 10030 / "unsupported
        filling mode" we re-send the same request through a short in-process
        MetaTrader5 session (`_direct_oneshot`) which negotiates the symbol's
        real filling mask.  On macOS/Wine direct is unavailable and the original
        error is returned unchanged.
        """
        res = call()
        if self.mode != "mcp":
            return res
        if isinstance(res, dict) and res.get("error") and is_fill_error(res.get("message")):
            first = str(res.get("message") or "")[:200]
            alt = self._direct_oneshot(direct_fn)
            if isinstance(alt, dict):
                alt = dict(alt)
                alt["fill_fallback"] = True
                alt["note"] = (f"{label}: MCP answered '{first}' — retried through the direct "
                               f"MetaTrader5 session with the symbol's own filling mode")
                try:
                    config.journal({"event": "fill_fallback", "label": label, "first": first,
                                    "ok": not alt.get("error"),
                                    "message": str(alt.get("message") or "")[:200]})
                except Exception:  # noqa: BLE001
                    pass
                return alt
        return res

    def market_order(self, symbol: str, side: str, volume: float,
                     sl: float | None = None, tp: float | None = None,
                     entry: float | None = None, verify: bool = True) -> dict:
        """Place a market order, attach SL/TP and VERIFY both on the broker.

        Why so much care:
          * volume must be snapped to the broker's lot step / min / max
          * Deriv's synthetic indices enforce a minimum stop distance
          * the MCP server answers "success" even when the terminal rejected the
            request (it never checks the retcode), so we re-read the broker's
            positions and confirm the stop is really attached
        `ok` is True only when the position exists AND its SL/TP were applied.
        If the stop cannot be attached the position is closed again (a naked
        position is never left behind) and `emergency_close` is True.
        """
        side = side.upper()
        symbol = _symbols.CATALOG.resolve(symbol) or symbol
        spec = broker_spec(symbol)
        digits = int(spec.get("digits") or 2)
        point = float(spec.get("point") or 10 ** (-digits))
        vol = round_volume(symbol, volume)
        if vol <= 0:
            return {"ok": False, "order_placed": False,
                    "message": f"volume {volume} is not tradable on {symbol} "
                               f"(broker min lot {spec.get('vol_min')})"}
        planned_risk = abs(float(entry) - float(sl)) if (entry and sl) else None
        planned_reward = abs(float(tp) - float(entry)) if (entry and tp) else None
        # the broker measures the stop against the opposite side of the spread
        spread_est = float(spec.get("spread_points") or 0.0) * point
        min_d = risk_min_stop(symbol, spec) + spread_est
        try:
            before_ids = {int(p.get("id") or 0) for p in self.positions() if p.get("symbol") == symbol}
        except Exception:
            before_ids = set()
        res = self._fill_safe_order(
            "place_market_order",
            lambda: self.call("place_market_order", symbol=symbol, volume=vol, type=side),
            lambda mt5: self._direct_market_order(mt5, symbol, side, vol))
        if not isinstance(res, dict):
            return {"ok": False, "order_placed": False, "message": f"unexpected response: {str(res)[:200]}"}
        if res.get("error"):
            out = {"ok": False, "order_placed": False, "message": res.get("message", "order error"),
                   "fill_error": is_fill_error(res.get("message")), "attempts": (res.get("data") or {}).get("attempts")
                   if isinstance(res.get("data"), dict) else None}
            if res.get("note"):
                out["note"] = res["note"]
            return out
        msg = res.get("message", "")
        pid = None
        m = re.search(r"Position ID:\s*(\d+)", msg)
        if m and int(m.group(1)) > 0:
            pid = int(m.group(1))
        elif isinstance(res.get("data"), dict):
            pid = res["data"].get("order") or res["data"].get("ticket") or None
        out = {"ok": True, "order_placed": True, "message": msg, "position_id": pid,
               "volume": vol, "sl": None, "tp": None, "sl_tp_attached": False,
               "fill_price": None, "verified": False,
               "filling": (res.get("data") or {}).get("filling") if isinstance(res.get("data"), dict) else None,
               "fill_fallback": bool(res.get("fill_fallback"))}
        if res.get("note"):
            out["note"] = res["note"]
        pos = None
        if verify:
            pos = self.find_position(pid, symbol if pid is None else None, before_ids)
            if pos is None:
                out.update({"ok": False, "order_placed": False,
                            "message": f"broker did not open the position — {msg[:160]}"})
                return out
            pid = int(pos.get("id") or pid or 0)
            out.update({"position_id": pid, "verified": True,
                        "fill_price": float(pos.get("open") or 0.0)})
        if not (sl or tp):
            out["sl_tp_attached"] = True
            return out
        fill = float(out.get("fill_price") or entry or 0.0)
        attempts = []
        for i in range(4):
            try:
                cur = self.find_position(pid, timeout=0.8) if (pid and verify) else None
                now_px = float((cur or {}).get("open") or fill)
                want_sl = want_tp = None
                risk_dist = max(min_d * 1.03, (planned_risk or min_d * 1.5) + i * min_d * 0.25)
                if sl is not None:
                    want_sl = round_price(symbol, now_px - risk_dist if side == "BUY" else now_px + risk_dist)
                if tp is not None:
                    reward = max(planned_reward or risk_dist * 2.0, min_d * 1.5)
                    want_tp = round_price(symbol, now_px + reward if side == "BUY" else now_px - reward)
                mod = self.call("modify_position", id=int(pid),
                                stop_loss=float(want_sl or 0.0), take_profit=float(want_tp or 0.0))
                attempts.append({"try": i + 1, "sl": want_sl, "tp": want_tp,
                                 "reply": (mod or {}).get("message", "")[:140] if isinstance(mod, dict) else str(mod)[:120]})
                if verify:
                    chk = self.find_position(pid, timeout=1.2)
                    if chk:
                        have_sl = float(chk.get("sl") or 0.0)
                        have_tp = float(chk.get("tp") or 0.0)
                        tol = max(point, 1e-9)
                        ok_sl = (want_sl is None) or abs(have_sl - want_sl) <= tol
                        ok_tp = (want_tp is None) or abs(have_tp - want_tp) <= tol
                        if ok_sl and ok_tp:
                            out.update({"ok": True, "sl_tp_attached": True, "sl": have_sl,
                                        "tp": have_tp, "attempts": attempts})
                            return out
                    continue
                out.update({"ok": True, "sl_tp_attached": True, "sl": want_sl, "tp": want_tp,
                            "attempts": attempts})
                return out
            except Exception as exc:  # noqa: BLE001
                attempts.append({"try": i + 1, "error": str(exc)[:140]})
        out.update({"ok": False, "sl_tp_attached": False, "attempts": attempts,
                    "message": msg + " | SL/TP could not be attached (broker rejected the stops)"})
        try:
            if pid:
                self.call("close_position", id=int(pid))
                gone = self.find_position(pid, timeout=1.5) is None
                out["emergency_close"] = bool(gone)
                out["message"] += " — position CLOSED for safety" if gone else " — emergency close unconfirmed"
        except Exception as exc:  # noqa: BLE001
            out["emergency_close"] = False
            out["message"] += f" — EMERGENCY CLOSE FAILED: {exc}"
        return out

    def pending_order(self, symbol: str, side: str, volume: float, price: float,
                      sl: float | None = None, tp: float | None = None) -> dict:
        vol = round(float(volume), 2)
        res = self._fill_safe_order(
            "place_pending_order",
            lambda: self.call("place_pending_order", symbol=symbol, volume=vol,
                              type=side.upper(), price=float(price), stop_loss=float(sl or 0.0),
                              take_profit=float(tp or 0.0)),
            lambda mt5: self._direct_pending_order(mt5, symbol, side, vol, float(price),
                                                   float(sl or 0.0), float(tp or 0.0)))
        if not isinstance(res, dict):
            return {"ok": False, "message": str(res)[:200]}
        if res.get("error"):
            return {"ok": False, "message": res.get("message", "pending error"),
                    "fill_error": is_fill_error(res.get("message"))}
        msg = res.get("message", "")
        oid = None
        m = re.search(r"Order ID:\s*(\d+)", msg)
        if m:
            oid = int(m.group(1))
        return {"ok": True, "message": msg, "order_id": oid}

    def modify_position(self, position_id, sl: float | None = None, tp: float | None = None,
                        verify: bool = True) -> dict:
        """Change the SL/TP of an open position and VERIFY it on the broker.

        The MCP server answers "success" even when the terminal rejects the
        change (invalid stops / too close to price), so the result is confirmed
        by re-reading the broker's position.
        """
        pid = int(position_id)
        cur = self.find_position(pid, timeout=0.6)
        sym = (cur or {}).get("symbol", "")
        spec = broker_spec(sym) if sym else {}
        point = float(spec.get("point") or 1e-5)
        want_sl = round_price(sym, sl) if sl else None
        want_tp = round_price(sym, tp) if tp else None
        args = {"id": pid,
                "stop_loss": float(want_sl if want_sl is not None else ((cur or {}).get("sl") or 0.0)),
                "take_profit": float(want_tp if want_tp is not None else ((cur or {}).get("tp") or 0.0))}
        try:
            mod = self.call("modify_position", **args)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "message": str(exc)[:200]}
        msg = (mod or {}).get("message", "") if isinstance(mod, dict) else str(mod)[:160]
        if isinstance(mod, dict) and mod.get("error"):
            return {"ok": False, "message": msg, "sl": args["stop_loss"], "tp": args["take_profit"]}
        if not verify:
            return {"ok": True, "message": msg, "sl": args["stop_loss"], "tp": args["take_profit"]}
        chk = self.find_position(pid, timeout=1.2)
        if not chk:
            return {"ok": False, "message": "position not found after modify", "sl": args["stop_loss"],
                    "tp": args["take_profit"]}
        have_sl, have_tp = float(chk.get("sl") or 0.0), float(chk.get("tp") or 0.0)
        tol = max(point, 1e-9)
        ok_sl = want_sl is None or abs(have_sl - want_sl) <= tol
        ok_tp = want_tp is None or abs(have_tp - want_tp) <= tol
        return {"ok": bool(ok_sl and ok_tp), "sl": have_sl, "tp": have_tp,
                "message": msg if (ok_sl and ok_tp) else
                f"broker did not apply the change (asked SL {want_sl} TP {want_tp}, has SL {have_sl} TP {have_tp})"}

    def close_position(self, position_id) -> dict:
        pid = int(position_id)
        res = self._fill_safe_order(
            "close_position",
            lambda: self.call("close_position", id=pid),
            lambda mt5: self._direct_close(mt5, pid))
        if isinstance(res, dict) and res.get("error") and is_fill_error(res.get("message")):
            return {"error": True, "message": res.get("message"), "fill_error": True}
        return res

    def close_all(self) -> dict:
        return self.call("close_all_positions")


LINK = MT5Link()
