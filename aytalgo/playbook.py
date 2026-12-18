"""
playbook.py — deterministic, STEP-GATED strategy execution for AYT ATM.

Why this module exists
----------------------
Before 2.3.0 "Strategy Mode", "Auto Mode", "Grind Mode" and Agent O all leaned
on the same free-form analyst ensemble: the model could take *any* setup the
ensemble liked, on any symbol, as often as the loop happened to run.  That is
what blew accounts: the user's plan was never a hard gate.

A **Playbook** is an ORDERED list of steps the market must satisfy, one after
the other, before the desk is allowed to send an order:

    Step 1  H1  → bullish engulfing candle closing above the 20 EMA
    Step 2  M15 → a bullish fair-value gap forms AFTER step 1 closed
    Step 3  M15 → price retests that fair-value gap

Rules of the engine (non-negotiable):

  * Step N is only ever evaluated once step N-1 has been satisfied.
    A step can never be skipped, reordered or satisfied out of sequence.
  * A satisfied step is remembered with the candle time it triggered on, so a
    later step can demand "after the previous step" strictly.
  * If a step does not fire inside its bar budget (``max_bars``) the whole
    sequence resets to step 1 and nothing is traded.
  * If the setup is invalidated (the entry-timeframe candle closes back through
    the trigger candle) the sequence resets to step 1 and nothing is traded.
  * Only when the FINAL step is satisfied does the playbook emit a signal.
    That signal is handed to the Risk Manager, which applies the risk settings
    of THAT mode (Strategy / Agent / Grind each have their own).

Every transition is written to the mode's own journal.
"""
from __future__ import annotations

import bisect
import copy
import datetime as _dt
import json
import os
import threading
import time

from . import config, indicators as ind, ruleexpr
from .mt5link import TF_SECONDS

TIMEFRAMES = ["M1", "M5", "M15", "M30", "H1", "H4", "D1"]


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def _nz(x, d=0.0) -> float:
    try:
        if x is None or x == "":
            return float(d)
        return float(x)
    except (TypeError, ValueError):
        return float(d)


# candle timestamps repeat constantly (every bar of every replay re-reads the
# same strings), and strptime is the single most expensive call in a backtest:
# 271k parses for 300 bars.  Memoise it — this is worth ~30x on the replay.
_EPOCH_CACHE: dict[str, float] = {}
_EPOCH_CACHE_MAX = 200_000


def _epoch(t) -> float:
    """Best-effort candle time → epoch seconds (0.0 when unknown)."""
    if t is None or t == "":
        return 0.0
    if isinstance(t, (int, float)):
        v = float(t)
        return v / 1000.0 if v > 1e11 else v
    raw = str(t)
    hit = _EPOCH_CACHE.get(raw)
    if hit is not None:
        return hit
    s = raw.strip().replace("Z", "").replace("+00:00", "").strip()
    s = s[:19]
    out = 0.0
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y.%m.%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            out = _dt.datetime.strptime(s, fmt).replace(tzinfo=_dt.timezone.utc).timestamp()
            break
        except ValueError:
            continue
    if len(_EPOCH_CACHE) > _EPOCH_CACHE_MAX:
        _EPOCH_CACHE.clear()
    _EPOCH_CACHE[raw] = out
    return out


def _closed(candles: list[dict], tf: str) -> list[dict]:
    """Drop the still-forming bar so a condition never repaints."""
    if not candles:
        return []
    sec = TF_SECONDS.get(str(tf).upper(), 0)
    if sec <= 0 or len(candles) < 3:
        return list(candles)
    t = _epoch(candles[-1].get("time"))
    if t and time.time() < t + sec:
        return list(candles[:-1])
    return list(candles)


# ---------------------------------------------------------------------------
# per-timeframe market data (index-addressable indicator series)
# ---------------------------------------------------------------------------
def candle_pattern_at(candles: list[dict], i: int) -> dict:
    """Engulfing / pin-bar / inside-bar / doji read-out for candle ``i``."""
    empty = {"engulfing": None, "pin": None, "inside_bar": False, "doji": False,
             "body_frac": 0.0, "bull": False}
    if i < 1 or i >= len(candles):
        return empty
    c1, c2 = candles[i - 1], candles[i]
    o1, h1, l1, cl1 = (_nz(c1.get("open")), _nz(c1.get("high")), _nz(c1.get("low")), _nz(c1.get("close")))
    o2, h2, l2, cl2 = (_nz(c2.get("open")), _nz(c2.get("high")), _nz(c2.get("low")), _nz(c2.get("close")))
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
    return {"engulfing": engulf, "pin": pin,
            "inside_bar": bool(h2 <= h1 and l2 >= l1),
            "doji": bool(body / rng < 0.1), "body_frac": round(body / rng, 3),
            "bull": cl2 > o2}


class TFData:
    """Candles of one timeframe plus lazily computed indicator series."""

    def __init__(self, tf: str, candles: list[dict]):
        self.tf = str(tf).upper()
        self.candles = _closed(candles or [], self.tf)
        self.n = len(self.candles)
        self.open = [_nz(c.get("open")) for c in self.candles]
        self.high = [_nz(c.get("high")) for c in self.candles]
        self.low = [_nz(c.get("low")) for c in self.candles]
        self.close = [_nz(c.get("close")) for c in self.candles]
        self.time = [_epoch(c.get("time")) for c in self.candles]
        self._c: dict = {}

    # -- generic cache ------------------------------------------------------
    def _get(self, key, fn):
        if key not in self._c:
            self._c[key] = fn()
        return self._c[key]

    @property
    def ok(self) -> bool:
        return self.n >= 30

    @property
    def i(self) -> int:
        return self.n - 1

    @property
    def price(self) -> float:
        return self.close[-1] if self.n else 0.0

    def bars_after(self, epoch: float) -> int:
        """How many closed bars opened at/after ``epoch``.

        ``epoch`` is the CLOSE time of the previous step's trigger candle, so a
        bar opening exactly at that instant is the first bar "after" it.
        """
        if not epoch or not self.n:
            return 0
        c = 0
        for k in range(self.n - 1, -1, -1):
            if self.time[k] >= epoch:
                c += 1
            else:
                break
        return c

    def index_after(self, epoch: float) -> int:
        """Index of the first bar opening at/after ``epoch`` (or n)."""
        if not epoch or not self.n:
            return 0
        for k in range(self.n):
            if self.time[k] >= epoch:
                return k
        return self.n

    # -- indicators ---------------------------------------------------------
    def ema_at(self, n: int, i: int | None = None):
        n = int(_nz(n, 20))
        series = self._get(f"ema{n}", lambda: ind.ema(self.close, n))
        i = self.i if i is None else i
        return series[i] if 0 <= i < len(series) else None

    def rsi_at(self, n: int = 14, i: int | None = None):
        n = int(_nz(n, 14))
        series = self._get(f"rsi{n}", lambda: ind.rsi(self.close, n))
        i = self.i if i is None else i
        return series[i] if 0 <= i < len(series) else None

    def atr_at(self, i: int | None = None) -> float:
        series = self._get("atr14", lambda: ind.atr(self.candles, 14))
        i = self.i if i is None else i
        v = series[i] if 0 <= i < len(series) else None
        if v is None:
            for x in reversed(series):
                if x is not None:
                    return float(x)
            return 0.0
        return float(v)

    def adx_at(self, i: int | None = None):
        i = self.i if i is None else i
        a, _p, _m = self._get("adx14", lambda: ind.adx(self.candles, 14))
        return a[i] if 0 <= i < len(a) else None

    def macd_at(self, i: int | None = None) -> dict:
        i = self.i if i is None else i
        line, sig, hist = self._get("macd", lambda: ind.macd(self.close))
        def at(series):
            return series[i] if 0 <= i < len(series) else None
        return {"line": at(line), "signal": at(sig), "hist": at(hist),
                "line_prev": line[i - 1] if 0 <= i - 1 < len(line) else None,
                "signal_prev": sig[i - 1] if 0 <= i - 1 < len(sig) else None,
                "hist_prev": hist[i - 1] if 0 <= i - 1 < len(hist) else None}

    def bb_at(self, i: int | None = None) -> dict:
        i = self.i if i is None else i
        up, mid, lo, w = self._get("bb", lambda: ind.bollinger(self.close, 20, 2.0))
        def at(series):
            return series[i] if 0 <= i < len(series) else None
        widths = [x for x in w if x is not None]
        cur = at(w)
        pct = None
        if cur is not None and widths:
            pct = 100.0 * sum(1 for x in widths if x <= cur) / len(widths)
        return {"upper": at(up), "mid": at(mid), "lower": at(lo), "width": cur, "width_pct": pct}

    def stoch_at(self, i: int | None = None) -> dict:
        i = self.i if i is None else i
        k, d = self._get("stoch", lambda: ind.stochastic(self.candles, 14, 3, 3))
        return {"k": k[i] if 0 <= i < len(k) else None,
                "d": d[i] if 0 <= i < len(d) else None}

    def vwap_at(self, i: int | None = None):
        i = self.i if i is None else i
        series = self._get("vwap", lambda: ind.vwap_session(self.candles))
        return series[i] if 0 <= i < len(series) else None

    def pattern_at(self, i: int | None = None) -> dict:
        i = self.i if i is None else i
        return candle_pattern_at(self.candles, i)

    def fvgs(self, min_atr: float = 0.15, look: int = 80) -> list[dict]:
        key = f"fvg{round(float(min_atr), 3)}_{int(look)}"
        return self._get(key, lambda: ind.fair_value_gaps(self.candles, int(look), float(min_atr)))

    def obs(self, look: int = 80) -> list[dict]:
        return self._get(f"ob{int(look)}", lambda: ind.order_blocks(self.candles, int(look)))

    def structure_at(self, j: int | None = None) -> dict:
        j = self.i if j is None else j
        j = max(0, min(j, self.n - 1))
        return self._get(f"st{j}", lambda: ind.structure(self.candles[:j + 1]))

    def sweep_at(self, j: int | None = None) -> dict:
        j = self.i if j is None else j
        j = max(0, min(j, self.n - 1))
        return self._get(f"sw{j}", lambda: ind.liquidity_sweep(self.candles[:j + 1]))

    def sr_at(self, j: int | None = None) -> dict:
        j = self.i if j is None else j
        j = max(0, min(j, self.n - 1))
        return self._get(f"sr{j}", lambda: ind.support_resistance(self.candles[:j + 1]))


