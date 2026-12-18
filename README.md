# AYT ATM — AI Trading Desk for MetaTrader 5

**Version 2.3.2** · pure Python standard library at runtime · macOS + Windows

> 2.3.2 gives the three modes **their own brain**. **Strategy Mode** is a step builder:
> an ordered list of entry steps the desk must satisfy in order — no step can be skipped,
> and if a step does not align there is **no trade**. **Auto Mode is removed**; **Agent
> Mode** asks a few questions, curates several strategies and lets you pick one, which
> then becomes the hard gate. **Grind Mode** ships a library of **20 strategies you can
> back-test** on your own broker data before choosing. **MetaTrader 5 is now actually
> found on Windows** (registry, `origin.txt`, all drives, broker-named folders, both
> `terminal.exe` and `terminal64.exe`). See §13 and `UPGRADE_2.3.0.md`.
> 2.2.0 fixed **"unsupported filling mode" (retcode 10030) on Windows** — see §12 and
> `UPGRADE_2.2.0.md`.
> 2.1.0 adds the **🪙 Token Vault** — LLM token/cost metering, budgets, consumption profiles
> (low / medium / high / custom) and a cost calculator — see §11 and `UPGRADE_2.1.0.md`.
> 2.0.1 (stability/honesty patch) is documented in `UPGRADE_2.0.1.md` and §10.

A multi-agent MetaTrader 5 trading desk with a live web dashboard.

Two things make this build different from AYTalgo 1.0:

| | AYTalgo 1.0 | **AYT ATM 2.0** |
|---|---|---|
| Watchlist | hard-coded list of FX pairs, type a symbol and hope | **broker symbol catalogue** — every symbol your broker lists (730 on Deriv: Volatility, Boom/Crash, Step, Jump, Range Break, forex, metals, crypto, stocks…) is searchable, inspectable and addable |
| Synthetic indices | could not really trade them | **broker-spec sizing** — lot step, min lot, value per price unit, minimum stop distance and digits all come from the broker's own contract specification |
| AI | LLM as a "review overlay" | **Agent O** — an AI trader with 4 personas that reads the chart, decides, executes, protects and closes trades |
| Strategy Mode | parsed text, most rules unused | the LLM *understands* the strategy (plain-English interpretation) and the parsed rules **gate every signal** |
| Safety | trust the broker replies | every order / stop change / close is **verified against the broker's position list** (the MCP server reports success even on rejected requests) |

---

## 1. Quick start

```bash
cd "AYT ATM"
python3 AYT_ATM.py                # dashboard opens in your browser (port 8770)
python3 AYT_ATM.py --webview      # native desktop window (needs pywebview)
python3 AYT_ATM.py --no-browser   # headless (server only)
python3 AYT_ATM.py --backend sim  # offline simulator (no MT5 needed)
```

On macOS you can also double-click **`run.command`**, on Windows **`run.bat`**.

The dashboard signs in automatically when the MT5 link is up; otherwise use the
sign-in card (login / password / server / backend).  `Auto` tries, in order:
**MCP server over stdio** → **MetaTrader5 python module** (Windows) →
**built-in simulator**.

> In MT5: **Tools → Options → Expert Advisors → Allow algorithmic trading** must be enabled.

---

## 2. The watchlist fix — why synthetics did not work before

AyTalgo 1.0 only knew about the pairs you typed by hand, and it sized every
trade with one hard-coded formula (`risk / (sl × 100 000)` rounded to 0.01 lot).
Deriv's synthetic indices break all three assumptions:

| Symbol | Reality on Deriv-Demo | What 1.0 did | Result |
|---|---|---|---|
| **Volatility 100 (1s) Index** | min lot **1.00** | ask for 0.01 lot | `Invalid volume` |
| **Step Index** | **$10** per 1.0 price move per lot | assumed $1 | 10× over-sized |
| **Volatility 75 Index** | minimum stop **107.7** price units (+ spread 15.4) | ATR stop ≈ 45 | `Invalid stops` |
| **Volatility 250 (1s) Index** | price 0.26132, 5 digits, min lot 10 | rounded volume to 2 decimals | `Invalid volume` |

