#!/usr/bin/env python3
"""
smoke_agent_o.py — live end-to-end probe of Agent O's brain.

    python3 tests/smoke_agent_o.py [SYMBOL] [PERSONA] [--execute]

Connects to MetaTrader 5 (MCP), reads the multi-timeframe chart of SYMBOL,
renders the exact prompt Agent O sends to the LLM, asks the model for a
decision, validates it through the house rules and (with --execute) sends it
to the broker.  Nothing here is mocked.
"""
from __future__ import annotations

import json
import os
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from aytalgo import config, llm, symbols  # noqa: E402
from aytalgo.agento import AGENT_O, PERSONAS  # noqa: E402
from aytalgo.mt5link import LINK  # noqa: E402


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    execute = "--execute" in sys.argv
    symbol = args[0] if args else "Volatility 75 Index"
    persona_key = args[1] if len(args) > 1 else "scalper"
    s = config.settings()

    print("== connecting ==")
    st = LINK.connect(mode="auto")
    print("  link:", st.get("mode"), "connected:", st.get("connected"), st.get("error", "")[:120])
    if not st.get("connected"):
        return 2
    acc = LINK.account()
    print(f"  account: balance {acc.get('balance')} equity {acc.get('equity')} "
          f"free margin {acc.get('free_margin')} leverage {acc.get('leverage')}")

    persona = PERSONAS[persona_key]
    print(f"\n== reading the chart: {symbol} as {persona['label']} "
          f"({persona['entry_tf']}/{persona['confirm_tf']}/{persona['context_tf']}) ==")
    t0 = time.time()
    ctx = AGENT_O.read_chart(symbol, persona)
    if not ctx:
        print("  !! could not read the chart (no candles / no tick)")
        return 3
    print(f"  read in {time.time() - t0:.2f}s · bid {ctx['bid']} ask {ctx['ask']} spread {ctx['spread']} "
          f"· ATR({persona['entry_tf']}) {ctx['atr']:.6g} · min stop {ctx['min_stop']:.6g}")
    quant = AGENT_O._quant_view(ctx, s)
    system, user = AGENT_O.build_prompt(ctx, persona, s, quant)
    print("\n---- SYSTEM PROMPT ----")
    print(system)
    print("\n---- USER PROMPT ----")
    print(user)

    ok, why = AGENT_O.prefilter(ctx, persona)
    print(f"\nprefilter: {'PASS' if ok else 'BLOCKED ' + why}")

    print("\n== asking the brain ==")
    print("  brain:", AGENT_O.brain_info(s))
    t1 = time.time()
    raw = AGENT_O.llm_decide(ctx, persona, s, quant)
    print(f"  llm round-trip {time.time() - t1:.2f}s")
    if raw is None:
        print("  no LLM reply — falling back to the quant brain")
        raw = AGENT_O.quant_decide(ctx, persona, s, quant)
        source = "quant"
    else:
        source = "llm"
    print("  RAW DECISION:")
    print("  " + json.dumps(raw, indent=2, default=str).replace("\n", "\n  "))

    plan = AGENT_O.validate(raw, ctx, persona, s, source)
    print("\n== validation ==")
    print("  " + json.dumps(plan, indent=2, default=str).replace("\n", "\n  "))
    if not plan.get("ok"):
        print("\n  → Agent O WAITS:", plan.get("reason"))
        return 0

    plan["symbol"] = symbol
    plan = AGENT_O.size_plan(plan, ctx, persona, s)
    print("\n== sizing (broker spec) ==")
    print("  " + json.dumps(plan.get("sizing"), indent=2, default=str).replace("\n", "\n  "))
    okg, whyg = AGENT_O.guard(plan, s)
    print(f"  guard: {'PASS' if okg else 'BLOCKED ' + whyg}")
    if not execute:
        print("\n(dry run — pass --execute to send this to the broker)")
        return 0
    if not okg:
        return 0
    print("\n== executing ==")
    res = AGENT_O.execute(plan, s, persona)
    print("  " + json.dumps(res, indent=2, default=str).replace("\n", "\n  "))
    return 0


if __name__ == "__main__":
    sys.exit(main())
