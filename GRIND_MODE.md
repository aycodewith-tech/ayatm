# Grind Mode — how it really works (AYT ATM 2.3.0)

> **2.3.0 update — read this first.** Grind Mode no longer borrows "the same strategy
> ensemble as Auto Mode" (Auto Mode was removed in 2.3.0). Grind Mode now trades **one
> of 20 mechanically defined strategies** from `aytalgo/grindlib.py`, which you
> **back-test on your own broker data and then choose**. Every one of them is a
> step-gated playbook (`aytalgo/playbook.py`): a trade can only be sent when every step
> of that strategy has been satisfied, in order — if a step does not align, there is no
> trade. The risk, sizing, aggression curve, targets and hard stops described below are
> unchanged and still apply. Pick the strategy in **🔥 Grind Mode → Pick a Grind
> strategy** (back-test first if you want). See `UPGRADE_2.3.0.md` §3.

> Grind Mode is **not** an AI and it does **not** predict the market.
> It is a *capital-allocation engine*: the same strategy ensemble as Auto Mode
> finds the trades, and Grind adds four things on top of them —
> **a profit target, a risk-per-trade stake you choose, an aggression curve, and hard stops.**
> This document explains every line of that logic, with the real numbers, so you
> can decide with your eyes open.

---

## 1. One-paragraph summary

You start Grind. The desk snapshots your **equity** at that moment. Every
`scan_interval` seconds (12 s by default) the Researcher → Analyst pipeline
scans your watchlist and proposes setups. For each setup the Risk Manager sizes
the position so that **losing the stop costs `risk_per_trade_pct × aggression`
percent of your equity** (never more). The Supervisor confirms it (paper or
live) and the trade is placed **with its stop-loss and take-profit already
attached and verified on the broker**. Every 5 s the Supervisor manages open
trades: breakeven move at +1R, time stop, and reconciliation with the broker's
real fills. After every scan the engine compares your **live equity** with the
snapshot: when the gain reaches the **profit target** it stops; when the loss
reaches the **loss limit** it stops. That is the whole machine.

```
                 ┌──────────── every 12 s (scan_interval) ─────────────┐
 watchlist ──►  RESEARCHER.scan()  ──►  ANALYST.analyse()  ──►  setups[]
 (any broker                          (6 strategy engines,
  symbol)                              confidence ≥ 62)
                                              │
                                              ▼
                                   RISK_MANAGER.plan(mode="grind")
                        risk %  ×  aggression curve  ×  broker contract spec
                        + every hard guard (R:R, spread, margin, rate caps…)
                                              │
                                              ▼
                                   SUPERVISOR.confirm()  ──► execute()  ──► broker / paper
                                              │
                 ┌──────────── every 5 s (manage_interval) ────────────┐
                 │ SUPERVISOR.manage(mode="grind")                      │
                 │  breakeven at +1R · time stop · broker reconciliation│
                 └──────────────────────────────────────────────────────┘
                                              │
                                              ▼
                                   ENGINE._grind_check()
                            equity − start_equity  ≥ target ?  stop  🎯
                            equity − start_equity  ≤ −limit ?  stop  🛑
```

Code map: `aytalgo/engine.py` (`start`, `_tick`, `_grind_check`, `_trade_counts`),
`aytalgo/agents.py` (`RiskManager.plan` grind branch, `Supervisor.manage`),
`aytalgo/risk.py` (`aggression_multiplier`, `validate_signal`),
`aytalgo/web/app.js` (`renderGrind`, `#btn-grind-save`, `#btn-grind-start`).

---

## 2. What Grind changes compared with Auto Mode

| Stage | Auto Mode | **Grind Mode** |
|---|---|---|
| Watchlist / timeframes | `market.watchlist`, `market.htf` + `market.ltf` | identical |
| Setups | 6 engines, `market.min_confidence` (62) | identical |
| Risk per trade | `risk.risk_per_trade_pct` (1 %) | **`grind.risk_per_trade_pct`** |
| Stake multiplier | none | **`aggression` 1–10 → ×0.5 … ×2.8** |
| Take profit | `risk.target_rr` (2.0R) | **`grind.target_rr`** (1.5R) |
| Position size maths | broker contract spec | identical (same code path) |
| Trade-rate caps | none | **per minute / hour / day + max concurrent** |
| Profit target & stop | none | **`_grind_check` stops the engine** |
| Management | breakeven, time stop | same **+ the two switches below** |