# ---------------------------------------------------------------------------
# evaluation context handed to every condition
# ---------------------------------------------------------------------------
class Ctx:
    __slots__ = ("symbol", "d", "direction", "since", "bars_since", "price",
                 "bid", "ask", "session", "now", "all_data", "step_index",
                 "prev", "seq_since", "artifact")

    def __init__(self, symbol: str, data: TFData, direction: str, since: float = 0.0,
                 price: float = 0.0, bid: float = 0.0, ask: float = 0.0,
                 session: str = "", all_data: dict | None = None, step_index: int = 0,
                 prev: dict | None = None, seq_since: float = 0.0):
        self.symbol = symbol
        self.d = data
        self.direction = (direction or "BOTH").upper()
        self.since = float(since or 0.0)          # when the PREVIOUS step fired
        self.bars_since = data.bars_after(self.since) if self.since else -1
        self.price = float(price or 0.0)
        self.bid, self.ask = float(bid or 0.0), float(ask or 0.0)
        self.session = session or ""
        self.now = time.time()
        self.all_data = all_data or {}
        self.step_index = int(step_index)
        self.prev = prev or None                  # artifact produced by the previous step
        self.seq_since = float(seq_since or 0.0)  # when the SEQUENCE started (step 1)
        self.artifact = None                      # set by a condition that found a level

    # convenience accessors -------------------------------------------------
    @property
    def i(self) -> int:
        return self.d.i

    @property
    def close(self) -> float:
        return self.d.price

    @property
    def atr(self) -> float:
        return self.d.atr_at()

    @property
    def live_price(self) -> float:
        """Current tradeable price when available, else the last close."""
        return self.price or self.close

    def data_for(self, tf: str | None) -> TFData:
        t = str(tf or "").upper()
        if t and t in self.all_data:
            return self.all_data[t]
        return self.d

    def ema_at(self, n: int):
        return self.d.ema_at(n)

    # "after the previous step" window --------------------------------------
    def window(self, within: int = 1) -> range:
        """Bar indices (of this timeframe) to inspect for a 'within N bars' test."""
        w = max(1, int(_nz(within, 1)))
        start = max(0, self.i - w + 1)
        if self.since:
            start = max(start, self.d.index_after(self.since))
        return range(start, self.i + 1)

    def after_since(self, bar_index: int) -> bool:
        """True when this bar opened at/after the previous step's candle closed."""
        if not self.since:
            return True
        return self.d.time[bar_index] >= self.since

    def after_seq(self, bar_index: int) -> bool:
        """True when bar ``bar_index`` formed at/after the sequence started."""
        if not self.seq_since:
            return True
        return self.d.time[bar_index] >= self.seq_since


# ---------------------------------------------------------------------------
# condition registry
# ---------------------------------------------------------------------------
CONDITIONS: dict[str, dict] = {}


def _cond(cid: str, label: str, group: str, side: str = "neutral",
          params: list | None = None, help_: str = ""):
    def deco(fn):
        CONDITIONS[cid] = {"id": cid, "label": label, "group": group, "side": side,
                           "params": params or [], "help": help_, "fn": fn}
        return fn
    return deco


def P_int(name, label, default, lo=1, hi=500):
    return {"name": name, "label": label, "type": "int", "default": default, "min": lo, "max": hi}


def P_float(name, label, default, lo=0.0, hi=100.0, step=0.05):
    return {"name": name, "label": label, "type": "float", "default": default,
            "min": lo, "max": hi, "step": step}


def P_ema_filter(default=0):
    return {"name": "ema", "label": "Must close above/below EMA (0 = off)", "type": "int",
            "default": default, "min": 0, "max": 400}


def P_tf(default=""):
    return {"name": "tf", "label": "Timeframe (blank = this step's)",
            "type": "select", "default": default,
            "options": [["", "This step's timeframe"]] + [[t, t] for t in TIMEFRAMES]}


def P_text(name, label, default="", maxlen=None, hint=""):
    """Free-text parameter (used by the custom-condition step)."""
    return {"name": name, "label": label, "type": "text", "default": default,
            "maxlen": int(maxlen or ruleexpr.MAX_EXPR), "hint": hint}


def _ema_filter(ctx: Ctx, p: dict, bullish: bool) -> tuple[bool, str]:
    n = int(_nz(p.get("ema"), 0))
    if n <= 0:
        return True, ""
    v = ctx.ema_at(n)
    if v is None:
        return False, f"EMA{n} not ready"
    ok = (ctx.close > v) if bullish else (ctx.close < v)
    return ok, f"close {ctx.close:.5f} {'>' if bullish else '<'} EMA{n} {v:.5f}"


def _combine(ok: bool, parts: list[str]) -> tuple[bool, str]:
    return ok, "; ".join(x for x in parts if x)


# ---- 1. candle behaviour ---------------------------------------------------
@_cond("engulfing_bull", "Bullish engulfing candle", "Candle behaviour", "bullish",
       [P_ema_filter()], "The last closed candle engulfs the previous bearish candle.")
def _c_engulf_bull(ctx, p):
    pat = ctx.d.pattern_at()
    ok1 = pat.get("engulfing") == "bullish"
    ok2, d2 = _ema_filter(ctx, p, True)
    return _combine(ok1 and ok2, ["bullish engulfing" if ok1 else "no bullish engulfing", d2])


@_cond("engulfing_bear", "Bearish engulfing candle", "Candle behaviour", "bearish",
       [P_ema_filter()], "The last closed candle engulfs the previous bullish candle.")
def _c_engulf_bear(ctx, p):
    pat = ctx.d.pattern_at()
    ok1 = pat.get("engulfing") == "bearish"
    ok2, d2 = _ema_filter(ctx, p, False)
    return _combine(ok1 and ok2, ["bearish engulfing" if ok1 else "no bearish engulfing", d2])


@_cond("pin_hammer", "Hammer / bullish pin bar", "Candle behaviour", "bullish",
       [P_ema_filter()], "Long lower wick rejection candle.")
def _c_hammer(ctx, p):
    pat = ctx.d.pattern_at()
    ok1 = pat.get("pin") == "hammer"
    ok2, d2 = _ema_filter(ctx, p, True)
    return _combine(ok1 and ok2, ["hammer" if ok1 else "no hammer", d2])


@_cond("pin_shooting_star", "Shooting star / bearish pin bar", "Candle behaviour", "bearish",
       [P_ema_filter()], "Long upper wick rejection candle.")
def _c_star(ctx, p):
    pat = ctx.d.pattern_at()
    ok1 = pat.get("pin") == "shooting_star"
    ok2, d2 = _ema_filter(ctx, p, False)
    return _combine(ok1 and ok2, ["shooting star" if ok1 else "no shooting star", d2])


@_cond("strong_bull_close", "Strong bullish candle (body ≥ N×ATR)", "Candle behaviour", "bullish",
       [P_float("min_body_atr", "Min body (× ATR)", 0.8, 0.1, 5.0, 0.1), P_ema_filter()],
       "Momentum candle: closes bullish with a body of at least N ATR.")
def _c_strong_bull(ctx, p):
    o, c = ctx.d.open[-1], ctx.close
    atr = ctx.atr or 1e-9
    body = (c - o) / atr
    ok1 = c > o and body >= _nz(p.get("min_body_atr"), 0.8)
    ok2, d2 = _ema_filter(ctx, p, True)
    return _combine(ok1 and ok2, [f"body {body:.2f}×ATR", d2])


@_cond("strong_bear_close", "Strong bearish candle (body ≥ N×ATR)", "Candle behaviour", "bearish",
       [P_float("min_body_atr", "Min body (× ATR)", 0.8, 0.1, 5.0, 0.1), P_ema_filter()],
       "Momentum candle: closes bearish with a body of at least N ATR.")
def _c_strong_bear(ctx, p):
    o, c = ctx.d.open[-1], ctx.close
    atr = ctx.atr or 1e-9
    body = (o - c) / atr
    ok1 = c < o and body >= _nz(p.get("min_body_atr"), 0.8)
    ok2, d2 = _ema_filter(ctx, p, False)
    return _combine(ok1 and ok2, [f"body {body:.2f}×ATR", d2])


@_cond("close_above_prev_high", "Close above previous candle high", "Candle behaviour", "bullish",
       [P_ema_filter()], "Breakout candle: the close takes out the previous candle's high.")
def _c_caph(ctx, p):
    ok1 = ctx.d.n >= 2 and ctx.close > ctx.d.high[-2]
    ok2, d2 = _ema_filter(ctx, p, True)
    return _combine(ok1 and ok2, ["close > prev high" if ok1 else "close below prev high", d2])


@_cond("close_below_prev_low", "Close below previous candle low", "Candle behaviour", "bearish",
       [P_ema_filter()], "Breakdown candle: the close takes out the previous candle's low.")
def _c_capl(ctx, p):
    ok1 = ctx.d.n >= 2 and ctx.close < ctx.d.low[-2]
    ok2, d2 = _ema_filter(ctx, p, False)
    return _combine(ok1 and ok2, ["close < prev low" if ok1 else "close above prev low", d2])


@_cond("bull_candle", "Bullish candle close", "Candle behaviour", "bullish",
       [P_ema_filter()], "Any candle that closes above its open.")
def _c_bull(ctx, p):
    ok1 = ctx.close > ctx.d.open[-1]
    ok2, d2 = _ema_filter(ctx, p, True)
    return _combine(ok1 and ok2, ["bullish close" if ok1 else "bearish close", d2])


@_cond("bear_candle", "Bearish candle close", "Candle behaviour", "bearish",
       [P_ema_filter()], "Any candle that closes below its open.")
def _c_bear(ctx, p):
    ok1 = ctx.close < ctx.d.open[-1]
    ok2, d2 = _ema_filter(ctx, p, False)
    return _combine(ok1 and ok2, ["bearish close" if ok1 else "bullish close", d2])


@_cond("three_bull_candles", "3 consecutive bullish candles", "Candle behaviour", "bullish", [],
       "Three higher closes in a row.")
def _c_3bull(ctx, p):
    d = ctx.d
    ok = d.n >= 3 and all(d.close[k] > d.open[k] for k in (d.n - 1, d.n - 2, d.n - 3))
    return ok, "3 bullish candles" if ok else "not 3 bullish candles"


@_cond("three_bear_candles", "3 consecutive bearish candles", "Candle behaviour", "bearish", [],
       "Three lower closes in a row.")
def _c_3bear(ctx, p):
    d = ctx.d
    ok = d.n >= 3 and all(d.close[k] < d.open[k] for k in (d.n - 1, d.n - 2, d.n - 3))
    return ok, "3 bearish candles" if ok else "not 3 bearish candles"


@_cond("doji", "Doji / indecision candle", "Candle behaviour", "neutral", [],
       "Body is less than 10% of the candle range.")
def _c_doji(ctx, p):
    ok = bool(ctx.d.pattern_at().get("doji"))
    return ok, "doji" if ok else "not a doji"


@_cond("inside_bar", "Inside bar", "Candle behaviour", "neutral", [],
       "The last candle is contained inside the previous one.")
