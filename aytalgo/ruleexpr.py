"""
ruleexpr — the safe little language behind Strategy Mode's "Custom condition".

The step builder ships ~65 named conditions (`aytalgo/playbook.py`).  This
module lets the trader write their OWN rule for a step instead of picking one
from the list:

    close > ema(20) and rsi(14) < 30
    cross_above(ema(9), ema(21)) and close > vwap()
    body > 0.6 * atr and close > high[1]
    low[1] < low[2] and close > ema(50) and not (rsi(14) > 70)

Design rules (this code sits in the trade-entry path, so it is deliberately
boring):

  * NO eval(), NO exec(), NO attribute access, NO imports, no names other than
    the whitelist below.  A tokenizer + recursive-descent parser over a closed
    grammar; the AST is walked by the same kind of code that walks the built-in
    conditions.
  * Anything the engine cannot read (a typo, an unknown field, an indicator
    that is not warm yet, a division by zero) raises :class:`ExprError`.  The
    caller turns that into **no trade** — never into a trade.
  * Evaluation is deterministic and pure: it reads the closed candles of one
    timeframe at bar ``i`` and nothing else.  No clock, no network, no state.

Public API
----------
    evaluate(expr, data, i=None) -> (ok: bool, detail: str)
    cheat_sheet()                -> one-line help for the dashboard
    ExprError                    -> the rule could not be read / evaluated
"""

from __future__ import annotations

import threading

from . import indicators as ind

MAX_EXPR = 300          # characters; the UI caps the input at the same length
MAX_DEPTH = 24          # guard against absurd nesting / pathological input
_CACHE_MAX = 512        # parsed rules kept in memory

# ---- whitelist advertised to the dashboard --------------------------------
FIELDS = ("open", "high", "low", "close", "body", "abs_body", "range",
          "upper_wick", "lower_wick", "hl2", "volume", "atr")

FUNCTIONS = ("ema(n)", "sma(n)", "rsi(n)", "atr(n)", "adx(n)",
             "macd_line()", "macd_signal()", "macd_hist()",
             "bb_upper()", "bb_mid()", "bb_lower()", "bb_width()",
             "stoch_k()", "stoch_d()", "vwap()",
             "cross_above(a, b)", "cross_below(a, b)",
             "abs(x)", "min(a, b)", "max(a, b)")


class ExprError(ValueError):
    """The rule could not be parsed, or could not be evaluated on this bar."""


def cheat_sheet() -> str:
    """Short reference shown under the custom-condition step (one line each)."""
    return ("\n".join([
        "Fields: " + ", ".join(FIELDS),
        "Functions: " + ", ".join(FUNCTIONS),
        "Operators: > >= < <= == != and or not + - * / ( )  ·  "
        "older candles: close[1], high[2]",
    ]))


# ---------------------------------------------------------------------------
# tokenizer
# ---------------------------------------------------------------------------
_OPS = ("<=", ">=", "==", "!=", "&&", "||", "<", ">", "+", "-", "*", "/",
        "(", ")", "[", "]", ",", "!")
_WORDS = frozenset(("and", "or", "not"))
_CMP = frozenset((">", ">=", "<", "<=", "==", "!="))


def _tokenize(src: str) -> list[tuple[str, str]]:
    toks: list[tuple[str, str]] = []
    i, n = 0, len(src)
    while i < n:
        ch = src[i]
        if ch.isspace():
            i += 1
            continue
        if ch.isdigit() or (ch == "." and i + 1 < n and src[i + 1].isdigit()):
            j = i
            while j < n and (src[j].isdigit() or src[j] == "."):
                j += 1
            # scientific notation (1e-5, 2.5E3) — floats round-trip through repr()
            if j < n and src[j] in "eE":
                k = j + 1
                if k < n and src[k] in "+-":
                    k += 1
                if k < n and src[k].isdigit():
                    while k < n and src[k].isdigit():
                        k += 1
                    j = k
            toks.append(("num", src[i:j]))
            i = j
            continue
        if ch.isalpha() or ch == "_":
            j = i
            while j < n and (src[j].isalnum() or src[j] == "_"):
                j += 1
            toks.append(("word", src[i:j].lower()))
            i = j
            continue
        for op in _OPS:
            if src.startswith(op, i):
                toks.append(("op", op))
                i += len(op)
                break
        else:
            raise ExprError(f"unexpected character {ch!r} in the rule")
    return toks