AYT ATM reads the broker's own contract specification for every symbol
(`vol_min`, `vol_step`, `vol_max`, `value_per_unit` from `order_calc_profit`,
`trade_stops_level`, `digits`, `spread`) and uses it everywhere:

* `risk.size_by_spec()` → volume that really carries the risk budget
* `risk.geometry_from_spec()` → stop widened to the broker minimum (+ spread)
* Refuses a trade when the broker's minimum lot would risk more than the budget
  — it tells you why instead of sending a doomed order

### The catalogue

* **730 symbols / 12 asset classes** ship with the app (`aytalgo/data/broker_catalog.json`,
  generated from the live terminal with `tools/mt5_specs_dump.py`).
* **Auto Mode → Watchlist** is now a broker browser:
  * search 725 tradable symbols,
  * filter by asset class (📈 Volatility 32 · 💥 Crash/Boom 24 · 🪜 Step 12 · 🦘 Jump 5 ·
    🌊 Range Break/Drift/DEX 22 · 💱 Forex 70 · 🥇 Metals 9 · ₿ Crypto 41 ·
    🛢 Commodities 8 · 🏛 Stock Indices 16 · 🏢 Stocks & ETFs 481),
  * every row shows `lot min–max (step) · min stop · $ per point`,
  * **+ Add** any symbol, **+ Add top 8 of this class**, remove with ×,
  * **saved watchlists** (presets) — save / load / delete,
  * **⟳ Sync broker** re-reads the symbol list and the contract specs from MT5
    (the Wine-side helper `tools/mt5_specs_dump.py` runs inside the MT5 bottle).
* Typing an unknown symbol is rejected with suggestions ("did you mean …?").
* The same watchlist feeds Auto Mode, Strategy Mode, Grind Mode **and Agent O**.

---

## 3. Agent O — the AI trader

`aytalgo/agento.py` · dashboard pane **🧠 Agent O**

Agent O runs its own threads: a **scanner** (reads charts → asks the LLM →
validates → sizes → executes) and a **manager** (protects open trades).
It does not sit around waiting for you.

### The four personas

| | Entry / Confirm / Context | Risk | Min R:R | Stop | Break-even | Trail | Time stop | Max/day |
|---|---|---|---|---|---|---|---|---|
| ⚡ **The Scalper** | M1 / M5 / M15 | 0.5 % | 1.3 | 1.1×ATR (max 2.4) | +0.6R | +0.8R, 0.9×ATR | 25 min | 40 |
| 🕐 **The Intraday** | M5 / M15 / H1 | 0.75 % | 1.7 | 1.4×ATR (max 3.0) | +0.9R | +1.0R, 1.2×ATR | 150 min | 14 |
| 📅 **The Day Trader** | M15 / H1 / H4 | 1.0 % | 2.0 | 1.8×ATR (max 3.5) | +1.0R | +1.2R, 1.6×ATR | 7 h | 5 |
| 🌊 **The Swing Trader** | H1 / H4 / D1 | 1.25 % | 2.5 | 2.2×ATR (max 4.5) | +1.0R | +1.5R, 2.2×ATR | 7 days | 2 |

Each persona carries its own trading style, house rules, conviction threshold,
spread/ATR tolerance, cooldown and scan cadence.

### The decision loop

```
read the chart  →  think (LLM)  →  validate  →  size  →  execute  →  manage
```

1. **Read the chart** — three timeframes per symbol: OHLCV, EMA stack, RSI,
   ADX/±DI, ATR, MACD, Bollinger, Stochastic, session VWAP, market structure
   (HH/HL/LH/LL, BOS, CHoCH), support/resistance clusters with touch counts,
   fair-value gaps, order blocks, liquidity sweeps, candle patterns, RSI
   divergence, volume ratio, range position — plus the raw candle table.
