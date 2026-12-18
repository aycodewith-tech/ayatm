"""
server.py — the AYT ATM local web server (stdlib ThreadingHTTPServer).

  GET  /                     → dashboard (web/index.html)
  GET  /api/state            → full snapshot (account, positions, agents, engine, agent_o)
  GET  /api/stream           → Server-Sent Events: pushes the snapshot every 1.5 s
  GET  /api/broker/symbols   → broker symbol catalogue (search / asset class)
  GET  /api/watchlist        → watchlist with broker specs + saved presets
  GET  /api/candles          → candles for the chart (any broker symbol)
  POST /api/...              → commands (connect, settings, engine, watchlist, broker/sync,
                               agent_o, strategy parse, backtest, llm test …)
"""
from __future__ import annotations

import json
import mimetypes
import os
import queue
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import backtest as bt
from . import agentmode, config, grindlib, llm, playbook, risk, strategies, symbols, tokens
from .agents import ALL_AGENTS, FEED, RESEARCHER, RISK_MANAGER, agents_snapshot, session_now, SESSION_LABEL
from .agento import AGENT_O, PERSONAS, PERSONA_ORDER
from .engine import ENGINE, MODE_LABEL, MODES, playbook_for_mode, symbols_for_mode
from .mt5link import LINK, MT5Error
from .store import STORE

START_TS = time.time()
_STATE_LOCK = threading.RLock()
_state_cache = {"ts": 0.0, "data": None}
_acct_cache = {"ts": 0.0, "data": None}
_pos_cache = {"ts": 0.0, "data": None}
_quote_cache = {"ts": 0.0, "data": {}}
_tok_cache = {"ts": 0.0, "data": None}


# ---------------------------------------------------------------------------
# state builder
# ---------------------------------------------------------------------------
def _cached_account(ttl: float = 1.2) -> dict:
    now = time.time()
    if _acct_cache["data"] is not None and now - _acct_cache["ts"] < ttl:
        return _acct_cache["data"]
    try:
        acc = LINK.account() if LINK.connected else {}
    except Exception:
        acc = {}
    _acct_cache.update({"ts": now, "data": acc})
    return acc


def _cached_positions(ttl: float = 1.5) -> list:
    now = time.time()
    if _pos_cache["data"] is not None and now - _pos_cache["ts"] < ttl:
        return _pos_cache["data"]
    try:
        pos = LINK.positions() if LINK.connected else []
    except Exception:
        pos = []
    _pos_cache.update({"ts": now, "data": pos})
    return pos


def _quotes(settings: dict) -> dict:
    """Live bid/ask for the watchlist (short TTL)."""
    now = time.time()
    if now - _quote_cache["ts"] < 5.0 and _quote_cache["data"]:
        return _quote_cache["data"]
    out = dict(_quote_cache["data"] or {})
    if LINK.connected:
        for sym in (settings.get("market", {}).get("watchlist") or [])[:14]:
            try:
                p = FEED.price(sym)
                if p:
                    bid, ask = float(p.get("bid") or 0), float(p.get("ask") or 0)
                    out[sym] = {"bid": bid, "ask": ask, "price": (bid + ask) / 2,
                                "spread": round(max(0.0, ask - bid), 8)}
            except Exception:
                continue
    _quote_cache.update({"ts": now, "data": out})
    return out


def _token_block(settings: dict, ttl: float = 2.0) -> dict:
    """Token Vault live block (status + aggregates), cached 2 s for the SSE push."""
    now = time.time()
    if _tok_cache["data"] is not None and now - _tok_cache["ts"] < ttl:
        return _tok_cache["data"]
    try:
        st = tokens.status(settings)
        sm = tokens.summary(settings=settings)
        sm.pop("recent", None)
        brief = {"profile": st["profile"], "label": st["label"], "icon": st["icon"],
                 "state": st["state"], "used_pct": st["used_pct"],
                 "tokens_today": st["today"]["total_tokens"], "budget_tokens": st["budget_tokens"],
                 "cost_today": st["today"]["cost_usd"], "budget_usd": st["budget_usd"],
                 "calls_today": st["today"]["calls"],
                 "burn_tokens_per_min": st["burn_tokens_per_min"], "on_limit": st["on_limit"]}
        data = {"ok": True, "status": st, "summary": sm, "brief": brief}
    except Exception as exc:  # never break the dashboard for accounting
        data = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "brief": {}}
    _tok_cache.update({"ts": now, "data": data})
    return data


def _strategy_block(s: dict) -> dict:
    pb = playbook_for_mode(s, "strategy")
    steps = [x for x in pb["steps"] if x.get("enabled", True)]
    return {
        "playbook": pb,
        "steps": len(steps),
        "ready": bool(steps),
        "risk": config.mode_risk_summary(s, "strategy"),
        "traces": (ENGINE.snapshot().get("playbook") or {}).get("traces") or [],
        "journal": config.read_mode_journal("strategy", 12),
    }


def _agentmode_block(s: dict) -> dict:
    st = agentmode.state(s)
    st["journal"] = config.read_mode_journal("agent", 12)
    return st