def _c_inside(ctx, p):
    ok = bool(ctx.d.pattern_at().get("inside_bar"))
    return ok, "inside bar" if ok else "not an inside bar"


# ---- 2. indicators ---------------------------------------------------------
@_cond("price_above_ema", "Price above EMA", "Indicator", "bullish",
       [P_int("ema", "EMA period", 20, 2, 400)], "The close is above the EMA.")
def _c_pae(ctx, p):
    n = int(_nz(p.get("ema"), 20))
    v = ctx.ema_at(n)
    if v is None:
        return False, f"EMA{n} not ready"
    ok = ctx.close > v
    return ok, f"close {ctx.close:.5f} {'>' if ok else '<'} EMA{n} {v:.5f}"


@_cond("price_below_ema", "Price below EMA", "Indicator", "bearish",
       [P_int("ema", "EMA period", 20, 2, 400)], "The close is below the EMA.")
def _c_pbe(ctx, p):
    n = int(_nz(p.get("ema"), 20))
    v = ctx.ema_at(n)
    if v is None:
        return False, f"EMA{n} not ready"
    ok = ctx.close < v
    return ok, f"close {ctx.close:.5f} {'<' if ok else '>'} EMA{n} {v:.5f}"


@_cond("ema_stack_bull", "EMA stack bullish (fast > mid > slow)", "Indicator", "bullish",
       [P_int("fast", "Fast EMA", 9, 2, 200), P_int("mid", "Mid EMA", 20, 3, 300),
        P_int("slow", "Slow EMA", 50, 5, 400)], "Classic stacked-EMA uptrend.")
def _c_stack_bull(ctx, p):
    a = ctx.d.ema_at(p.get("fast", 9)); b = ctx.d.ema_at(p.get("mid", 20)); c = ctx.d.ema_at(p.get("slow", 50))
    if None in (a, b, c):
        return False, "EMAs not ready"
    ok = a > b > c
    return ok, f"EMA{a:.5f}/{b:.5f}/{c:.5f} {'stacked up' if ok else 'not stacked'}"


@_cond("ema_stack_bear", "EMA stack bearish (fast < mid < slow)", "Indicator", "bearish",
       [P_int("fast", "Fast EMA", 9, 2, 200), P_int("mid", "Mid EMA", 20, 3, 300),
        P_int("slow", "Slow EMA", 50, 5, 400)], "Classic stacked-EMA downtrend.")
def _c_stack_bear(ctx, p):
    a = ctx.d.ema_at(p.get("fast", 9)); b = ctx.d.ema_at(p.get("mid", 20)); c = ctx.d.ema_at(p.get("slow", 50))
    if None in (a, b, c):
        return False, "EMAs not ready"
    ok = a < b < c
    return ok, f"EMA{a:.5f}/{b:.5f}/{c:.5f} {'stacked down' if ok else 'not stacked'}"


def _ema_cross(ctx, p, bull: bool):
    d = ctx.d
    fast, slow = int(_nz(p.get("fast"), 9)), int(_nz(p.get("slow"), 21))
    f = d._get(f"ema{fast}", lambda: ind.ema(d.close, fast))
    s = d._get(f"ema{slow}", lambda: ind.ema(d.close, slow))
    for j in ctx.window(p.get("within", 3)):
        if j < 1:
            continue
        if None in (f[j], s[j], f[j - 1], s[j - 1]):
            continue
        if bull and f[j - 1] <= s[j - 1] and f[j] > s[j]:
            return True, f"EMA{fast} crossed above EMA{slow} at bar {j}"
        if (not bull) and f[j - 1] >= s[j - 1] and f[j] < s[j]:
            return True, f"EMA{fast} crossed below EMA{slow} at bar {j}"
    return False, f"no EMA{fast}/{slow} cross"


@_cond("ema_cross_bull", "EMA fast crossed above slow", "Indicator", "bullish",
       [P_int("fast", "Fast EMA", 9, 2, 200), P_int("slow", "Slow EMA", 21, 3, 400),
        P_int("within", "Within last N bars", 3, 1, 50)], "Golden-cross style trigger.")
def _c_xbull(ctx, p):
    return _ema_cross(ctx, p, True)


@_cond("ema_cross_bear", "EMA fast crossed below slow", "Indicator", "bearish",
       [P_int("fast", "Fast EMA", 9, 2, 200), P_int("slow", "Slow EMA", 21, 3, 400),
        P_int("within", "Within last N bars", 3, 1, 50)], "Death-cross style trigger.")
def _c_xbear(ctx, p):
    return _ema_cross(ctx, p, False)


@_cond("rsi_below", "RSI below level", "Indicator", "bullish",
       [P_float("value", "RSI below", 40, 1, 99, 1), P_int("period", "RSI period", 14, 2, 100)],
       "RSI is under the level (pullback / oversold).")
def _c_rsi_below(ctx, p):
    v = ctx.d.rsi_at(p.get("period", 14))
    if v is None:
        return False, "RSI not ready"
    ok = v < _nz(p.get("value"), 40)
    return ok, f"RSI {v:.1f} {'<' if ok else '≥'} {_nz(p.get('value'), 40):.0f}"


@_cond("rsi_above", "RSI above level", "Indicator", "bearish",
       [P_float("value", "RSI above", 60, 1, 99, 1), P_int("period", "RSI period", 14, 2, 100)],
       "RSI is above the level (momentum / overbought).")
def _c_rsi_above(ctx, p):
    v = ctx.d.rsi_at(p.get("period", 14))
    if v is None:
        return False, "RSI not ready"
    ok = v > _nz(p.get("value"), 60)
    return ok, f"RSI {v:.1f} {'>' if ok else '≤'} {_nz(p.get('value'), 60):.0f}"


@_cond("adx_above", "ADX above level (trend strength)", "Indicator", "neutral",
       [P_float("value", "ADX above", 22, 5, 80, 1)], "Trending market filter.")
def _c_adx_above(ctx, p):
    v = ctx.d.adx_at()
    if v is None:
        return False, "ADX not ready"
    ok = v > _nz(p.get("value"), 22)
    return ok, f"ADX {v:.1f} {'>' if ok else '≤'} {_nz(p.get('value'), 22):.0f}"


@_cond("adx_below", "ADX below level (range)", "Indicator", "neutral",
       [P_float("value", "ADX below", 22, 5, 80, 1)], "Range / mean-reversion filter.")
def _c_adx_below(ctx, p):
    v = ctx.d.adx_at()
    if v is None:
        return False, "ADX not ready"
    ok = v < _nz(p.get("value"), 22)
    return ok, f"ADX {v:.1f} {'<' if ok else '≥'} {_nz(p.get('value'), 22):.0f}"


@_cond("macd_hist_pos", "MACD histogram positive", "Indicator", "bullish", [],
       "Momentum is expanding to the upside.")
def _c_macd_pos(ctx, p):
    h = ctx.d.macd_at().get("hist")
    ok = h is not None and h > 0
    return ok, f"MACD hist {h if h is None else round(h, 6)}"


@_cond("macd_hist_neg", "MACD histogram negative", "Indicator", "bearish", [],
       "Momentum is expanding to the downside.")
def _c_macd_neg(ctx, p):
    h = ctx.d.macd_at().get("hist")
    ok = h is not None and h < 0
    return ok, f"MACD hist {h if h is None else round(h, 6)}"


@_cond("macd_cross_bull", "MACD bullish cross", "Indicator", "bullish",
       [P_int("within", "Within last N bars", 3, 1, 30)], "MACD line crosses above its signal.")
def _c_macd_xbull(ctx, p):
    d = ctx.d
    line, sig, _h = d._get("macd", lambda: ind.macd(d.close))
    for j in ctx.window(p.get("within", 3)):
        if j < 1 or None in (line[j], sig[j], line[j - 1], sig[j - 1]):
            continue
        if line[j - 1] <= sig[j - 1] and line[j] > sig[j]:
            return True, f"MACD cross up at bar {j}"
    return False, "no MACD bullish cross"


@_cond("macd_cross_bear", "MACD bearish cross", "Indicator", "bearish",
       [P_int("within", "Within last N bars", 3, 1, 30)], "MACD line crosses below its signal.")
def _c_macd_xbear(ctx, p):
    d = ctx.d
    line, sig, _h = d._get("macd", lambda: ind.macd(d.close))
    for j in ctx.window(p.get("within", 3)):
        if j < 1 or None in (line[j], sig[j], line[j - 1], sig[j - 1]):
            continue
        if line[j - 1] >= sig[j - 1] and line[j] < sig[j]:
            return True, f"MACD cross down at bar {j}"
    return False, "no MACD bearish cross"


@_cond("bb_lower_touch", "Price at lower Bollinger band", "Indicator", "bullish",
       [P_int("within", "Within last N bars", 1, 1, 20)], "Exhaustion at the lower 2σ band.")
def _c_bb_lower(ctx, p):
    d = ctx.d
    for j in ctx.window(p.get("within", 1)):
        b = d.bb_at(j)
        if b["lower"] is not None and d.low[j] <= b["lower"]:
            return True, f"low {d.low[j]:.5f} ≤ lower band {b['lower']:.5f}"
    return False, "no lower-band touch"


@_cond("bb_upper_touch", "Price at upper Bollinger band", "Indicator", "bearish",
       [P_int("within", "Within last N bars", 1, 1, 20)], "Exhaustion at the upper 2σ band.")
def _c_bb_upper(ctx, p):
    d = ctx.d
    for j in ctx.window(p.get("within", 1)):
        b = d.bb_at(j)
        if b["upper"] is not None and d.high[j] >= b["upper"]:
            return True, f"high {d.high[j]:.5f} ≥ upper band {b['upper']:.5f}"
    return False, "no upper-band touch"


@_cond("bb_squeeze", "Bollinger squeeze (bandwidth in lowest N%)", "Indicator", "neutral",
       [P_float("pct", "Bandwidth percentile ≤", 25, 5, 60, 5)],
       "Volatility contraction before an expansion.")
def _c_bb_squeeze(ctx, p):
    b = ctx.d.bb_at()
    pct = b.get("width_pct")
    if pct is None:
        return False, "bandwidth not ready"
    ok = pct <= _nz(p.get("pct"), 25)
    return ok, f"bandwidth at {pct:.0f}th percentile"


@_cond("stoch_oversold", "Stochastic oversold", "Indicator", "bullish",
       [P_float("value", "Stoch below", 25, 5, 50, 1)], "Stochastic %K under the level.")
def _c_stoch_os(ctx, p):
    k = ctx.d.stoch_at().get("k")
    if k is None:
        return False, "stochastic not ready"
    ok = k < _nz(p.get("value"), 25)
    return ok, f"stoch {k:.1f} {'<' if ok else '≥'} {_nz(p.get('value'), 25):.0f}"


