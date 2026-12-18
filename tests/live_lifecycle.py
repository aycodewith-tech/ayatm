#!/usr/bin/env python3
"""
live_lifecycle.py — prove the whole Agent O order lifecycle on the DEMO account.

    python3 tests/live_lifecycle.py ["Symbol"] [persona] [--paper]

Steps (all real, nothing mocked):
  1. connect to MetaTrader 5 through the MCP server
  2. let Agent O read the chart and ask the LLM for a decision
  3. execute the order (market order + SL + TP) on the broker
  4. verify the position exists on the broker and is tracked by the desk
  5. let the AI review the open trade (HOLD / TIGHTEN / CLOSE)
  6. run the deterministic management pass (break-even / trailing / time stop)
  7. close the trade and verify it is gone from the broker
"""
from __future__ import annotations

import json
import os
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from aytalgo import config, symbols  # noqa: E402
from aytalgo.agento import AGENT_O, PERSONAS  # noqa: E402
from aytalgo.mt5link import LINK  # noqa: E402
from aytalgo.store import STORE  # noqa: E402


def j(x):
    return json.dumps(x, indent=2, default=str)


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    paper = "--paper" in sys.argv
    symbol = args[0] if args else "Volatility 75 Index"
    pkey = args[1] if len(args) > 1 else "intraday"

    config.patch_settings({"agent_o": {"paper": paper, "persona": pkey, "min_conviction": 50}})
    s = config.settings()
    print(f"== connect ==")
    st = LINK.connect(mode="auto")
    print("  ", st.get("mode"), st.get("connected"), str(st.get("error"))[:100])
    if not st.get("connected"):
        return 2
    acc = LINK.account()
    print("  account:", {k: acc.get(k) for k in ("balance", "equity", "free_margin", "leverage", "currency")})
    print("  paper mode:", paper, "| persona:", pkey)

    persona = PERSONAS[pkey]
    print(f"\n== 1. read + think: {symbol} ==")
    ctx = AGENT_O.read_chart(symbol, persona)
    quant = AGENT_O._quant_view(ctx, s)
    raw = AGENT_O.llm_decide(ctx, persona, s, quant)
    source = "llm"
    if raw is None:
        raw = AGENT_O.quant_decide(ctx, persona, s, quant)
        source = "quant"
    print("  raw:", j({k: raw.get(k) for k in ("decision", "conviction", "entry", "stop_loss", "take_profit", "thesis", "analysis")}) if raw else None)
    if raw is None:
        print("  no decision available"); return 3
    # for the lifecycle test, if the model wants to wait, force the ensemble view
    if str(raw.get("decision", "")).upper() not in ("BUY", "SELL"):
        print("  model says WAIT → using the quant brain's view for this lifecycle test")
        raw = AGENT_O.quant_decide(ctx, persona, s, quant) or raw
        source = "quant"
    plan = AGENT_O.validate(raw, ctx, persona, s, source)
    if not plan.get("ok"):
        print("  validation refused:", plan.get("reason"))
        return 4
    plan["symbol"] = symbol
    plan = AGENT_O.size_plan(plan, ctx, persona, s)
    ok, why = AGENT_O.guard(plan, s)
    print("  plan:", j({k: plan.get(k) for k in ("side", "entry", "sl", "tp", "rr", "conviction", "volume", "risk_amount", "margin_estimate")}))
    print("  guard:", ok, why)
    if not ok:
        return 5

    print("\n== 2. execute ==")
    res = AGENT_O.execute(plan, s, persona)
    print("  ", j({k: res.get(k) for k in ("ok", "message", "trade_id", "position_id", "paper", "verified_on_broker")}))
    if not res.get("ok"):
        return 6
    tid = res.get("trade_id")
    pid = res.get("position_id")
    time.sleep(1.5)

    print("\n== 3. verify on the broker ==")
    live = LINK.positions()
    mine = [p for p in live if pid and int(p.get("id") or 0) == int(pid)]
    print("  broker position:", j(mine) if mine else "NOT FOUND")
    desk = [t for t in STORE.open_trades() if t.get("id") == tid]
    print("  desk trade:", j({k: desk[0].get(k) for k in ("id", "symbol", "side", "volume", "entry", "sl", "tp", "paper", "owner", "persona", "broker_position_id")}) if desk else "NOT FOUND")

    print("\n== 4. deterministic management pass ==")
    print("  ", AGENT_O.manage_pass(s))
    print("  trade after pass:", j({k: STORE.open_trades()[0].get(k) for k in ("r_now", "pnl", "peak_r", "sl", "be_moved")}) if STORE.open_trades() else "closed")

    print("\n== 5. AI review of the open trade ==")
    t = [x for x in STORE.open_trades() if x.get("id") == tid]
    if t:
        rec = AGENT_O.ai_review(t[0], s, persona)
        print("  review:", j(rec))
        again = [x for x in STORE.open_trades() if x.get("id") == tid]
        print("  still open:", bool(again))
    else:
        print("  trade already closed by management pass")

    print("\n== 6. close the trade ==")
    still = [x for x in STORE.open_trades() if x.get("id") == tid]
    if still:
        print("  ", AGENT_O.close_trade(tid))
    time.sleep(1.0)
    live2 = LINK.positions()
    print("  broker still has it:", any(pid and int(p.get("id") or 0) == int(pid) for p in live2))
    closed = [t for t in STORE.closed_trades() if t.get("id") == tid]
    print("  desk closed trade:", j({k: closed[0].get(k) for k in ("id", "status", "pnl", "exit", "close_reason", "r_multiple")}) if closed else "NOT CLOSED")
    print("\n== 7. Agent O stats ==")
    print(j(AGENT_O.stats()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