Everything below the "Setups" line is shared with Auto Mode — the watchlist
work, the broker-spec sizing, the "verify SL/TP at the broker" logic, the paper /
live switch.

### 2.1 Fixed in 2.2.0 — two switches that used to be decorative

In 2.1.0 the Grind pane showed **Compound equity** and **Trail to breakeven at
1R** checkboxes but nothing read them. 2.2.0 wires both:

| Switch | On (default) | Off |
|---|---|---|
| **Compound equity** (`grind.compound`) | risk is a % of **live equity** → the stake grows as the account grows, shrinks as it shrinks | **fixed stake**: the stake is computed once from the equity the grind *started* with (`risk_equity = start_equity`) → the money risked per trade never grows |
| **Trail to breakeven at 1R** (`grind.trail_to_breakeven`) | when a trade reaches `+risk.breakeven_at_r` (1.0R) the stop is moved to entry ± 0.02R | **the stop stays exactly where it was** for the life of the trade in Grind Mode (Auto / Strategy / Agent O keep their normal breakeven behaviour) |

Code: `risk_equity` in `agents.py:RiskManager.plan` (lines ~438-443), `be_at` in
`agents.py:Supervisor.manage` (line ~680), `mode=self.mode` passed by
`engine.py:_tick`, `grind_state=self.grind` passed by `engine.py:scan_once`.

Tested: `tests/test_filling_and_grind.py::GrindCompoundTest` and `GrindBreakevenTest`
(8 tests). `GrindDefaultsTest::test_every_grind_default_is_actually_used_somewhere`
fails the build if a grind knob ever becomes decorative again.

---

## 3. The stake: `risk_per_trade_pct × aggression`

```
risk_equity  = live equity            (compound ON)
             = start equity           (compound OFF)
risk_amount  = risk_equity × risk_per_trade_pct / 100 × aggression_multiplier(aggression)
risk_amount  = min(risk_amount, 25 % of free margin)      ← hard ceiling
volume       = risk_amount / (stop_distance × value_per_unit), snapped to the lot step
```

Aggression curve (`risk.aggression_multiplier`, non-linear on purpose so that the
top of the slider is *not* a linear "I'll just double it"):

| aggression | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 |
|---|---|---|---|---|---|---|---|---|---|---|
| multiplier | 0.50 | 0.70 | 0.85 | 1.00 | 1.15 | 1.35 | 1.60 | 1.90 | 2.30 | **2.80** |

**Effective risk per trade** = `risk_per_trade_pct × multiplier` (the Grind pane
now prints this number next to the slider and in the runes, with a ⚠️ when it
exceeds 5 %):

| risk% ↓ / aggr → | 3 | 5 | 7 | 10 |
|---|---|---|---|---|
| 0.5 % | 0.43 % | 0.58 % | 0.80 % | 1.40 % |
| 1.0 % | 0.85 % | 1.15 % | 1.60 % | **2.80 %** |
| 1.5 % | 1.28 % | 1.73 % | 2.40 % | **4.20 %** |
| 3.0 % | 2.55 % | 3.45 % | 4.80 % | **8.40 %** |
| 10 % | 8.50 % | 11.50 % | 16.00 % | **28.00 %** ⚠️ |

### Worked example (derivatives, real broker specs)

Account **$10,000** · risk 1.5 % · aggression 5 (×1.15) → stake **$172.50** per trade.

* Setup: **Volatility 75 Index SELL** at 42,100, ATR-based stop 42,250 (150 points).
* Broker spec: value per unit ≈ **$1.00 per 1.0 price move per lot**, lot step 0.001, min lot 0.01, **minimum stop distance 107.7**.
* 172.50 / (150 × 1.00) = 1.15 lot → snapped to **1.150**. If the stop is hit you lose ≈ **$172.50**.
* Take profit at `grind.target_rr` 1.5 → 42,100 − 1.5×150 = **41,875**. A win pays ≈ **$258.75**.
* If the broker's contract paid $10 per point per lot (Step Index) the same
  $172.50 buys **0.115 lot** — the code computes this from the synced contract
  spec, never from a hard-coded pip value.