@_cond("stoch_overbought", "Stochastic overbought", "Indicator", "bearish",
       [P_float("value", "Stoch above", 75, 50, 95, 1)], "Stochastic %K above the level.")
def _c_stoch_ob(ctx, p):
    k = ctx.d.stoch_at().get("k")
    if k is None:
        return False, "stochastic not ready"
    ok = k > _nz(p.get("value"), 75)
    return ok, f"stoch {k:.1f} {'>' if ok else '≤'} {_nz(p.get('value'), 75):.0f}"


@_cond("atr_above_pct", "ATR% above level (alive market)", "Indicator", "neutral",
       [P_float("pct", "ATR% above", 0.05, 0.001, 5.0, 0.01)], "Rejects dead / flat tape.")
def _c_atr_pct(ctx, p):
    price = ctx.close or 1e-9
    pct = (ctx.atr / price * 100.0) if price else 0.0
    ok = pct >= _nz(p.get("pct"), 0.05)
    return ok, f"ATR {pct:.3f}% of price"


@_cond("price_above_vwap", "Price above session VWAP", "Indicator", "bullish", [],
       "Intraday buyers are in control.")
def _c_above_vwap(ctx, p):
    v = ctx.d.vwap_at()
    if v is None:
        return False, "VWAP not ready"
    ok = ctx.close > v
    return ok, f"close {ctx.close:.5f} {'>' if ok else '<'} VWAP {v:.5f}"


@_cond("price_below_vwap", "Price below session VWAP", "Indicator", "bearish", [],
       "Intraday sellers are in control.")
def _c_below_vwap(ctx, p):
    v = ctx.d.vwap_at()
    if v is None:
        return False, "VWAP not ready"
    ok = ctx.close < v
    return ok, f"close {ctx.close:.5f} {'<' if ok else '>'} VWAP {v:.5f}"


# ---- 3. structure / smart money -------------------------------------------
@_cond("fvg_bull_formed", "Bullish FVG formed", "Structure / SMC", "bullish",
       [P_float("min_atr", "Min gap (× ATR)", 0.15, 0.05, 2.0, 0.05),
        P_int("within", "Within last N bars", 3, 1, 40)],
       "A 3-candle bullish fair-value gap (imbalance) printed after the previous step.")
def _c_fvg_bull(ctx, p):
    d = ctx.d
    gaps = d.fvgs(_nz(p.get("min_atr"), 0.15))
    win = ctx.window(p.get("within", 3))
    lo = win.start if len(win) else ctx.i
    for g in reversed(gaps):
        if g.get("kind") != "bullish":
            continue
        if g["i"] < lo or g["i"] > ctx.i:
            continue
        if not ctx.after_since(g["i"]):
            continue
        ctx.artifact = {"kind": "fvg", "side": "bullish", "top": float(g["top"]),
                        "bottom": float(g["bottom"]), "i": int(g["i"]), "tf": d.tf}
        return True, (f"bullish FVG {g['bottom']:.5f}–{g['top']:.5f} "
                      f"({g['size'] / (ctx.atr or 1e-9):.2f}×ATR) at bar {g['i']}")
    return False, "no fresh bullish FVG"


@_cond("fvg_bear_formed", "Bearish FVG formed", "Structure / SMC", "bearish",
       [P_float("min_atr", "Min gap (× ATR)", 0.15, 0.05, 2.0, 0.05),
        P_int("within", "Within last N bars", 3, 1, 40)],
       "A 3-candle bearish fair-value gap printed after the previous step.")
def _c_fvg_bear(ctx, p):
    d = ctx.d
    gaps = d.fvgs(_nz(p.get("min_atr"), 0.15))
    win = ctx.window(p.get("within", 3))
    lo = win.start if len(win) else ctx.i
    for g in reversed(gaps):
        if g.get("kind") != "bearish":
            continue
        if g["i"] < lo or g["i"] > ctx.i:
            continue
        if not ctx.after_since(g["i"]):
            continue
        ctx.artifact = {"kind": "fvg", "side": "bearish", "top": float(g["top"]),
                        "bottom": float(g["bottom"]), "i": int(g["i"]), "tf": d.tf}
        return True, (f"bearish FVG {g['bottom']:.5f}–{g['top']:.5f} "
                      f"({g['size'] / (ctx.atr or 1e-9):.2f}×ATR) at bar {g['i']}")
    return False, "no fresh bearish FVG"


def _zone_touched(ctx: Ctx, top: float, bottom: float, gap_i: int, tol: float) -> bool:
    """Has price come back into [bottom, top]?  Live tick *or* the last closed bar."""
    price = ctx.live_price or ctx.close
    if (bottom - tol) <= price <= (top + tol):
        return True
    d = ctx.d
    # the most recent CLOSED candle wicked into the zone — but only a candle
    # that printed AFTER the gap itself can be a retest of it.
    if d.n and gap_i < ctx.i:
        if d.low[-1] <= (top + tol) and d.high[-1] >= (bottom - tol):
            return True
    return False


def _fvg_retest(ctx: Ctx, p: dict, kind: str) -> tuple[bool, str]:
    """Step: price must trade back into the imbalance identified earlier.

    When the previous step named a specific gap (``ctx.prev``) that exact zone
    is used — "the 15m FVG" really is the one the plan pointed at.  Without such
    an artifact we fall back to the freshest qualifying gap of the sequence.
    """
    d = ctx.d
    tol = _nz(p.get("tolerance_atr"), 0.25) * (ctx.atr or 0.0)
    look = int(_nz(p.get("look"), 60))
    prev = ctx.prev or {}
    if prev.get("kind") == "fvg" and prev.get("side") == kind and prev.get("top") is not None:
        top, bot = float(prev["top"]), float(prev["bottom"])
        if _zone_touched(ctx, top, bot, int(prev.get("i", 0)), tol):
            ctx.artifact = dict(prev)
            return True, f"price retesting the {kind} FVG {bot:.5f}–{top:.5f}"
        return False, f"price has not returned to the {kind} FVG {bot:.5f}–{top:.5f}"

    gaps = [g for g in d.fvgs(0.1, look) if g.get("kind") == kind and g["i"] <= ctx.i]
    for g in reversed(gaps):
        if ctx.seq_since and not ctx.after_seq(g["i"]) and g["i"] < ctx.d.index_after(ctx.seq_since) - look:
            continue
        top, bot = float(g["top"]), float(g["bottom"])
        if _zone_touched(ctx, top, bot, int(g["i"]), tol):
            ctx.artifact = {"kind": "fvg", "side": kind, "top": top, "bottom": bot,
                            "i": int(g["i"]), "tf": d.tf}
            return True, f"price {ctx.live_price:.5f} retesting {kind} FVG {bot:.5f}–{top:.5f}"
    return False, f"no {kind} FVG retest"


@_cond("fvg_bull_retest", "Price retests a bullish FVG", "Structure / SMC", "bullish",
       [P_float("tolerance_atr", "Tolerance (× ATR)", 0.25, 0.0, 2.0, 0.05),
        P_int("look", "Look back N bars for the gap", 60, 5, 300)],
       "Entry trigger: price trades back into the bullish imbalance.")
def _c_fvg_bull_retest(ctx, p):
    return _fvg_retest(ctx, p, "bullish")


@_cond("fvg_bear_retest", "Price retests a bearish FVG", "Structure / SMC", "bearish",
       [P_float("tolerance_atr", "Tolerance (× ATR)", 0.25, 0.0, 2.0, 0.05),
        P_int("look", "Look back N bars for the gap", 60, 5, 300)],
       "Entry trigger: price trades back into the bearish imbalance.")
def _c_fvg_bear_retest(ctx, p):
    return _fvg_retest(ctx, p, "bearish")


def _ob_retest(ctx: Ctx, p: dict, kind: str) -> tuple[bool, str]:
    d = ctx.d
    tol = _nz(p.get("tolerance_atr"), 0.25) * (ctx.atr or 0.0)
    prev = ctx.prev or {}
    if prev.get("kind") == "ob" and prev.get("side") == kind and prev.get("top") is not None:
        top, bot = float(prev["top"]), float(prev["bottom"])
        if _zone_touched(ctx, top, bot, int(prev.get("i", 0)), tol):
            ctx.artifact = dict(prev)
            return True, f"price retesting the {kind} order block {bot:.5f}–{top:.5f}"
        return False, f"price has not returned to the {kind} order block {bot:.5f}–{top:.5f}"
    blocks = [b for b in d.obs(int(_nz(p.get("look"), 60))) if b.get("kind") == kind and b["i"] <= ctx.i]
    for b in reversed(blocks):
        top, bot = float(b["top"]), float(b["bottom"])
        if _zone_touched(ctx, top, bot, int(b["i"]), tol):
            ctx.artifact = {"kind": "ob", "side": kind, "top": top, "bottom": bot,
                            "i": int(b["i"]), "tf": d.tf}
            return True, f"price {ctx.live_price:.5f} retesting {kind} order block {bot:.5f}–{top:.5f}"
    return False, f"no {kind} order block retest"


@_cond("ob_bull_retest", "Price retests a bullish order block", "Structure / SMC", "bullish",
       [P_float("tolerance_atr", "Tolerance (× ATR)", 0.25, 0.0, 2.0, 0.05),
        P_int("look", "Look back N bars", 60, 5, 300)], "Last down-candle before the impulse.")
def _c_ob_bull(ctx, p):
    return _ob_retest(ctx, p, "bullish")


@_cond("ob_bear_retest", "Price retests a bearish order block", "Structure / SMC", "bearish",
       [P_float("tolerance_atr", "Tolerance (× ATR)", 0.25, 0.0, 2.0, 0.05),
        P_int("look", "Look back N bars", 60, 5, 300)], "Last up-candle before the impulse.")
def _c_ob_bear(ctx, p):
    return _ob_retest(ctx, p, "bearish")


@_cond("bos_bull", "Bullish break of structure", "Structure / SMC", "bullish",
       [P_int("within", "Within last N bars", 3, 1, 30)],
       "Close takes out the last confirmed swing high.")
def _c_bos_bull(ctx, p):
    for j in ctx.window(p.get("within", 3)):
        if ctx.d.structure_at(j).get("bos") == "BULLISH_BOS":
            return True, f"bullish BOS at bar {j}"
    return False, "no bullish BOS"


@_cond("bos_bear", "Bearish break of structure", "Structure / SMC", "bearish",
       [P_int("within", "Within last N bars", 3, 1, 30)],
       "Close loses the last confirmed swing low.")
def _c_bos_bear(ctx, p):
    for j in ctx.window(p.get("within", 3)):
        if ctx.d.structure_at(j).get("bos") == "BEARISH_BOS":
            return True, f"bearish BOS at bar {j}"
    return False, "no bearish BOS"