def _grind_block(s: dict) -> dict:
    g = s.get("grind") or {}
    chosen = grindlib.selected(s) or {}
    return {
        "strategy_id": g.get("strategy_id") or "",
        "count": len(grindlib.GRIND_STRATEGIES),
        "selected": ({"id": chosen.get("id"), "name": chosen.get("name"),
                      "blurb": chosen.get("blurb"), "tp_rr": chosen.get("tp_rr"),
                      "entry_tf": chosen.get("entry_tf")} if chosen else {}),
        "backtests": g.get("backtests") or {},
        "ready": grindlib.can_run(s),
        "risk": config.mode_risk_summary(s, "grind"),
        "journal": config.read_mode_journal("grind", 12),
    }


def snapshot_state(light: bool = False) -> dict:
    with _STATE_LOCK:
        now = time.time()
        if not light and _state_cache["data"] is not None and now - _state_cache["ts"] < 0.8:
            return _state_cache["data"]
        s = config.settings()
        acc = _cached_account()
        pos = _cached_positions()
        eng = ENGINE.snapshot()
        trades_open = STORE.open_trades()
        closed = STORE.closed_trades()[-60:]
        state = {
            "ts": now,
            "app": {"name": config.APP_NAME, "version": config.VERSION,
                    "tagline": config.APP_TAGLINE,
                    "uptime": round(now - START_TS, 1), "root": config.ROOT},
            "link": LINK.status(),
            "account": acc,
            "positions": pos,
            "pending_orders": [],
            "engine": eng,
            "agent_o": eng.get("agent_o") or AGENT_O.snapshot(),
            "agents": agents_snapshot(),
            "trades": {"open": trades_open, "closed": closed, "stats": STORE.trade_stats()},
            "events": STORE.recent(90),
            "settings": config.redact(s),
            "market": eng.get("last_market") or {},
            "quotes": _quotes(s),
            "clock": {"utc": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()),
                      "local": time.strftime("%Y-%m-%d %H:%M:%S"),
                      "session": session_now(), "session_label": SESSION_LABEL[session_now()]},
            "strategies": [{"id": k, **{kk: vv for kk, vv in v.items() if kk != "desc"}, "desc": v["desc"]}
                           for k, v in strategies.STRATEGIES.items()],
            "risk_state": RISK_MANAGER.tracker.state(float(acc.get("equity") or 0)) if acc else {},
            "catalog": {"size": len(symbols.CATALOG), "groups": symbols.CATALOG.groups(),
                        "source": symbols.CATALOG.source,
                        "meta": symbols.CATALOG.meta},
            "tokens": _token_block(s).get("brief") or {},
            "token_vault": _token_block(s),
            # ---- 2.3.0: one block per mode, each with its own settings + risk ----
            "strategy": _strategy_block(s),
            "agent_mode": _agentmode_block(s),
            "grind_mode": _grind_block(s),
            "modes": [{"id": m, "label": MODE_LABEL[m]} for m in MODES],
            "terminal": {"path": LINK.terminal_path() if LINK.connected else ""},
        }
        if not light:
            _state_cache.update({"ts": now, "data": state})
        return state


# ---------------------------------------------------------------------------
# command handlers
# ---------------------------------------------------------------------------
def do_tokens_calc(body: dict) -> dict:
    """Token Vault calculator — project tokens/$ for the current or a given profile."""
    keys = ("persona", "profile", "hours_per_day", "scans_per_hour", "candidates_per_scan",
            "open_trades", "reviews_per_hour", "max_calls_per_hour", "prompt_tokens",
            "completion_tokens", "price_in", "price_out", "provider", "model")
    params = {k: (body or {}).get(k) for k in keys if (body or {}).get(k) not in (None, "")}
    out = tokens.estimate(config.settings(), params)
    out["ok"] = True
    return out


def do_tokens_profile(body: dict) -> dict:
    return tokens.apply_profile((body or {}).get("profile") or "", (body or {}).get("custom"))


def do_connect(body: dict) -> dict:
    mt5 = dict(config.settings().get("mt5", {}))
    for k in ("login", "password", "server", "mode", "terminal_path", "mcp_command"):
        if k in body and body[k] not in (None, "", "••••••••"):
            mt5[k] = body[k]
    config.patch_settings({"mt5": mt5})
    mode = body.get("backend") or "auto"
    st = LINK.connect(cfg=mt5, mode=mode, force=True)
    out = {"ok": bool(st.get("connected")), **st}
    if st.get("connected"):
        try:
            out["account"] = LINK.account()
        except Exception as exc:
            out["account_error"] = str(exc)
        config.patch_settings({"mt5": {"connected": True}})
        STORE.emit("system", f"MT5 connected via {st['mode'].upper()} backend "
                             f"({st.get('server_info', {}).get('name', '?')})", "engine", "success")
        # make sure every symbol the broker lists is in the catalogue
        try:
            names = LINK.symbols()
            res = symbols.CATALOG.merge_broker_names(names, source="mcp")
            out["catalog"] = {"total": res.get("total"), "new": res.get("added")}
        except Exception as exc:
            out["catalog_error"] = str(exc)[:120]
    else:
        STORE.emit("error", f"MT5 connection failed: {st.get('error')}", "engine", "error")
    return out