# ---------------------------------------------------------------------------
# parser — returns a tuple AST, never executes anything
# ---------------------------------------------------------------------------
class _Parser:
    def __init__(self, toks: list[tuple[str, str]]):
        self.t = toks
        self.p = 0
        self.depth = 0

    # -- helpers ------------------------------------------------------------
    def peek(self):
        return self.t[self.p] if self.p < len(self.t) else None

    def take(self):
        tok = self.peek()
        if tok is not None:
            self.p += 1
        return tok

    def hit(self, kind: str, val: str) -> bool:
        tok = self.peek()
        return tok is not None and tok[0] == kind and tok[1] == val

    def eat(self, kind: str, val: str) -> bool:
        if self.hit(kind, val):
            self.p += 1
            return True
        return False

    # -- grammar ------------------------------------------------------------
    def parse(self):
        if not self.t:
            raise ExprError("the rule is empty")
        node = self.expr()
        if self.p != len(self.t):
            raise ExprError(f"unexpected {self.t[self.p][1]!r} in the rule")
        return node

    def expr(self):
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise ExprError("the rule is nested too deeply")
        node = self.and_()
        while True:
            tok = self.peek()
            if tok and ((tok[0] == "word" and tok[1] == "or")
                        or (tok[0] == "op" and tok[1] == "||")):
                self.take()
                node = ("or", node, self.and_())
            else:
                break
        self.depth -= 1
        return node

    def and_(self):
        node = self.not_()
        while True:
            tok = self.peek()
            if tok and ((tok[0] == "word" and tok[1] == "and")
                        or (tok[0] == "op" and tok[1] == "&&")):
                self.take()
                node = ("and", node, self.not_())
            else:
                break
        return node

    def not_(self):
        tok = self.peek()
        if tok and ((tok[0] == "word" and tok[1] == "not")
                    or (tok[0] == "op" and tok[1] == "!")):
            self.take()
            return ("not", self.not_())
        return self.cmp_()

    def cmp_(self):
        left = self.add_()
        tok = self.peek()
        if tok and tok[0] == "op" and tok[1] in _CMP:
            self.take()
            return ("cmp", tok[1], left, self.add_())
        return left

    def add_(self):
        node = self.mul_()
        while True:
            tok = self.peek()
            if tok and tok[0] == "op" and tok[1] in ("+", "-"):
                self.take()
                node = ("bin", tok[1], node, self.mul_())
            else:
                break
        return node

    def mul_(self):
        node = self.unary_()
        while True:
            tok = self.peek()
            if tok and tok[0] == "op" and tok[1] in ("*", "/"):
                self.take()
                node = ("bin", tok[1], node, self.unary_())
            else:
                break
        return node

    def unary_(self):
        if self.eat("op", "-"):
            return ("neg", self.unary_())
        if self.eat("op", "+"):
            return self.unary_()
        return self.offset_()

    def offset_(self):
        node = self.atom_()
        while self.eat("op", "["):
            tok = self.take()
            if not tok or tok[0] != "num":
                raise ExprError("'[' needs a bar offset like close[1] or high[2]")
            try:
                k = int(tok[1])
            except ValueError:
                raise ExprError(f"[{tok[1]}] is not a whole number of bars")
            if not self.eat("op", "]"):
                raise ExprError("missing ']'")
            if k < 0 or k > 500:
                raise ExprError("bar offsets go from 0 (this candle) to 500")
            node = ("off", node, k)
        return node

    def atom_(self):
        tok = self.take()
        if tok is None:
            raise ExprError("the rule ends too early")
        kind, val = tok
        if kind == "num":
            try:
                return ("num", float(val))
            except ValueError:
                raise ExprError(f"{val!r} is not a number")
        if kind == "op" and val == "(":
            node = self.expr()
            if not self.eat("op", ")"):
                raise ExprError("missing ')'")
            return node
        if kind == "word":
            if val in _WORDS:
                raise ExprError(f"{val!r} is out of place in the rule")
            if self.eat("op", "("):
                args = []
                if not self.eat("op", ")"):
                    while True:
                        args.append(self.expr())
                        if self.eat("op", ","):
                            continue
                        if self.eat("op", ")"):
                            break
                        raise ExprError(f"missing ')' after {val}(")
                if len(args) > 4:
                    raise ExprError(f"{val}() takes too many arguments")
                return ("call", val, tuple(args))
            return ("field", val, 0)
        raise ExprError(f"unexpected {val!r} in the rule")


# ---------------------------------------------------------------------------
# evaluation
# ---------------------------------------------------------------------------
_CACHE: dict[str, tuple] = {}
_CACHE_LOCK = threading.Lock()


