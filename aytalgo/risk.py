"""
risk.py — position sizing, exposure maths and the hard guard rails.

Nothing here talks to the broker for sizing: it only needs prices.
Formula (works for every instrument class):
    risk_per_lot = sl_distance_in_price * value_per_price_unit_per_lot
    volume       = risk_amount / risk_per_lot
"""
from __future__ import annotations

import math
import time

from . import symbols as _symbols

# value of a 1.0 price move per 1.00 lot, in account currency (USD)
UNIT_VALUE_HINTS = {
    "XAUUSD": 100.0, "XAGUSD": 5000.0, "XPTUSD": 100.0, "XPDUSD": 100.0,
    "BTCUSD": 1.0, "ETHUSD": 1.0, "XRPUSD": 1.0, "LTCUSD": 1.0, "SOLUSD": 1.0, "ADAUSD": 1.0,
    "US30": 1.0, "US500": 1.0, "USTEC": 1.0, "NAS100": 1.0, "SPX500": 1.0, "GER40": 1.0,
    "UK100": 1.0, "JP225": 1.0, "USOIL": 1000.0, "UKOIL": 1000.0, "XNGUSD": 1000.0,
}
SYNTHETIC_PREFIXES = ("VOLATILITY", "VOL", "BOOM", "CRASH", "STEP", "JUMP", "RANGE BREAK",
                      "DRIFT SWITCH", "SKEW STEP", "MULTIPLIER", "PAIN", "DEX", "DRI")
FX_MAJORS_QUOTE_USD = ("EURUSD", "GBPUSD", "AUDUSD", "NZDUSD", "USDJPY", "USDCHF", "USDCAD")


def pip_size(price: float) -> float:
    if price <= 0:
        return 0.0001
    if price > 500:
        return 0.01
    if price > 50:
        return 0.01
    if price > 5:
        return 0.001
    return 0.0001


def unit_value(symbol: str, price: float, quote_usd_rate: float | None = None) -> float:
    """Value (account ccy) of a 1.0 price-unit move for 1.00 lot.

    Prefers the broker's own contract specification (order_calc_profit on the
    live terminal) and only falls back to heuristics for unknown symbols.
    """
    try:
        spec = _symbols.CATALOG.spec(symbol)
    except Exception:
        spec = None
    if spec and spec.get("known") and spec.get("value_per_unit"):
        return float(spec["value_per_unit"])
    s = (symbol or "").upper()
    if s in UNIT_VALUE_HINTS:
        return UNIT_VALUE_HINTS[s]
    for p in SYNTHETIC_PREFIXES:
        if s.startswith(p):
            return 1.0
    # metals / crypto caught by prefix
    if s.startswith("XAU"):
        return 100.0
    if s.startswith("XAG"):
        return 5000.0
    if s.startswith("BTC"):
        return 1.0
    if s.startswith("ETH"):
        return 1.0
    # 6-char FX pair
    if len(s) == 6 and s.isalpha():
        quote = s[3:]
        if quote == "USD":
            return 100000.0
        rate = quote_usd_rate if quote_usd_rate else None
        if rate:
            return 100000.0 / rate if rate > 0 else 100000.0
        # fall back to typical rates
        table = {"JPY": 149.5, "CHF": 0.882, "CAD": 1.362, "GBP": 1.265, "EUR": 1.072,
                 "AUD": 0.658, "NZD": 0.612}
        r = table.get(quote, 1.0)
        return 100000.0 / r
    return 1.0


def round_volume(volume: float, step: float = 0.01, min_lot: float = 0.01, max_lot: float = 200.0) -> float:
    if step <= 0:
        step = 0.01
    v = math.floor(volume / step) * step
    v = round(v, 8)
    if v < min_lot:
        v = min_lot
    if v > max_lot:
        v = max_lot
    # clean float noise
    return float(f"{v:.4f}".rstrip("0").rstrip(".") or "0")


def lots_for_risk(risk_amount: float, sl_distance: float, value_per_unit: float,
                  step: float = 0.01, min_lot: float = 0.01, max_lot: float = 200.0) -> float:
    if sl_distance <= 0 or value_per_unit <= 0 or risk_amount <= 0:
        return 0.0
    raw = risk_amount / (sl_distance * value_per_unit)
    return round_volume(raw, step, min_lot, max_lot)


def margin_required(volume: float, price: float, value_per_unit: float, leverage: int) -> float:
    if leverage <= 0:
        leverage = 100
    return volume * value_per_unit * price / float(leverage)


def r_multiple(entry: float, sl: float, price: float, side: str) -> float:
    risk = abs(entry - sl)
    if risk <= 0:
        return 0.0
    moved = (price - entry) if side.upper() == "BUY" else (entry - price)
    return moved / risk