def do_settings(body: dict) -> dict:
    patch = dict(body or {})
    # never overwrite a secret with the mask
    for section, key in (("mt5", "password"), ("llm", "api_key")):
        if patch.get(section, {}).get(key) == "••••••••":
            patch[section].pop(key, None)
    provs = patch.get("llm", {}).get("providers") or {}
    for p, v in list(provs.items()):
        if isinstance(v, dict) and v.get("api_key") == "••••••••":
            v.pop("api_key")
    new = config.patch_settings(patch)
    return {"ok": True, "settings": config.redact(new)}


def do_backtest(body: dict) -> dict:
    if not LINK.connected:
        st = LINK.connect()
        if not st.get("connected"):
            return {"ok": False, "error": f"MT5 not connected: {st.get('error')}"}
    symbol = (body.get("symbol") or "EURUSD").strip()
    canon = symbols.CATALOG.resolve(symbol) or symbol.upper()
    ltf = (body.get("ltf") or "M1").upper()
    htf = (body.get("htf") or "M15").upper()
    candles = int(body.get("candles") or 1500)
    engines = body.get("engines") or None
    rules = body.get("rules") or {}
    if body.get("strategy_text"):
        rules = {**strategies.parse_strategy_text(body["strategy_text"]), **rules}
    res = bt.run(canon, ltf=ltf, htf=htf, candles=candles,
                 engines=engines, rules=rules,
                 min_confidence=float(body.get("min_confidence") or 60),
                 tp_rr=float(body.get("tp_rr") or 2.0),
                 risk_pct=float(body.get("risk_pct") or 1.0),
                 start_equity=float(body.get("start_equity") or 10000))
    if res.get("ok"):
        try:
            fn = os.path.join(config.BACKTEST_DIR, f"{canon.replace(' ', '_')}_{ltf}_{int(time.time())}.json")
            with open(fn, "w", encoding="utf-8") as fh:
                json.dump(res, fh, default=str)
            res["saved"] = fn
        except Exception:
            pass
        STORE.emit("analysis", f"Backtest {canon} {ltf}/{htf}: {res['trades']} trades · "
                               f"WR {res['win_rate']}% · PF {res['profit_factor']} · "
                               f"{res['return_pct']:+.1f}% · DD {res['max_drawdown_pct']}%",
                   "analyst", "success" if res["net_pnl"] > 0 else "info")
    return res


# ---- Strategy Mode: the LLM really understands the strategy ----------------
RULE_KEYS_NUM = ("min_rr", "min_confidence", "min_adx", "rsi_buy", "rsi_sell", "max_sl_atr",
                 "risk_pct", "max_trades")
RULE_KEYS_SET = ("engines", "asset_classes", "sessions", "entry_tf", "confirm_tf")
RULE_KEYS_BOOL = ("trend_follow_only", "allow_hedge")
ENGINE_IDS = list(strategies.ENGINE_FUNCS.keys())
ASSET_IDS = [k for k in symbols.CATEGORY_LABELS.keys()]
SESSION_IDS = ["asia", "london", "london_ny", "newyork", "late"]

STRATEGY_SYSTEM = """You are a quantitative strategy analyst on a MetaTrader 5 prop desk.
You read a trader's strategy written in plain English and convert it into an EXACT,
machine-executable rule set for the desk's engine, plus a short interpretation.

Engine ids you may use:
  trend_pullback      – HTF trend + LTF pullback into EMA20 with rejection
  breakout_retest     – break of structure + retest hold
  liquidity_sweep     – wick through a prior swing then reclaim (stop hunt reversal)
  orderblock_fvg      – entry from a fresh fair-value gap / order block
  ema_stack_momentum  – EMA 9>20>50 stack + ADX + MACD expansion
  mean_reversion_bb   – Bollinger 2σ exhaustion + RSI + divergence in a range

Asset classes you may use (only if the trader says what they trade):
  volatility, crashboom, step, jump, rangebreak, forex, metals, crypto, commodities, stocks_idx, stocks

Return ONE JSON object only:
{
  "interpretation": "2-4 sentences: what this trader is really doing, the edge, and what the desk must NOT do",
  "engines": [engine ids that fit],
  "side": "BUY" | "SELL" | "BOTH",
  "min_rr": number, "min_confidence": number, "min_adx": number,
  "rsi_buy": number, "rsi_sell": number, "max_sl_atr": number, "risk_pct": number,
  "trend_follow_only": boolean,
  "asset_classes": [ids], "sessions": [ids],
  "entry_tf": "M1|M5|M15|M30|H1|H4|D1" (if stated), "confirm_tf": same,
  "risk_notes": "<= 20 words of the trader's own risk rules"
}
Omit a key when the trader did not specify it. Numbers must be plain numbers."""