def _parse(src: str):
    node = _CACHE.get(src)
    if node is not None:
        return node
    node = _Parser(_tokenize(src)).parse()
    with _CACHE_LOCK:
        if len(_CACHE) >= _CACHE_MAX:
            _CACHE.clear()
        _CACHE[src] = node
    return node


def _n(v) -> float:
    """Number from an AST value (bools count as 1 / 0)."""
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    try:
        return float(v)
    except (TypeError, ValueError):
        raise ExprError(f"{v!r} is not a number")


def _atr(d, n: int, i: int) -> float:
    if n == 14:                      # reuse TFData's cached ATR14
        v = d.atr_at(i)
        if not v:
            raise ExprError("atr is not ready yet — not enough candles")
        return float(v)
    series = d._get(f"atr{n}", lambda: ind.atr(d.candles, n))
    v = series[i] if 0 <= i < len(series) else None
    if v is None:
        raise ExprError(f"atr({n}) is not ready yet — not enough candles")
    return float(v)


def _field(d, name: str, i: int) -> float:
    if i < 0 or i >= d.n:
        raise ExprError(f"no candle at bar {i} (need more history)")
    o, h, l, c = d.open[i], d.high[i], d.low[i], d.close[i]
    if name == "open":
        return o
    if name == "high":
        return h
    if name == "low":
        return l
    if name == "close":
        return c
    if name == "body":
        return c - o
    if name == "abs_body":
        return abs(c - o)
    if name == "range":
        return h - l
    if name == "upper_wick":
        return h - max(o, c)
    if name == "lower_wick":
        return min(o, c) - l
    if name == "hl2":
        return (h + l) / 2.0
    if name == "volume":
        try:
            return float(d.candles[i].get("volume") or 0.0)
        except (AttributeError, IndexError, TypeError):
            raise ExprError("volume is not available on this symbol")
    if name == "atr":
        return _atr(d, 14, i)
    raise ExprError(f"unknown field '{name}' — see: {', '.join(FIELDS)}")


def _adx(d, n: int, i: int) -> float:
    """ADX of period ``n`` at bar ``i`` (TFData caches the full (adx, +di, -di))."""
    a, _plus, _minus = d._get(f"adx{n}", lambda: ind.adx(d.candles, n))
    v = a[i] if 0 <= i < len(a) else None
    if v is None:
        raise ExprError(f"adx({n}) is not ready yet — not enough candles")
    return float(v)


def _series_at(d, key: str, fn, i: int, label: str):
    series = d._get(key, fn)
    v = series[i] if 0 <= i < len(series) else None
    if v is None:
        raise ExprError(f"{label} is not ready yet — not enough candles")
    return float(v)


def _call(d, name: str, argnodes: tuple, i: int):
    # -- crossings need the previous candle on both sides -------------------
    if name in ("cross_above", "cross_below"):
        if len(argnodes) != 2:
            raise ExprError(f"{name}() needs two values, e.g. {name}(ema(9), ema(21))")
        a = _n(_eval(argnodes[0], d, i))
        b = _n(_eval(argnodes[1], d, i))
        if i - 1 < 0:
            raise ExprError(f"{name}() has no previous candle yet")
        pa = _n(_eval(argnodes[0], d, i - 1))
        pb = _n(_eval(argnodes[1], d, i - 1))
        if name == "cross_above":
            return a > b and pa <= pb
        return a < b and pa >= pb

    # -- small numeric helpers ---------------------------------------------
    if name in ("abs", "min", "max"):
        vals = [_n(_eval(x, d, i)) for x in argnodes]
        if name == "abs":
            if len(vals) != 1:
                raise ExprError("abs() takes one value, e.g. abs(body)")
            return abs(vals[0])
        if len(vals) != 2:
            raise ExprError(f"{name}() takes two values, e.g. {name}(a, b)")
        return min(vals) if name == "min" else max(vals)

    # -- indicators with an optional period --------------------------------
    if name in ("ema", "sma", "rsi", "atr", "adx"):
        if len(argnodes) > 1:
            raise ExprError(f"{name}() takes one period, e.g. {name}(20)")
        n = 20 if name in ("ema", "sma") else 14
        if argnodes:
            v = _n(_eval(argnodes[0], d, i))
            if v != int(v) or v < 1 or v > 500:
                raise ExprError(f"{name}() period must be a whole number from 1 to 500")
            n = int(v)
        if name == "ema":
            val = d.ema_at(n, i)
            if val is None:
                raise ExprError(f"ema({n}) is not ready yet — not enough candles")
            return float(val)
        if name == "sma":
            return _series_at(d, f"sma{n}", lambda: ind.sma(d.close, n), i, f"sma({n})")
        if name == "rsi":
            val = d.rsi_at(n, i)
            if val is None:
                raise ExprError(f"rsi({n}) is not ready yet — not enough candles")
            return float(val)
        if name == "atr":
            return _atr(d, n, i)
        return _adx(d, n, i)

    # -- zero-argument indicator read-outs ---------------------------------
    if name in ("macd_line", "macd_signal", "macd_hist"):
        val = (d.macd_at(i) or {}).get(name.split("_")[1])
        if val is None:
            raise ExprError(f"{name}() is not ready yet — not enough candles")
        return float(val)
    if name in ("bb_upper", "bb_mid", "bb_lower", "bb_width"):
        val = (d.bb_at(i) or {}).get(name.split("_")[1])
        if val is None:
            raise ExprError(f"{name}() is not ready yet — not enough candles")
        return float(val)
    if name in ("stoch_k", "stoch_d"):
        val = (d.stoch_at(i) or {}).get(name[-1])
        if val is None:
            raise ExprError(f"{name}() is not ready yet — not enough candles")
        return float(val)
    if name == "vwap":
        val = d.vwap_at(i)
        if val is None:
            raise ExprError("vwap() is not ready yet — not enough candles")
        return float(val)

    raise ExprError(f"unknown function '{name}()' — see: {', '.join(FUNCTIONS)}")