@_cond("sweep_bull", "Liquidity sweep below a swing low (reclaim)", "Structure / SMC", "bullish",
       [P_int("within", "Within last N bars", 3, 1, 20)],
       "Stops hunted under a prior low, candle closes back above it.")
def _c_sweep_bull(ctx, p):
    for j in ctx.window(p.get("within", 3)):
        if ctx.d.sweep_at(j).get("bullish"):
            return True, f"bullish sweep at bar {j}"
    return False, "no bullish sweep"


@_cond("sweep_bear", "Liquidity sweep above a swing high (reject)", "Structure / SMC", "bearish",
       [P_int("within", "Within last N bars", 3, 1, 20)],
       "Stops hunted above a prior high, candle closes back below it.")
def _c_sweep_bear(ctx, p):
    for j in ctx.window(p.get("within", 3)):
        if ctx.d.sweep_at(j).get("bearish"):
            return True, f"bearish sweep at bar {j}"
    return False, "no bearish sweep"


def _sr_retest(ctx: Ctx, p: dict, want: str) -> tuple[bool, str]:
    tol = _nz(p.get("tolerance_atr"), 0.3) * (ctx.atr or 0.0)
    price = ctx.live_price or ctx.close
    sr = ctx.d.sr_at()
    levels = sr.get(want) or []
    for lv in levels:
        if abs(price - float(lv["price"])) <= tol:
            return True, (f"price {price:.5f} at {want} {lv['price']:.5f} "
                          f"({lv.get('touches', 1)} touches)")
    if not levels:
        return False, f"no {want} level mapped"
    return False, f"price not at a {want} level"


@_cond("support_retest", "Price retests a support level", "Structure / SMC", "bullish",
       [P_float("tolerance_atr", "Tolerance (× ATR)", 0.3, 0.0, 2.0, 0.05)],
       "Price trades into a clustered swing-low level.")
def _c_sup_retest(ctx, p):
    return _sr_retest(ctx, p, "support")


@_cond("resistance_retest", "Price retests a resistance level", "Structure / SMC", "bearish",
       [P_float("tolerance_atr", "Tolerance (× ATR)", 0.3, 0.0, 2.0, 0.05)],
       "Price trades into a clustered swing-high level.")
def _c_res_retest(ctx, p):
    return _sr_retest(ctx, p, "resistance")


@_cond("pullback_to_ema", "Pullback into EMA (within N×ATR)", "Structure / SMC", "neutral",
       [P_int("ema", "EMA period", 20, 2, 400),
        P_float("max_atr", "Max distance (× ATR)", 0.5, 0.05, 3.0, 0.05)],
       "Price has come back to the EMA — the classic continuation entry.")
def _c_pullback_ema(ctx, p):
    v = ctx.ema_at(p.get("ema", 20))
    if v is None:
        return False, "EMA not ready"
    dist = abs(ctx.live_price - v) / (ctx.atr or 1e-9)
    ok = dist <= _nz(p.get("max_atr"), 0.5)
    return ok, f"price is {dist:.2f}×ATR from EMA{int(_nz(p.get('ema'), 20))}"


def _dealing_range(d: TFData, look) -> tuple[float, float]:
    look = max(10, min(int(_nz(look, 60)), d.n or 10))
    return max(d.high[-look:]), min(d.low[-look:])


def _zone_pct(ctx: Ctx, look) -> tuple[float, float, float]:
    """Where price sits inside the dealing range: (percent, high, low)."""
    hi, lo = _dealing_range(ctx.d, look)
    if hi <= lo:
        return 50.0, hi, lo
    return (ctx.live_price - lo) / (hi - lo) * 100.0, hi, lo


@_cond("premium_zone", "Premium zone (upper half of the dealing range)", "Structure / SMC", "bearish",
       [P_int("look", "Range lookback (bars)", 60, 10, 500),
        P_float("level", "Premium above (%)", 50, 30, 90, 5)],
       "PD array: price is in the premium half of the range — where sells are looked for.")
def _c_premium(ctx, p):
    pos, hi, lo = _zone_pct(ctx, p.get("look", 60))
    ok = pos >= _nz(p.get("level"), 50)
    return ok, f"price at {pos:.0f}% of the {ctx.d.tf} dealing range ({lo:.5f}–{hi:.5f})"


@_cond("discount_zone", "Discount zone (lower half of the dealing range)", "Structure / SMC", "bullish",
       [P_int("look", "Range lookback (bars)", 60, 10, 500),
        P_float("level", "Discount below (%)", 50, 10, 70, 5)],
       "PD array: price is in the discount half of the range — where buys are looked for.")
def _c_discount(ctx, p):
    pos, hi, lo = _zone_pct(ctx, p.get("look", 60))
    ok = pos <= _nz(p.get("level"), 50)
    return ok, f"price at {pos:.0f}% of the {ctx.d.tf} dealing range ({lo:.5f}–{hi:.5f})"


@_cond("reaction_in_discount", "Bullish reaction inside a discount PD array", "Structure / SMC", "bullish",
       [P_int("look", "Range lookback (bars)", 60, 10, 500),
        P_float("level", "Discount below (%)", 50, 10, 70, 5)],
       "Price is in the discount half AND printed a bullish reaction candle "
       "(engulfing, hammer, or a close back above the previous high).")
def _c_react_discount(ctx, p):
    pos, hi, lo = _zone_pct(ctx, p.get("look", 60))
    in_zone = pos <= _nz(p.get("level"), 50)
    pat = ctx.d.pattern_at()
    d = ctx.d
    reacted = (pat.get("engulfing") == "bullish" or pat.get("pin") == "hammer"
               or (d.n >= 2 and d.close[-1] > d.high[-2]) or ctx.close > d.open[-1])
    return (in_zone and reacted), (f"price at {pos:.0f}% of the {d.tf} range · "
                                   f"reaction={'yes' if reacted else 'no'}")


@_cond("reaction_in_premium", "Bearish reaction inside a premium PD array", "Structure / SMC", "bearish",
       [P_int("look", "Range lookback (bars)", 60, 10, 500),
        P_float("level", "Premium above (%)", 50, 30, 90, 5)],
       "Price is in the premium half AND printed a bearish reaction candle "
       "(engulfing, shooting star, or a close back below the previous low).")
def _c_react_premium(ctx, p):
    pos, hi, lo = _zone_pct(ctx, p.get("look", 60))
    in_zone = pos >= _nz(p.get("level"), 50)
    pat = ctx.d.pattern_at()
    d = ctx.d
    reacted = (pat.get("engulfing") == "bearish" or pat.get("pin") == "shooting_star"
               or (d.n >= 2 and d.close[-1] < d.low[-2]) or ctx.close < d.open[-1])
    return (in_zone and reacted), (f"price at {pos:.0f}% of the {d.tf} range · "
                                   f"reaction={'yes' if reacted else 'no'}")


def _breaker(ctx: Ctx, p: dict, kind: str) -> tuple[bool, str]:
    """A broken order block that is now being retested from the other side."""
    d = ctx.d
    tol = _nz(p.get("tolerance_atr"), 0.25) * (ctx.atr or 0.0)
    opposite = "bearish" if kind == "bullish" else "bullish"
    for b in reversed([x for x in d.obs(int(_nz(p.get("look"), 80))) if x.get("kind") == opposite]):
        top, bot = float(b["top"]), float(b["bottom"])
        if b["i"] >= d.i:
            continue
        if kind == "bullish":
            broken = any(d.close[j] > top for j in range(b["i"] + 1, d.n))
        else:
            broken = any(d.close[j] < bot for j in range(b["i"] + 1, d.n))
        if not broken:
            continue
        if not _zone_touched(ctx, top, bot, int(b["i"]), tol):
            continue
        ctx.artifact = {"kind": "breaker", "side": kind, "top": top, "bottom": bot,
                        "i": int(b["i"]), "tf": d.tf}
        return True, f"{kind} breaker block {bot:.5f}–{top:.5f} being retested"
    return False, f"no {kind} breaker retest"


@_cond("breaker_bull_retest", "Bullish breaker block retest", "Structure / SMC", "bullish",
       [P_float("tolerance_atr", "Tolerance (× ATR)", 0.25, 0.0, 2.0, 0.05),
        P_int("look", "Look back N bars", 80, 10, 400)],
       "A bearish order block was broken to the upside; price is retesting it as support.")
def _c_breaker_bull(ctx, p):
    return _breaker(ctx, p, "bullish")


@_cond("breaker_bear_retest", "Bearish breaker block retest", "Structure / SMC", "bearish",
       [P_float("tolerance_atr", "Tolerance (× ATR)", 0.25, 0.0, 2.0, 0.05),
        P_int("look", "Look back N bars", 80, 10, 400)],
       "A bullish order block was broken to the downside; price is retesting it as resistance.")
def _c_breaker_bear(ctx, p):
    return _breaker(ctx, p, "bearish")


def _choch(ctx: Ctx, p: dict, kind: str) -> tuple[bool, str]:
    want = "BULLISH_CHOCH" if kind == "bullish" else "BEARISH_CHOCH"
    for j in ctx.window(p.get("within", 3)):
        ch = str(ctx.d.structure_at(j).get("choch") or "")
        primary = ch.split("/")[0].strip()
        if primary == want:
            return True, f"{kind} CHoCH at bar {j}"
    return False, f"no {kind} CHoCH"


@_cond("choch_bull", "Bullish change of character (CHoCH)", "Structure / SMC", "bullish",
       [P_int("within", "Within last N bars", 3, 1, 30)],
       "Market structure flips: the last lower-high is taken out.")
def _c_choch_bull(ctx, p):
    return _choch(ctx, p, "bullish")


@_cond("choch_bear", "Bearish change of character (CHoCH)", "Structure / SMC", "bearish",
       [P_int("within", "Within last N bars", 3, 1, 30)],
       "Market structure flips: the last higher-low is lost.")
def _c_choch_bear(ctx, p):
    return _choch(ctx, p, "bearish")


@_cond("inducement_sweep_bull", "Inducement taken out (bullish sweep + reclaim)", "Structure / SMC", "bullish",
       [P_int("within", "Within last N bars", 3, 1, 20)],
       "The minor liquidity (inducement) below the POI is swept and price closes back above it.")
def _c_inducement_bull(ctx, p):
    for j in ctx.window(p.get("within", 3)):
        if ctx.d.sweep_at(j).get("bullish"):
            return True, f"inducement swept at bar {j}"
    return False, "inducement still intact"


@_cond("inducement_sweep_bear", "Inducement taken out (bearish sweep + reject)", "Structure / SMC", "bearish",
       [P_int("within", "Within last N bars", 3, 1, 20)],
       "The minor liquidity (inducement) above the POI is swept and price closes back below it.")