def do_strategy_parse(body: dict) -> dict:
    text = (body.get("text") or "").strip()
    rules = strategies.parse_strategy_text(text)
    out = {"ok": True, "rules": rules, "summary": strategies.rules_summary(rules),
           "interpretation": "", "llm": None, "risk_notes": ""}
    s = config.settings()
    used_llm = False
    if body.get("use_llm") and llm.is_enabled(s) and text:
        r = llm.chat(s, [{"role": "user", "content": f"TRADER'S STRATEGY:\n{text[:4000]}"}],
                     system=STRATEGY_SYSTEM, max_tokens=700, temperature=0.1,
                     meta={"kind": "strategy"})
        if r.get("ok"):
            parsed = llm.parse_json_block(r.get("text", ""))
            if isinstance(parsed, dict):
                used_llm = True
                out["llm"] = {"provider": r.get("provider"), "model": r.get("model"),
                              "latency": r.get("latency")}
                out["interpretation"] = str(parsed.get("interpretation") or "")[:600]
                out["risk_notes"] = str(parsed.get("risk_notes") or "")[:200]
                for k in RULE_KEYS_NUM:
                    if parsed.get(k) not in (None, "", 0):
                        try:
                            rules[k] = float(parsed[k])
                        except (TypeError, ValueError):
                            pass
                for k in RULE_KEYS_SET:
                    v = parsed.get(k)
                    if isinstance(v, str) and v:
                        v = [v]
                    if isinstance(v, list) and v:
                        if k == "engines":
                            v = [str(x).strip().lower().replace(" ", "_") for x in v]
                            v = [x for x in v if x in ENGINE_IDS] or rules.get("engines")
                        elif k == "asset_classes":
                            v = [str(x).strip().lower() for x in v]
                            v = [x for x in v if x in ASSET_IDS]
                        elif k == "sessions":
                            v = [str(x).strip().lower() for x in v]
                            v = [x for x in v if x in SESSION_IDS]
                        else:
                            v = [str(x).strip().upper() for x in v]
                            v = [x for x in v if x in ("M1", "M5", "M15", "M30", "H1", "H4", "D1")] or None
                        if v:
                            rules[k] = v if k in ("engines", "asset_classes", "sessions") else v[0]
                for k in RULE_KEYS_BOOL:
                    if k in parsed and isinstance(parsed[k], bool):
                        rules[k] = parsed[k]
                side = str(parsed.get("side") or "").upper()
                if side in ("BUY", "SELL"):
                    rules["side"] = side
                elif side == "BOTH":
                    rules.pop("side", None)
        else:
            out["llm_error"] = r.get("error")
    out["rules"] = rules
    out["summary"] = strategies.rules_summary(rules)
    config.patch_settings({"strategy": {"custom_text": text, "custom_rules": rules,
                                        "interpretation": out["interpretation"]}})
    STORE.emit("analysis", f"Strategy parsed: {strategies.rules_summary(rules)}"
                           + (" (LLM-assisted)" if used_llm else ""), "analyst", "info", {"rules": rules})
    return out


# ---------------------------------------------------------------------------
# STRATEGY MODE — the step-gated playbook
# ---------------------------------------------------------------------------
def do_strategy_state() -> dict:
    s = config.settings()
    pb = playbook_for_mode(s, "strategy")
    steps = [x for x in pb["steps"] if x.get("enabled", True)]
    return {
        "ok": True,
        "playbook": pb,
        "catalog": playbook.catalog(),
        "timeframes": playbook.TIMEFRAMES,
        "risk": config.mode_risk_summary(s, "strategy"),
        "symbols": (s.get("strategy") or {}).get("symbols") or [],
        "watchlist": (s.get("market") or {}).get("watchlist") or [],
        "ready": {"ok": bool(steps), "steps": len(steps),
                  "message": "" if steps else "add at least one step — without steps the desk will not trade"},
        "traces": (ENGINE.snapshot().get("playbook") or {}).get("traces") or [],
        "journal": config.read_mode_journal("strategy", 80),
        "max_scan_symbols": int((s.get("market") or {}).get("max_scan_symbols", 24) or 24),
    }


def do_strategy_save(body: dict) -> dict:
    s = config.settings()
    patch: dict = {}
    if "playbook" in body:
        pb_in = dict(body.get("playbook") or {})
        try:
            pb = playbook.normalise_playbook(pb_in, "strategy")
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        pb.pop("id", None)
        patch["playbook"] = pb
    if "risk" in body:
        patch["risk"] = {k: v for k, v in (body.get("risk") or {}).items()
                         if k in ("risk_per_trade_pct", "max_daily_loss_pct", "max_drawdown_pct",
                                  "max_open_trades", "max_positions_per_symbol", "min_rr",
                                  "max_trades_per_day", "max_trades_per_hour", "cooldown_minutes",
                                  "max_spread_multiple", "breakeven_at_r")}
    if "symbols" in body:
        patch["symbols"] = [str(x).strip() for x in (body.get("symbols") or []) if str(x).strip()]
    if "engine" in body:
        patch["engine"] = "ensemble" if str(body["engine"]).lower() == "ensemble" else "playbook"
    new = config.patch_settings({"strategy": patch})
    pb = playbook_for_mode(new, "strategy")
    steps = [x for x in pb["steps"] if x.get("enabled", True)]
    config.mode_journal("strategy", {"event": "playbook_saved", "steps": len(steps),
                                     "name": pb.get("name")})
    STORE.emit("system", f"Strategy playbook saved — {len(steps)} step(s): "
                         f"{' → '.join(playbook.step_label(x) for x in steps)[:180]}",
               "analyst", "info")
    return {"ok": True, "playbook": pb, "risk": config.mode_risk_summary(new, "strategy"),
            "ready": {"ok": bool(steps), "steps": len(steps)}}