2. **Think** — the LLM (DeepSeek / OpenAI / Claude / Gemini / Groq / local …)
   receives that brief, the persona mandate, the risk budget, the broker's
   minimum stop, the mechanical ensemble's view, the trader's Strategy-Mode
   text (if any) and *its own last trades with their outcomes* — and must reply
   with one strict JSON object: `decision, conviction, entry, stop_loss,
   take_profit, rr, setup, thesis, invalidation, manage, key_levels`.
   * `mind = fast` switches off a reasoning model's internal thinking
     (DeepSeek v4: ~2–4 s per decision); `mind = deep` gives it the full
     chain-of-thought budget (~30 s+). A model override is available
     (default here: **deepseek-v4-pro** for Agent O, `deepseek-flash` elsewhere).
   * If the LLM is off/unreachable/over budget → the **quant brain** (the
     mechanical ensemble) takes over, so the desk never stops working.
3. **Validate** — hard house rules; the AI cannot bypass them:
   WAIT below the conviction threshold · no stop = refused · stop on the wrong
   side = refused · stop wider than the persona's ATR envelope = refused ·
   stop narrower than the broker minimum (level + spread) = widened · target
   below the persona's minimum R:R = extended · price already ran away
   (> 0.45 ATR) = skipped.
4. **Size** — from the broker spec (lot step / min / max / value per unit),
   with margin-buffer and free-margin checks.
5. **Execute** — market order on MetaTrader 5 (or paper), then SL and TP are
   attached and **verified by re-reading the broker's position**. If the broker
   refuses the stop, Agent O retries with a wider stop; if it still cannot be
   protected, the position is closed again — *a naked position is never left
   behind*. The trade record stores the broker's real fill price and stop.
6. **Manage** — deterministic protection on every tick: break-even, ATR
   trailing, time stop, max hold, paper SL/TP fills, broker reconciliation and
   stop repair. Plus an **AI review** of each open trade (every
   `ai_review_sec`): `HOLD` / `TIGHTEN` (new stop, validated against price and
   the broker minimum) / `CLOSE` when the thesis is dead — with its reason
   recorded on the trade and in the diary.

### The risk governor (equity-curve trading)

Agent O watches its own results and adapts — it does not keep swinging at the
same size after losing:

| Rolling state | What it does |
|---|---|
| last 10 trades ≤ **−4R** | risk **×0.5**, conviction threshold **+6** |
| **3 losses in a row** | risk ×0.5, conviction +8, **15-minute cooling-off pause** |
| last 10 trades ≥ +4R | back to full risk |

The governor is visible in the Agent O pane (*Risk governor · Rolling 10 trades*),
is written into every decision record, and is unit-tested.

### Guard rails (all enforced before any order)

risk-budget sizing from the broker spec · per-persona R:R and stop envelope ·
conviction threshold · max open trades · one position per symbol · max trades
per hour / per day · daily loss limit (`risk.max_daily_loss_pct`) on Agent O's
own results · spread vs ATR · dead-market ATR floor · margin buffer · LLM call
rate limit per minute · duplicate-scan lock.

### Dashboard (🧠 Agent O pane)

persona cards · live status and the AI's last thought · config (risk,
conviction, caps, intervals, brain, mind, model, temperature, paper/live,
mandate) · performance + per-persona breakdown · counters (scans, AI calls,
errors, reviews, vetoes) · **AI decision diary** (analysis, thesis,
invalidation, plan, reason, source, model, latency) · **Agent O positions**
with R-multiple, floating P&L, the AI's last action and the full thesis /
invalidation / management plan · **market read** table.

---

## 4. Strategy Mode — the AI understands your strategy

`Strategy Mode` → *Parse strategy* (tick **Let the LLM refine the rules**).