def aggression_multiplier(aggression: int) -> float:
    """Grind Mode: 1 (conservative) .. 10 (max aggression). Capped, non-linear."""
    a = max(1, min(10, int(aggression or 5)))
    table = {1: 0.5, 2: 0.7, 3: 0.85, 4: 1.0, 5: 1.15, 6: 1.35, 7: 1.6,
             8: 1.9, 9: 2.3, 10: 2.8}
    return table.get(a, 1.0)


def trade_geometry(entry: float, sl: float, side: str, tp_rr: float) -> dict:
    """Compute TP price + R:R from an entry/SL pair."""
    risk = abs(entry - sl)
    if risk <= 0:
        return {"tp": entry, "rr": 0.0, "risk": 0.0}
    tp = entry + risk * tp_rr if side.upper() == "BUY" else entry - risk * tp_rr
    return {"tp": tp, "rr": tp_rr, "risk": risk}


def validate_signal(sig: dict, account: dict, positions: list[dict], risk_cfg: dict,
                    daily_loss_pct: float = 0.0, drawdown_pct: float = 0.0,
                    spread: float = 0.0, atr: float = 0.0) -> dict:
    """Hard guard rails the Supervisor enforces before an order is allowed."""
    reasons, warn = [], []
    ok = True
    equity = float(account.get("equity") or 0.0)
    free_margin = float(account.get("free_margin") or equity)

    min_rr = float(risk_cfg.get("min_rr") or 1.5)
    rr = float(sig.get("rr") or 0.0)
    if rr < min_rr:
        ok = False
        reasons.append(f"R:R {rr:.2f} below the minimum {min_rr:.2f}")

    if daily_loss_pct >= float(risk_cfg.get("max_daily_loss_pct") or 3.0):
        ok = False
        reasons.append(f"Daily loss limit hit ({daily_loss_pct:.2f}% >= {risk_cfg.get('max_daily_loss_pct')}%) — trading halted")
    if drawdown_pct >= float(risk_cfg.get("max_drawdown_pct") or 8.0):
        ok = False
        reasons.append(f"Max drawdown breached ({drawdown_pct:.2f}% >= {risk_cfg.get('max_drawdown_pct')}%) — trading halted")

    max_open = int(risk_cfg.get("max_open_trades") or 3)
    if len(positions) >= max_open:
        ok = False
        reasons.append(f"Max open trades reached ({len(positions)}/{max_open})")

    per_sym = int(risk_cfg.get("max_positions_per_symbol") or 1)
    same = [p for p in positions if str(p.get("symbol", "")).upper() == sig.get("symbol", "").upper()]
    if len(same) >= per_sym:
        ok = False
        reasons.append(f"Already {len(same)} position(s) on {sig.get('symbol')} (max {per_sym})")

    if spread and atr and spread / atr > float(risk_cfg.get("max_spread_multiple") or 0.45):
        ok = False
        reasons.append(f"Spread {spread:.5f} is {spread / atr:.2f}x ATR — too expensive to enter")

    if float(sig.get("margin_estimate") or 0) > free_margin * (1.0 - float(risk_cfg.get("margin_buffer_pct") or 25.0) / 100.0):
        ok = False
        reasons.append("Not enough free margin (risk buffer)")

    return {"approved": ok, "reasons": reasons, "warnings": warn}


class DailyTracker:
    """Tracks the day's opening equity so loss limits are real, not guessed."""

    def __init__(self):
        self.day = time.strftime("%Y-%m-%d")
        self.start_equity = None
        self.peak_equity = None

    def roll(self, equity: float) -> None:
        today = time.strftime("%Y-%m-%d")
        if self.day != today or self.start_equity is None:
            self.day = today
            self.start_equity = equity
            self.peak_equity = equity
        self.peak_equity = max(self.peak_equity or equity, equity)

    def loss_pct(self, equity: float) -> float:
        if not self.start_equity:
            return 0.0
        return max(0.0, (self.start_equity - equity) / self.start_equity * 100.0)

    def drawdown_pct(self, equity: float) -> float:
        if not self.peak_equity:
            return 0.0
        return max(0.0, (self.peak_equity - equity) / self.peak_equity * 100.0)

    def state(self, equity: float) -> dict:
        self.roll(equity)
        return {"day": self.day, "start_equity": self.start_equity, "peak_equity": self.peak_equity,
                "daily_loss_pct": round(self.loss_pct(equity), 3),
                "drawdown_pct": round(self.drawdown_pct(equity), 3)}


# ---------------------------------------------------------------------------
# broker-spec position sizing  (used by Agent O and by the Risk Manager when a
# live spec is available)
# ---------------------------------------------------------------------------
def spec_of(symbol: str) -> dict:
    return _symbols.CATALOG.spec(symbol)


