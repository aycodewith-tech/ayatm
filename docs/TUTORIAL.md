# AYT ATM — The Complete Operator's Manual

> ## ⚠ 2.3.0 supersedes parts of this manual
>
> This manual was written against **2.0.0** and is still the right guide to the desk's
> internals — indicators, sizing, the LLM router, Agent O's chart reading, the Risk
> Manager and the Supervisor are all unchanged.
>
> **What changed in 2.3.0 — read `UPGRADE_2.3.0.md` before using these sections:**
>
> * **§6.1 Auto Mode is REMOVED.** `auto` is no longer an engine mode; `ENGINE.start("auto")`
>   is refused. The dashboard pane that hosted the watchlist is now **📈 Market Watch**.
> * **Strategy Mode is a step builder**, not a plain-English prompt: you add ordered entry
>   steps (timeframe · condition · parameters), and the desk only trades when **every** step
>   is satisfied, in order. See `UPGRADE_2.3.0.md` §1.
> * **Agent Mode** (was Agent O) asks a few questions, curates several strategies and lets
>   you pick **one** — that one becomes the hard gate. See §2.
> * **Grind Mode** ships **20 strategies you can back-test** before choosing. See §3.
> * **MetaTrader 5 on Windows** is now found properly (registry, `origin.txt`, all drives,
>   broker-named folders, `terminal.exe` **and** `terminal64.exe`). See §4.
> * Each mode now has **its own risk block and its own journal**.
>
> Sections below that describe the old shared ensemble / Auto Mode describe **2.0–2.2**
> behaviour and are kept for reference only.

**How the machine really works, and how to run it like a professional desk.**

> Written for the build installed in `/Users/aacellular/Downloads/AYT ATM`
> (version 2.0.0, macOS, MetaTrader 5 via Wine + the `metatrader-mcp-server` bridge,
> Deriv account `5856944` on **Deriv-Demo**, LLM provider: **DeepSeek**).
> Every number, setting name, rule and file path in this guide was read from the
> actual source code and from your live account on 18 Dec 2026.

---

## Table of Contents