The LLM returns a plain-English **desk interpretation** plus a strict rule set:

```json
{
  "interpretation": "This trader is a trend-following scalp on Volatility indices: EMA20 pullbacks in the direction of the M15 trend, RSI as the pullback-depth gauge, ADX>20 as the trend filter. The desk must NOT allow counter-M15-trend entries …",
  "engines": ["trend_pullback"], "side": "BUY",
  "min_rr": 1.8, "rsi_buy": 45, "rsi_sell": 60, "min_adx": 20, "risk_pct": 0.5,
  "asset_classes": ["volatility"], "entry_tf": "M1", "confirm_tf": "M5",
  "trend_follow_only": true
}
```

…and those rules are **actually enforced**:
`strategies._rules_gate()` blocks any signal that breaks your RSI ceiling/floor,
ADX floor, side, stop envelope; the Analyst honours `asset_classes` and
`sessions`; the Risk Manager uses your `risk_pct` / `min_rr`.

The same text can be used as Agent O's **mandate** (Agent O → *Mandate*), so
the AI trader trades *your* playbook, not a generic one.

---

## 5. The rest of the desk (from AYTalgo 1.0, improved)

* **Auto Mode** — 🔭 Researcher → 🧠 Analyst → 🛡️ Risk Manager → ⚖️ Supervisor
  over the watchlist (HTF/LTF), now with broker-spec sizing for every asset class.
* **Grind Mode** — profit-target compounding with aggression 1–10, trade-rate
  caps, daily loss limit, stop-at-target.
* **Backtest Lab** — same engines/filters on real MT5 history, any broker
  symbol; conservative fills (stop wins if both hit); PF, expectancy R, DD, Sharpe.
* **Subagents / Live Activity** — every message, veto and order is streamed
  and journaled (`data/agent_activity.jsonl`, `data/journal.jsonl`,
  `data/agent_o_decisions.jsonl`).
* **LLM router** — OpenAI · Anthropic · Gemini · DeepSeek · Groq · OpenRouter ·
  Qwen · Ollama · LM Studio · Mistral · xAI · Together · Perplexity · Fireworks ·
  Custom OpenAI-compatible · none.

---

## 6. Honest notes on "making money"

AYT ATM is a professional **execution and decision** system: it reads the
market, sizes correctly for your broker, protects every position, and lets a
frontier LLM reason about each setup with a strict, auditable decision contract.
What it is **not** — and what nothing can be — is a guarantee of profit:

* The LLM's judgement is probabilistic. It says WAIT most of the time (which is
  correct behaviour), and it will also be wrong sometimes. The guard rails bound
  the damage of a wrong call (≤ 0.75 % of equity per Agent O trade by default,
  daily loss limit 3 %, max 3 open trades), they do not remove it.
* Deriv synthetic indices are simulated instruments with a spread cost. Scalping
  them is spread-sensitive: that is why the personas filter on spread ÷ ATR.
* Past performance (including the test runs in `data/test_runs/`) predicts nothing.
* Run on a **demo account** until you have weeks of your own data. Start with
  paper or small risk, watch the diary, and only then scale.

Default safety: Agent O ships **paper-first** in code (`agent_o.paper` defaults
to `True`); this installation's `data/settings.json` is set to `paper: false`
because the connected account is **Deriv-Demo** — flip *Execution → Paper* in the
Agent O pane to simulate instead of trading the demo account.

---

## 7. Tests

```bash
python3 -m unittest discover -s tests -v          # 259 unit tests, offline
AYTATM_LIVE=1 python3 -m unittest discover -s tests -v   # + live broker test
python3 tests/smoke_agent_o.py "Volatility 75 Index" scalper            # see the AI think
python3 tests/smoke_agent_o.py "Volatility 75 Index" scalper --execute  # …and send it
python3 tests/live_lifecycle.py "Volatility 75 Index" intraday          # order → review → close
```