def _c_inducement_bear(ctx, p):
    for j in ctx.window(p.get("within", 3)):
        if ctx.d.sweep_at(j).get("bearish"):
            return True, f"inducement swept at bar {j}"
    return False, "inducement still intact"


# ---- 4. context filters ----------------------------------------------------
@_cond("session_in", "Session is one of…", "Market context", "neutral",
       [{"name": "sessions", "label": "Sessions", "type": "multi", "default": ["london", "newyork"],
         "options": [["asia", "Asia"], ["london", "London"], ["london_ny", "London/NY"],
                     ["newyork", "New York"], ["late", "Late"]]}],
       "Only arm this step inside the chosen sessions.")
def _c_session(ctx, p):
    want = p.get("sessions") or []
    if isinstance(want, str):
        want = [want]
    if not want:
        return True, ""
    ok = ctx.session in want
    return ok, f"session {ctx.session or '?'}{'' if ok else ' not in ' + ','.join(want)}"


@_cond("spread_below_atr", "Spread ≤ N×ATR (cheap to trade)", "Market context", "neutral",
       [P_float("ratio", "Max spread (× ATR)", 0.3, 0.02, 2.0, 0.02)],
       "Refuses to enter when the broker spread is wide.")
def _c_spread(ctx, p):
    if not (ctx.bid and ctx.ask):
        return True, "spread n/a — skipped"
    spread = max(0.0, ctx.ask - ctx.bid)
    ratio = spread / (ctx.atr or 1e-9)
    ok = ratio <= _nz(p.get("ratio"), 0.3)
    return ok, f"spread {ratio:.2f}×ATR"


@_cond("trend_up", "Uptrend (EMA20 > EMA50)", "Market context", "bullish",
       [P_tf()], "Direction filter; can be read from any timeframe.")
def _c_trend_up(ctx, p):
    d = ctx.data_for(p.get("tf"))
    a, b = d.ema_at(20), d.ema_at(50)
    if None in (a, b):
        return False, "EMAs not ready"
    ok = a > b
    return ok, f"{d.tf} EMA20 {a:.5f} {'>' if ok else '<'} EMA50 {b:.5f}"


@_cond("trend_down", "Downtrend (EMA20 < EMA50)", "Market context", "bearish",
       [P_tf()], "Direction filter; can be read from any timeframe.")
def _c_trend_down(ctx, p):
    d = ctx.data_for(p.get("tf"))
    a, b = d.ema_at(20), d.ema_at(50)
    if None in (a, b):
        return False, "EMAs not ready"
    ok = a < b
    return ok, f"{d.tf} EMA20 {a:.5f} {'<' if ok else '>'} EMA50 {b:.5f}"


@_cond("htf_structure_bull", "Higher-timeframe structure bullish", "Market context", "bullish",
       [P_tf()], "HH/HL structure on the chosen timeframe.")
def _c_htf_struct_bull(ctx, p):
    d = ctx.data_for(p.get("tf"))
    st = d.structure_at()
    ok = st.get("trend") == "bullish"
    return ok, f"{d.tf} structure {st.get('trend')}"


@_cond("htf_structure_bear", "Higher-timeframe structure bearish", "Market context", "bearish",
       [P_tf()], "LH/LL structure on the chosen timeframe.")
def _c_htf_struct_bear(ctx, p):
    d = ctx.data_for(p.get("tf"))
    st = d.structure_at()
    ok = st.get("trend") == "bearish"
    return ok, f"{d.tf} structure {st.get('trend')}"


# ---- 5. the trader's own rule ---------------------------------------------
@_cond("custom", "Custom condition", "Custom", "neutral",
       [P_text("expr", "Your rule", "", hint="close > ema(20) and rsi(14) < 30")],
       "Your own condition instead of the list — e.g. close > ema(20) and "
       "rsi(14) < 30. " + ruleexpr.cheat_sheet()
       + " A custom rule has no built-in side: set Direction (Long only / "
         "Short only) or let an earlier step define it.")
def _c_custom(ctx, p):
    """The trader's own rule, read by :mod:`aytalgo.ruleexpr`.

    This is a normal step condition: it is evaluated on the step's own
    timeframe at its last closed candle, it must return True before the
    sequence advances, and it cannot skip the steps around it.  A rule that
    cannot be read (typo, unknown field, indicator not warm yet) returns
    False with the reason in the detail — i.e. NO TRADE, never a trade.
    """
    try:
        ok, detail = ruleexpr.evaluate((p or {}).get("expr"), ctx.d, ctx.i)
    except ruleexpr.ExprError as exc:
        return False, f"custom rule not usable: {exc}"
    return bool(ok), str(detail)


# ---------------------------------------------------------------------------
# catalogue for the UI + step helpers
# ---------------------------------------------------------------------------
def catalog() -> list[dict]:
    """JSON-safe list of every condition the dashboard can offer."""
    out = []
    for c in CONDITIONS.values():
        out.append({"id": c["id"], "label": c["label"], "group": c["group"],
                    "side": c["side"], "params": c["params"], "help": c["help"]})
    order = {"Candle behaviour": 0, "Indicator": 1, "Structure / SMC": 2, "Market context": 3}
    out.sort(key=lambda c: (order.get(c["group"], 9), c["label"]))
    return out


def default_params(condition_id: str) -> dict:
    c = CONDITIONS.get(condition_id) or {}
    return {p["name"]: p.get("default") for p in c.get("params", [])}


def step_label(step: dict) -> str:
    c = CONDITIONS.get((step or {}).get("condition") or "")
    if not c:
        return (step or {}).get("name") or "unknown condition"
    bits = []
    for prm in c.get("params", []):
        val = (step.get("params") or {}).get(prm["name"], prm.get("default"))
        if prm["name"] == "ema" and not _nz(val, 0):
            continue
        if prm["name"] == "tf" and not val:
            continue
        if isinstance(val, list):
            val = "/".join(str(v) for v in val)
        bits.append(f"{prm['label'].split('(')[0].strip()} {val}")
    tf = str((step or {}).get("tf") or "").upper()
    label = c["label"] + ((" · " + ", ".join(bits)) if bits else "")
    return (f"{tf} — {label}" if tf else label)


def normalise_step(step: dict, index: int = 0) -> dict:
    """Sanitise a step coming from the UI / settings file."""
    step = dict(step or {})
    cid = str(step.get("condition") or "").strip()
    if cid not in CONDITIONS:
        raise ValueError(f"unknown condition '{cid}'")
    c = CONDITIONS[cid]
    params = {}
    incoming = step.get("params") or {}
    for prm in c.get("params", []):
        val = incoming.get(prm["name"], prm.get("default"))
        if val in (None, ""):
            val = prm.get("default")
        if prm["type"] in ("int", "float"):
            try:
                val = int(float(val)) if prm["type"] == "int" else float(val)
            except (TypeError, ValueError):
                val = prm.get("default")
            lo, hi = prm.get("min"), prm.get("max")
            if lo is not None:
                val = max(lo, val)
            if hi is not None:
                val = min(hi, val)
        elif prm["type"] == "text":
            val = str(val if val is not None else "").strip()[:int(prm.get("maxlen") or 300)]
        elif prm["type"] == "multi":
            if isinstance(val, str):
                val = [x.strip() for x in val.split(",") if x.strip()]
            allowed = {o[0] for o in prm.get("options", [])}
            val = [x for x in (val or []) if x in allowed]
        elif prm["type"] == "select":
            allowed = {o[0] for o in prm.get("options", [])}
            val = val if val in allowed else prm.get("default")
        params[prm["name"]] = val
    tf = str(step.get("tf") or "M15").upper()
    if tf not in TIMEFRAMES:
        tf = "M15"
    return {
        "id": str(step.get("id") or f"s{index + 1}"),
        "name": str(step.get("name") or step_label({"condition": cid, "params": params, "tf": tf}))[:120],
        "tf": tf,
        "condition": cid,
        "params": params,
        "max_bars": int(_nz(step.get("max_bars"), 0)),
        "note": str(step.get("note") or "")[:200],
        "enabled": bool(step.get("enabled", True)),
    }


DEFAULT_PLAYBOOK = {
    "id": "strategy",
    "name": "My playbook",
    "direction": "BOTH",          # BOTH | BUY | SELL
    "entry_tf": "M15",
    "step_expiry_bars": 12,       # bars a step may stay armed before the sequence resets
    "sequence_timeout_min": 240,  # whole sequence lifetime
    "invalidate_break": True,     # reset when price closes back through the trigger candle
    "sl": {"mode": "atr", "value": 1.5},   # atr | structure | percent
    "steps": [],
}


def normalise_playbook(pb: dict | None, pid: str = "strategy") -> dict:
    pb = dict(pb or {})
    out = copy.deepcopy(DEFAULT_PLAYBOOK)
    out["id"] = str(pb.get("id") or pid)
    out["name"] = str(pb.get("name") or DEFAULT_PLAYBOOK["name"])[:120]
    direction = str(pb.get("direction") or "BOTH").upper()
    out["direction"] = direction if direction in ("BOTH", "BUY", "SELL") else "BOTH"
    etf = str(pb.get("entry_tf") or "").upper()
    out["step_expiry_bars"] = max(0, int(_nz(pb.get("step_expiry_bars"), 12)))
    out["sequence_timeout_min"] = max(0, int(_nz(pb.get("sequence_timeout_min"), 240)))
    out["invalidate_break"] = bool(pb.get("invalidate_break", True))
    sl = pb.get("sl") if isinstance(pb.get("sl"), dict) else {}
    mode = str(sl.get("mode") or "atr").lower()
    out["sl"] = {"mode": mode if mode in ("atr", "structure", "percent") else "atr",
                 "value": max(0.05, _nz(sl.get("value"), 1.5))}
    steps = []
    for k, st in enumerate(pb.get("steps") or []):
        try:
            steps.append(normalise_step(st, k))
        except ValueError:
            continue
    out["steps"] = steps
    if etf in TIMEFRAMES:
        out["entry_tf"] = etf
    elif steps:
        out["entry_tf"] = steps[-1]["tf"]
    return out


def describe(pb: dict) -> str:
    """One-line human summary, e.g. for the journal / activity feed."""
    steps = pb.get("steps") or []
    if not steps:
        return f"{pb.get('name')}: no steps"
    return f"{pb.get('name')}: " + " → ".join(f"[{s['tf']}] {s['name']}" for s in steps)


def required_timeframes(pb: dict) -> list[str]:
    """Every timeframe a playbook needs candles for (steps + context filters + entry)."""
    tfs = []
    for st in pb.get("steps") or []:
        if st.get("enabled", True) and st.get("tf") not in tfs:
            tfs.append(st["tf"])
        tf2 = (st.get("params") or {}).get("tf")
        if tf2 and tf2 not in tfs:
            tfs.append(str(tf2).upper())
    if pb.get("entry_tf") and pb["entry_tf"] not in tfs:
        tfs.append(pb["entry_tf"])
    return tfs or ["M15"]