**Part 0 — Read this first**
- [0.1 The 60-second version](#01-the-60-second-version)
- [0.2 The honesty clause (what no software can do)](#02-the-honesty-clause-what-no-software-can-do)
- [0.3 The mental model: you are the fund manager, Agent O is the trader](#03-the-mental-model-you-are-the-fund-manager-agent-o-is-the-trader)

**Part 1 — How AYT ATM really works**
- [1.1 The architecture, layer by layer](#11-the-architecture-layer-by-layer)
- [1.2 What a "chart read" actually contains](#12-what-a-chart-read-actually-contains)
- [1.3 The broker-spec engine — why synthetics work now](#13-the-broker-spec-engine--why-synthetics-work-now)
- [1.4 The two brains: LLM and quant ensemble](#14-the-two-brains-llm-and-quant-ensemble)
- [1.5 The decision contract (what the AI must return)](#15-the-decision-contract-what-the-ai-must-return)
- [1.6 The house rules — ten ways the AI gets told "no"](#16-the-house-rules--ten-ways-the-ai-gets-told-no)
- [1.7 Execution: placing, verifying, repairing, closing](#17-execution-placing-verifying-repairing-closing)
- [1.8 Position management: break-even, trail, time stop, AI review](#18-position-management-break-even-trail-time-stop-ai-review)
- [1.9 The risk governor](#19-the-risk-governor)
- [1.10 Where everything is written (the evidence trail)](#110-where-everything-is-written-the-evidence-trail)

**Part 2 — Install, run, connect**
- [2.1 Launching](#21-launching)
- [2.2 Connecting to MetaTrader 5](#22-connecting-to-metatrader-5)
- [2.3 Prove you are on DEMO before you arm anything](#23-prove-you-are-on-demo-before-you-arm-anything)
- [2.4 Only one instance at a time](#24-only-one-instance-at-a-time)
- [2.5 Wiring the LLM](#25-wiring-the-llm)

**Part 3 — The watchlist: every asset your broker lists**
- [3.1 Using the broker browser](#31-using-the-broker-browser)
- [3.2 Reading a contract-spec row](#32-reading-a-contract-spec-row)
- [3.3 Your 730 symbols, class by class](#33-your-730-symbols-class-by-class)
- [3.4 Which synthetics actually suit an AI trader](#34-which-synthetics-actually-suit-an-ai-trader)
- [3.5 Watchlist recipes](#35-watchlist-recipes)

**Part 4 — Agent O, the AI trader**
- [4.1 What Agent O is (and why it is not a bot)](#41-what-agent-o-is-and-why-it-is-not-a-bot)
- [4.2 The four personas, field by field](#42-the-four-personas-field-by-field)
- [4.3 When to use which persona](#43-when-to-use-which-persona)
- [4.4 Every Agent O setting explained](#44-every-agent-o-setting-explained)
- [4.5 Writing a mandate the model can actually execute](#45-writing-a-mandate-the-model-can-actually-execute)
- [4.6 Reading the AI decision diary](#46-reading-the-ai-decision-diary)
- [4.7 The open positions panel and AI position review](#47-the-open-positions-panel-and-ai-position-review)
- [4.8 Fast vs deep mind, model choice, temperature, cost](#48-fast-vs-deep-mind-model-choice-temperature-cost)
- [4.9 Paper vs live](#49-paper-vs-live)
- [4.10 The operating routine](#410-the-operating-routine)

**Part 5 — Strategy Mode: make the desk trade your playbook**
- [5.1 From plain English to machine rules](#51-from-plain-english-to-machine-rules)
- [5.2 How the rules gate every signal](#52-how-the-rules-gate-every-signal)
- [5.3 The strategy → mandate pipeline](#53-the-strategy--mandate-pipeline)
- [5.4 A template that survives contact with the market](#54-a-template-that-survives-contact-with-the-market)

**Part 6 — The other modes**
- [6.1 Auto Mode](#61-auto-mode)
- [6.2 Grind Mode](#62-grind-mode)
- [6.3 Backtest Lab](#63-backtest-lab)
- [6.4 Subagents & Live Activity](#64-subagents--live-activity)

**Part 7 — Risk: where the money is actually made**
- [7.1 The sizing formula, with live numbers](#71-the-sizing-formula-with-live-numbers)
- [7.2 The three dials that decide whether you survive](#72-the-three-dials-that-decide-whether-you-survive)
- [7.3 Audit of your current settings (read this today)](#73-audit-of-your-current-settings-read-this-today)
- [7.4 Recommended setting blocks](#74-recommended-setting-blocks)
- [7.5 The mathematics of "making a lot of money"](#75-the-mathematics-of-making-a-lot-of-money)

**Part 8 — Your demo account, honestly**
- [8.1 What the account says right now](#81-what-the-account-says-right-now)
- [8.2 Real money vs paper in your own data](#82-real-money-vs-paper-in-your-own-data)
- [8.3 What the AI did well](#83-what-the-ai-did-well)
- [8.4 Three defects found while writing this guide](#84-three-defects-found-while-writing-this-guide)

**Part 9 — The profitability playbook**
- [9.1 Stage 0 — Backtest the geometry (week 1)](#91-stage-0--backtest-the-geometry-week-1)
- [9.2 Stage 1 — Paper forward test (weeks 1–2)](#92-stage-1--paper-forward-test-weeks-12)
- [9.3 Stage 2 — Demo, real fills, 30 trades per persona (weeks 2–5)](#93-stage-2--demo-real-fills-30-trades-per-persona-weeks-25)
- [9.4 Stage 3 — Small live](#94-stage-3--small-live)
- [9.5 The scaling ladder](#95-the-scaling-ladder)
- [9.6 The drawdown protocol](#96-the-drawdown-protocol)
- [9.7 The pre-session checklist](#97-the-pre-session-checklist)
- [9.8 What "profitable" will look like in the numbers](#98-what-profitable-will-look-like-in-the-numbers)

**Part 10 — Automation & API reference**
**Part 11 — Tests & verification**
**Part 12 — Troubleshooting**
**Part 13 — Glossary**
**Appendix A — settings.json reference**
**Appendix B — File map**
**Appendix C — Copy-paste recipes**
**Appendix D — Hard limits of this system**

---

# Part 0 — Read this first

## 0.1 The 60-second version

AYT ATM is a **trading desk** that runs on your Mac, talks to your MetaTrader 5
terminal, and does four things:

1. **Sees the market** — pulls candles for any symbol your broker lists, on three
   timeframes, and computes ~40 indicators plus market structure (swings, BOS,
   CHoCH, support/resistance, fair-value gaps, order blocks, liquidity sweeps,
   candle patterns, RSI divergence).
2. **Thinks** — hands that reading to a large language model (DeepSeek in your
   install) with a persona ("Scalper", "Intraday", "Day Trader", "Swing Trader")
   and a strict JSON contract; the model must answer BUY / SELL / WAIT with an
   entry, a stop, a target, a thesis and an invalidation.
3. **Checks the answer like a risk desk** — ten hard house rules the AI cannot
   bypass; then sizes the position **from the broker's own contract
   specification** and sends the order.
4. **Manages the position** — break-even, ATR trailing, time stop, and an AI
   re-read of the chart (`HOLD` / `TIGHTEN` / `CLOSE`), plus a risk governor
   that cuts size after losses.

There are **four AIs in one app**:

| Mode | Who decides | What it is good for |
|---|---|---|
| **🧠 Agent O** | one LLM, per-symbol, per-persona | discretionary AI trading — the flagship |
| **🎯 Strategy Mode** | your text → parsed rules → 6 mechanical engines | forcing the desk to trade *your* playbook |
| **⚡ Auto Mode** | Researcher → Analyst → Risk Manager → Supervisor | scanning a whole watchlist mechanically |
| **🔥 Grind Mode** | same pipeline with profit-target compounding | aggressive session grinding (dangerous) |

## 0.2 The honesty clause (what no software can do)

Read this paragraph twice, because it decides whether you make money with this
tool or lose money faster than you would by hand.

**AYT ATM cannot guarantee profit, and neither can any other software.** What it
*can* do — and what it does well — is:

* remove the mistakes that kill retail traders: wrong lot size, no stop, moved
  stops, revenge trades, over-leverage, trading 20 symbols at once, refusing to
  cut a dead trade;
* give an AI a **structured, auditable** look at the chart on three timeframes,
  with the broker's real constraints in front of it;
* keep a complete diary so **you** can tell the difference between "the AI got
  unlucky" and "the strategy has no edge".

Trading is a **probabilistic** business. An edge of +0.20R per trade is a good
professional edge, and it still means you lose 40–45 % of your trades. "Make a
lot of money" is the *result* of (a) a real edge, (b) position sizing that
survives losing streaks, and (c) time. The app gives you (b) and (c) for free.
(a) is what you and the AI have to find — and Part 9 tells you exactly how to
test whether you've found it.

## 0.3 The mental model: you are the fund manager, Agent O is the trader

A professional prop desk has three roles. If you play all three badly, you lose.
Split them:

| Role | Who | What you decide |
|---|---|---|
| **Risk officer** | you | how much per trade, daily loss limit, which symbols, paper or live |
| **Trader** | Agent O (or Strategy Mode) | direction, entry, stop, target, when to exit |
| **Auditor** | you, every day | read the diary, the R-multiples, the equity curve |

The rules of the desk:

1. You **never** take a trade yourself in the same account while the AI is
   armed on that symbol — the AI will not know your manual position exists and
   the risk numbers become lies.
2. You **never** raise risk to recover a loss. The governor handles that; you
   handle the daily loss limit.
3. Every decision that matters is judged **on the data in `data/`**, not on how
   the last trade felt.

---

# Part 1 — How AYT ATM really works

## 1.1 The architecture, layer by layer

```
        YOU ──► browser ──► http://127.0.0.1:8770  (local only)
                                   │
                     ┌─────────────┴───────────────┐
                     │  aytalgo/server.py          │  HTTP + SSE API, serves web/
                     └─────────────┬───────────────┘
                                   │
          ┌────────────────────────┼─────────────────────────┐
          ▼                        ▼                         ▼
   aytalgo/engine.py        aytalgo/agento.py          aytalgo/backtest.py
   auto · strategy · grind   AGENT O (own threads)      history replays
          │                        │                         │
   aytalgo/agents.py        (chart read → LLM → validate → size → execute)
   Researcher/Analyst/
   RiskManager/Supervisor
          │                        │
          └────────────┬───────────┘
                       ▼
              aytalgo/mt5link.py   (MCP stdio client)
                       ▼
        metatrader-mcp-server   ← runs inside the Wine bottle
        (C:\aria-mcp\Python311\python.exe -m metatrader_mcp.cli
          --login 5856944 --server Deriv-Demo)
                       ▼
        MetaTrader 5 terminal64.exe  ──►  Deriv-Demo
```

Supporting modules:

| File | What it does |
|---|---|
| `aytalgo/config.py` | settings (persisted, chmod 600 because it holds your password + API key), journal writer |
| `aytalgo/symbols.py` | the **broker symbol catalogue** (730 symbols with contract specs), watchlist manager, presets, spec sync |
| `aytalgo/indicators.py` | 465 lines of pure-python indicators + structure detection |
| `aytalgo/strategies.py` | 6 signal engines, the strategy-text parser, `_rules_gate()` |
| `aytalgo/risk.py` | broker-spec position sizing, stop geometry, guard rails, daily tracker |
| `aytalgo/llm.py` | 16-provider LLM router (OpenAI, Anthropic, Gemini, DeepSeek, Groq, OpenRouter, Qwen, Ollama, LM Studio, Mistral, xAI, Together, Perplexity, Fireworks, custom, none) |
| `aytalgo/store.py` | in-memory trade store + event bus (SSE to the browser) |
| `aytalgo/web/` | the dashboard (`index.html`, `app.js`, `watchlist.js`, `agent_o.js`, `styles.css`) |

Everything at runtime is **pure Python standard library** — no pip packages are
needed to run the desk.

## 1.2 What a "chart read" actually contains

Every Agent O decision starts with `AGENT_O.read_chart(symbol, persona)`. It
pulls three timeframes (the persona decides which) through
`FEED.candles(symbol, tf, n)`, and for each timeframe `indicators.snapshot()`
computes:

* price, open/high/low/close, time
* **EMA** 9 / 20 / 50 / 200 + bull/bear stack flags
* **RSI** (14), overbought/oversold flags
* **ATR** (14) and `atr_pct` (ATR as % of price)
* **ADX** (14) with +DI / −DI
* **MACD** 12/26/9 (line, signal, histogram)
* **Bollinger** 20/2 (upper, mid, lower, width)
* **Stochastic** 14/3 (k, d)
* **session VWAP**
* **market structure**: swing highs/lows, HH/HL/LH/LL labels, BOS (break of
  structure) and CHoCH (change of character)
* **support/resistance clusters** with touch counts
* **fair-value gaps (FVG)**, **order blocks**, **liquidity sweeps**
* **candle patterns** (engulfing, pin bar, marubozu, inside bar …)
* **RSI divergence**, volume ratio, volatility regime, range position

Then the brief (`build_prompt`) adds:

1. **The symbol and its reality** — class, digits, spread in price units and as
   % of price and as a multiple of entry-TF ATR, min lot, lot step, max lot,
   value per 1.0 price move per lot, **broker minimum stop**
2. **Account reality** — equity, currency, leverage, free margin, session (UTC time)
3. **The multi-timeframe read** — one line per timeframe with trend stack, RSI,
   ADX, ATR, MACD, Bollinger position, Stochastic, VWAP, range position
4. **Structure & levels** — the entry-TF structure lines
5. **The last 30 entry-TF candles** as an OHLC table (so the model sees raw
   price action, not just indicator summaries)
6. **The quant desk view** — what the 6 mechanical engines say (side, engines,
   confidence, reasons) "for reference"
7. **The trader's mandate** — your Strategy Mode text / Agent O mandate
8. **Its own last 6 trades on this persona with outcomes** — so it can adapt
9. **The task** — "Decide {symbol} now as {persona}. Return ONLY the JSON object."

This is why Agent O behaves differently from a chatbot: it never sees the
symbol name in isolation — it sees the market, the account, the costs and its
own recent mistakes in one structured brief.

## 1.3 The broker-spec engine — why synthetics work now

The old AYTalgo 1.0 sized every trade with
`lots = risk / (sl_distance × 100 000)` rounded to 0.01. Deriv's synthetic
indices break all three assumptions. Real examples from your catalogue:

| Symbol | Contract reality | What naive sizing does | Result |
|---|---|---|---|
| **Volatility 100 (1s) Index** | `vol_min` **1.00**, step 0.01 | asks for 0.01 lot | broker: *Invalid volume* |
| **Step Index** | **$10** per 1.0 price unit per lot (`value_per_unit = 9.9995`), min stop 0.8 | assumes $1/pt | **10× under/over sizing** |
| **Volatility 75 Index** | min stop **107.7** price units, spread 15.43 | ATR stop ≈ 45 | broker: *Invalid stops* |
| **Volatility 250 (1s) Index** | price 0.26, 5 digits, min lot **10** | rounds volume to 2 dp | *Invalid volume* |
| **XAUUSD** | `value_per_unit` **99.997** | assumes 100 000 per lot | 1000× off |

AYT ATM reads the broker's own contract spec for every symbol
(`data/broker_catalog.json`, produced from the live terminal by
`tools/mt5_specs_dump.py`) and uses it **everywhere**:

* `risk.size_by_spec()` — volume that really carries your risk budget, rounded
  to the broker's lot step, clamped to min/max, checked against free margin
  (with a 25 % buffer);
* `risk.geometry_from_spec()` — the stop is widened to
  `max(broker_min × 1.10, broker_min + 2×point) + spread` when the idea's stop
  is tighter than the broker accepts;
* `risk.min_stop_distance()` — the spread is added **on the correct side**
  (broker measures the stop against the opposite side of the spread);
* a trade is **refused with a plain-English reason** when the broker's minimum
  lot would risk more than the budget, instead of sending a doomed order.

**Working example (Volatility 75 Index, live prices 18 Dec 2026):**

| Input | Value | Source |
|---|---|---|
| price | 42 114.60 | live |
| ATR(M5) | 125.37 (0.298 % of price) | live |
| Intraday persona stop = 1.4 × ATR | **175.52** price units | persona `sl_atr` |
| broker min stop (+spread) | 133.90 | catalogue |
| spread / ATR | 0.12 (limit 0.28) → tradable | pre-filter |
| risk per lot | 175.52 × $1.0005 = **$175.58** | spec |
| budget at 0.75 % of $6 336 | $47.52 | equity |
| **volume** | 47.52 / 175.58 = 0.2707 → **0.271 lots** (step 0.001) | `size_by_spec` |
| margin needed (1:1000) | 0.271 × $42 = **$11.4** | spec |

At **5 % risk** the same setup would be **1.805 lots** and a 1R loss would be
$316. Both are "correct" arithmetic — only one of them is survivable.

## 1.4 The two brains: LLM and quant ensemble

**Brain = LLM** (default). The model is called with the brief above; it returns
the JSON contract in §1.5. On your install this is **DeepSeek**
(`agent_o.model = deepseek-flash`, or `deepseek-v4-pro` in the other dashboard
instance). If the call fails, times out, or you hit the per-minute call limit,
the desk **falls back to the quant brain** for that symbol — it never sits idle
with a broken brain.

**Brain = Quant only.** No LLM at all: the six mechanical engines
(`trend_pullback`, `breakout_retest`, `liquidity_sweep`, `orderblock_fvg`,
`ema_stack_momentum`, `mean_reversion_bb`) vote, the ensemble picks the
strongest side and confidence, and Agent O converts that into a plan with the
persona's stop/target geometry. Use it as a **control group**: if the LLM is not
beating the quant brain on the same persona and watchlist over 30+ trades, the
LLM is not adding value *on that setup* and you should change something.

Both brains go through the **same** validation, sizing, execution and
management code. The AI can never bypass the risk desk.

## 1.5 The decision contract (what the AI must return)

```json
{
  "analysis": "<= 45 words: what price is doing right now and why",
  "bias": "bullish | bearish | neutral",
  "decision": "BUY | SELL | WAIT",
  "conviction": 0,
  "setup": "pullback | breakout-retest | sweep-reclaim | trend-continuation | momentum | range-fade | other",
  "entry": 0.0,
  "stop_loss": 0.0,
  "take_profit": 0.0,
  "rr": 0.0,
  "thesis": "<= 25 words",
  "invalidation": "<= 20 words: the exact condition that kills this idea",
  "manage": "<= 20 words: how to trail this position",
  "key_levels": {"resistance": [], "support": []}
}
```

Why this matters: **`invalidation` is not decoration.** It is stored on the
trade and fed back to the model on every AI review — that is how the AI decides
`CLOSE` when the reason for the trade is gone, instead of hoping.

## 1.6 The house rules — ten ways the AI gets told "no"

`AGENT_O.validate()` turns the model's JSON into a tradable plan, or refuses it
with a recorded reason. None of these can be argued with:

| # | Rule | Failure message you will see in the diary |
|---|---|---|
| 1 | Decision must be BUY or SELL | anything else → recorded as WAIT with the model's `analysis` |
| 2 | **Conviction ≥ threshold** (max of your `min_conviction` and the persona's, + governor boost) | `conviction 58 < 68 threshold` |
| 3 | **A stop is mandatory** | `no stop loss given — refusing an unprotected idea` |
| 4 | Stop must be on the **correct side** | `stop above entry on a BUY — invalid geometry` |
| 5 | Stop tighter than `max(broker min stop, 0.8 × persona sl_atr × ATR)` is **widened** to that floor | shown as `widened_to_broker_min` |
| 6 | Stop wider than `persona max_sl_atr × ATR` is **refused** | `stop 8.20 is 4.1×ATR — wider than The Intraday limit of 3.0×ATR` |
| 7 | Target must be on the correct side | `target on the wrong side of entry` |
| 8 | Target below the persona's **min R:R** → *extended* to min R:R (never shrunk) | silent, shown as `rr` in the plan |
| 9 | Price must not have run away from the analysed entry | `price moved away from the analysed entry (>0.45×ATR) — skipping` |
| 10 | Quote must still exist | no bid/ask → no trade |

Then **portfolio guards** (`AGENT_O.guard()`), also hard:

* governor pause active → *"risk governor pause until HH:MM"*
* `max_open` (Agent O's own open trades) reached
* already in a position on this symbol
* `max_trades_per_day` reached (`daily trade cap reached (14/14)`)
* `max_trades_per_hour` reached
* **daily loss limit**: realised + floating loss today ≥ `risk.max_daily_loss_pct`
  of equity → *"no new risk today"*
* per-persona **pre-filter**: `atr_pct < min_atr_pct` (dead market) or
  `spread / ATR > max_spread_atr` (too expensive) → symbol skipped before the
  LLM is even called (this saves API cost)

## 1.7 Execution: placing, verifying, repairing, closing

The single most important engineering fix in 2.0:

> **The MCP bridge reports success even when the broker rejects the request.**

So the desk never trusts a reply. `SUPERVISOR.execute()` does:

1. **Size** from the spec (`size_by_spec`), refuse if the minimum lot overshoots
   the budget or margin is short.
2. **Send** a market order (`place_market_order`).
3. **Find the position** on the broker by re-reading the position list.
4. **Attach SL and TP** (`modify_position`), retrying with a progressively wider
   stop if the broker says *Invalid stops*.
5. **Verify** by reading the position again: is `sl` really set, at the value we
   think? The trade record stores the **broker's real fill price and stop**, not
   the intended ones.
6. If after all retries the stop still cannot be attached, the position is
   **closed immediately** — *a naked position is never left behind*. (This path
   fired once during testing: −$52.87, and it was the correct action.)
7. Every action emits an SSE event to the dashboard and a line to
   `data/journal.jsonl` and `data/agent_activity.jsonl`.

Closing is verified the same way: the desk asks the broker for the position
list and only marks a trade closed when the position is really gone. If the
broker closed it (SL/TP hit), the realised result is read from the **deal
history** (`LINK.position_result`) so the P&L and the exit reason ("SL hit at
broker") are real.

## 1.8 Position management: break-even, trail, time stop, AI review

The manager thread runs every `manage_interval` seconds (default 6) and, for
each open Agent O trade (`_manage_one`):

| Step | What happens | Per-persona parameter |
|---|---|---|
| **Paper fill** | checks SL/TP against bid/ask and closes at the level | — |
| **Broker reconciliation** | if the position vanished → realise from deal history; if the broker's SL differs from ours → adopt the broker's | — |
| **Naked-stop repair** | broker shows no SL → re-attach immediately (3 widening attempts), else close the trade | — |
| **Break-even** | when trade reaches `breakeven_r`, stop → entry ± 10 % of the original risk | `breakeven_r` |
| **ATR trailing** | from `trail_after_r`, stop → price ∓ `trail_atr × ATR(current)`, only ever in your favour | `trail_after_r`, `trail_atr` |
| **Time stop** | if age ≥ `time_stop_min` **and** R < +0.25 → close: the idea is not working | `time_stop_min` |
| **Max hold** | hard close at `max_hold_min` | `max_hold_min` |
| **Stop-loss repair** | any rejection of a stop move is logged and retried | — |

**AI position review** (`ai_review`, every `ai_review_sec`): the model is shown
the current chart of the open trade, the original thesis, the invalidation
condition and the current R, and must answer:

```json
{"action": "HOLD | TIGHTEN | CLOSE", "new_sl": 0.0, "reason": "<= 25 words", "confidence": 0}
```

* `HOLD` — do nothing
* `TIGHTEN` — move the stop (validated against price and the broker minimum
  before it is sent; a `new_sl` on the wrong side or inside the broker's minimum
  distance is refused)
* `CLOSE` — close now (only if `close_on_invalidation` is on), with the reason
  stored on the trade.

That is the "intelligent exit" — the stop protects you from catastrophe, the AI
gets you out when the *reason* for the trade is gone. In your demo it closed
three scalps with reasons like:

> *"M1 flipped bullish with CHoCH, EMA bull stack, price reclaimed VWAP and
> bullish OB; short thesis invalidated."* (−0.48R)
> *"M1 CHoCH bullish, EMA stack up, price reclaimed FVG base; short thesis
> invalidated, cut dead trade fast."* (−0.32R)

## 1.9 The risk governor

`AGENT_O.governor()` reads Agent O's own last **10 closed trades** and adapts —
this is trading the equity curve, not the chart:

| Rolling state | Effect |
|---|---|
| **3 losses in a row** | risk **×0.5**, conviction threshold **+8**, **15-minute pause** |
| last 10 trades net **≤ −4R** | risk ×0.5, conviction +6 |
| last 10 trades net **≥ +4R** | back to full risk |
| otherwise | normal risk |

The governor is shown in the Agent O pane, written into every decision record
and into `plan.governor`, and it was observable on your account: after the
three scalper losses the state read
`factor 0.5, conviction_boost 8, streak 3, note "3 losses in a row → risk ×0.5, conviction +8, 15 min pause"`.

## 1.10 Where everything is written (the evidence trail)

| File | Content | How to read it |
|---|---|---|
| `data/settings.json` | every setting, API key, MT5 password (chmod 600) | ⚙︎ Settings in the UI, or `python3 -c "import json;print(json.dumps(json.load(open('data/settings.json')),indent=1))"` |
| `data/trades.json` | every trade, open and closed, with thesis, invalidation, plan, AI reviews, R, P&L, broker id | Overview table, or Python |
| `data/agent_o_decisions.jsonl` | **every AI decision**, including WAITs and refusals, with analysis, thesis, source, model, latency, reason | the AI decision diary |
| `data/journal.jsonl` | orders, closes, engine start/stop, settings changes | `tail -f data/journal.jsonl` |
| `data/agent_activity.jsonl` | every agent message (2.7 MB by now) | 📡 Live Activity pane |
| `data/broker_catalog.json` | 730 symbols with contract specs (runtime copy) | watchlist browser |
| `data/test_runs/` | evidence of the development test trades | — |
| `logs/app.log`, `logs/http.log` | server logs | troubleshooting |

One-liner to summarise your own performance at any time:

```bash
cd "AYT ATM" && python3 - <<'PY'
import json, collections
t = json.load(open('data/trades.json'))
rows = t.get('trades', t) if isinstance(t, dict) else t
rows = [r for r in (rows.values() if isinstance(rows, dict) else rows)]
closed = [r for r in rows if r.get('status') == 'closed']
for paper in (False, True):
    c = [r for r in closed if bool(r.get('paper')) == paper]
    if not c: continue
    pnl = sum(float(r.get('pnl') or 0) for r in c)
    wins = sum(1 for r in c if float(r.get('pnl') or 0) > 0)
    print(f"paper={paper}: n={len(c)} wins={wins} ({100*wins/len(c):.0f}%) net=${pnl:,.2f}")
PY
```

---

# Part 2 — Install, run, connect

## 2.1 Launching

```bash
cd "/Users/aacellular/Downloads/AYT ATM"
python3 AYT_ATM.py                 # normal: server + opens the dashboard in your browser
python3 AYT_ATM.py --webview       # native macOS window (needs: pip install pywebview)
python3 AYT_ATM.py --no-browser    # headless (for automation / background running)
python3 AYT_ATM.py --backend sim   # offline simulator, no MT5 needed (great for training yourself)
python3 AYT_ATM.py --port 8780     # force a port
python3 AYT_ATM.py --no-connect    # do not auto-connect to MT5 on start
```

In Finder you can double-click **`run.command`** (macOS) or `run.bat` (Windows).

* Default address: **http://127.0.0.1:8770** — local only, nothing is exposed to
  the internet.
* If the port is busy the launcher **silently picks the next free port**
  (8771, 8772 …). Watch the banner it prints.
* `--backend auto` (the default) connects in this order: **MCP server over
  stdio** → **MetaTrader5 python module** (Windows only) → **built-in simulator**.

## 2.2 Connecting to MetaTrader 5

Your setup on this Mac:

| Piece | Where |
|---|---|
| MT5 terminal | `/Applications/MetaTrader 5.app` (Wine bottle) — `terminal64.exe` must be running and logged in |
| Credentials | `~/.aria/mcp/metatrader-mcp/credentials.env` → `MT5_LOGIN=5856944`, `MT5_SERVER='Deriv-Demo'` |
| Bridge launcher | `~/.aria/mcp/metatrader-mcp/run-metatrader-mcp.sh` |
| Bridge process | `C:\aria-mcp\Python311\python.exe -m metatrader_mcp.cli --login 5856944 --server Deriv-Demo` |

Checklist before anything else:

1. **MetaTrader 5 is open and logged in.** The terminal must not be on the
   login screen.
2. **Tools → Options → Expert Advisors → "Allow algorithmic trading"** is ticked.
3. The dashboard footer shows `MT5 connected · mode mcp`. You can confirm from
   the shell:

```bash
curl -s http://127.0.0.1:8770/api/health
# {"ok": true, "uptime": ..., "connected": true, "mode": "mcp", "catalog": 730, "agent_o": false}
```

4. If it shows `connected: false`: ⚙︎ **Settings → Reconnect**. The sign-in card
   also accepts login / password / server and a backend choice.

> A symbol is only tradable once it exists in the terminal's Market Watch —
> use **⟳ Sync broker** in the watchlist (Part 3) or add it in MT5 itself.

## 2.3 Prove you are on DEMO before you arm anything

This is not optional. Right now on this machine:

* `~/.aria/mcp/metatrader-mcp/credentials.env` and the running bridge process
  both say **login 5856944 / server Deriv-Demo** → demo account.
* **But** the MCP payload `get_account_info` returns `"account_type": "real"` —
  it is a field the bridge fills in, and it is wrong for this account.

So **never** trust that field alone. Check in the MT5 window title bar / the
Navigator → Accounts tree, where it says `5856944 - Deriv-Demo: Demo Account`.
And keep this habit: before arming Agent O with `Execution = LIVE orders`,
glance at MT5. On a live Deriv account, one careless click is real money.

## 2.4 Only one instance at a time

Right now **two** dashboards are running against the same `data/` folder:

| Port | Started | What it holds in memory |
|---|---|---|
| 8770 | 06:51 | an **older** settings snapshot (persona Intraday, risk 0.75 %, no mandate, `model deepseek-v4-pro`) |
| 8771 | 07:20 | your **current** settings (persona Scalper, risk 5 %, mandate, `model deepseek-flash`) |

Both write to the same `data/trades.json`, `data/settings.json`,
`data/journal.jsonl`. Two engines fighting over one account is how you get
double positions and numbers you can't reconcile.

**Rule:** run exactly one dashboard. Close the other (Ctrl+C in its terminal, or
`kill <pid>`), keep the one that has your settings, and from then on launch
once.

Find them:

```bash
lsof -nP -iTCP:8770-8780 -sTCP:LISTEN | grep Python
pgrep -fl "AYT_ATM.py|app.py"
```

## 2.5 Wiring the LLM

⚙︎ **Settings → AI models**:

| Field | Notes |
|---|---|
| **Provider** | 16 options (`deepseek` is what you use). `none` = pure quant desk |
| **Model** | free text with a datalist. Click **Load models** to fetch the provider's list |
| **API key** | stored in `data/settings.json` (chmod 600) |
| **Base URL** | optional; needed for custom OpenAI-compatible endpoints, Ollama (`http://localhost:11434/v1`), LM Studio (`http://localhost:1234/v1`) |
| **Temperature** | 0.2–0.3 is right for trading — higher = creative = expensive mistakes |
| **Max tokens** | 900 for the pipeline; Agent O uses its own `max_tokens` (1100–1300) |
| **Use AI in the pipeline** | master switch for the LLM in Auto/Strategy modes |

Then **⚡ Test connection** — it must return a successful round-trip before you
arm Agent O. Agent O's own model override lives in the Agent O pane
(`Model override`, e.g. `deepseek-v4-pro`) and its own brain switch
(`Brain: LLM + quant guard rails` / `Quant only`).

**Cost control.** Each Agent O decision is one LLM call; a per-minute cap
(`Max LLM calls / min`, default 10) protects your wallet. A 12-symbol watchlist
with a 15 s scan interval and fast mind is roughly 40–60 calls per scan cycle
*only for symbols that pass the pre-filter*; the pre-filter is what keeps the
bill sane. If you want fewer calls: shorter watchlist, longer `scan_interval`,
`Brain = quant` for the low-quality hours.

---

# Part 3 — The watchlist: every asset your broker lists

## 3.1 Using the broker browser

**⚡ Auto Mode → Watchlist** (the same list feeds Auto, Strategy, Grind and
Agent O):

| Control | What it does |
|---|---|
| chips row | the active watchlist; `×` removes a symbol |
| **Add** box + Add | type any broker symbol (datalist autocompletes). Unknown names are rejected with *"did you mean …?"* |
| **⟳ Sync broker** | re-reads the symbol list **and the contract specs** from MT5 (runs the helper inside the Wine bottle — takes a while) |
| **Search broker symbols…** | search across all 725 tradable symbols |
| class chips | Volatility 32 · Crash/Boom 24 · Step 12 · Jump 5 · Range Break/Drift/DEX 22 · Forex 70 · Metals 9 · Crypto 41 · Commodities 8 · Stock Indices 16 · Stocks & ETFs 481 |
| **+ Add** on a row | add that symbol |
| **+ Add top 8 of this class** | bulk-add the 8 most liquid names of a class |
| **saved watchlists** | save the current list under a name, load it, delete it |

Your saved presets right now: *Deriv synthetics (core)*, *Forex majors*,
*Metals & crypto* — and a live watchlist of 26 symbols (all the Volatility
indices plus Boom/Crash/Control Gold), which is why the desk is scanning a lot.

## 3.2 Reading a contract-spec row

Every row shows `lot min–max (step) · min stop · $ per point`. Decode with real
catalogue rows:

| Symbol | digits | min lot | step | max lot | broker min stop | spread | $ per 1.0 move per lot | margin/lot |
|---|---|---|---|---|---|---|---|---|
| Volatility 75 Index | 2 | 0.01 | 0.001 | 15 | **107.70** | 15.43 | 1.00 | $42 |
| Volatility 100 (1s) Index | 2 | **1.00** | 0.01 | 330 | 0.72 | 0.93 | 1.00 | $1.55 |
| Volatility 25 Index | 3 | 0.50 | 0.01 | 400 | 0.423 | 0.331 | 1.00 | $0.76 |
| Volatility 10 Index | 3 | 0.50 | 0.01 | 400 | 0.72 | 0.188 | 1.00 | $0.98 |
| Volatility 50 Index | 4 | **4.00** | 0.01 | 3700 | 0.135 | 0.0264 | 1.00 | $0.03 |
| Volatility 250 (1s) Index | 5 | **10.0** | 0.001 | 30 | 0.002 | 0.00205 | 1.148 | $0.001 |
| Step Index | 1 | 0.10 | 0.01 | 100 | 0.80 | 0.10 | **9.9995** | $7.30 |
| Boom 1000 Index | 4 | 0.20 | 0.01 | 80 | 2.616 | 1.7315 | 1.00 | $26.95 |
| Crash 500 Index | 3 | 0.20 | 0.01 | 290 | 0.927 | 0.327 | 1.00 | $7.50 |
| XAUUSD | 2 | 0.01 | 0.01 | 10 | 0.20 | 0.19 | **99.997** | $459 |
| EURUSD | 5 | 0.01 | 0.01 | 50 | 0.0002 | 0.0001 | **100 039** | $107 |
| BTCUSD | 3 | 0.01 | 0.01 | 5 | 20.0 | 19.37 | 1.001 | $56 |

Three things to internalise:

1. **`$ per 1.0 move per lot` is the whole game.** On EURUSD it is 100 039 —
   one *lot* moving one full price unit. On Volatility 75 it is 1.00 — one lot
   moving 1 point. Same "1 lot", 100 000× different risk. That is why the old
   one-formula sizing was hopeless.
2. **`min stop` is the broker's hard floor.** If your idea needs a tighter stop
   than that, the desk widens it (and the position gets smaller).
3. **`min lot` decides whether a symbol is tradable at your risk level.** Risk of
   the smallest possible position = `min_lot × stop_distance × $/point`. If that
   is more than your budget, the trade is refused — correctly.

Example of that refusal: **Volatility 50 Index** has `min_lot 4.00`. On a $6 336
account at 0.75 % risk the budget is $47.52. A 1.4×ATR stop there is ~400 price
units → the smallest position risks 4 × 400 × 1.00 = **$1 600 = 25 % of the
account**. `size_by_spec` refuses it with a plain-English reason. On a $200 000
account the same trade is fine. That is the broker-spec engine doing its job.

## 3.3 Your 730 symbols, class by class

| Class | Count | Character | Notes for trading |
|---|---|---|---|
| **Volatility** (incl. 1s variants) | 32 | constant-volatility synthetic indices (10–250 %, plus 1-second tick variants) | the core Deriv product; trends well, spreads vary enormously — always check `spread / ATR` |
| **Crash / Boom** | 24 | crash: slow rise + sudden drops; boom: mirror image | strong directional bias with violent spikes — stops must sit beyond the spike |
| **Step** | 12 | smooth, steady steps, low noise | `$/point ≈ 10`; trends cleanly; very low ATR% |
| **Jump** | 5 | mostly calm + sudden jumps (10/25/50/75/100) | the jump can take out a tight stop instantly |
| **Range Break / Drift / DEX** | 22 | mean-reverting ranges and drifting indices | range-fade setups, not trend following |
| **Forex** | 70 | majors, minors, exotics | session-dependent; spreads/ATR are favourable in London/NY |
| **Metals** | 9 | gold, silver, … | XAUUSD `$/point = 100` per lot |
| **Crypto** | 41 | BTC, ETH, … | wide spreads; weekend gaps |
| **Commodities** | 8 | oil, gas, … | session-driven |
| **Stock Indices** | 16 | US/EU/Asia indices | cash-session only |
| **Stocks & ETFs** | 481 | single names | cash-session only, gap risk overnight |

Synthetic indices are **24/7** — which is why they suit an AI that scans
continuously (there is no session to miss), and why the desk gives them a
different session label.

## 3.4 Which synthetics actually suit an AI trader

Judged on the two things that matter — **spread relative to ATR** and
**structure quality** — here is the honest ranking of what's on your terminal
(right now, live):

| Symbol | ATR(M5 or stated) | ATR% of price | spread ÷ ATR | Verdict |
|---|---|---|---|---|
| **Volatility 75 Index** | 125.4 (M5) | 0.30 % | 0.12 | ✅ excellent — clean trends, cheap spread vs range |
| **Volatility 25 Index** | 3.72 (M5) | 0.12 % | 0.09 | ✅ very good |
| **Volatility 10 Index** | 4.60 (M15) | 0.09 % | 0.04 | ✅ very good, calmer, good for Day Trader |
| **XAUUSD** | 3.11 (M5) | 0.085 % | 0.06 | ✅ good, but behaviour is session-driven |
| **Volatility 100 (1s) Index** | 4.90 (M1) | 0.21 % | 0.19 | ⚠️ OK for Intraday, **too noisy for M1 scalping** (see Part 8) |
| **Step Index** | 2.88 (M5) | 0.04 % | 0.03 | ⚠️ very low ATR% — `min_atr_pct 0.03–0.05` filters will often reject it; use wider targets |
| **EURUSD** | 0.0006 (M15) | 0.057 % | 0.16 | ⚠️ R:R must be big enough to cover the spread; London/NY only |
| **Boom/Crash & Jump** | spiky | — | 0.2–0.6+ | ⚠️ only with stops placed beyond the spike; the AI's `max_sl_atr` will often refuse |
| **Volatility 250 (1s)** | tiny price | — | — | ⚠️ `min_lot 10`, 5 digits, spread ≈ stop distance → usually rejected, and rightly |

**Recommendation:** keep the working watchlist to **6–10 symbols**, dominated by
**Volatility 75, Volatility 25, Volatility 10, Volatility 100 (1s)** and maybe
XAUUSD/one forex major. Scanning 26 symbols does not create edge; it creates
API bills and 26 mediocre decisions per cycle.

## 3.5 Watchlist recipes

Save each as a preset so you can switch in one click:

| Preset name | Symbols | Use with |
|---|---|---|
| `Swing synthetics` | Volatility 75, Volatility 25, Volatility 10, Volatility 30 | 🌊 Swing / 📅 Day Trader |
| `Intraday synthetics` | Volatility 75, Volatility 25 Index, Volatility 100 (1s), Crash 500, Boom 1000 | 🕐 Intraday |
| `Scalp core` | Volatility 75, Volatility 25 Index, Volatility 100 (1s) | ⚡ Scalper (only after Part 9 Stage 2) |
| `FX + gold` | EURUSD, GBPUSD, USDJPY, XAUUSD | Day Trader during London/NY |
| `Control group` | exactly the same symbols as your test preset | The quant-brain comparison run |

---

# Part 4 — Agent O, the AI trader

## 4.1 What Agent O is (and why it is not a bot)

A bot follows `if rsi < 30 then buy`. Agent O does this instead, per symbol,
every scan:

```
read 3 timeframes  →  brief the model  →  validate the answer against 10 house rules
     →  size from the broker spec  →  send the order  →  verify on the broker
     →  attach + verify SL/TP  →  manage on every tick  →  AI re-reads the trade
     →  journal everything  →  adapt with the risk governor
```

Two consequences that matter:

* **It says WAIT most of the time.** In your own diary there are 96 recorded
  decisions and the large majority are WAIT with a written reason. That is
  correct behaviour, not a malfunction.
* **It improvises inside a frame.** The model chooses the setup, the level and
  the invalidation; the frame (stop envelope, R:R floor, risk %, caps) is not
  negotiable. This is exactly how a prop desk works — the trader has discretion,
  the risk desk has veto.

## 4.2 The four personas, field by field

Each persona is a complete trading plan — timeframes, risk, stop envelope,
target, break-even, trailing, time stops, caps, cadence and a written style.

| Parameter | ⚡ The Scalper | 🕐 The Intraday | 📅 The Day Trader | 🌊 The Swing Trader |
|---|---|---|---|---|
| Entry / confirm / context TF | M1 / M5 / M15 | M5 / M15 / H1 | M15 / H1 / H4 | H1 / H4 / D1 |
| Candles read | 120 / 120 / 150 | 200 / 200 / 200 | 220 / 220 / 200 | 240 / 240 / 200 |
| Risk per trade (persona default) | 0.5 % | 0.75 % | 1.0 % | 1.25 % |
| Max open | 3 | 3 | 2 | 2 |
| Max trades / day | 40 | 14 | 5 | 2 |
| Max trades / hour | 15 | 6 | 2 | 1 |
| **Min conviction** | 68 | 65 | 66 | 63 |
| **Min R:R** | 1.3 | 1.7 | 2.0 | 2.5 |
| Recommended target | 1.6R | 2.0R | 2.4R | 3.0R |
| Stop = sl_atr × ATR | 1.1 | 1.4 | 1.8 | 2.2 |
| **Max stop** (max_sl_atr × ATR) | 2.4 | 3.0 | 3.5 | 4.5 |
| Break-even at | +0.6R | +0.9R | +1.0R | +1.0R |
| Trailing starts at | +0.8R | +1.0R | +1.2R | +1.5R |
| Trail distance | 0.9 × ATR | 1.2 × ATR | 1.6 × ATR | 2.2 × ATR |
| Time stop (close if < +0.25R) | 25 min | 150 min | 7 h | — (off) |
| Max hold (hard close) | 45 min | 8 h | 18 h | **7 days** |
| Scan interval | 15 s | 25 s | 45 s | 60 s |
| AI review interval | 35 s | 75 s | 150 s | 300 s |
| Max candidates / scan | 3 | 3 | 3 | 2 |
| Min ATR % (dead-market filter) | 0.03 | 0.03 | 0.04 | 0.05 |
| Max spread ÷ ATR | 0.30 | 0.28 | 0.25 | 0.22 |
| Cooldown after a trade on a symbol | 180 s | 180 s | 300 s | 600 s |
| **Style in one line** | momentum + liquidity on M1, aligned with M5 | M15 trend, M5 pullback into EMA/structure/FVG | selective, H1+H4 narrative, 2 good trades is a great day | H4/D1 bias, multi-day holds, 3R+ |

**Read the `Max stop` row carefully** — it is the house rule that refuses the
trade if the model proposes a stop wider than `max_sl_atr × ATR`. It is what
stops the AI from "hiding" a bad entry behind a huge stop.

## 4.3 When to use which persona

| If you have… | Use | Why |
|---|---|---|
| 30 minutes and a quiet, trending synthetic | ⚡ **Scalper** | fast feedback — but the **hardest** persona (see 8.2) |
| 2–4 hours in front of the screen | 🕐 **Intraday** | best balance of signal quality and opportunity; the shipped default |
| a day job, check twice a day | 📅 **Day Trader** | 2–5 trades/day, 2R+ targets, H1/H4 bias |
| patience and a multi-day view | 🌊 **Swing Trader** | few trades, wide stops, needs a bigger account to size properly |
| a strategy text you want obeyed | **Day Trader** or **Intraday**, with your text as the **mandate** | the persona's timeframes must match the timeframes your strategy talks about (see 4.5) |

**Honest ranking for a beginner with a $6k demo:** Intraday (best) → Day Trader
→ Swing (needs bigger stops → smaller size → slower learning) → Scalper (last;
it is the spread-noise meat grinder).

## 4.4 Every Agent O setting explained

The **Agent O configuration** card, field by field, with the value you should
think about:

| Field | Default | What it really does | Recommended |
|---|---|---|---|
| **Persona cards** | — | click to switch; changes timeframes, stop envelope, R:R, caps, cadence | one at a time |
| **Risk per trade (%)** | 0.75 | Agent O's own risk override (it ignores `risk.risk_per_trade_pct`). `risk_amount = equity × pct/100 × governor factor` | **0.5–1.0** on demo; 0.25–0.5 live |
| **Min conviction (0-100)** | 62 | the bar; effective bar = `max(this, persona.min_conviction) + governor boost` | 62–70. Lower = more trades, worse trades |
| **Max open trades** | 3 | simultaneous Agent O positions | 2–3 |
| **Max trades / day** | 25 | Agent O's own cap | 6–15 |
| **Scan interval (s)** | 20 | how often the scanner runs a full cycle | 20–45 |
| **Manage interval (s)** | 6 | how often SL/TP/BE/trail/time-stop are checked | 5–10 |
| **Brain** | LLM + quant guard rails | `Quant only` = the 6 engines, no API cost | LLM |
| **Mind** | Fast | `Fast` = reasoning switches off (~2–4 s per decision); `Deep` = full chain-of-thought (30 s+, more tokens) | Fast for Scalper/Intraday; Deep for Day/Swing |
| **Model override** | empty | per-Agent-O model, e.g. `deepseek-v4-pro` | Deep/Swing → the strongest model you have |
| **Temperature** | 0.25–0.3 | randomness of the answer | 0.2–0.3 |
| **Max LLM calls / min** | 10 | hard rate limit protecting your API bill | 6–12 |
| **Execution** | Paper (code default) | **LIVE orders (broker)** vs Paper (simulated fills) | Paper for Stage 1, LIVE on demo for Stage 2 |
| **Mandate** | empty | your playbook; **defaults to your Strategy Mode text** if empty | see 4.5 |
| **Auto-execute** | on | off = proposals are logged but no order is sent | on when testing, off when learning |
| **AI reviews open trades** | on | the `HOLD/TIGHTEN/CLOSE` review | on |
| **AI may close on invalidation** | on | lets the model close trades itself | on (the whole point) |

Plus the **▶ Start Agent O / ■ Stop / ⤳ Scan now** buttons, **🔍 AI review now**
and the per-position **Close** button.

The pane also shows: the live **status + last thought**, **Performance** (trades,
win %, avg R, PF, net P&L), **By persona** table, **Counters** (scans, LLM calls,
errors, reviews, vetoes), the **risk governor** line, the **AI decision diary**,
**Agent O positions** (with R, floating P&L, the AI's last action, and the full
thesis/invalidation/management plan) and the **market read** table (what the AI
sees per symbol right now).

## 4.5 Writing a mandate the model can actually execute

The mandate is the most under-used weapon in the app. It goes in the prompt
under **"TRADER'S MANDATE (the account owner's strategy — follow it strictly)"**.

### Your current mandate — and the mismatch

You have written:

> *only trade Volatility indicies.*
> *step 1; starting from a 24 hours PD arrays on the 24hrs timeframe.*
> *step 2; then go to the 4hrs timeframe PD arrays to confirm from the 24hrs POI,
> then wait for market to react on the 4hrs PD arrays*
> *step 3; then go to the 1hrs timeframe from the 4hrs POI and look at the market
> structure and wait for the inducement to be taken out either by sweep, breaker
> block or order block..*
> *step 4; then go to the 15mins timeframe from the 1hrs POI and wait for a FVG
> retest to the direction of the 24hrs bias from the pd arrays we started from.*
> *step 4; then go to the 2mins timeframe from the 15mins POI FVG and wait for
> the 3mins break of structure or change in character and take the trade from
> the break on the 2mins and set the stoploss at the 2mins low*

Two problems, and both are structural, not the model's fault:

1. **The persona you have armed is ⚡ Scalper.** It feeds the model **M1, M5 and
   M15 only**. Your mandate talks about a 24-hour, 4-hour, 1-hour, 15-minute and
   2/3-minute cascade. The model **cannot see the 24h or 4h arrays** — they are
   not in the brief. It will either ignore your mandate or hallucinate those
   levels. Neither is what you want.
2. **The mandate asks for five timeframes of confirmed structure.** A single
   LLM call with three timeframe summaries and a 30-candle table cannot verify a
   24h→4h→1h→15m PD-array cascade to the standard you mean. It can only
   approximate it.

### How to make it executable

**Option A — fit the mandate to the persona (recommended).** Use 📅 **Day
Trader** (M15 / H1 / H4 — its "context" timeframe *is* H4) or 🌊 **Swing**
(H1 / H4 / D1 — includes D1, the closest thing to your 24h array). Then rewrite
the mandate in the timeframes the persona actually reads, and boil it down to
conditions the model can check:

```
Only trade Volatility indices (Volatility 75, Volatility 25, Volatility 10, Volatility 100 (1s)).

BIAS (H4 = context timeframe):
- Determine the premium/discount array on H4: mark the most recent H4 swing high and
  swing low, and the H4 supply/demand zone (order block) that caused the last impulse.
- Long bias only if price is in the DISCOUNT half of that H4 range and above the H4
  demand zone; short bias only in the PREMIUM half below the H4 supply zone.

SETUP (H1 = confirmation timeframe):
- Wait until price reaches the H4 zone.
- Require one of: a liquidity sweep of a prior H1 swing (wick beyond, close back inside),
  a change of character (CHoCH) on H1, or a break of the H1 order block.
- No entry while H1 structure still makes lower lows for a long (or higher highs for a short).

ENTRY (M15 = entry timeframe):
- Enter only after a fair-value gap (FVG) forms in the direction of the H4 bias and
  price retests it, OR a break of structure (BOS) on M15 in the bias direction.
- Stop: beyond the M15 swing that invalidates the setup (never tighter than the
  broker minimum stop, never wider than 2.5 × ATR(M15)).
- Target: at least 2R, aim for the opposite side of the H1 range.
- If the H4 and H1 bias disagree, WAIT. If there is no FVG or BOS, WAIT.
```

**Option B — keep the exact five-step cascade, and accept the limit.** Write it
and understand that the model sees M15/H1/H4 only; the 2m/3m entries must be
approximated by the entry timeframe you give the persona. If you want the
literal 24h→4h→1h→15m→2m cascade you need a different tool (or an extension to
the code that feeds five timeframes).

**What makes a mandate good — checklist:**

* [ ] names the **symbols/class** allowed
* [ ] names the **timeframes** — and they exist in the persona you armed
* [ ] states the **bias rule** in terms of price location (premium/discount,
      above/below a zone), not vibes
* [ ] states **one or two entry triggers** the model can verify from the brief
      (sweep, CHoCH, BOS, FVG retest, EMA pullback, break-retest)
* [ ] states the **stop rule** and the **minimum R:R**
* [ ] ends with an explicit **WAIT rule** ("if X is missing, WAIT")
* [ ] is under ~200 words. Every extra paragraph dilutes the ones that matter.

## 4.6 Reading the AI decision diary

The diary is the truth serum. Each row: analysis, thesis, invalidation, plan,
reason, source (`llm`/`quant`), model, latency. Examples pulled from your own
`data/agent_o_decisions.jsonl`:

| Symbol | Decision | Conv. | Source | Reason (verbatim) |
|---|---|---|---|---|
| Volatility 25 Index | WAIT | 58 | llm | *"Price is at 3036.35, 91-97 % of range, RSI 70+, Stoch 86-94, BB %B 86-99 % across M1/M5/M15 — overextended. M5/M…"* |
| Volatility 25 Index | WAIT | 55 | llm | *"M1/M5/M15 all bullish with BOS and EMA stacks, but price is at 94-98 % of range, RSI 71, Stoch 88-95, BB %B 90-…"* |
| XAUUSD | WAIT | 58 | llm | *"M1 is ranging with a bearish EMA stack and CHoCH bearish, price below VWAP 3674.14 and rejected off the 3673.3…"* |
| XAUUSD | WAIT | 0 | quant | *"no LLM reply and no mechanical setup"* |

Read it like an auditor. The questions:

1. **Are the WAITs sensible?** ("price at 97 % of range, RSI 71 → overextended")
   = yes, the model is protecting capital.
2. **When it says BUY/SELL, is the thesis specific?** ("M5 swept the prior swing
   low and reclaimed; H1 demand below; target the H1 range high") — good.
   ("bullish momentum") — bad, and it will get filtered by the conviction bar.
3. **Is it repeating the same mistake?** The desk feeds the model its **last 6
   trades on that persona** with outcomes — check that the behaviour changes
   after losses.
4. **Is it being refused by the house rules?** Look for refusals:
   *"stop 8.2 is 4.1×ATR — wider than The Intraday limit of 3.0×ATR"* means the
   model wants unreasonable stops on that symbol → drop the symbol or change
   persona.

## 4.7 The open positions panel and AI position review

**Agent O positions** shows, per open trade: symbol, side, volume, entry, SL,
TP, **R**, floating P&L, the AI's last action — and clicking a row shows the
full **thesis / invalidation / management plan**. The **🔍 AI review now**
button forces an immediate re-read of every open trade.

What the AI can do on review, and how it is constrained:

| AI action | How it is executed | Guard |
|---|---|---|
| `HOLD` | nothing (recorded) | — |
| `TIGHTEN` | `new_sl` validated: correct side of price, ≥ broker min stop distance, better than the current stop; then sent and **verified** | refused if it would be rejected |
| `CLOSE` | full close (broker verified) | only if **AI may close on invalidation** is on |

Plus the deterministic protections that do not need the AI: break-even, ATR
trail, time stop, max hold, stop repair, broker reconciliation.

## 4.8 Fast vs deep mind, model choice, temperature, cost

| Setting | Use when | Cost/latency |
|---|---|---|
| `Mind = fast` | Scalper, Intraday; most demo work | 2–4 s, cheapest; reasoning tokens off |
| `Mind = deep` | Day Trader, Swing Trader; weekly review | 30 s+, more tokens, better structured reasoning |
| `Brain = quant` | API down, or as the **control group** | free, instant |
| `Model override` | stronger model for deep/higher timeframes | — |
| `Temperature` | 0.2–0.3 — anything above 0.5 makes the JSON less consistent | — |

Note: in the 8770 instance the override is `deepseek-v4-pro`; in the 8771
instance it is `deepseek-flash`. **Pick one and standardise**, otherwise your
results are not comparable across runs.

## 4.9 Paper vs live

| | Paper | Live orders (broker) |
|---|---|---|
| What happens | fills simulated at bid/ask, P&L simulated | real order on the MT5 account (demo here) |
| Broker rejects (invalid stops/volume) | never happens | happens — and the desk handles it |
| Slippage, spread, requotes | none | real |
| Use in | Stage 1 (learning the diary, testing mandates) | Stage 2+ (true forward test) |

Set with **Execution → LIVE orders (broker) / Paper**. The setting is per Agent O
(`agent_o.paper`); Auto/Strategy/Grind have their own (`engine.paper`).

> In the current build the Agent O default is `paper: true`, but **your settings
> file has `paper: false`** — Agent O is sending real orders to Deriv-Demo. That
> is the right place to be *after* Stage 1, not before.

## 4.10 The operating routine

**Before you arm it (5 minutes)**

1. MT5 open, logged in, algo trading allowed; `curl …/api/health` → connected
2. One dashboard only
3. Watchlist ≤ 10 symbols, all with `spread/ATR` sane (the market-read table
   shows it)
4. Persona chosen; risk %, conviction, caps set per §7.4
5. Mandate written in the persona's timeframes
6. Execution = Paper (Stage 1) or LIVE on demo (Stage 2)
7. ⚙︎ Settings → ⚡ Test connection → OK

**During the session (every 20–30 min)**

* Read the **last thought** and a few diary rows. Are the WAITs sensible?
* Look at **Agent O positions**: every open trade must show SL and TP. No SL
  = stop and investigate (the manager should have repaired it).
* Check the governor line: if it says *risk ×0.5, 15 min pause*, that is the app
  protecting you. Do not override it.

**At the end of the day (10 minutes — the part that makes you money)**

1. `python3` the summary snippet in §1.10 — write the day's numbers down:
   trades, wins, avg R, net.
2. Read the closed trades' **close_reason**: how many were `SL`, `TP`, `AI close`,
   `time stop`? A strategy whose exits are mostly `time stop` has no edge.
3. Ask: **did any single decision break a rule I set?** If yes, fix the rule, not
   the trade.
4. Log the equity. One line per day, in a text file. In two weeks you will have
   the only data that matters.

---
# Part 5 — Strategy Mode: make the desk trade your playbook

## 5.1 From plain English to machine rules

**🎯 Strategy Mode** is the bridge between how you think and what a machine can
check. Type your strategy in the **Your strategy** box (plain English), press
**Parse strategy** — optionally with **Let the LLM refine the rules** ticked —
and read the rules box that appears.

Two layers are produced:

1. **Deterministic parser** (`strategies.parse_strategy_text`) — regex
   extraction of concrete numbers and keywords:

| Extracted key | Triggered by, e.g. |
|---|---|
| `min_rr` | "minimum RR 2", "risk reward of 1.8" |
| `rsi_buy` | "RSI below 40" (buy ceiling) |
| `rsi_sell` | "RSI above 60" (sell floor) |
| `min_adx` | "ADX above 22" |
| `max_sl_atr` | "stop 2*ATR" |
| `risk_pct` | "risk 1% per trade" |
| `max_trades` | "max 3 trades" |
| `ema_fast` | "EMA 20 …" |
| `side` | "long only" / "short only" |
| `trend_follow_only` | "with the trend", "trend follow" |
| `engines` | keywords: pullback / breakout / BOS / retest / sweep / liquidity / order block / FVG / imbalance / SMC / EMA / momentum / ADX / MACD / trend / Bollinger / mean reversion / fade / range |
| `asset_classes` | "volatility", "synthetic", "boom/crash", "step index", "jump", "range break", "forex", "metals", "crypto", … (only if you mention them and ≤3 classes) |
| `entry_tf`, `confirm_tf` | two timeframes mentioned, e.g. "M5 entries with H1 confirmation" |
| `sessions` | "london", "new york", "asia" |

2. **LLM interpretation** (when enabled) — the model returns
   `interpretation` (2–4 sentences: what this trader is really doing, the edge,
   and what the desk must NOT do), `risk_notes`, and may refine every rule
   (`min_rr`, `min_confidence`, `min_adx`, `rsi_buy`, `rsi_sell`, `max_sl_atr`,
   `risk_pct`, `engines`, `side`, `trend_follow_only`, `asset_classes`,
   `sessions`, `entry_tf`, `confirm_tf`).

Example:

> *"I trade trend pullbacks on M1 when the M15 trend is up. Buy when RSI drops
> below 40 and price touches EMA20, risk 1% per trade, minimum RR 2, ADX above
> 22, long only, volatility indices."*

→ `engines=[trend_pullback, ema_stack_momentum]`, `side=BUY`, `rsi_buy=40`,
`min_adx=22`, `min_rr=2`, `risk_pct=1`, `asset_classes=[volatility]`,
`trend_follow_only=True` … and the LLM adds an interpretation the desk keeps.

## 5.2 How the rules gate every signal

`strategies._rules_gate()` runs on **every** candidate signal before it can
become a trade:

| Rule | Gate |
|---|---|
| `rsi_buy` | a BUY is blocked if entry-TF **RSI > rsi_buy** → *"RSI 46.2 above the strategy's buy ceiling 40"* |
| `rsi_sell` | a SELL is blocked if RSI < rsi_sell |
| `min_adx` | blocked if `max(ADX HTF, ADX LTF) < min_adx` |
| `side` | BUY-only / SELL-only |
| `engines` | the Analyst may only use the engines you allowed |
| `asset_classes` | symbols outside your classes are ignored |
| `sessions` | outside your sessions → no trades |
| `risk_pct`, `min_rr` | used by the Risk Manager for sizing and target |

And the LLM's **interpretation** is shown on screen and passed to the Analyst,
so the mechanical desk "knows" what you meant.

> **The honest limit:** the parser is keyword-based, so it can only enforce what
> it can parse. Write numbers and engine keywords explicitly ("RSI below 40",
> "minimum RR 2", "ADX above 22", "liquidity sweep", "order block", "FVG",
> "breakout retest", "pullback"). Poetic descriptions get an LLM
> interpretation but no enforceable numbers.

## 5.3 The strategy → mandate pipeline

```
your text ──► Parse strategy (rules + interpretation)
          ──► Run Strategy Mode       (mechanical engines gated by the rules)
          ──► Agent O → Mandate       (the same text, followed by the LLM)
```

Agent O's **Mandate** field defaults to your Strategy-Mode text if you leave it
empty, and the desk's interpretation is passed along with it. So one good piece
of writing can drive both the mechanical desk and the AI trader.

## 5.4 A template that survives contact with the market

Copy this, fill it in, and keep it under 200 words:

```
I trade:            <symbols or asset class>
Bias timeframe:     <TF> — bias is LONG when <condition>, SHORT when <condition>, else no trade
Setup timeframe:    <TF> — I wait for <one or two triggers: sweep / CHoCH / BOS / FVG retest / EMA pullback / breakout-retest>
Entry timeframe:    <TF> — enter on <trigger>. Do not enter if price is already > <X> ATR from the level
Stop:               beyond <the swing / the FVG / the order block>, never tighter than the broker minimum
Target:             at least <N>R, or the opposite side of the <TF> range
Filters:            ADX above <N>, RSI <below/above N> for entries, spread below <N>×ATR, ATR% above <N>
Sessions:           <any | london | new york | asia>
Risk:               <N>% per trade, max <N> open, max <N> trades per day
Never:              <your 1–2 red lines — e.g. no counter-trend trades, no trades in the last hour of the session>
```

Then use **Backtest Lab** (§6.3) with *"Use my Strategy Mode text"* ticked to
check whether the rules you just wrote would have made money on 1 500 candles
of history before any AI touches them.

---

# Part 6 — The other modes

## 6.1 Auto Mode

The classic pipeline, run mechanically over the watchlist:

```
🔭 Researcher  →  🧠 Analyst  →  🛡️ Risk Manager  →  ⚖️ Supervisor
   (market brief)   (6 engines)     (size, vetoes)      (order + management)
```

| Control | Notes |
|---|---|
| Watchlist | see Part 3 — this is the same list |
| **Analyst filters** | Min confidence (default 62) · Max spread × ATR (0.35) · Min ATR % (0.02) · sessions · asset classes |
| **▶ Start / ⤳ Scan now** | each scan produces setups; the Risk Manager sizes or vetoes each one with a reason (visible in the Subagents pane) |
| **Auto-execute** | off = every plan waits for your **approve / reject** in the UI |
| `engine.paper` | paper or broker orders for Auto/Strategy/Grind |

Use Auto Mode when you want **many mechanical opinions** (and a paper trail of
vetoes). It is also the mode whose signals feed the quant brain in Agent O.

## 6.2 Grind Mode

Auto Mode plus an aggressive compounding layer:

| Setting | Default | Meaning |
|---|---|---|
| Profit target (USD) / (% equity) | 50 / 0 | stop when the target is hit (`stop_on_target`) |
| Risk per trade (%) | 1.5 | before the aggression multiplier |
| **Aggression 1–10** | 5 | multiplies risk (see `risk.aggression_multiplier`) |
| Max concurrent | 4 | |
| Max trades / minute · hour · day | 1 / 6 / 20 | trade-rate caps |
| Daily loss limit (%) | 5 | halt for the day |
| Time stop (minutes) | 45 | close stale trades |
| Target RR | 1.5 | |
| Compound equity · Trail to breakeven at 1R | on | |

Grind is the mode that produced most of the real trades in your `trades.json`
today, at 3 % risk per trade with `min_rr 1.2`. **Treat it as the most
dangerous mode in the app**: it is designed to trade often and compound, and
that is exactly the profile that destroys accounts when the edge is not proven.
If you use it: aggression 2–3, risk ≤ 0.5 %, daily loss limit 3 %.

## 6.3 Backtest Lab

🧪 **Backtest Lab** replays the same engines and filters on **real MT5
history** for **any broker symbol**:

| Field | Notes |
|---|---|
| Symbol | any of the 730 (e.g. `Volatility 75 Index`) |
| LTF / HTF | e.g. M5 / M15, M15 / H1 |
| Candles | 1500 is a good default (more = slower) |
| Min confidence | 62 |
| Target RR | 2.0 |
| Use my Strategy Mode text | applies your rules + engines |

Output: **net return, win rate, profit factor, expectancy in R, max drawdown,
Sharpe, equity curve, results by strategy, full trade log**. Fills are
conservative — if the stop and the target are both touched in one candle, the
**stop wins**.

How to use it properly:

1. Backtest **the geometry** you intend to trade live (same LTF/HTF/RR/min
   confidence as the persona you'll arm).
2. Run it on **all** symbols of your watchlist. Keep the symbols with PF > 1.2
   and ≥ 30 trades in-sample.
3. Change one parameter at a time. Ten variants per symbol is data snooping; two
   is research.
4. Remember the gap: the backtest tests the **mechanical engines**, not Agent
   O's LLM. It tells you whether the *symbol + timeframe + R:R* combination has
   an exploitable structure at all. If the mechanical version is hopeless on a
   symbol, the LLM has to be extraordinary to fix it there.

## 6.4 Subagents & Live Activity

* **🤖 Subagents** — the four pipeline agents, their status, last message, run
  counters, latency. If the Risk Manager is vetoing everything, read its reasons
  here.
* **📡 Live Activity** — the raw event stream (SSE) of every message, veto and
  order.

---

# Part 7 — Risk: where the money is actually made

## 7.1 The sizing formula, with live numbers

```
risk_amount  = equity × risk_per_trade_pct / 100 × governor_factor
stop_distance = max(idea_stop, broker_min_stop × 1.10 + spread)        (capped by persona max_sl_atr × ATR)
volume        = risk_amount / (stop_distance × value_per_unit)          → rounded DOWN to vol_step, ≥ vol_min, ≤ vol_max
```

Live examples (equity $6 336, **0.75 %** risk → budget **$47.52**):

| Symbol | TF | ATR | Stop (×ATR) | Risk per lot | **Volume** | Margin (1:1000) |
|---|---|---|---|---|---|---|
| Volatility 75 Index | M5 | 125.4 | 175.5 (1.4×) | $175.58 | **0.271** | $11.4 |
| Volatility 25 Index | M5 | 3.72 | 5.21 (1.4×) | $5.21 | **9.12** | $6.9 |
| Volatility 100 (1s) Index | M1 | 4.90 | 5.39 (1.1×) | $5.39 | **8.81** | $13.7 |
| Volatility 10 Index | M15 | 4.60 | 8.27 (1.8×) | $8.27 | **5.74** | $5.6 |
| Step Index | M5 | 2.88 | 4.03 (1.4×) | **$40.25** | **1.18** | $8.6 |
| XAUUSD | M5 | 3.11 | 4.35 (1.4×) | **$435.46** | **0.109** | $50 |
| EURUSD | M15 | 0.0006 | 0.00110 (1.8×) | **$109.43** | **0.43** | $46 |

Read the two bold columns together: the *same* risk budget produces 0.271 lots
of Volatility 75 and 0.109 lots of gold, because one lot of gold is worth 100×
more per point. The app does this for you; what you must decide is the **budget**.

Same table at **5 %** risk (your current setting): V75 **1.805 lots**, V100(1s)
**58.75**, Step **7.87**, XAUUSD **0.728**. One 1R loss = **$317**.

## 7.2 The three dials that decide whether you survive

| Dial | Setting | What it really controls | Safe range (demo → live) |
|---|---|---|---|
| **Risk per trade** | `agent_o.risk_per_trade_pct` (Agent O) · `risk.risk_per_trade_pct` (other modes) | the size of every loss | **0.5–1.0 %** demo · **0.25–0.5 %** live |
| **Daily loss limit** | `risk.max_daily_loss_pct` | after this much loss today, Agent O stops opening trades | **2–4 %** — never above 5 |
| **Max open trades** | `agent_o.max_open` | how many simultaneous bets | **2–3** |

The arithmetic to keep in your head:

* **Risk per trade × max open = maximum simultaneous exposure.**
  5 % × 10 = half your account on at the same time. 0.75 % × 3 = 2.25 %.
* **A losing streak of 5 is normal.** Even with a 45 % win rate, 5 losses in a
  row happens roughly every 25 trades. At 5 % risk that is **−23 % of equity**;
  at 0.75 % it is **−3.7 %**.
* The daily loss limit is the only thing that stops a bad day from becoming a
  bad month. It works **only if it's set sensibly** — see next.

## 7.3 Audit of your current settings (read this today)

These are the values your desk is running with right now (8771 instance,
`data/settings.json`), with what they mean:

| Setting | Your value | Default / safe | What it does to you |
|---|---|---|---|
| `agent_o.persona` | **scalper** | intraday | the hardest persona on synthetic indices (see 8.2) |
| `agent_o.risk_per_trade_pct` | **5.0 %** | 0.75 % | **$317 per trade** on $6 336 equity. 6.7× the default |
| `agent_o.max_open` | **10** | 3 | up to **50 % of equity** at risk simultaneously |
| `agent_o.max_trades_per_day` | **2000** | 25 | the daily cap is effectively disabled |
| `agent_o.max_trades_per_hour` | 6 | 6–8 | still the only rate limit in force |
| `agent_o.scan_interval` | **5 s** | 20–30 s | ~12× more scans → more LLM calls, more temptation |
| `agent_o.min_conviction` | 62 (persona forces **68**) | 62–70 | fine |
| `agent_o.paper` | **false (LIVE orders)** | true | real orders on Deriv-Demo |
| `agent_o.mind` / `model` | fast / deepseek-flash | fast | fine for testing |
| `risk.risk_per_trade_pct` | **3 %** | 1 % | Auto/Strategy/Grind risk 3 % per trade |
| `risk.max_daily_loss_pct` | **100 %** | 3 % | **the daily loss guard can never fire** |
| `risk.max_drawdown_pct` | **100 %** | 8 % | the drawdown halt can never fire |
| `risk.min_rr` | 1.2 | 1.5 | low — allows thin-R trades |
| `market.watchlist` | **26 symbols** | 6–10 | 24 symbols per scan (cap) → API cost, diluted attention |
| `engine.paper` | **false** | true | Grind/Auto/Strategy also trade for real |

**What this configuration did today** (from `data/trades.json`, 07:27 → 09:00):

* **27 closed real (broker) trades, net −$2 537, 26 % win rate, mean −0.24R**
* Agent O alone: 3 trades, −$498.96, mean −0.42R → triggered the governor
* median `risk_amount` per real trade **$224.65** (≈3.5 % of equity)
* the largest single risk taken: **$741.35**
* balance **$6 336.49** — down from roughly $8 000 at the start of the day; the Grind engine was still running while this guide was being written

**The lesson is not "the app is broken".** The governor fired correctly, the
daily guard could not fire because it was set to 100 %, and the size was chosen
by you, not by the AI. A 5 % per-trade risk on a strategy whose real expectancy
is still unknown is not a strategy — it is a coin-flip with an accelerated
clock. **Set the numbers in §7.4 before the next session.**

## 7.4 Recommended setting blocks

### Block A — "Stage 1: learn the machine" (paper)

```
Agent O:  persona = intraday     risk = 0.50 %   min conviction = 68
          max open = 2           max trades/day = 8     max/hour = 2
          scan = 30 s            mind = fast             temperature = 0.25
          Execution = Paper      Auto-execute = on      AI reviews = on
          close on invalidation = on
Risk:     risk_per_trade_pct = 0.5   max_daily_loss_pct = 2.0
          max_drawdown_pct = 6       max_open_trades = 2      min_rr = 1.8
Watchlist: 6–8 symbols (Volatility 75, 25, 10, 100 (1s), XAUUSD)
Engine:   engine.paper = true
```

### Block B — "Stage 2: demo forward test" (real orders, small risk)

```
Agent O:  persona = intraday or daytrader   risk = 0.75 %   min conviction = 65–68
          max open = 3    max trades/day = 12   max/hour = 3   scan = 25 s
          Execution = LIVE orders (broker)     mind = fast
Risk:     risk_per_trade_pct = 0.75   max_daily_loss_pct = 3.0
          max_drawdown_pct = 8        max_open_trades = 3      min_rr = 1.8
```

### Block C — "Stage 3: small live money" (only after §9.4)

```
Agent O:  persona = daytrader (or swing)   risk = 0.25–0.5 %   min conviction = 68
          max open = 2    max trades/day = 5   scan = 45 s    mind = deep for swing
Risk:     max_daily_loss_pct = 2.0    max_drawdown_pct = 6    max_open_trades = 2
```

You can apply these directly in the Agent O pane + ⚙︎ Settings, or by editing
`data/settings.json` **while the dashboard is stopped** (it caches settings in
memory; editing the file under a running instance does nothing — this is exactly
why the 8770 instance is still running old values).

## 7.5 The mathematics of "making a lot of money"

**Expectancy in R** is the only number that matters:

```
E = win_rate × avg_win_R − (1 − win_rate) × avg_loss_R
```

With a 2R target and 1R stops:

| Win rate | Expectancy | Meaning |
|---|---|---|
| 30 % | −0.10R | losing system |
| 33.3 % | **0.00R** | break-even before costs |
| 40 % | **+0.20R** | a genuinely good edge |
| 45 % | +0.35R | excellent, rare, usually means your stops are too tight |
| 50 % | +0.50R | almost certainly curve-fitted |

**What +0.20R does to the account** at 0.75 % risk and 6 trades/day:

```
per trade   = 0.20R × 0.75 % = +0.15 % of equity
per day     = 6 × 0.15 %      = +0.90 % of equity   (compounding)
per month   = 20 trading days ≈ +19 % (before drawdowns, slippage, costs)
```

That is the *ceiling* of a good month if everything is real. Expect roughly
half of it once slippage, spread, missed fills and human impatience are paid
for — and expect **−8 to −12 % drawdowns inside that month** as normal. Nobody
compounds 20 % a month forever; the realistic professional target is **3–8 % a
month** with a maximum drawdown under 10 %.

**How many trades until you know?** With per-trade R volatility around 1R, the
standard error of your mean R is `1/√n`:

| Trades | Standard error on mean R | What you can conclude |
|---|---|---|
| 10 | ±0.32R | nothing |
| 30 | ±0.18R | smoke test only |
| 100 | ±0.10R | a +0.2R edge is barely distinguishable from luck |
| 300 | ±0.06R | you have a result |

So: **judge nothing on 10 trades.** The app's own diary is designed to get you
to 100+ trades with the smallest possible tuition fee — that is why Stages 1 and
2 exist and why Stage 1 is paper.

---

# Part 8 — Your demo account, honestly

## 8.1 What the account says right now

From the live bridge and `data/trades.json` at 08:57, 18 Dec 2026
(equity moves with the open positions — the balance and the closed-trade
numbers are the stable ones):

| | Value |
|---|---|
| Account | login **5856944**, server **Deriv-Demo** (from `credentials.env` and the bridge command line) |
| Balance | **$6 336.49** (equity was $5 985–$6 111 with the open trades floating) |
| Leverage | 1:1000 |
| Open positions | **4** (1 Agent O · 3 engine, one of them Grind still running on the 8771 instance) |
| Closed trades today | **38** (27 real, 11 paper) |
| Real (broker) closed | **27 trades · 26 % win rate · net −$2 537 · mean −0.24R** |
| Paper closed | 11 trades · 45 % win rate · net +$2 717 |
| Agent O (scalper) | 3 trades · 0 wins · **−$498.96** · mean −0.42R |
| Governor state | `factor 0.5 · conviction +8 · streak 3 · 15 min pause` |

The gap between the paper number (+$2 717) and the real number (−$2 537) is
exactly why **paper results are not results**. The paper trades never faced a
broker rejection, a real spread, or a real requote.

## 8.2 Real money vs paper in your own data

| | Real (broker) | Paper (simulated) |
|---|---|---|
| trades | 27 | 11 |
| win rate | **26 %** | 45 % |
| net | **−$2 537** | +$2 717 |
| characteristics | normal stops (broker minimum + ATR), some AI closes | very tight stops (e.g. 0.98 on Volatility 10 Index), 2R targets |

**What this tells you:**

1. The mechanical modes at 3 % risk with `min_rr 1.2` on 24 symbols are **not
   profitable** yet: 26 % win rate at ~1R average loss is a losing system.
2. The paper trades look good because fills are free. Never make a decision from
   paper P&L alone.
3. Agent O's three scalper trades all lost, **but all three were closed by the AI
   itself, early** (−0.48R, −0.46R, −0.32R) rather than at full −1R. That is the
   invalidation logic working: it lost 0.42R on average instead of 1.00R.
   3 trades is not a sample. It is a signal that the Scalper persona on
   Volatility 100 (1s) in a fast market is fighting noise.

## 8.3 What the AI did well

* **Refused to trade**: 96 recorded decisions, the majority WAIT with specific
  reasons ("price at 91–97 % of range, RSI 70+, Stoch 86–94, BB %B 86–99 %
  across M1/M5/M15 — overextended").
* **Closed dead trades itself** with written invalidations (see §1.8).
* **Respected the broker's geometry**: stops widened to the broker minimum when
  needed, trades refused when the minimum lot overshot the budget.
* **The risk governor adapted** after three losses — exactly as designed.

## 8.4 Three defects found while writing this guide

1. **R-multiple display bug in the legacy engine modes** (not Agent O).
   In `agents.py` the break-even move rewrites `sl` to ~entry; `r_now` is then
   computed against the *new* stop, so a 2R win can be displayed as **101.99R**
   and a small BE loss as −0.02R. The **P&L ($) is correct**; the R column for
   Auto/Strategy/Grind rows is not. Agent O's R is computed against the original
   stop and is correct (for broker closes it is `pnl / risk_amount`).
   *Workaround:* judge engine rows by $ P&L; fix is a one-line change (store the
   initial stop as `sl0` and compute R against it) — worth doing.
2. **`account_type` from the MCP bridge says `"real"` on a demo account.**
   Never rely on it; verify in the MT5 window (§2.3).
3. **Two dashboard instances share one `data/` folder** and the launcher
   silently uses the next free port. Run one instance (§2.4).

None of these affects Agent O's execution safety (verified stops, verified
closes). They affect how you *read* the numbers, which is why they are written
here.

---
# Part 9 — The profitability playbook

This is the part the hype never gives you: a sequence. Do it in order. Each
stage has an **exit condition** — you do not advance until it is met.

## 9.1 Stage 0 — Backtest the geometry (week 1)

**Goal:** find out which (symbol, timeframe, R:R) combinations have a pulse,
before any AI is involved.

1. ⚙︎ Settings → set risk block **A** (§7.4). Stop both dashboards except one.
2. 🧪 Backtest Lab, for each of Volatility 75, Volatility 25, Volatility 10,
   Volatility 100 (1s), XAUUSD:
   * run 1: LTF M5 / HTF M15, 1500 candles, min confidence 62, target RR 2.0
   * run 2: LTF M15 / HTF H1, same settings
   * run 3: the same with *Use my Strategy Mode text* ticked
3. Write the results in a table: symbol, LTF/HTF, trades, win %, PF, expectancy
   R, max DD.
4. **Exit condition:** you have 2–4 symbol/timeframe pairs with PF > 1.2 and
   ≥ 30 trades. Those become your **watchlist for Stage 1**. Everything else is
   removed from the watchlist.

## 9.2 Stage 1 — Paper forward test (weeks 1–2)

**Goal:** learn to read the diary, test your mandate, at zero risk.

1. Watchlist = the Stage 0 winners (≤ 6 symbols). Preset name: `Stage1`.
2. 🧠 Agent O: persona **Intraday**; risk **0.5 %**; min conviction **68**; max
   open **2**; max trades/day **8**; scan **30 s**; mind **fast**;
   **Execution = Paper**.
3. Mandate = your strategy in the persona's timeframes (§4.5).
4. Start Agent O. Let it run for **2 full sessions** (or 48 hours of synthetics).
5. Each evening: write the daily numbers + read 10 diary rows.
6. **Exit condition:** ≥ 40 closed paper trades on the persona, and you can
   explain, in one sentence, why each of the last 5 losing trades lost. If you
   can't explain them, you don't yet know whether it's the strategy or the noise
   → stay in Stage 1 and change one thing (mandate or persona or symbol).

## 9.3 Stage 2 — Demo, real fills, 30 trades per persona (weeks 2–5)

**Goal:** the only number that counts — real fills on Deriv-Demo.

1. Apply risk block **B**; **Execution = LIVE orders (broker)**.
2. Run **one persona at a time**, 30+ trades each, **same watchlist and same
   mandate** for every persona (so you can compare personas honestly):

| Persona | Trades needed | What to watch for |
|---|---|---|
| 🕐 Intraday | 30 | are 2R targets actually reached, or do time stops cut everything? |
| 📅 Day Trader | 20 (= 4–10 days) | quality of the 2–5 daily decisions; H1/H4 consistency |
| 🌊 Swing Trader | 10 (= 2–4 weeks) | needs overnight/weekend holding; check swap costs |
| ⚡ Scalper | 30 | **spread ÷ ATR on the entry TF**. If it's > 0.2 on your symbols, the scalper cannot win — remove it from the plan |

3. Between personas: keep the **same** risk so the R-multiples are comparable.
4. Track **expectancy in R** and **average MAE** (how far a trade went against
   you before working).
5. **Exit condition:** at least one persona with **≥ 30 real trades and mean
   R > +0.05 after costs**. That is the minimum evidence of an edge. If no
   persona gets there after 100 total trades, **change the mandate, not the
   risk** (and re-run Stage 0).

## 9.4 Stage 3 — Small live

**Goal:** pay tuition in cents, not dollars.

1. **Live account money you can afford to lose entirely.**
2. Risk block **C**: 0.25 % per trade, max open 2, max/day 5, daily loss limit
   2 %, max drawdown 6 %.
3. One persona (the Stage 2 winner), one watchlist (≤ 4 symbols), one mandate.
4. Run **30 trades** and compare your live mean R with your demo mean R. Anyone
   who trades both will tell you: live is worse — by 20–50 %. If the edge
   survives that haircut, you have something.
5. **Never** increase risk after winning streak. Increase risk only after
   100+ live trades with positive expectancy — and never above 1 %.

## 9.5 The scaling ladder

| Stage | Risk/trade | Total open risk | Advance when |
|---|---|---|---|
| 1 Paper | 0.5 % | ≤ 1 % | 40 trades, diary understood |
| 2 Demo | 0.75 % | ≤ 2.25 % | ≥ 30 real demo trades, mean R > 0 |
| 3 Live small | 0.25 % | ≤ 0.5 % | 30 live trades, mean R > 0 |
| 4 Live standard | 0.5 % | ≤ 1.5 % | 100 live trades, mean R > 0, max DD < 10 % |
| 5 Live max | 1.0 % | ≤ 3 % | 300 live trades, mean R ≥ +0.10, max DD < 12 % |

Rule that has saved every survivor: **the risk % goes up only when the trade
count goes up**, never because the last trade won.

## 9.6 The drawdown protocol

Written in advance so you don't have to think when it happens:

| Equity drawdown | Action |
|---|---|
| −3 % | do nothing — normal noise |
| −6 % | cut `risk_per_trade_pct` in half; read the last 20 trades' diary |
| −10 % | **stop Agent O.** Paper only until you can name the cause (mandate / symbol / regime) |
| −15 % | stop entirely. Re-run Stage 0 backtests. The system as configured has no edge |

The governor will do part of this automatically (risk ×0.5 after 3 losses,
15-minute pause). It cannot know your account-level drawdown — that's your job.

## 9.7 The pre-session checklist

Print it. Tick it.

```
[ ] MT5 running, logged in to the DERIV-DEMO account (verify in the window title)
[ ] ONE dashboard running (lsof -nP -iTCP:8770-8780 -sTCP:LISTEN | grep Python)
[ ] /api/health → "connected": true, "mode": "mcp"
[ ] Watchlist ≤ 8 symbols, preset loaded
[ ] Persona chosen and its timeframes match the mandate
[ ] risk per trade ≤ 1 %   |   daily loss limit 2–4 %   |   max open ≤ 3
[ ] Execution = Paper (Stage 1) or LIVE on demo (Stage 2)
[ ] Mandate written, ends with a WAIT rule
[ ] ⚙︎ Settings → ⚡ Test connection → OK
[ ] Today's equity written in the log file (data/daily_equity.txt)
```

## 9.8 What "profitable" will look like in the numbers

After a month of Stage 2, a working setup looks like this:

```
trades            120–200  (Intraday, 8 symbols, 2 sessions/day)
win rate          38–46 %
avg win           1.6–2.1R
avg loss          −0.9 to −1.1R   (AI closes some early → slightly better than −1R)
expectancy        +0.10 to +0.30R
profit factor     1.2–1.5
max drawdown      6–12 % of equity
net               +3 % to +10 % of equity per month at 0.75 % risk
```

Anything much better than that in a first month is almost certainly luck (or a
sample of 12 trades). Anything worse than **expectancy −0.05R** over 100+ trades
is a system that does not work as configured — and the fix is to change the
mandate/symbol/persona, not to double the risk.

---

# Part 10 — Automation & API reference

The dashboard is a thin client over a local HTTP API. Everything you can click
you can script.

**GET**

| Endpoint | Returns |
|---|---|
| `/api/health` | `{ok, uptime, connected, mode, catalog, agent_o}` |
| `/api/state` | the whole desk: account, positions, trades, engine, agent_o, settings, catalog meta |
| `/api/stream` | SSE event stream (what Live Activity shows) |
| `/api/candles?symbol=…&tf=M5&count=180` | candles + contract spec |
| `/api/quote?symbol=…` | bid/ask |
| `/api/broker/symbols?q=volatility&cat=volatility&limit=200` | catalogue search |
| `/api/watchlist` | current watchlist + presets + meta |
| `/api/agent_o/state` | Agent O snapshot (config, personas, stats, positions, diary, market read, governor) |
| `/api/journal?n=200` · `/api/llm/providers` | journal lines · provider metadata |

**POST** (JSON body)

| Endpoint | Body | Does |
|---|---|---|
| `/api/connect` | `{login, password, server, mode}` | connect MT5 |
| `/api/disconnect` | — | disconnect |
| `/api/settings` | partial settings object | patch settings |
| `/api/engine/start` | `{mode: "auto"\|"strategy"\|"grind"\|"agent_o"}` | start a mode |
| `/api/engine/stop` | — | stop the engine |
| `/api/engine/scan` | `{mode}` | one scan now |
| `/api/engine/approve` · `/api/engine/reject` | `{index}` | manual approval flow |
| `/api/backtest` | `{symbol, ltf, htf, candles, min_confidence, tp_rr, strategy_text?}` | run a backtest (saves the report in `data/backtests/`) |
| `/api/strategy/parse` | `{text, use_llm}` | parse your strategy |
| `/api/llm/test` · `/api/llm/models` | `{provider, api_key, model, base_url}` | test / list models |
| `/api/close` | `{trade_id}` | close a trade |
| `/api/watchlist/add` | `{symbol}` or `{symbols: [...]}` | add (strict validation) |
| `/api/watchlist/remove` | `{symbol}` | remove |
| `/api/watchlist/group` | `{cat, limit}` | add top-N of a class |
| `/api/watchlist/clear` | — | empty the list |
| `/api/watchlist/preset` | `{action: "save"\|"load"\|"delete", name, symbols}` | presets |
| `/api/broker/sync` | — | re-read symbols + specs from MT5 |
| `/api/agent_o/start` · `/api/agent_o/stop` | — | arm / disarm Agent O |
| `/api/agent_o/persona` | `{persona: "scalper"\|"intraday"\|"daytrader"\|"swing"}` | switch persona |
| `/api/agent_o/scan` · `/api/agent_o/review` | — | force a scan / force an AI review |
| `/api/agent_o/close` | `{trade_id}` | close an Agent O trade |

**Examples**

```bash
BASE=http://127.0.0.1:8770

# is the desk alive and connected?
curl -s $BASE/api/health

# switch to paper, 0.5 % risk, 2 open trades, scan every 30 s
curl -s -X POST $BASE/api/settings -H 'Content-Type: application/json' -d '{
  "agent_o": {"paper": true, "risk_per_trade_pct": 0.5, "max_open": 2,
              "scan_interval": 30, "min_conviction": 68, "max_trades_per_day": 8},
  "risk": {"max_daily_loss_pct": 2.0, "max_drawdown_pct": 6.0,
           "risk_per_trade_pct": 0.5, "min_rr": 1.8}
}'

# add symbols, save a preset
curl -s -X POST $BASE/api/watchlist/add  -H 'Content-Type: application/json' -d '{"symbol":"Volatility 75 Index"}'
curl -s -X POST $BASE/api/watchlist/preset -H 'Content-Type: application/json' -d '{"action":"save","name":"Stage1"}'

# pick the Intraday persona, arm Agent O
curl -s -X POST $BASE/api/agent_o/persona -H 'Content-Type: application/json' -d '{"persona":"intraday"}'
curl -s -X POST $BASE/api/agent_o/start

# look at the last decisions
curl -s $BASE/api/agent_o/state | python3 -c "import sys,json; d=json.load(sys.stdin)['agent_o']; [print(x.get('symbol'), x.get('decision'), x.get('conviction'), (x.get('reason') or '')[:90]) for x in d.get('decisions',[])[:10]]"

# stop everything
curl -s -X POST $BASE/api/agent_o/stop
curl -s -X POST $BASE/api/engine/stop
```

**Scheduling** — with the desk running headless (`--no-browser`), use `launchd`,
`cron` or the ARIA scheduler to start/stop Agent O around sessions, e.g. only
during London/NY. Example cron lines (macOS: `crontab -e`):

```cron
# arm Agent O at 07:05 on weekdays, disarm at 20:00
5 7 * * 1-5  curl -s -X POST http://127.0.0.1:8770/api/agent_o/start
0 20 * * 1-5 curl -s -X POST http://127.0.0.1:8770/api/agent_o/stop
```

---

# Part 11 — Tests & verification

The repo ships 44 offline unit tests plus two live helpers. Run them after any
change, and after a crash:

```bash
cd "/Users/aacellular/Downloads/AYT ATM"
python3 -m unittest discover -s tests -v            # 44 tests, no broker needed
AYTATM_LIVE=1 python3 -m unittest discover -s tests -v   # + live broker test

python3 tests/smoke_agent_o.py "Volatility 75 Index" scalper             # watch the AI think (no order)
python3 tests/smoke_agent_o.py "Volatility 75 Index" scalper --execute   # …and send it
python3 tests/live_lifecycle.py "Volatility 75 Index" intraday           # order → review → close
```

What is covered by the offline suite: broker-spec sizing and geometry (including
the real Deriv rows: Volatility 100 (1s) min lot 1.0, Step Index $10/point,
Volatility 75 min stop 107.7), validation refusals, the governor, watchlist
management and presets, strategy parsing and the rules gate, backtest
accounting, settings deep-merge (including preset deletion).

`tests/live_lifecycle.py` is the end-to-end proof: it places a real order on the
connected account, verifies the SL/TP on the broker position, runs an AI review,
closes it and verifies the position is gone.

---

# Part 12 — Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `connected: false` | MT5 not running / not logged in / bridge down | open MT5, log in, ⚙︎ Settings → Reconnect; check `pgrep -fl metatrader_mcp` |
| Dashboard opens on 8771 instead of 8770 | another instance holds the port | `lsof -nP -iTCP:8770 -sTCP:LISTEN` → kill the old one (§2.4) |
| Settings edits do nothing | you edited `data/settings.json` under a running instance | edit via the UI, or stop → edit → start |
| `Invalid volume` | computed size below the broker's min lot | the app refuses and tells you; pick a symbol with a smaller min lot or a bigger account |
| `Invalid stops` | stop inside the broker minimum | Agent O widens automatically; if it still fails it closes the trade |
| Broker rejects a symbol | not in MT5 Market Watch | ⟳ Sync broker, or add it in MT5 |
| Agent O only says WAIT | conviction bar, or genuinely no setup | read the diary reasons; lower `min_conviction` a little (not below 60) or use a faster persona |
| Agent O says `no LLM reply` | API key/quota/timeout | ⚙︎ Settings → Test connection; the quant brain covers while it's down |
| `stop … wider than the {persona} limit` | the model proposed a huge stop | drop that symbol from the watchlist or use a higher-timeframe persona |
| `daily loss limit hit` | cap reached | wait for tomorrow, or investigate why (don't raise the cap) |
| `risk governor pause` | 3 losses in a row | let it pause 15 min — that's the design |
| Paper P&L looks amazing | paper has no spread/requote | judge on real orders only (§8.2) |
| R column shows 101R on engine trades | known cosmetic bug (§8.4) | judge engine rows by $ |
| No positions appear in MT5 after a "success" | MCP reports success on rejected requests | fixed in 2.0: the desk re-reads positions; check `data/journal.jsonl` for the broker message |
| The app is slow | 24-symbol watchlist, MCP calls are serial | cut the watchlist to ≤ 10, raise `scan_interval` |
| Everything is fuzzy, nothing makes sense | you have two instances writing one `data/` folder | §2.4 |

---

# Part 13 — Glossary

| Term | Meaning here |
|---|---|
| **Agent O** | the LLM trader: personas, chart read, decision contract, execution, management |
| **Persona** | a complete trading plan (timeframes, risk, stops, targets, caps, cadence) |
| **Mandate** | your strategy text that Agent O must follow |
| **House rule** | a hard validation in `AGENT_O.validate()` the model cannot bypass |
| **Guard** | a portfolio-level block in `AGENT_O.guard()` (caps, daily loss, pause) |
| **Governor** | adaptive risk based on Agent O's own last 10 trades |
| **Brain** | LLM or quant ensemble |
| **Mind** | fast (reasoning off) or deep (chain-of-thought) |
| **Chart read** | the multi-timeframe structured brief the model receives |
| **ATR** | average true range — the volatility ruler everything is measured in |
| **R** | one unit of risk: distance from entry to stop. +2R = you made twice what you risked |
| **Expectancy** | average R per trade — the only measure of edge |
| **PF** | profit factor: gross wins ÷ gross losses |
| **Spec** | the broker's contract specification (lot step/min/max, value per unit, min stop, digits, spread) |
| **value_per_unit** | $ gained/lost per 1.0 price move per 1 lot (Step Index ≈ 10, EURUSD ≈ 100 039) |
| **min stop** | broker's minimum SL/TP distance in price units |
| **Quant brain** | the six mechanical engines voting |
| **Governor pause** | 15-minute cool-off after 3 consecutive losses |
| **Paper** | simulated fills, no broker |
| **Stage 0–3** | the four-phase adoption plan in Part 9 |
| **BOS / CHoCH** | break of structure / change of character — market-structure events |
| **FVG / OB** | fair-value gap / order block — price inefficiency zones |
| **Sweep** | wick through a prior swing that closes back inside (stop hunt) |

---

# Appendix A — settings.json reference

Top-level keys with their code defaults (`aytalgo/config.py`). Remember: the
running instance holds these in memory — change them via the UI or restart.

```
mt5        mode(auto|mcp|direct|sim), login, password, server, terminal_path, mcp_command, connected
llm        enabled, provider, model, api_key, base_url, temperature(0.2), max_tokens(900), timeout(60),
           providers{name:{api_key, model, base_url}}
market     watchlist[], presets{name:[symbols]}, max_scan_symbols(24), htf(M15), ltf(M1),
           candles_htf(300), candles_ltf(180), min_confidence(62), max_spread_atr(0.35),
           min_atr_pct(0.02), sessions[any], asset_classes[any]
risk       risk_per_trade_pct(1.0), max_daily_loss_pct(3.0), max_drawdown_pct(8.0), max_open_trades(3),
           max_positions_per_symbol(1), min_rr(1.5), breakeven_at_r(1.0), partial_tp_pct(0),
           max_spread_multiple(0.45), margin_buffer_pct(25.0), leverage_cap(0)
strategy   engine(auto|custom), active[6 engines], custom_text, custom_rules{}, interpretation,
           entry_tf(M1), confirm_tf(M15)
grind      enabled, profit_target_usd(50), profit_target_pct(0), aggression(5), risk_per_trade_pct(1.5),
           max_trades_per_minute(1), max_trades_per_hour(6), max_trades_per_day(20), max_concurrent(4),
           compound(true), trail_to_breakeven(true), time_stop_minutes(45), stop_on_target(true),
           daily_loss_limit_pct(5.0)
agent_o    persona(scalper), enabled, auto_execute(true), brain(llm|quant), mind(fast|deep), model,
           temperature(0.25), max_tokens(1100), min_conviction(62), risk_per_trade_pct(0.75),
           max_open(3), max_trades_per_day(25), max_trades_per_hour(8), max_llm_calls_per_min(10),
           scan_interval(20), manage_interval(6), review_open_positions(true),
           close_on_invalidation(true), paper(true), use_watchlist(true), symbols[],
           persona_overrides{}, mandate, last_thought, last_decision_at
engine     mode(idle|auto|strategy|grind|agent_o), paper(true), scan_interval(12), manage_interval(5),
           auto_execute(true), max_signals_per_scan(2)
ui         port(8770), open_browser(true)
```

Your current (non-default) values are listed in §7.3.

---

# Appendix B — File map

```
AYT ATM/
├── AYT_ATM.py                  launcher (server + browser / --webview / --no-browser / --backend)
├── app.py                      same launcher under its old name
├── run.command · run.bat       double-click launchers
├── README.md                   technical README
├── docs/
│   ├── TUTORIAL.md             ← this document
│   ├── TUTORIAL.html           this document, styled (open in a browser)
│   ├── agent_o_live.png · agent_o_ready.png · watchlist_manager.png
├── aytalgo/
│   ├── config.py               settings, secrets (chmod 600), journal
│   ├── symbols.py              broker catalogue, watchlist, presets, spec sync
│   ├── mt5link.py              MCP / direct / simulator link, spec-aware orders, verification
│   ├── risk.py                 sizing from spec, geometry, guard rails, daily tracker
│   ├── agento.py               AGENT O (personas, chart read, LLM, validation, execution, management)
│   ├── agents.py               Researcher / Analyst / Risk Manager / Supervisor
│   ├── strategies.py           6 engines + strategy parser + rules gate
│   ├── indicators.py           indicators + structure (BOS/CHoCH, S/R, FVG, OB, sweeps …)
│   ├── llm.py                  16-provider router
│   ├── engine.py               orchestration (auto / strategy / grind / agent_o)
│   ├── server.py               HTTP + SSE API
│   ├── store.py                trade store + event bus
│   ├── backtest.py             backtest lab
│   ├── data/broker_catalog.json   730 broker symbols with specs (shipped copy)
│   └── web/                    index.html · app.js · watchlist.js · agent_o.js · styles.css
├── tools/mt5_specs_dump.py     runs inside the MT5 Wine bottle → live contract specs
├── tests/                      test_aytatm.py (44 tests) · smoke_agent_o.py · live_lifecycle.py
├── data/
│   ├── settings.json           your settings (chmod 600)
│   ├── trades.json             every trade
│   ├── agent_o_decisions.jsonl every AI decision incl. WAITs
│   ├── journal.jsonl · agent_activity.jsonl
│   ├── broker_catalog.json     runtime catalogue (after ⟳ Sync broker)
│   └── test_runs/              evidence of development test trades
└── logs/                       app.log · http.log
```

---

# Appendix C — Copy-paste recipes

**Check the desk is healthy, in one line**

```bash
curl -s http://127.0.0.1:8770/api/health | python3 -m json.tool
```

**Show the last 10 AI decisions in plain text**

```bash
cd "/Users/aacellular/Downloads/AYT ATM" && tail -n 10 data/agent_o_decisions.jsonl | python3 -c "
import sys, json
for l in sys.stdin:
    r = json.loads(l)
    print(f\"{r.get('time','')[-8:]:>8} {r.get('symbol','')[:24]:24s} {r.get('decision',''):4s} c={r.get('conviction',0):>5} #{r.get('source','')[:4]} {(r.get('reason') or '')[:80]}\")"
```

**Real vs paper P&L summary** — the snippet in §1.10.

**Switch to paper mode and safe risk immediately (API)**

```bash
B=http://127.0.0.1:8770
curl -s -X POST $B/api/agent_o/stop
curl -s -X POST $B/api/engine/stop
curl -s -X POST $B/api/settings -H 'Content-Type: application/json' -d '{
 "agent_o":{"paper":true,"risk_per_trade_pct":0.5,"max_open":2,"max_trades_per_day":8,
            "max_trades_per_hour":2,"scan_interval":30,"min_conviction":68},
 "risk":{"risk_per_trade_pct":0.5,"max_daily_loss_pct":2.0,"max_drawdown_pct":6.0,"max_open_trades":2,"min_rr":1.8},
 "engine":{"paper":true}}'
```

**Trim the watchlist to 6 symbols and save it as "Stage1"**

```bash
B=http://127.0.0.1:8770
curl -s -X POST $B/api/watchlist/clear
for s in "Volatility 75 Index" "Volatility 25 Index" "Volatility 10 Index" \
         "Volatility 100 (1s) Index" "XAUUSD" "Volatility 30 Index"; do
  curl -s -X POST $B/api/watchlist/add -H 'Content-Type: application/json' -d "{\"symbol\":\"$s\"}" >/dev/null
done
curl -s -X POST $B/api/watchlist/preset -H 'Content-Type: application/json' -d '{"action":"save","name":"Stage1"}'
curl -s $B/api/watchlist
```

> ⚠️ `/api/watchlist/clear` empties the list before adding — this is deliberate,
> so do it when the engine is stopped.

**Run a backtest from the shell**

```bash
curl -s -X POST http://127.0.0.1:8770/api/backtest -H 'Content-Type: application/json' \
  -d '{"symbol":"Volatility 75 Index","ltf":"M5","htf":"M15","candles":1500,
       "min_confidence":62,"tp_rr":2.0}' \
  | python3 -c "import sys,json;d=json.load(sys.stdin);print({k:d.get(k) for k in ('ok','return_pct','win_rate','profit_factor','expectancy_r','max_drawdown_pct','trades','sharpe','elapsed_s')})"

# with your Strategy Mode text applied (the UI sends the textarea content as strategy_text):
#   ... -d '{"symbol":"Volatility 75 Index","ltf":"M5","htf":"M15","candles":1500,
#            "min_confidence":62,"tp_rr":2.0,"strategy_text":"I trade pullbacks ... "}'
```

**Daily log line (append to `data/daily_equity.txt`)**

```bash
cd "/Users/aacellular/Downloads/AYT ATM" && python3 - <<'PY' | tee -a data/daily_equity.txt
import json, time, urllib.request
s = json.load(urllib.request.urlopen("http://127.0.0.1:8770/api/state", timeout=10))
acc = s.get("account") or {}
ao = s.get("agent_o") or {}
st = ao.get("stats") or {}
print(f"{time.strftime('%Y-%m-%d %H:%M')}  equity={acc.get('equity')}  "
      f"ao_trades={st.get('trades')}  ao_net={st.get('net_pnl')}  ao_avgR={st.get('avg_r')}  "
      f"governor={st.get('governor', {}).get('note', '') if isinstance(st.get('governor'), dict) else (ao.get('governor') or {}).get('note','')}")
PY
```

---

# Appendix D — Hard limits of this system

Knowing what a tool cannot do is half of using it well.

1. **No guarantee of profit.** The LLM's judgement is probabilistic; the house
   rules bound the damage, they do not create an edge.
2. **The AI only sees what the brief contains.** Three timeframes per persona and
   30 raw candles. A mandate written in timeframes the persona does not read is
   partially invisible to the model (see §4.5).
3. **The AI cannot see news, sentiment, economic calendars, or other traders.**
   It sees price structure and indicators. On scheduled news, forex and gold can
   jump through stops — that risk is yours to manage (don't run Agent O through
   NFP/CPI if you care).
4. **MT5 is on Wine.** If the terminal crashes or logs out, the desk loses its
   eyes. `data/trades.json` still has the open positions and their broker ids; the
   manager re-attaches when the link returns.
5. **The MCP bridge can lie.** Success on a rejected order — already handled by
   verification everywhere, but never add a new code path that trusts it.
6. **Paper mode is not a simulator of reality.** No spread, no slippage, no
   requotes, no partial fills. Real orders are the only evidence.
7. **Backtests are the mechanical engines only** — not the LLM — and they assume
   the stop wins when both stop and target are hit in one candle. Real results
   are worse than a good backtest.
8. **Synthetic indices are simulated instruments** offered by the broker with a
   spread cost. They are the only "market" the LLM sees 24/7 — but they are
   still a house game with a house edge in the spread.
9. **Two dashboard instances share one data folder** and corrupt each other's
   view. One at a time.
10. **The R-multiple column on legacy engine trades is wrong** (see §8.4).
    Trust $ P&L there; trust Agent O's R.

---

*End of manual — AYT ATM 2.0 · generated 18 Dec 2026 from the live build in
`/Users/aacellular/Downloads/AYT ATM`.*