---

## 4. Every hard guard that can veto the trade

The Risk Manager (`risk.validate_signal`) plus the grind block append a veto
reason to the plan; a vetoed plan is **never** sent. In the Activity feed you
see `SYMBOL SIDE VETOED — <reason>`.

| Guard | Setting | Default | Veto text you will see |
|---|---|---|---|
| Minimum reward:risk | `risk.min_rr` | 1.5 | `R:R 0.91 below the minimum 1.50` |
| Daily loss vs **day's opening equity** | `risk.max_daily_loss_pct` | 3 % | `Daily loss limit hit … trading halted` |
| Drawdown from peak equity | `risk.max_drawdown_pct` | 8 % | `Max drawdown breached … trading halted` |
| Open trades | `risk.max_open_trades` | 3 | `Max open trades reached (3/3)` |
| One position per symbol | `risk.max_positions_per_symbol` | 1 | `Already 1 position(s) on …` |
| Spread too expensive | `risk.max_spread_multiple` | 0.45×ATR | `Spread 15.43 is 0.62x ATR — too expensive to enter` |
| Margin buffer | `risk.margin_buffer_pct` | 25 % | `Not enough free margin (risk buffer)` |
| Stop inside the spread | built-in | 1.8× spread | `stop distance … is < 1.8x the spread — not tradable` |
| Stop closer than the broker minimum | contract spec | — | widened automatically to the broker's minimum (info message) |
| **Max trades / minute** | `grind.max_trades_per_minute` | 1 | `Grind: max trades/minute reached (1)` |
| **Max trades / hour** | `grind.max_trades_per_hour` | 6 | `Grind: max trades/hour reached (6)` |
| **Max trades / day** | `grind.max_trades_per_day` | 20 | `Grind: max trades/day reached (20)` |
| **Max concurrent** | `grind.max_concurrent` | 4 | `Grind: max concurrent positions reached (4)` |
| **Grind loss limit** | `grind.daily_loss_limit_pct` | 5 % | `Grind: daily loss limit hit (5.21%)` |
| Price ran away since the analysis | Supervisor drift check | 0.35R | `price moved 0.41R from the analysed entry — order skipped` |
| Signals per scan | `engine.max_signals_per_scan` | 2 | best confidence wins, the rest are dropped |

Trade counts come from the desk's own trade log (`STORE.trades[*].opened_at`):
trades opened in the last 60 s / 3600 s / 86400 s.

> **Read this twice about the two "loss limits".**
> `grind.daily_loss_limit_pct` is measured against the **equity the grind run
> started with** — it is a *round* stop that fires `ENGINE.stop()` once, whether
> the run lasted 10 minutes or 10 hours. It is **not** reset at midnight.
> `risk.max_daily_loss_pct` is measured against the **day's opening equity** and
> only halts new entries until the next day. Both are vetoes; neither closes
> the trades you already have — the broker's stops do that.

---

## 5. Target, stop, and the progress ring

`start("grind")` snapshots `start_equity` and computes the target:

```
target_usd = grind.profit_target_usd                       (if profit_target_pct == 0)
target_usd = start_equity × profit_target_pct / 100        (if profit_target_pct > 0 — overrides the USD value)
```

Every scan, `_grind_check` recomputes:

```
equity       = broker equity right now (floating P&L included)
gain         = equity − start_equity
progress_pct = clamp(gain / target_usd × 100, 0…100)     ← the ring in the pane
```

| Condition | What the engine does |
|---|---|
| `gain ≥ target_usd` and `grind.stop_on_target` is on | sets `hit = True`, emits **🎯 GRIND TARGET HIT**, calls `ENGINE.stop()` — the run is over until you start it again |
| `gain ≤ −grind.daily_loss_limit_pct %` | emits **🛑 GRIND LOSS LIMIT**, calls `ENGINE.stop()` |
| anything else | keeps going, ring shows the progress |