def min_stop_distance(symbol: str, price: float, spec: dict | None = None,
                      include_spread: bool = True) -> float:
    """Smallest SL/TP distance the broker will accept, in price units.

    The terminal measures the stop against the *current* price (the opposite
    side of the spread: bid for a BUY stop, ask for a SELL stop), so the spread
    has to be added on top of the broker's stops level — otherwise Deriv rejects
    the request with "Invalid stops" even though the distance looked fine.
    """
    spec = spec or spec_of(symbol)
    broker_min = float(spec.get("min_stop") or 0.0)
    point = float(spec.get("point") or 0.0)
    spread = spread_cost(symbol, price, spec) if include_spread else 0.0
    if broker_min <= 0:
        return max(point * 20, 0.0) + spread
    return max(broker_min * 1.10, broker_min + point * 2) + spread


def spread_cost(symbol: str, price: float, spec: dict | None = None) -> float:
    """Current spread in price units estimated from the spec (points × point)."""
    spec = spec or spec_of(symbol)
    pts = float(spec.get("spread_points") or 0.0)
    return pts * float(spec.get("point") or 0.0)


def size_by_spec(symbol: str, entry: float, sl: float, risk_amount: float,
                 spec: dict | None = None, max_overshoot: float = 2.5,
                 leverage: int = 0, free_margin: float | None = None,
                 margin_buffer_pct: float = 25.0) -> dict:
    """Size a trade from the broker's real contract specification.

    Returns a dict with the final volume, the risk it really carries and a
    plain-English reason when the trade cannot be sized safely.
    """
    from .mt5link import round_volume  # local import: avoids a cycle at import time

    spec = spec or spec_of(symbol)
    vpu = float(spec.get("value_per_unit") or 1.0)
    step = float(spec.get("vol_step") or 0.01)
    vmin = float(spec.get("vol_min") or 0.01)
    vmax = float(spec.get("vol_max") or 100.0)
    digits = int(spec.get("digits") or 2)
    out = {"symbol": symbol, "volume": 0.0, "risk_amount": 0.0, "requested_risk": round(risk_amount, 2),
           "value_per_unit": vpu, "risk_per_lot": 0.0, "min_lot": vmin, "lot_step": step,
           "max_lot": vmax, "digits": digits, "ok": False, "reason": "", "overshoot": 1.0}

    sl_dist = abs(float(entry) - float(sl))
    if sl_dist <= 0 or risk_amount <= 0:
        out["reason"] = "invalid stop distance or risk budget"
        return out
    out["sl_distance"] = round(sl_dist, digits + 2)
    out["risk_per_lot"] = round(sl_dist * vpu, 4)

    raw = risk_amount / (sl_dist * vpu)
    vol = round_volume(symbol, raw, strict=True, max_overshoot=max_overshoot)
    if vol <= 0:
        out["reason"] = (f"a {vmin} lot minimum on {symbol} risks "
                         f"${vmin * sl_dist * vpu:,.2f} at this stop — more than the "
                         f"${risk_amount:,.2f} budget allows (widen the account risk or skip)")
        return out

    # margin sanity
    margin = vpu * float(entry) * vol / max(1, int(leverage or 1))
    if free_margin is not None and margin > free_margin * (1.0 - margin_buffer_pct / 100.0):
        affordable = (free_margin * (1.0 - margin_buffer_pct / 100.0)) / max(1e-9, vpu * float(entry) / max(1, int(leverage or 1)))
        vol2 = round_volume(symbol, affordable, strict=True)
        if vol2 <= 0:
            out["reason"] = f"not enough free margin (${free_margin:,.2f}) for the smallest lot"
            return out
        out["margin_capped"] = True
        vol = vol2
        margin = vpu * float(entry) * vol / max(1, int(leverage or 1))

    actual_risk = sl_dist * vpu * vol
    out.update({"volume": vol, "risk_amount": round(actual_risk, 4),
                "margin_estimate": round(margin, 2), "ok": True,
                "overshoot": round(actual_risk / risk_amount, 3) if risk_amount else 0.0,
                "raw_volume": round(raw, 6)})
    return out


def geometry_from_spec(symbol: str, side: str, entry: float, sl: float,
                       spec: dict | None = None) -> dict:
    """Validate / round an SL against the broker's minimum stop distance."""
    spec = spec or spec_of(symbol)
    side = side.upper()
    entry = float(entry)
    sl = float(sl)
    digits = int(spec.get("digits") or 2)
    min_d = min_stop_distance(symbol, entry, spec)
    dist = abs(entry - sl)
    widened = False
    if dist < min_d:
        dist = min_d
        widened = True
    sl = entry - dist if side == "BUY" else entry + dist
    return {"sl": round(sl, digits), "sl_distance": dist, "widened_to_broker_min": widened,
            "min_stop_distance": round(min_d, digits + 2), "digits": digits}


def tp_from_rr(side: str, entry: float, sl: float, rr: float, digits: int = 2) -> float:
    risk = abs(float(entry) - float(sl))
    tp = float(entry) + risk * rr if side.upper() == "BUY" else float(entry) - risk * rr
    return round(tp, digits)