def do_strategy_catalog() -> dict:
    return {"ok": True, "catalog": playbook.catalog(), "timeframes": playbook.TIMEFRAMES}


# ---------------------------------------------------------------------------
# AGENT MODE — trader type → interview → curated strategies → pick one
# ---------------------------------------------------------------------------
def do_agentmode_state() -> dict:
    st = agentmode.state(config.settings())
    st["ok"] = True
    st["journal"] = config.read_mode_journal("agent", 80)
    return st


def do_agentmode_persona(body: dict) -> dict:
    key = str(body.get("persona") or "").strip().lower()
    if key not in agentmode.TRADER_TYPES_BY_KEY:
        return {"ok": False, "error": f"unknown trader type '{key}'"}
    config.patch_settings({"agent_mode": {"persona": key, "interview_done": False,
                                          "candidates": [], "selected_id": "", "selected": {}},
                           "agent_o": {"persona": key}})
    config.mode_journal("agent", {"event": "trader_type", "persona": key})
    return {"ok": True, **agentmode.state(config.settings())}


def do_agentmode_questions(qs: dict) -> dict:
    persona = (qs.get("persona") or ["scalper"])[0]
    return {"ok": True, "persona": persona, "questions": agentmode.questions(persona),
            "defaults": agentmode.default_answers(persona)}


def do_agentmode_curate(body: dict) -> dict:
    persona = str(body.get("persona") or (config.settings().get("agent_mode") or {}).get("persona")
                  or "scalper")
    res = agentmode.curate(persona, body.get("answers") or {})
    if not res.get("ok"):
        return {"ok": False, "error": res.get("message", "could not curate")}
    agentmode.save_curation(res["persona"], res["answers"], res["candidates"])
    config.mode_journal("agent", {"event": "strategies_curated", "persona": res["persona"],
                                  "candidates": [c["id"] for c in res["candidates"]]})
    STORE.emit("analysis", f"Agent Mode curated {len(res['candidates'])} strategies for a "
                           f"{res['persona_label']} — waiting for the trader to pick one",
               "analyst", "success")
    return {"ok": True, "persona": res["persona"], "answers": res["answers"],
            "candidates": res["candidates"],
            "selected_id": "", "ready": agentmode.can_run(config.settings())}


def do_agentmode_select(body: dict) -> dict:
    res = agentmode.select(str(body.get("strategy_id") or ""))
    if res.get("ok"):
        STORE.emit("system", f"Agent Mode strategy locked: {res['selected'].get('name')} "
                             f"(risk {res['risk'].get('risk_per_trade_pct')}% per trade)",
                   "engine", "success")
    return res


def do_agentmode_risk(body: dict) -> dict:
    patch = {k: v for k, v in (body.get("risk") or {}).items()
             if k in ("risk_per_trade_pct", "max_daily_loss_pct", "max_drawdown_pct",
                      "max_open_trades", "max_positions_per_symbol", "min_rr",
                      "max_trades_per_day", "max_trades_per_hour", "cooldown_minutes",
                      "max_spread_multiple", "breakeven_at_r")}
    s = config.patch_settings({"agent_mode": {"risk": patch}})
    return {"ok": True, "risk": config.mode_risk_summary(s, "agent_o")}


# ---------------------------------------------------------------------------
# GRIND MODE — 20 strategies, back-test first, then pick one
# ---------------------------------------------------------------------------
def do_grind_state() -> dict:
    st = grindlib.state(config.settings())
    st["ok"] = True
    st["journal"] = config.read_mode_journal("grind", 80)
    return st


def do_grind_select(body: dict) -> dict:
    res = grindlib.select(str(body.get("strategy_id") or ""))
    if res.get("ok"):
        STORE.emit("system", f"Grind strategy selected: {res['name']} "
                             f"({res['target_rr']}R target)", "engine", "success")
    return res


def do_grind_backtest(body: dict) -> dict:
    sid = str(body.get("strategy_id") or "")
    if sid not in grindlib.GRIND_BY_ID:
        return {"ok": False, "error": f"unknown Grind strategy '{sid}'"}
    if not LINK.connected:
        st = LINK.connect()
        if not st.get("connected"):
            return {"ok": False, "error": f"MT5 not connected: {st.get('error')}"}
    symbol = str(body.get("symbol") or "").strip()
    if not symbol:
        wl = (config.settings().get("market") or {}).get("watchlist") or []
        symbol = wl[0] if wl else "Volatility 75 Index"
    symbol = symbols.CATALOG.resolve(symbol) or symbol
    res = grindlib.run_backtest(sid, symbol, bars=int(body.get("bars") or 1200),
                               tp_rr=(float(body["tp_rr"]) if body.get("tp_rr") else None),
                               risk_pct=(float(body["risk_pct"]) if body.get("risk_pct") else None))
    if res.get("ok"):
        STORE.emit("analysis", f"Grind backtest · {res['strategy']} on {symbol}: "
                               f"{res['trades']} trades · WR {res['win_rate']}% · "
                               f"PF {res['profit_factor']} · {res['return_pct']:+.1f}% · "
                               f"DD {res['max_drawdown_pct']}%",
                   "analyst", "success" if res["net_pnl"] > 0 else "info")
    return res