Verified on the Deriv-Demo account (login 5856944, server Deriv-Demo):

* `Volatility 75 Index` SELL 0.477 lot @ 42220.20, SL 42354.1, TP 41944.67 —
  accepted by the broker, **SL/TP confirmed on the position**, AI review →
  HOLD, closed from the dashboard, confirmed gone from the broker.
* 12/12 watchlist symbols (7 synthetic indices + forex/metals/crypto) scanned
  by the Researcher; Analyst produced setups on Crash 500 (93 %), Boom 1000
  (86 %), Volatility 10 (85 %), Step Index (72 %), Volatility 25 (66 %);
  Risk Manager sized them (62.7 lots Crash 500, 7.68 lots Step Index at its
  real $10/point value) and **vetoed Boom 1000** because its stop was inside
  1.8× the spread.
* Agent O decided WAIT on most symbols with written reasons, and executed when
  it found an edge — exactly the intended behaviour.

**And the honest part.** In the first fully autonomous live run (clean start,
default ⚡ Scalper, real demo orders, ~4 minutes, log in
`data/test_runs/autonomous_run_1/`) Agent O took 8 trades: 1 win, 7 losses,
−$227 (−2.7 % of the demo equity). The AI's reasoning was sound and its exits
worked (one trade was closed by the AI itself at −0.53R because "the bearish
thesis broke"; one was trailed into profit), but on Deriv's synthetic indices a
30-second M1 scalp with a ~1×ATR stop is fighting noise and spread. The app
reacted correctly: the **risk governor** halved risk and raised the conviction
bar, the hourly cap stopped the overtrading, and the daily loss limit was never
close. Read that as a warning, not a bug: **the Scalper persona is the hardest
and most spread-sensitive one — the shipped default is The Intraday (2R
targets, 1.4×ATR stop).** Trade the demo, read the diary, and judge for yourself.

---

## 8. Files

```
AYT_ATM.py              launcher (server + browser / webview)
run.command / run.bat   double-click launchers
aytalgo/
  config.py             settings, secrets (chmod 600), journal
  symbols.py            ⭐ broker symbol catalogue + watchlist manager + spec sync
  mt5link.py            MCP / direct / simulator link, spec-aware orders, verification
  risk.py               ⭐ broker-spec sizing, geometry, guard rails
  agento.py             ⭐ Agent O — personas, chart reading, LLM brain, execution, management
  playbook.py           ⭐ 2.3.0 step-gate engine — the ordered entry steps + replay back-test
  agentmode.py          ⭐ 2.3.0 Agent Mode — trader types, interview, deterministic curator
  grindlib.py           ⭐ 2.3.0 the 20 Grind strategies + back-test + gating
  mt5locate.py          ⭐ 2.3.0 finds MetaTrader 5 (registry · origin.txt · drives · Wine)
  agents.py             Researcher / Analyst / Risk Manager / Supervisor
  strategies.py         6 engines + strategy-text parser + rule gates
  indicators.py         SMA EMA RSI ATR MACD BB Stoch ADX VWAP structure S/R FVG OB sweeps …
  llm.py                16-provider LLM router (incl. reasoning-model switches)
  engine.py             orchestration loop (agent_o / strategy / grind — auto removed in 2.3.0)
  server.py             local HTTP + SSE API
  store.py              event bus + trade store
  backtest.py           backtest lab
  data/broker_catalog.json  ⭐ 730 broker symbols with contract specs
  web/                  index.html · app.js · watchlist.js · agent_o.js · tokens.js · modes.js · styles.css
tools/mt5_specs_dump.py  runs inside the MT5 Wine bottle → live contract specs
tests/                  test_aytatm.py · test_playbook.py · test_agentmode.py ·
                        test_grindlib.py · test_mt5locate.py · test_filling_and_grind.py ·
                        test_tokens.py · smoke_agent_o.py · live_lifecycle.py
data/                   settings.json, trades.json, journal.jsonl, agent_o_decisions.jsonl,
                        test_runs/ (evidence of the development test trades)
```

---

## 9. Troubleshooting

| Symptom | Fix |
|---|---|
| `MT5 not connected` | MT5 must be running and logged in; check the sign-in card, backend `mcp` |
| Broker rejects a symbol | the symbol is in Market Watch only after `⟳ Sync broker` (or select it in MT5's Market Watch) |
| `Invalid volume` | the computed size is below the broker's minimum lot — Agent O/risk refuses it and explains |
| `Invalid stops` | stop too close to price: Agent O widens to `min stop + spread` automatically |
| `Unsupported filling mode` / `retcode=10030` | fixed in 2.2.0 (`mt5link` negotiates FOK/IOC/RETURN per symbol). On a Windows PC run the `upgrade ayt 2.2` folder — 2.1.0 and older hard-code IOC and Deriv is FOK-only |
| LLM errors | Settings → LLM → *Test connection*; Agent O falls back to the quant brain meanwhile |
| Agent O produces only WAITs | that is a decision, not a bug — lower *Min conviction* or pick a faster persona to see more trades |
| `already running (pid …)` on launch | normal since 2.0.1 — the running desk is reused; `--force-new` starts another |
| Top-bar badge says `REAL ACCOUNT` on a demo login | it is fail-safe: if neither the MT5 journal nor the server name proves "demo", the desk treats the account as real. Check `account_type_evidence` in `/api/state` |

---

## 10. What changed in 2.0.1 (stability + honesty patch)

Full detail, evidence and commands: **`UPGRADE_2.0.1.md`**. Short version:

1. **One desk per installation.** A second launch used to start a twin on the next port (two
   engines, one account, one `data/`). Now `data/app.lock` + `/api/health` identify the running
   desk, the second launch just says `already running (pid …) → http://…` and exits 0.
   `--force-new` overrides. `/api/health` also reports `version`, `root`, `data_dir`, `pid`, so a
   launch never attaches to a *different* copy of AYT ATM that happens to hold the port.
2. **The account type is no longer taken on trust.** The MT5 MCP bridge reports a DEMO login as
   `"real"` (its trade_mode constants are swapped). `mt5link.resolve_account_type()` re-derives it
   from MT5's own journal (`'5856944': trading has been enabled, demo account - hedging mode`),
   then the server name, then **fails safe to REAL**. The dashboard shows a green **DEMO ACCOUNT**
   badge with the evidence in its tooltip, and Agent O's prompt is told the truth.
3. **Quiet logs.** `QuietThreadingHTTPServer` swallows the `ConnectionResetError` storm caused by
   closing/refreshing a browser tab; genuine errors are still logged, as one line.

Tests: **63** (`python3 -m unittest discover -s tests`), 1 skipped unless `AYTATM_LIVE=1`.

---

## 11. What changed in 2.1.0 — the Token Vault (LLM consumption control)

Full detail, evidence and commands: **`UPGRADE_2.1.0.md`**. Short version:

1. **Every AI call is metered.** `aytalgo/tokens.py` writes one line per LLM request to
   `data/token_usage.jsonl`: prompt / completion / total tokens (the provider's own `usage`, or a
   flagged `chars/4` estimate when the provider returns none), $ cost from an editable 48-model
   pricing table, the kind of call (`decision` / `review` / `research` / `strategy` / `test`),
   model, symbol, persona, latency, ok/error. Anthropic and Gemini usage parsing was broken
   (`UnboundLocalError`, swallowed as "LLM error") — fixed and covered by tests.
2. **Consumption profiles — 🍃 Low (Sipper) · ⚖️ Medium (Balanced) · 🔥 High (Max Power) · 🎛️ Custom.**
   A profile is enforced by Agent O on its next scan: chart reads per scan (1 / 2 / 3), whether the
   LLM is asked for every candidate or only when the quant ensemble scores ≥ 40, scan pacing
   (×1.5 / ×1.0 / ×0.8), review cadence (×2.0 / ×1.0 / ×0.6), calls-per-minute cap (4 / 8 / 15),
   completion-token caps (700/350 · 1100/500 · 4000/800), mind (fast · Agent O setting · deep), and
   the suggested budgets (5M·$2·$45/mo · 12M·$5·$120/mo · 24M·$16·$350/mo). Custom exposes every knob.
3. **Budget governor.** `tokens.gate()` runs *before* each call: `warn` at `warn_pct` of any budget,
   then at 100 % it does what you chose — `warn` (keep spending), `slow` (halve the scan cadence,
   refuse research calls) or `quant` (default: no LLM at all, Agent O continues on the quant engine,
   open trades keep their hard SL/TP). Daily token, daily $ and monthly $ budgets, `0` = no cap.
4. **Token & cost calculator.** Persona + profile + hours/day + open trades + model + latency →
   calls/day, tokens/day, $/day, $/month, $/year, per-call cost, a low/medium/high comparison table
   with *fits / over* against each budget, and the assumptions spelled out. Per-call token sizes come
   from your own ledger average once 3+ calls of a kind exist, otherwise from the profile estimate.
5. **🪙 Token Vault pane** (new sidebar item): live gauges (tokens today, spend today, burn rate +
   ETA to budget + projected day, calls today), today's burn chart, 14-day table, by-kind and
   by-model breakdowns, profile cards, custom knobs, budget form, calculator, recent calls and the
   pricing table with per-model overrides. A `🪙 … tok · $… today` badge also sits in the Agent O hero.
6. **API**: `GET /api/tokens`, `POST /api/tokens/profile | budget | calc | prices | reset`;
   `/api/state` now carries `tokens` (brief) and `token_vault` (`status` + `summary`).
7. **Small fixes**: duplicate element id `ao-review` (checkbox vs. "AI review now" button) renamed
   to `ao-review-open`; price-override removal now works (`patch_settings` deep-merge could not
   delete a key); `fits` returns real booleans so the "over budget" warning actually fires.

Tests: **108** (`python3 -m unittest discover -s tests`), 1 skipped unless `AYTATM_LIVE=1`
(45 of them are `tests/test_tokens.py`). Live proof on `127.0.0.1:8775` (simulator + local stub
provider): 5 metered calls, 6 533 tokens, $0.003387, screenshots in `docs/token_vault.png`,
artifacts in `data/test_runs/token_vault_live/`.

---

## 12. What changed in 2.2.0 — the filling-mode fix + Grind Mode made real

Full detail, evidence and commands: **`UPGRADE_2.2.0.md`**. Grind Mode explained end to end:
**`GRIND_MODE.md`**. Short version:

1. **`Unsupported filling mode` on Windows — fixed at the root.** A fresh dump of your
   Deriv-Demo terminal shows **all 730 symbols advertise `filling_mode = 1` (FOK only)**.
   The MCP server the Mac uses reads that mask and sends FOK; our own **direct** adapter
   (what a Windows PC uses when the MCP command is absent) had `ORDER_FILLING_IOC`
   **hard-coded** for market orders and closes — so the broker refused every one with
   retcode 10030. `mt5link` now builds a filling ladder per symbol from the broker's
   bitmask (market/close `IOC → FOK → RETURN`, pending `RETURN → IOC → FOK`, advertised
   modes first), retries the next mode on 10030 with a fresh price, and stops on any other
   retcode. If the desk is on the MCP backend and the server still refuses the filling,
   `_fill_safe_order()` re-sends that one request through a short in-process
   `MetaTrader5` session. The catalogue now carries `filling_mode` / `filling` ("FOK") and
   the broker browser shows `· fill FOK`.
2. **Grind Mode's two decorative switches now do something.** `grind.compound` off = fixed
   stake computed off the start equity (on = % of live equity). `grind.trail_to_breakeven`
   off = the stop is not moved to breakeven in grind mode (`Supervisor.manage(..., mode)`),
   on = moved at `risk.breakeven_at_r`. `grind.target_rr` is now in the defaults.
3. **Paper trades count against the caps.** `engine.with_paper_positions()` adds the desk's
   own open paper trades to the position list the Risk Manager sees — before this,
   `max_open_trades`, `max_positions_per_symbol` and `grind.max_concurrent` did nothing in
   paper mode (seen live: cap 2 → 4 open trades; after the fix: 32 scans, 2 open, 35 vetoes).
4. **Grind pane tells the truth**: `risk % × aggression = effective risk`, the $ that means
   on the current equity (⚠️ above 5 %), Compounding and Breakeven-move rows.
5. **`tools/grind_odds.py`** — Monte-Carlo of a grind configuration (win rate, R:R, stake,
   target, loss limit) so the win-rate assumption is checked *before* money is risked.

Tests: **135** (`python3 -m unittest discover -s tests`), 1 skipped unless `AYTATM_LIVE=1`
(27 of them are the new `tests/test_filling_and_grind.py`).

---

## 13. What changed in 2.3.0 — three modes, three brains, no random AI

Full detail, evidence and commands: **`UPGRADE_2.3.0.md`**.

| fix | what it does now |
|---|---|
| **1 · Strategy Mode** | A **step builder**. Each step is a card: timeframe, condition, typed parameters, bar budget, note, on/off, ↑ ↓ ✕. The engine (`aytalgo/playbook.py`) evaluates step N only after step N-1 is satisfied, remembers the candle time each step triggered on, resets the whole sequence on timeout or invalidation, and **only signals when the final step is met**. Shipped default is *H1 bullish engulfing above the 20 EMA → 15m FVG after the H1 close → retest of that FVG*. It has its own **`strategy.risk`** block (11 fields) and its own journal `data/strategy_journal.jsonl`. |
| **2 · Auto Mode → Agent Mode** | `MODES = ("agent_o","strategy","grind")` — `auto` is refused everywhere, and the dashboard pane that hosted the watchlist is now **📈 Market Watch**. Agent Mode (`aytalgo/agentmode.py`): pick **scalper / intraday / day trader / swing**, answer 6 questions, the desk **curates** several complete strategies by deterministic scoring, you **pick one** — and that one becomes the gate. `can_run()` refuses to start until you do. |
| **3 · Grind library** | `aytalgo/grindlib.py` — **20 strategies**, each a step-gated playbook. **Back-test any of them** on your broker's candles (`/api/grind/backtest`, no look-ahead, stop-first fills): trades, win rate, profit factor, expectancy in R, net P&L, return %, max drawdown. `grind.require_backtest` can refuse to run an untested or unprofitable strategy. |
| **4 · MT5 detection on Windows** | `aytalgo/mt5locate.py` searches the **registry**, every instance's **`origin.txt`**, **every drive root** and Program Files variant, **broker-named folders** (`MetaTrader 5 EXNESS`, `MT5 <Broker>`), **both `terminal.exe` and `terminal64.exe`**, case-insensitively — and on macOS every **Wine prefix**. A stale configured path falls back to the detected terminal instead of leaving the MCP server without `--path`. Button: **⚙︎ Settings → 🔍 Detect MetaTrader 5**. |

Also fixed in 2.3.0: the back-test replay re-parsed every candle of every timeframe on every
bar (300 bars took 29.9 s, 1200 bars over 500 s — the button never returned). It is ~30x
faster now (300 bars ≈ 1 s) with **identical** results.

Tests: **244** (`python3 -m unittest discover -s tests`), 1 skipped unless `AYTATM_LIVE=1`.