The **Grind progress** card shows: start equity, current equity, gain (USD and
%), target, realised desk P&L, aggression, risk per trade, effective risk per
trade (USD + %), compounding on/off, breakeven rule, trades per minute · hour ·
day, and the stop reason (`—` while running).

> Restarting a grind takes a **new** equity snapshot. If you stop at +8 % and
> restart, the target counts from the new level.

---

## 6. Position management while the grind runs

`SUPERVISOR.manage(settings, mode="grind")` runs every `engine.manage_interval` (5 s):

1. **Breakeven move** — once the trade is ≥ `risk.breakeven_at_r` (1.0R) in
   profit **and** `grind.trail_to_breakeven` is on **and** it hasn't been moved
   yet: stop → entry ± 0.02R (paper: stored; live: `modify_position` on the
   broker, verified by re-reading the position). Message: `🔒 VOL75: moved stop to
   breakeven 42003.00 at +1.02R`. It only ever moves **towards** the entry — a
   winner is never turned back into a bigger risk.
2. **Time stop** — if the trade is older than `grind.time_stop_minutes` (45) and
   is **not** yet +0.25R, it is closed (paper or broker). Message: `⏱ Time stop:
   … closed after 45m with 0.11R`. *(This one is read from the grind block in
   every engine mode — it is the desk's general "dead trade" rule.)*
3. **Broker reconciliation** — for live trades: if the broker no longer has the
   position, the desk reads the deal history (`get_deals`) and records the
   **real** profit, exit price and reason (`SL hit at broker`, `TP hit at broker`,
   `closed at broker`). That is why the trade log shows broker reality, not the
   plan's hopes.
4. **Paper fills** — in paper mode the bid/ask is checked against SL/TP and the
   trade is closed at the level, marked `SL` or `TP`.

---

## 7. The honest odds (run the numbers before you run the money)

Grind Mode has no edge of its own. Its result is a function of **win rate**,
**R:R** and **stake**. `tools/grind_odds.py` Monte-Carlos the exact equity path
this engine will take (compound or fixed stake, stop at target / loss limit):

```
python3 tools/grind_odds.py --scan --rr 1.5 --risk 1.5 --agg 5 --target 10 --loss 5
```

```
reward 1.5R · stake 1.5% x agg 5 (1.73%) · target +10% · loss limit -5% · compound
break-even win rate at 1.5R = 40.0% (before spread)

  win%  edge?  P(target)   P(stop)  P(neither)
    35     no      17.7%     82.3%        0.0%
    40    yes      33.1%     66.9%        0.0%
    45    yes      51.3%     48.7%        0.0%
    50    yes      67.6%     32.4%        0.0%
    55    yes      79.9%     20.1%        0.0%
    60    yes      88.1%     11.9%        0.0%
```

Read that correctly: **with a 45 % win rate (a real, modest edge) and a 1.5R
target you still lose the −5 % limit before the +10 % target in almost half the
runs.** The target being twice the loss limit is what makes it a coin flip
instead of a slam dunk. Make the target smaller than the loss limit and the
probability flips the other way — at the cost of taking profit earlier.

Break-even win rate = `1 / (1 + R:R)` before costs:

| `grind.target_rr` | break-even win rate | you need |
|---|---|---|
| 1.0R | 50.0 % | more than half your trades right |
| 1.5R | 40.0 % | 2 in 5 |
| 2.0R | 33.3 % | 1 in 3 |
| 3.0R | 25.0 % | 1 in 4 |

Spread is a real cost on every trade. On Volatility 75 the spread is ~15 price
points — on a 150-point stop that is **0.1R per trade**; on a 60-point stop it
is 0.25R. A 1.5R target with a 0.1R cost needs ≈44 % instead of 40 % (the cost is paid on winners and losers: `p×(1.5−0.1) = (1−p)×(1+0.1)`).

### Your own demo log, so far (copied from 2.1.0, `data/trades.json`)

| Mode | closed trades | wins | win % | net P&L |
|---|---|---|---|---|
| strategy | 17 | 8 | 47.1 % | **+$3,722.34** |
| grind | 7 | 2 | 28.6 % | −$458.00 |
| auto | 9 | 2 | 22.2 % | −$2,191.50 |
| agent_o | 3 | 0 | 0 % | −$498.96 |
| idle (manual tests) | 7 | 2 | 28.6 % | +$109.08 |
| **all** | **43** | **14** | **32.6 %** | **+$682.96** |

Grind at 28.6 % wins with a 3R target is only just above its 25 % break-even —
which is exactly why the outcome was slightly red. This is the number to beat,
not the marketing.

---

## 8. Using it, step by step

1. **Connect** the MT5 bridge (Header → Connect; `connected: true`).
2. **Watchlist** — make sure the symbols you want are in Auto Mode → Watchlist
   (any broker symbol: Volatility, Boom/Crash, Step, Jump, forex, metals, crypto…).
3. **Paper first.** `engine.paper` is `true` by default. If it is `false` you are
   sending **real orders** to whatever account is connected (Deriv-Demo is still
   a demo — `account_type: demo` in `/api/state`; a live account is not).
4. Open **🔥 Grind Mode** and set:
   * *Profit target* — e.g. `$250` or target % `+5`;
   * *Risk per trade* — start at **1.0–1.5 %**;
   * *Aggression* — start at **4 or 5** (×1.0–1.15) → effective risk 1.0–1.7 %;
   * *Max concurrent* 2–3, *trades/minute* 1, */hour* 6, */day* 15–20;
   * *Daily loss limit* **5 %** (a real stop you can live with);
   * *Time stop* 45 min, *Target RR* 1.5, **Compound** on, **Trail to breakeven** on, **Stop engine at target** on.
5. **Save**, then **🔥 Start Grind**. The engine starts in `grind` mode, snapshots
   equity and begins scanning.
6. **Watch** the Activity feed (`⚖️ risk`, `✅ LIVE EXECUTED`, `🔒 breakeven`,
   `⏱ time stop`, `🎯 GRIND TARGET HIT`), the Grind progress runes and the
   Trade log.
7. **Let the stops do their job.** Do not widen a stop, do not restart the grind
   after a loss limit to "get it back" — the limit exists because of that instinct.

### Recommended starting presets

| | Conservative | Balanced | Aggressive (only with a proven edge) |
|---|---|---|---|
| risk per trade | 0.5 % | 1.0 % | 1.5 % |
| aggression | 3 (×0.85) | 5 (×1.15) | 7 (×1.6) |
| **effective risk** | **0.43 %** | **1.15 %** | **2.40 %** |
| target RR | 1.5 | 1.5 | 1.5–2.0 |
| profit target | +3 % | +5 % | +8 % |
| loss limit | −2 % | −4 % | −5 % |
| compound | off (fixed stake) | on | on |
| trail to BE | on | on | on |
| trades / min · hr · day | 1 · 4 · 10 | 1 · 6 · 15 | 1 · 8 · 20 |
| max concurrent | 2 | 3 | 3 |

### ⚠️ What is in your copied `data/settings.json` right now

The 2.2.0 folder was copied with your 2.1.0 settings, and they are **not** a
starting preset — they are a stress test:

| setting | your value | what it means |
|---|---|---|
| `grind.risk_per_trade_pct` × `aggression` | 10 % × 10 (×2.8) | **28 % of equity per trade** (capped at 25 % of free margin) — two losses ≈ −50 % of the account |
| `grind.daily_loss_limit_pct` | 50 | the run only stops after losing half the start equity |
| `risk.max_daily_loss_pct` / `max_drawdown_pct` | 100 / 100 | effectively **disables** the desk-wide daily-loss and drawdown guards |
| `risk.min_rr` | 1.2 | accepts setups barely above 1R |
| `grind.profit_target_usd` | 50,000 | no reachable target → the run is bounded only by the loss limit |
| `engine.paper` | **false** | orders go to the broker (Deriv-Demo right now) |

Change these to the Balanced column before you press Start, especially the
`100` loss/drawdown limits — with those at 100 % the only thing protecting the
account is `grind.daily_loss_limit_pct` and the per-trade stop.

---

## 9. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `MT5 not connected: …` on Start | Bridge not connected → Header → Connect (or `POST /api/mt5/connect`) |
| Engine starts but the feed shows `0 setups` | The analysts found nothing above `market.min_confidence` (62) or outside the sessions / asset classes filter; or the watchlist is empty |
| Many `VETOED — R:R 1.20 below the minimum 1.50` | `grind.target_rr` is below `risk.min_rr` → lower `risk.min_rr` or raise `target_rr` |
| Many `VETOED — stop distance … < 1.8x the spread` | Scalping a wide-spread synthetic on M1; use a higher timeframe or a lower-spread symbol |
| `Grind: max trades/hour reached (6)` | Working as designed — raise the cap only if the edge survives more trades |
| `🔥 Start Grind` says `already running in agent_o mode` | Stop the other engine first (one engine at a time) |
| Ring shows `0 %` but trades are running | Progress is measured in **equity** (floating P&L included), not realised P&L |
| Stop reason shows a loss limit after restart | `self.grind` is reset on start; if it fires immediately the equity is already below the start − limit (e.g. floating loss carried over) |
| `Order FAILED … unsupported filling mode` | Fixed in 2.2.0 — see `UPGRADE_2.2.0.md` (the desk now negotiates FOK/IOC/RETURN with the broker). On a Windows PC use the new folder; the old one still hard-codes IOC |

---

## 10. Grind vs Agent O vs Auto vs Strategy — which one?

| | Auto | Strategy | **Grind** | Agent O |
|---|---|---|---|---|
| Who decides | 6 strategy engines + confidence score | same engines gated by **your text** | same as Auto | **the LLM reads 3 timeframes** and decides (quant fallback) |
| Cost | none | none | none | LLM tokens (metered in the Token Vault) |
| Risk model | `risk.*` | rules + `risk.*` | `grind.*` + aggression + rate caps | per-persona risk, AI conviction, governor |
| Target / kill-switch | none | none | **profit target + loss limit** | daily/hourly caps, loss-streak governor |
| Closes trades | only SL/TP + BE + time stop | same | same | **the AI can close on thesis invalidation** |
| Best for | set-and-forget scanning | a written edge you trust | **a mechanical edge you have already measured**, with compounding discipline | market judgement where levels / structure matter |

Rule of thumb: use **Strategy Mode** (or Backtest Lab) first to find out whether
an edge exists at all. Use **Grind** to run that edge with discipline. Use
**Agent O** when the decision needs chart reading. Never use Grind with a stake
you would not be willing to lose twice in a row — because it will happen.

---

## 11. Settings reference (`data/settings.json` → `grind`)

| key | default | meaning |
|---|---|---|
| `enabled` | false | set true by `start("grind")`; bookkeeping flag |
| `profit_target_usd` | 50 | stop the run at `start_equity + this` |
| `profit_target_pct` | 0 | if > 0 overrides the USD target (`start_equity × pct / 100`) |
| `aggression` | 5 | 1–10 → ×0.5 … ×2.8 on the stake |
| `risk_per_trade_pct` | 1.5 | stake as % of risk equity (before the aggression multiplier) |
| `max_trades_per_minute` | 1 | hard rate cap |
| `max_trades_per_hour` | 6 | hard rate cap |
| `max_trades_per_day` | 20 | hard rate cap (rolling 24 h, not calendar) |
| `max_concurrent` | 4 | open trades cap on top of `risk.max_open_trades` |
| `compound` | true | true = risk % of live equity · false = fixed stake off start equity |
| `trail_to_breakeven` | true | move stop to BE at `risk.breakeven_at_r` in grind mode |
| `time_stop_minutes` | 45 | close a trade older than this if it is < +0.25R |
| `target_rr` | 1.5 | take-profit distance in R (clamped 0.8 … 5.0) |
| `stop_on_target` | true | stop the engine when the target is reached |
| `daily_loss_limit_pct` | 5.0 | round stop: `gain_pct ≤ −limit` → stop the engine |

Backtest note: Grind's extra logic is pure risk overlay, so a Backtest Lab run
of the same engines / symbols / timeframes tells you the **win rate** to feed
into `tools/grind_odds.py`. Do that before going live.