# ---------------------------------------------------------------------------
# MetaTrader 5 terminal discovery (Windows installs are named "MetaTrader 5")
# ---------------------------------------------------------------------------
def do_mt5_detect() -> dict:
    from . import mt5locate
    return {"ok": True, **mt5locate.report()}


def do_mt5_autodetect(body: dict) -> dict:
    from . import mt5locate
    rep = mt5locate.report()
    best = rep.get("best") or ""
    if not best:
        return {"ok": False, "error": rep.get("hint") or "no MetaTrader 5 terminal found",
                "detected": rep.get("terminals") or []}
    config.patch_settings({"mt5": {"terminal_path": best}})
    out = {"ok": True, "terminal_path": best, "detected": rep.get("terminals") or []}
    if body.get("reconnect", True):
        st = LINK.connect(force=True)
        out["connected"] = bool(st.get("connected"))
        out["link"] = st
    return out


def do_close(body: dict) -> dict:
    pid = body.get("id")
    try:
        if pid is None:
            r = LINK.close_all()
        else:
            r = LINK.close_position(int(pid))
        STORE.emit("order", f"Close requested for position {pid or 'ALL'}", "supervisor", "info")
        return {"ok": True, "result": r}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


# ---- broker catalogue / watchlist -----------------------------------------
def do_broker_symbols(qs: dict) -> dict:
    q = (qs.get("q") or [""])[0]
    cat = (qs.get("cat") or [""])[0]
    limit = int((qs.get("limit") or ["300"])[0])
    symbols.CATALOG.load()
    rows = symbols.CATALOG.list(q=q, cat=cat, limit=limit)
    return {"ok": True, "count": len(rows), "total": len(symbols.CATALOG),
            "groups": symbols.CATALOG.groups(), "symbols": rows,
            "meta": symbols.CATALOG.meta, "watchlist": symbols.get_watchlist()}


def do_broker_sync(body: dict) -> dict:
    if not LINK.connected:
        st = LINK.connect()
        if not st.get("connected"):
            return {"ok": False, "error": f"MT5 not connected: {st.get('error')}"}
    with_specs = bool(body.get("with_specs", True))
    res = symbols.sync_from_broker(LINK, with_specs=with_specs)
    if res.get("ok"):
        STORE.emit("system", f"Broker catalogue synced — {res.get('total')} symbols "
                             f"({res.get('specs') or 0} with live contract specs)", "engine", "success")
    return res


def do_watchlist() -> dict:
    return {"ok": True, "watchlist": symbols.watchlist_meta(), "presets": symbols.presets(),
            "raw": symbols.get_watchlist(), "catalog_size": len(symbols.CATALOG)}


