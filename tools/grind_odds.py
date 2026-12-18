#!/usr/bin/env python3
"""
grind_odds.py — honest odds for a Grind Mode configuration (AYT ATM 2.2.0).

Grind Mode does not predict anything: it applies a fixed stake, a fixed R:R and
two hard stops (profit target, loss limit).  Whether that ends green is pure
arithmetic of three numbers you choose:

    win rate  (p)   — how often the strategy's target is hit before its stop
    reward    (R:R) — grind.target_rr
    stake     (f)   — grind.risk_per_trade_pct x aggression multiplier

This script Monte-Carlos the equity path of one grind run: each trade wins
+R x stake or loses 1R x stake, risk is a % of *current* equity when
grind.compound is on (a fixed stake off the start equity when it is off), and
the run stops at the first of: equity >= start x (1 + target%) or
equity <= start x (1 - loss_limit%), or after `max_trades`.

    python3 tools/grind_odds.py                          # the shipped table
    python3 tools/grind_odds.py --win 0.45 --rr 1.5 --risk 1.5 --agg 5 \
                                --target 10 --loss 5 --compound 1
    python3 tools/grind_odds.py --scan                   # sweep win rates

No network, no MT5, no dependency outside the standard library.
"""
from __future__ import annotations

import argparse
import random

AGGRESSION = {1: 0.5, 2: 0.7, 3: 0.85, 4: 1.0, 5: 1.15, 6: 1.35, 7: 1.6,
              8: 1.9, 9: 2.3, 10: 2.8}


def simulate(win_rate: float, rr: float, risk_pct: float, aggression: int = 5,
             target_pct: float = 10.0, loss_limit_pct: float = 5.0,
             compound: bool = True, max_trades: int = 200, runs: int = 20000,
             seed: int = 7) -> dict:
    rnd = random.Random(seed)
    stake0 = risk_pct * AGGRESSION.get(max(1, min(10, int(aggression))), 1.0)
    hits = blown = timed_out = 0
    trades_used = []
    peak_gains = []
    for _ in range(runs):
        equity = 100.0            # index units: start = 100
        start = 100.0
        peak = start
        hi = start * (1 + target_pct / 100.0)
        lo = start * (1 - loss_limit_pct / 100.0)
        base = start
        n = 0
        while n < max_trades:
            frac = (stake0 / 100.0) if compound else (stake0 / 100.0) * (base / equity)
            stake = equity * frac
            n += 1
            if rnd.random() < win_rate:
                equity += stake * rr
            else:
                equity -= stake
            peak = max(peak, equity)
            if equity >= hi:
                hits += 1
                break
            if equity <= lo:
                blown += 1
                break
        else:
            timed_out += 1
        trades_used.append(n)
        peak_gains.append((peak - start) / start * 100.0)
    trades_used.sort()
    peak_gains.sort()
    return {
        "runs": runs, "stake_pct": round(stake0, 3),
        "p_target_first": round(100.0 * hits / runs, 1),
        "p_loss_limit_first": round(100.0 * blown / runs, 1),
        "p_neither": round(100.0 * timed_out / runs, 1),
        "median_trades": trades_used[len(trades_used) // 2],
        "median_peak_gain_pct": round(peak_gains[len(peak_gains) // 2], 2),
        "worst_peak_gain_pct": round(peak_gains[0], 2),
    }


def breakeven_win_rate(rr: float, cost_r: float = 0.0) -> float:
    """Win rate needed to break even at this R:R (before costs)."""
    rr = rr - cost_r
    return 100.0 / (1.0 + rr) if rr > 0 else 100.0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--win", type=float, default=0.45, help="win rate 0..1")
    ap.add_argument("--rr", type=float, default=1.5, help="reward:risk (grind.target_rr)")
    ap.add_argument("--risk", type=float, default=1.5, help="grind.risk_per_trade_pct")
    ap.add_argument("--agg", type=int, default=5, help="grind.aggression 1..10")
    ap.add_argument("--target", type=float, default=10.0, help="profit target %% of equity")
    ap.add_argument("--loss", type=float, default=5.0, help="daily loss limit %%")
    ap.add_argument("--compound", type=int, default=1, help="1 = compound, 0 = fixed stake")
    ap.add_argument("--trades", type=int, default=200, help="max trades in the run")
    ap.add_argument("--runs", type=int, default=20000)
    ap.add_argument("--scan", action="store_true",
                    help="sweep win rates 35..60%% for the current settings")
    args = ap.parse_args()

    print(f"reward {args.rr}R · stake {args.risk}% x agg {args.agg} · "
          f"target +{args.target}% · loss limit -{args.loss}% · "
          f"{'compound' if args.compound else 'fixed stake'}")
    print(f"break-even win rate at {args.rr}R = {breakeven_win_rate(args.rr):.1f}% (before spread)")
    print()
    if args.scan:
        print(f"{'win%':>6} {'edge?':>6} {'P(target)':>10} {'P(stop)':>9} {'P(neither)':>11} "
              f"{'med.trades':>11} {'med.peak':>9}")
        for w in (0.35, 0.40, 0.45, 0.50, 0.55, 0.60):
            r = simulate(w, args.rr, args.risk, args.agg, args.target, args.loss,
                         bool(args.compound), args.trades, args.runs)
            edge = "yes" if (w * args.rr - (1 - w)) > 0 else "no"
            print(f"{w*100:6.0f} {edge:>6} {r['p_target_first']:9.1f}% {r['p_loss_limit_first']:8.1f}% "
                  f"{r['p_neither']:10.1f}% {r['median_trades']:11d} {r['median_peak_gain_pct']:8.2f}%")
        return
    r = simulate(args.win, args.rr, args.risk, args.agg, args.target, args.loss,
                 bool(args.compound), args.trades, args.runs)
    for k, v in r.items():
        print(f"  {k:24s} {v}")


if __name__ == "__main__":
    main()