def _eval(node, d, i: int):
    kind = node[0]
    if kind == "num":
        return node[1]
    if kind == "field":
        return _field(d, node[1], i)
    if kind == "call":
        return _call(d, node[1], node[2], i)
    if kind == "off":
        return _eval(node[1], d, i - int(node[2]))
    if kind == "neg":
        return -_n(_eval(node[1], d, i))
    if kind == "not":
        return not bool(_eval(node[1], d, i))
    if kind == "and":
        return bool(_eval(node[1], d, i)) and bool(_eval(node[2], d, i))
    if kind == "or":
        return bool(_eval(node[1], d, i)) or bool(_eval(node[2], d, i))
    if kind == "cmp":
        op = node[1]
        l = _n(_eval(node[2], d, i))
        r = _n(_eval(node[3], d, i))
        if op == ">":
            return l > r
        if op == ">=":
            return l >= r
        if op == "<":
            return l < r
        if op == "<=":
            return l <= r
        if op == "==":
            return l == r
        if op == "!=":
            return l != r
    if kind == "bin":
        op = node[1]
        l = _n(_eval(node[2], d, i))
        r = _n(_eval(node[3], d, i))
        if op == "+":
            return l + r
        if op == "-":
            return l - r
        if op == "*":
            return l * r
        if op == "/":
            if r == 0:
                raise ExprError("the rule divides by zero")
            return l / r
    raise ExprError(f"cannot evaluate {kind!r}")


def _fmt(v: float) -> str:
    return f"{v:.5f}"


# ---------------------------------------------------------------------------
# public entry point
# ---------------------------------------------------------------------------
def evaluate(expr: str, data, i: int | None = None) -> tuple[bool, str]:
    """Read ``expr`` on candle ``i`` of ``data`` (a ``playbook.TFData``).

    ``data`` only needs the attributes TFData exposes (open/high/low/close
    arrays, ``n``, ``i``, the indicator accessors and ``_get``).

    Returns ``(ok, detail)`` where ``detail`` is journal-ready text.  Raises
    :class:`ExprError` when the rule cannot be read — the caller must treat
    that as "no trade".
    """
    src = str(expr or "").strip()
    if not src:
        raise ExprError("no rule written yet")
    if len(src) > MAX_EXPR:
        raise ExprError(f"the rule is too long ({len(src)} characters, max {MAX_EXPR})")
    bar = int(getattr(data, "i", 0) if i is None else i)
    node = _parse(src)
    try:
        ok = bool(_eval(node, data, bar))
    except ExprError:
        raise
    except Exception as exc:                      # never leak a raw traceback
        raise ExprError(f"{type(exc).__name__}: {exc}")

    if node[0] == "cmp":
        try:
            l = _n(_eval(node[2], data, bar))
            r = _n(_eval(node[3], data, bar))
            return ok, f"custom rule {'TRUE' if ok else 'FALSE'}: {_fmt(l)} {node[1]} {_fmt(r)}"
        except ExprError:
            pass
    return ok, f"custom rule {'TRUE' if ok else 'FALSE'}: {src[:90]}"