# ---------------------------------------------------------------------------
# one step, evaluated against the current market data
# ---------------------------------------------------------------------------
def _check_step(pb: dict, step: dict, idx: int, st: dict, all_data: dict,
                symbol: str, mid: float, bid: float, ask: float, session: str):
    """Evaluate a single step.  Returns ``(ok, detail, ctx)``.

    The direction of the trade is taken from the playbook when it is explicit,
    otherwise from the step's own condition (bullish → BUY / bearish → SELL),
    otherwise from whatever the sequence already decided.
    """
    tf = step["tf"]
    d = all_data.get(tf)
    if d is None or not d.ok:
        return False, f"{tf} candles not ready", None
    cond = CONDITIONS.get(step["condition"])
    if not cond:
        return False, f"unknown condition {step['condition']}", None
    direction = pb.get("direction") or "BOTH"
    step_side = cond.get("side") or "neutral"
    if direction in ("BUY", "SELL"):
        eff_dir = direction
    elif step_side == "bullish":
        eff_dir = "BUY"
    elif step_side == "bearish":
        eff_dir = "SELL"
    else:
        eff_dir = st.get("side") or "BOTH"
    ctx = Ctx(symbol, d, eff_dir,
              since=(float(st.get("since") or 0.0) if idx > 0 else 0.0),
              price=mid, bid=bid, ask=ask, session=session, all_data=all_data,
              step_index=idx, prev=(st.get("artifacts") or {}).get(str(idx - 1)),
              seq_since=float(st.get("seq_since") or 0.0))
    try:
        ok, detail = cond["fn"](ctx, step.get("params") or {})
    except Exception as exc:          # a broken condition must never trade
        ok, detail = False, f"condition error: {type(exc).__name__}: {exc}"
    return bool(ok), str(detail), ctx


# ---------------------------------------------------------------------------
# the runner: strict sequential state machine
# ---------------------------------------------------------------------------
class PlaybookRunner:
    """Keeps, per (playbook, symbol), which step is armed and what has fired."""

    def __init__(self, path: str | None = None):
        self._lock = threading.RLock()
        self.path = path or os.path.join(config.DATA_DIR, "playbook_state.json")
        self.states: dict[str, dict] = {}
        self._load()
        self.last_eval: dict[str, dict] = {}

    # ---- persistence ------------------------------------------------------
    def _load(self) -> None:
        try:
            if os.path.exists(self.path):
                with open(self.path, "r", encoding="utf-8") as fh:
                    self.states = json.load(fh) or {}
        except Exception:
            self.states = {}

    def _save(self) -> None:
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self.states, fh, default=str)
            os.replace(tmp, self.path)
        except Exception:
            pass

    # ---- state helpers ----------------------------------------------------
    @staticmethod
    def key(pid: str, symbol: str) -> str:
        return f"{pid}|{symbol.upper()}"

    def reset(self, pid: str, symbol: str | None = None, reason: str = "") -> None:
        with self._lock:
            if symbol:
                st = self.states.get(self.key(pid, symbol))
                if st:
                    st.update({"step": 0, "since": 0.0, "started_at": 0.0, "side": "",
                               "trigger_low": None, "trigger_high": None, "reason": reason or "",
                               "updated_at": time.time(), "trace": []})
            else:
                for k in [k for k in self.states if k.startswith(pid + "|")]:
                    st = self.states[k]
                    st.update({"step": 0, "since": 0.0, "started_at": 0.0, "side": "",
                               "trigger_low": None, "trigger_high": None, "reason": reason or "",
                               "updated_at": time.time(), "trace": []})
            self._save()

    def state(self, pid: str, symbol: str) -> dict:
        k = self.key(pid, symbol)
        with self._lock:
            st = self.states.get(k)
            if not st:
                st = {"playbook": pid, "symbol": symbol.upper(), "step": 0, "since": 0.0,
                      "started_at": 0.0, "side": "", "trigger_low": None, "trigger_high": None,
                      "reason": "", "updated_at": time.time(), "trace": []}
                self.states[k] = st
            return st

    def snapshot(self, pid: str | None = None) -> list[dict]:
        with self._lock:
            out = []
            for k, st in self.states.items():
                if pid and not k.startswith(pid + "|"):
                    continue
                out.append(dict(st))
            return out

    # ---- the main evaluation ---------------------------------------------
    def evaluate(self, playbook: dict, symbol: str, all_data: dict[str, TFData],
                 quote: dict | None = None, session: str = "", mode: str = "strategy",
                 log: bool = True) -> dict:
        """Advance the state machine for one symbol and (maybe) return a signal.

        ``all_data`` maps timeframe → TFData for every TF the playbook needs.
        Returns a dict with ``status`` ∈ waiting | advanced | complete | reset.
        """
        pb = playbook
        steps = [s for s in (pb.get("steps") or []) if s.get("enabled", True)]
        pid = str(pb.get("id") or "strategy")
        quote = quote or {}
        bid = _nz(quote.get("bid")); ask = _nz(quote.get("ask"))
        mid = _nz(quote.get("price") or quote.get("mid") or
                  ((bid + ask) / 2.0 if bid and ask else 0.0))

        out = {"symbol": symbol, "playbook": pid, "status": "waiting", "step": 0,
               "steps_total": len(steps), "step_name": "", "detail": "", "signal": None,
               "trace": [], "side": ""}
        if not steps:
            out["detail"] = "playbook has no enabled steps"
            return out

        entry_tf = pb.get("entry_tf") or steps[-1]["tf"]
        ed = all_data.get(entry_tf) or all_data.get(steps[-1]["tf"])
        if ed is None or not ed.ok:
            out["detail"] = f"{entry_tf} candles not ready"
            return out

        with self._lock:
            st = self.state(pid, symbol)

            # ---- whole-sequence lifetime ---------------------------------
            timeout_min = int(_nz(pb.get("sequence_timeout_min"), 0))
            if (st.get("started_at") and timeout_min > 0
                    and time.time() - st["started_at"] > timeout_min * 60):
                self._reset_locked(st, reason="sequence timed out")
                out.update(status="reset", step=1,
                           step_name=(steps[0].get("name") or steps[0]["condition"]),
                           detail=f"sequence timed out after {timeout_min}m — back to step 1")
                self._journal(mode, {"event": "sequence_reset", "symbol": symbol, "playbook": pid,
                                     "reason": out["detail"]}, log)
                self._save()
                return out

            # ---- invalidation -------------------------------------------
            side = st.get("side") or ""
            if (pb.get("invalidate_break", True) and st.get("step", 0) > 0
                    and side in ("BUY", "SELL") and st.get("started_at")):
                tlow, thigh = st.get("trigger_low"), st.get("trigger_high")
                if tlow is not None and thigh is not None and ed.n:
                    broke = (ed.close[-1] < float(tlow)) if side == "BUY" \
                        else (ed.close[-1] > float(thigh))
                    if broke:
                        self._reset_locked(st, reason="setup invalidated")
                        out.update(status="reset", step=1,
                                   step_name=(steps[0].get("name") or steps[0]["condition"]),
                                   detail="setup invalidated — price closed through the trigger candle")
                        self._journal(mode, {"event": "sequence_reset", "symbol": symbol,
                                             "playbook": pid, "reason": out["detail"]}, log)
                        self._save()
                        return out

            # ---- walk the steps, in order, one at a time ------------------
            idx = int(st.get("step") or 0)
            guard = 0
            while idx < len(steps) and guard <= len(steps) + 1:
                guard += 1
                step = steps[idx]
                ok, detail, ctx = _check_step(pb, step, idx, st, all_data, symbol,
                                              mid, bid, ask, session)
                out["step"] = idx + 1
                out["step_name"] = f"[{step['tf']}] {step.get('name') or step['condition']}"
                out["detail"] = detail
                out["side"] = (ctx.direction if ctx and ctx.direction in ("BUY", "SELL") else "")

                if not ok:
                    max_bars = int(_nz(step.get("max_bars"), 0)) or int(_nz(pb.get("step_expiry_bars"), 0))
                    if ctx is not None and max_bars > 0 and ctx.since and ctx.bars_since > max_bars:
                        self._reset_locked(st, reason=f"step {idx + 1} expired")
                        out.update(status="reset", step=1,
                                   step_name=f"[{steps[0]['tf']}] {steps[0].get('name')}",
                                   detail=f"step {idx + 1} expired after {max_bars} bars — back to step 1")
                        self._journal(mode, {"event": "step_expired", "symbol": symbol, "playbook": pid,
                                             "step": idx + 1, "step_name": step.get("name"),
                                             "bars": ctx.bars_since, "why": detail}, log)
                        break
                    if st.get("step", 0) > 0 and idx == st.get("step") and ctx is not None:
                        st["bars_waited"] = ctx.bars_since
                        st["updated_at"] = time.time()
                    out["trace"].append({"step": idx + 1, "tf": step["tf"], "ok": False,
                                         "detail": detail})
                    break

                # ---- the step is satisfied → bank it and move on ----------
                d = ctx.d if ctx else all_data.get(step["tf"])
                tf_sec = TF_SECONDS.get(step["tf"], 900)
                trig_t = (float(d.time[d.i]) + tf_sec) if (d is not None and d.n) else time.time()
                if not st.get("side") and ctx is not None and ctx.direction in ("BUY", "SELL"):
                    st["side"] = ctx.direction
                if idx == 0:
                    st["started_at"] = time.time()
                    st["seq_since"] = trig_t
                    st["trigger_low"] = float(d.low[d.i])
                    st["trigger_high"] = float(d.high[d.i])
                    st["artifacts"] = {}
                st["since"] = trig_t
                st["step"] = idx + 1
                st["updated_at"] = time.time()
                if ctx is not None and ctx.artifact:
                    st.setdefault("artifacts", {})[str(idx)] = ctx.artifact
                st.setdefault("trace", []).append({"ts": time.time(), "step": idx + 1,
                                                   "tf": step["tf"], "ok": True, "detail": detail})
                st["trace"] = st["trace"][-20:]
                out["trace"].append({"step": idx + 1, "tf": step["tf"], "ok": True, "detail": detail})
                self._journal(mode, {"event": "step_passed", "symbol": symbol, "playbook": pid,
                                     "step": idx + 1, "steps_total": len(steps), "tf": step["tf"],
                                     "step_name": step.get("name"), "detail": detail}, log)
                idx += 1
                if idx >= len(steps):
                    signal = self._build_signal(pb, symbol, steps, st, all_data, quote, session)
                    self._reset_locked(st, reason="sequence completed")
                    out.update(status="complete", step=len(steps), signal=signal)
                    self._journal(mode, {"event": "sequence_complete", "symbol": symbol,
                                         "playbook": pid, "side": (signal or {}).get("side"),
                                         "entry": (signal or {}).get("entry"),
                                         "sl": (signal or {}).get("sl"),
                                         "steps": [{"tf": x["tf"], "name": x.get("name")} for x in steps]},
                                 log)
                    break
                out["status"] = "advanced"

            self._save()
            self.last_eval[self.key(pid, symbol)] = dict(out)
        return out

    # ---- internals --------------------------------------------------------
    @staticmethod
    def _reset_locked(st: dict, steps: list | None = None, reason: str = "") -> None:
        st.update({"step": 0, "since": 0.0, "started_at": 0.0, "seq_since": 0.0, "side": "",
                   "trigger_low": None, "trigger_high": None, "artifact": None,
                   "artifacts": {}, "bars_waited": 0, "reason": reason or "",
                   "updated_at": time.time(), "trace": []})

    @staticmethod
    def _journal(mode: str, entry: dict, log: bool) -> None:
        if not log:
            return
        try:
            entry = dict(entry or {})
            entry.setdefault("ts", time.time())
            entry["mode"] = mode
            config.mode_journal(mode, entry)
        except Exception:
            pass

    def _build_signal(self, pb, symbol, steps, st, all_data, quote, session) -> dict:
        entry_tf = pb.get("entry_tf") or steps[-1]["tf"]
        ed = all_data.get(entry_tf) or all_data[steps[-1]["tf"]]
        side = pb.get("direction") if pb.get("direction") in ("BUY", "SELL") else (st.get("side") or "")
        if side not in ("BUY", "SELL"):
            # last resort: infer from the final step's condition side
            last_side = (CONDITIONS.get(steps[-1]["condition"]) or {}).get("side")
            side = "BUY" if last_side == "bullish" else "SELL"
        bid, ask = _nz((quote or {}).get("bid")), _nz((quote or {}).get("ask"))
        mid = _nz((quote or {}).get("price") or ((bid + ask) / 2.0 if bid and ask else 0.0))
        entry = (ask if side == "BUY" else bid) or mid or ed.price
        sl = self.sl_price(pb, side, entry, ed, st)
        sl = float(sl)
        if side == "BUY" and sl >= entry:
            sl = entry - (ed.atr_at() or entry * 0.001) * 1.5
        if side == "SELL" and sl <= entry:
            sl = entry + (ed.atr_at() or entry * 0.001) * 1.5
        trail = [f"[{s['tf']}] {s.get('name')}" for s in steps]
        return {
            "symbol": symbol, "side": side, "entry": float(entry), "sl": sl,
            "sl_distance": abs(float(entry) - sl),
            "confidence": 100.0, "strategy": str(pb.get("id") or "strategy"),
            "strategy_label": str(pb.get("name") or "Playbook"),
            "reasons": trail, "votes": {}, "signals": [],
            "conflict": False, "session": session, "ts": time.time(),
            "meta": {"playbook": pb.get("id"), "steps_completed": len(steps),
                     "entry_tf": entry_tf, "trail": trail},
            "playbook": True, "steps_completed": len(steps),
            "atr": ed.atr_at(), "spread": max(0.0, ask - bid) if (bid and ask) else 0.0,
        }

    @staticmethod
    def sl_price(pb, side: str, entry: float, ed: TFData, st: dict) -> float:
        spec = pb.get("sl") or {}
        mode = str(spec.get("mode") or "atr").lower()
        val = _nz(spec.get("value"), 1.5)
        atr = ed.atr_at() or 0.0
        if mode == "percent":
            dist = entry * val / 100.0
        elif mode == "structure":
            look = max(3, min(ed.n, int(val) if val >= 2 else 12))
            if side == "BUY":
                dist = entry - min(ed.low[-look:])
            else:
                dist = max(ed.high[-look:]) - entry
            dist = max(dist, atr * 0.3)
        else:  # atr
            dist = atr * val
        if dist <= 0:
            dist = max(entry * 0.001, atr)
        return round(entry - dist if side == "BUY" else entry + dist, 8)