# ---------------------------------------------------------------------------
# HTTP handler
# ---------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "AYTATM/2.0"

    def log_message(self, fmt, *args):  # keep stdout clean
        try:
            with open(os.path.join(config.LOG_DIR, "http.log"), "a", encoding="utf-8") as fh:
                fh.write("%s %s\n" % (time.strftime("%H:%M:%S"), fmt % args))
        except Exception:
            pass

    # ---- helpers ---------------------------------------------------------
    def _send(self, code: int, body: bytes, ctype: str = "application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _json(self, obj, code: int = 200):
        self._send(code, json.dumps(obj, default=str).encode("utf-8"))

    def _body(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0:
                return {}
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return {}

    def _static(self, path: str):
        rel = path.lstrip("/") or "index.html"
        fn = os.path.normpath(os.path.join(config.WEB_DIR, rel))
        if not fn.startswith(config.WEB_DIR) or not os.path.exists(fn) or os.path.isdir(fn):
            fn = os.path.join(config.WEB_DIR, "index.html")
            if not os.path.exists(fn):
                return self._send(404, b"dashboard files missing", "text/plain")
        ctype = mimetypes.guess_type(fn)[0] or "application/octet-stream"
        with open(fn, "rb") as fh:
            data = fh.read()
        self._send(200, data, ctype)

    # ---- GET -------------------------------------------------------------
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path, qs = parsed.path, urllib.parse.parse_qs(parsed.query)
        try:
            if path == "/api/state":
                return self._json(snapshot_state())
            if path == "/api/stream":
                return self._sse()
            if path == "/api/candles":
                sym = (qs.get("symbol") or ["EURUSD"])[0].strip()
                sym = symbols.CATALOG.resolve(sym) or sym.upper()
                tf = (qs.get("tf") or ["M15"])[0].upper()
                n = int((qs.get("count") or ["180"])[0])
                if not LINK.connected:
                    return self._json({"ok": False, "error": "not connected"})
                c = FEED.candles(sym, tf, n)
                return self._json({"ok": True, "symbol": sym, "tf": tf, "candles": c,
                                   "spec": symbols.CATALOG.spec(sym)})
            if path == "/api/quote":
                sym = (qs.get("symbol") or ["EURUSD"])[0].strip()
                sym = symbols.CATALOG.resolve(sym) or sym.upper()
                return self._json({"ok": True, "symbol": sym, "quote": FEED.price(sym) if LINK.connected else {}})
            if path == "/api/broker/symbols":
                return self._json(do_broker_symbols(qs))
            if path == "/api/watchlist":
                return self._json(do_watchlist())
            if path == "/api/agent_o/state":
                return self._json({"ok": True, "agent_o": AGENT_O.snapshot()})
            if path == "/api/llm/providers":
                return self._json({"ok": True, "providers": llm.provider_meta()})
            if path == "/api/tokens":
                return self._json(tokens.dashboard(config.settings()))
            if path == "/api/journal":
                return self._json({"ok": True, "journal": config.read_journal(200)})
            if path == "/api/strategy/state":
                return self._json(do_strategy_state())
            if path == "/api/strategy/catalog":
                return self._json(do_strategy_catalog())
            if path == "/api/strategy/journal":
                lim = int((qs.get("limit") or ["100"])[0])
                return self._json({"ok": True, "journal": config.read_mode_journal("strategy", lim)})
            if path == "/api/agentmode/state":
                return self._json(do_agentmode_state())
            if path == "/api/agentmode/questions":
                return self._json(do_agentmode_questions(qs))
            if path == "/api/agentmode/journal":
                lim = int((qs.get("limit") or ["100"])[0])
                return self._json({"ok": True, "journal": config.read_mode_journal("agent", lim)})
            if path == "/api/grind/state":
                return self._json(do_grind_state())
            if path == "/api/grind/journal":
                lim = int((qs.get("limit") or ["100"])[0])
                return self._json({"ok": True, "journal": config.read_mode_journal("grind", lim)})
            if path == "/api/mt5/detect":
                return self._json(do_mt5_detect())
            if path == "/api/health":
                # `root` identifies this installation: a launcher may only reuse a
                # desk that serves the SAME folder (two copies of AYT ATM can live
                # side by side — e.g. AYT ATM and "upgrade ayt" — and must never
                # hijack each other's port).
                return self._json({"ok": True, "uptime": round(time.time() - START_TS, 1),
                                   "connected": LINK.connected, "mode": LINK.mode,
                                   "catalog": len(symbols.CATALOG),
                                   "agent_o": AGENT_O.running,
                                   "app": config.APP_NAME, "version": config.VERSION,
                                   "root": os.path.realpath(config.ROOT),
                                   "data_dir": os.path.realpath(config.DATA_DIR),
                                   "pid": os.getpid()})
            if path.startswith("/api/"):
                return self._json({"ok": False, "error": "unknown endpoint"}, 404)
            return self._static(path)
        except MT5Error as exc:
            return self._json({"ok": False, "error": str(exc)}, 200)
        except Exception as exc:
            return self._json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 200)

    def _sse(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        q = STORE.subscribe()
        last_state = 0.0
        try:
            self.wfile.write(b"retry: 2000\n\n")
            self.wfile.flush()
            while True:
                try:
                    ev = q.get(timeout=0.5)
                    self.wfile.write(b"event: activity\ndata: " + json.dumps(ev, default=str).encode() + b"\n\n")
                    self.wfile.flush()
                except queue.Empty:
                    pass
                now = time.time()
                if now - last_state >= 1.5:
                    last_state = now
                    payload = json.dumps(snapshot_state(light=True), default=str).encode()
                    self.wfile.write(b"event: state\ndata: " + payload + b"\n\n")
                    self.wfile.flush()
        except Exception:
            pass
        finally:
            STORE.unsubscribe(q)

    # ---- POST ------------------------------------------------------------
    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        body = self._body()
        try:
            if path == "/api/connect":
                return self._json(do_connect(body))
            if path == "/api/disconnect":
                LINK.disconnect()
                config.patch_settings({"mt5": {"connected": False}})
                STORE.emit("system", "MT5 disconnected", "engine", "warn")
                return self._json({"ok": True, "link": LINK.status()})
            if path == "/api/settings":
                return self._json(do_settings(body))
            if path == "/api/engine/start":
                return self._json(ENGINE.start(body.get("mode") or "strategy"))
            if path == "/api/engine/stop":
                return self._json(ENGINE.stop())
            if path == "/api/engine/scan":
                return self._json(ENGINE.scan_once(body.get("mode") or ENGINE.mode or "strategy"))
            if path == "/api/engine/approve":
                return self._json(ENGINE.approve(int(body.get("index", -1))))
            if path == "/api/engine/reject":
                return self._json(ENGINE.reject(int(body.get("index", -1))))
            if path == "/api/backtest":
                return self._json(do_backtest(body))
            # ---------------- Strategy Mode (step-gated playbook) ----------------
            if path == "/api/strategy/save":
                return self._json(do_strategy_save(body))
            # ---------------- Agent Mode (interview → curated strategies) -------
            if path == "/api/agentmode/persona":
                return self._json(do_agentmode_persona(body))
            if path == "/api/agentmode/curate":
                return self._json(do_agentmode_curate(body))
            if path == "/api/agentmode/select":
                return self._json(do_agentmode_select(body))
            if path == "/api/agentmode/risk":
                return self._json(do_agentmode_risk(body))
            # ---------------- Grind Mode (20 strategies + backtests) ------------
            if path == "/api/grind/select":
                return self._json(do_grind_select(body))
            if path == "/api/grind/backtest":
                return self._json(do_grind_backtest(body))
            # ---------------- MetaTrader 5 terminal discovery -------------------
            if path == "/api/mt5/autodetect":
                return self._json(do_mt5_autodetect(body))
            if path == "/api/strategy/parse":
                return self._json(do_strategy_parse(body))
            if path == "/api/llm/test":
                return self._json(llm.test_connection(body.get("provider", "openai"),
                                                      body.get("api_key", ""), body.get("model", ""),
                                                      body.get("base_url", ""),
                                                      int(body.get("timeout", 30))))
            if path == "/api/llm/models":
                return self._json(llm.list_models(body.get("provider", "openai"),
                                                  body.get("api_key", ""), body.get("base_url", "")))
            if path == "/api/close":
                return self._json(do_close(body))

            # ---------------- watchlist / broker ----------------
            if path == "/api/watchlist/add":
                syms = body.get("symbols") or ([body.get("symbol")] if body.get("symbol") else [])
                res = symbols.add_symbols(syms, strict=bool(body.get("strict", True)))
                if res.get("added"):
                    STORE.emit("system", f"Watchlist + {', '.join(res['added'][:6])}"
                                         f"{' …' if len(res['added']) > 6 else ''} "
                                         f"({len(res['watchlist'])} symbols)", "engine", "success")
                res["ok"] = bool(res.get("added")) or not res.get("rejected")
                return self._json(res)
            if path == "/api/watchlist/remove":
                wl = symbols.remove_symbol(body.get("symbol") or "")
                return self._json({"ok": True, "watchlist": wl})
            if path == "/api/watchlist/group":
                res = symbols.add_group(body.get("cat") or "", int(body.get("limit") or 8))
                if res.get("added"):
                    STORE.emit("system", f"Watchlist + {len(res['added'])} {body.get('cat')} symbols "
                                         f"({', '.join(res['added'][:4])}…)", "engine", "success")
                return self._json(res)
            if path == "/api/watchlist/clear":
                return self._json({"ok": True, "watchlist": symbols.set_watchlist([])})
            if path == "/api/watchlist/preset":
                act = body.get("action") or "save"
                name = body.get("name") or ""
                if act == "save":
                    return self._json(symbols.save_preset(name, body.get("symbols")))
                if act == "load":
                    return self._json(symbols.load_preset(name))
                if act == "delete":
                    return self._json(symbols.delete_preset(name))
                return self._json({"ok": False, "error": "unknown preset action"})
            if path == "/api/broker/sync":
                return self._json(do_broker_sync(body))

            # ---------------- Agent O ----------------
            if path == "/api/agent_o/start":
                return self._json(ENGINE.start("agent_o"))
            if path == "/api/agent_o/stop":
                return self._json(ENGINE.stop("agent o stopped by user"))
            if path == "/api/agent_o/persona":
                return self._json(AGENT_O.set_persona(body.get("persona") or ""))
            if path == "/api/agent_o/scan":
                return self._json(AGENT_O.force_scan())
            if path == "/api/agent_o/review":
                return self._json(AGENT_O.force_review())
            if path == "/api/agent_o/close":
                return self._json(AGENT_O.close_trade(body.get("trade_id") or ""))
            if path == "/api/agent_o/state":
                return self._json({"ok": True, "agent_o": AGENT_O.snapshot()})

            # ---------------- Token Vault ----------------
            if path == "/api/tokens/profile":
                return self._json(do_tokens_profile(body))
            if path == "/api/tokens/budget":
                return self._json(tokens.set_budget(body))
            if path == "/api/tokens/calc":
                return self._json(do_tokens_calc(body))
            if path == "/api/tokens/prices":
                return self._json(tokens.set_price(body))
            if path == "/api/tokens/reset":
                if not body.get("confirm"):
                    return self._json({"ok": False, "error": "send {\"confirm\": true} to wipe the token ledger"})
                r = tokens.clear_ledger()
                r["status"] = tokens.status(config.settings())
                return self._json(r)
            return self._json({"ok": False, "error": "unknown endpoint"}, 404)
        except MT5Error as exc:
            return self._json({"ok": False, "error": str(exc)})
        except Exception as exc:
            return self._json({"ok": False, "error": f"{type(exc).__name__}: {exc}"})


class QuietThreadingHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer that treats a dropped browser connection as normal.

    Refreshing/closing a dashboard tab kills an SSE stream or a queued request
    mid-write; socketserver would then dump a full ConnectionResetError
    traceback into logs/app.log for every event (hundreds of lines an hour).
    Those are not application errors: they are swallowed.  Anything else is
    still recorded, as one compact line instead of a stack dump.
    """

    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):  # noqa: ARG002
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionError, TimeoutError)):
            return
        try:
            with open(os.path.join(config.LOG_DIR, "app.log"), "a", encoding="utf-8") as fh:
                fh.write("[http] %s %s: %s\n" % (time.strftime("%H:%M:%S"),
                                                   type(exc).__name__, str(exc)[:300]))
        except Exception:
            pass


def serve(port: int = 8770, host: str = "127.0.0.1"):
    httpd = QuietThreadingHTTPServer((host, port), Handler)
    return httpd