RUNNER = PlaybookRunner()


# ---------------------------------------------------------------------------
# scan a symbol universe with a playbook (used by every non-AI mode)
# ---------------------------------------------------------------------------
def scan_symbols(pb: dict, symbols: list[str], mode: str = "strategy",
                 max_symbols: int = 24, feed=None, price_fn=None,
                 session: str | None = None, log: bool = True) -> dict:
    """Run the step machine over ``symbols`` and return the completed signals."""
    pb = normalise_playbook(pb, str(pb.get("id") or mode))
    steps = [x for x in pb["steps"] if x.get("enabled", True)]
    if not steps:
        return {"ok": False, "signals": [], "traces": [], "playbook": pb,
                "message": "no enabled steps — the desk will not trade"}
    if feed is None or price_fn is None:
        from .agents import FEED, session_now
        feed = feed or FEED.candles
        price_fn = price_fn or FEED.price
        session = session or session_now()
    tfs = required_timeframes(pb)
    signals: list[dict] = []
    traces: list[dict] = []
    for sym in [x for x in symbols if x][: max(1, int(max_symbols or 24))]:
        try:
            all_data = {tf: TFData(tf, feed(sym, tf, 300)) for tf in tfs}
            px = price_fn(sym) or {}
            res = RUNNER.evaluate(pb, sym, all_data, px, session or "", mode=mode, log=log)
        except Exception as exc:                       # never let one symbol kill the scan
            traces.append({"symbol": sym, "status": "error", "detail": str(exc)[:160],
                           "step": 0, "steps_total": len(steps)})
            continue
        traces.append({k: res.get(k) for k in ("symbol", "status", "step", "steps_total",
                                               "step_name", "detail", "side")})
        if res.get("status") == "complete" and res.get("signal"):
            sig = dict(res["signal"])
            sig["mode"] = mode
            sig["confidence"] = 100.0
            signals.append(sig)
    return {"ok": True, "signals": signals, "traces": traces, "playbook": pb,
            "steps": [step_label(x) for x in steps]}


# ---------------------------------------------------------------------------
# backtest helper: replay a playbook over historical candles
# ---------------------------------------------------------------------------
def backtest(playbook: dict, symbol: str, candles_by_tf: dict[str, list[dict]],
             latest_price: float | None = None, warmup: int = 60) -> dict:
    """Walk the entry-timeframe history bar by bar through the step machine.

    ``candles_by_tf`` must contain the entry timeframe plus every timeframe the
    steps read.  A higher timeframe is only ever sliced to the bars that had
    already CLOSED at the moment of each entry-timeframe bar — no look-ahead.
    Returns the list of completed sequences (signals), which is exactly what
    the live engine would have traded.
    """
    pb = normalise_playbook(playbook)
    steps = [s for s in pb["steps"] if s.get("enabled", True)]
    if not steps:
        return {"ok": False, "error": "playbook has no enabled steps"}
    entry_tf = pb.get("entry_tf") or steps[-1]["tf"]
    base = candles_by_tf.get(entry_tf) or []
    if len(base) < warmup + 20:
        return {"ok": False, "error": f"not enough {entry_tf} candles ({len(base)})"}

    tfs = required_timeframes(pb)
    blank = {"step": 0, "since": 0.0, "started_at": 0.0, "seq_since": 0.0, "side": "",
             "trigger_low": None, "trigger_high": None, "artifacts": {}, "bars_waited": 0}
    st = dict(blank)
    trades: list[dict] = []
    n_base = len(base)

    # The history each timeframe had *closed* at time t is a prefix of that
    # timeframe's candles.  Pre-compute the epochs once and bisect to the cut
    # instead of re-scanning (and re-parsing) every candle of every timeframe
    # on every bar — that was O(n_base x SUM(n_tf)) strptime calls.
    src = {tf: (candles_by_tf.get(tf) or []) for tf in tfs}
    tf_epochs = {tf: [_epoch(c.get("time")) for c in src[tf]] for tf in tfs}
    tf_ascending = {tf: all(tf_epochs[tf][i] <= tf_epochs[tf][i + 1]
                            for i in range(len(tf_epochs[tf]) - 1)) for tf in tfs}
    tf_cache: dict = {}

    for bi in range(warmup, n_base):
        t = _epoch(base[bi].get("time"))
        all_data = {}
        for tf in tfs:
            sec = TF_SECONDS.get(tf, 900)
            ep = tf_epochs[tf]
            if tf_ascending[tf]:
                cut = bisect.bisect_right(ep, t + 1e-6 - sec)
            else:                                   # unsorted feed: keep the exact old rule
                cut = len([e for e in ep if e + sec <= t + 1e-6])
            key = (tf, cut)
            d = tf_cache.get(key)
            if d is None:
                d = TFData(tf, src[tf][:cut])
                if len(tf_cache) > 8192:
                    tf_cache.clear()
                tf_cache[key] = d
            all_data[tf] = d
        ed = all_data.get(entry_tf)
        if ed is None or not ed.ok:
            continue
        mid = float(base[bi]["close"])
        idx = int(st.get("step") or 0)
        guard = 0
        while idx < len(steps) and guard <= len(steps) + 1:
            guard += 1
            step = steps[idx]
            ok, detail, ctx = _check_step(pb, step, idx, st, all_data, symbol,
                                          mid, mid, mid, "")
            if not ok:
                max_bars = int(_nz(step.get("max_bars"), 0)) or int(_nz(pb.get("step_expiry_bars"), 0))
                if ctx is not None and max_bars > 0 and ctx.since and ctx.bars_since > max_bars:
                    st = dict(blank)
                break
            d = ctx.d
            trig_t = (float(d.time[d.i]) + TF_SECONDS.get(step["tf"], 900)) if d.n else t
            if idx == 0:
                st.update({"started_at": time.time(), "seq_since": trig_t,
                           "trigger_low": float(d.low[d.i]), "trigger_high": float(d.high[d.i]),
                           "side": ctx.direction if ctx.direction in ("BUY", "SELL") else "",
                           "artifacts": {}})
            st["since"] = trig_t
            st["step"] = idx + 1
            if ctx.artifact:
                st.setdefault("artifacts", {})[str(idx)] = ctx.artifact
            idx += 1
            if idx >= len(steps):
                sig = RUNNER._build_signal(pb, symbol, steps, st, all_data,
                                           {"bid": mid, "ask": mid, "price": mid}, "")
                trades.append({"bar": bi, "time": base[bi].get("time"),
                               "side": sig["side"], "entry": sig["entry"], "sl": sig["sl"],
                               "sl_distance": sig["sl_distance"]})
                st = dict(blank)
                break

    return {"ok": True, "signals": trades, "bars": n_base, "entry_tf": entry_tf,
            "steps": [step_label(s) for s in steps]}
