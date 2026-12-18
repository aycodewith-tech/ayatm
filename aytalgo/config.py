"""Configuration, paths and persistent settings for AYT ATM (stdlib only)."""
from __future__ import annotations

import copy
import json
import os
import stat
import threading
import time

APP_NAME = "AYT ATM"
APP_TAGLINE = "AI Trading Desk · MetaTrader 5"
VERSION = "2.4.0"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.environ.get("AYTATM_DATA_DIR") or os.path.join(ROOT, "data")
LOG_DIR = os.path.join(ROOT, "logs")
WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
PKG_DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
JOURNAL_FILE = os.path.join(DATA_DIR, "journal.jsonl")
# every mode keeps its own journal (Strategy / Agent / Grind) — see mode_journal()
STRATEGY_JOURNAL_FILE = os.path.join(DATA_DIR, "strategy_journal.jsonl")
AGENT_JOURNAL_FILE = os.path.join(DATA_DIR, "agent_journal.jsonl")
GRIND_JOURNAL_FILE = os.path.join(DATA_DIR, "grind_journal.jsonl")
JOURNAL_FILES = {
    "strategy": STRATEGY_JOURNAL_FILE,
    "agent": AGENT_JOURNAL_FILE,
    "grind": GRIND_JOURNAL_FILE,
}
PLAYBOOK_STATE_FILE = os.path.join(DATA_DIR, "playbook_state.json")
TRADES_FILE = os.path.join(DATA_DIR, "trades.json")
AGENT_LOG_FILE = os.path.join(DATA_DIR, "agent_activity.jsonl")
BACKTEST_DIR = os.path.join(DATA_DIR, "backtests")
CATALOG_FILE = os.path.join(DATA_DIR, "broker_catalog.json")          # runtime (synced)
BUNDLED_CATALOG = os.path.join(PKG_DATA_DIR, "broker_catalog.json")   # shipped

for _d in (DATA_DIR, LOG_DIR, BACKTEST_DIR):
    os.makedirs(_d, exist_ok=True)

# --- MT5 credential bridge used on macOS/Wine -------------------------------
# The ARIA metatrader MCP launcher reads MT5_LOGIN / MT5_PASSWORD / MT5_SERVER
# from a shell file pointed to by MT5_CRED_FILE.
MCP_LAUNCHER_CANDIDATES = [
    os.path.expanduser("~/.aria/mcp/metatrader-mcp/run-metatrader-mcp.sh"),
    os.path.join(ROOT, "run-metatrader-mcp.sh"),
]

# ---------------------------------------------------------------------------
# Default settings
# ---------------------------------------------------------------------------
DEFAULT_SETTINGS = {
    "mt5": {
        # auto | mcp | direct | sim
        "mode": "auto",
        "login": "",
        "password": "",
        "server": "",
        "terminal_path": "",
        "mcp_command": "",     # optional explicit override, e.g. "metatrader-mcp-server"
        "connected": False,
    },
    "llm": {
        "enabled": False,
        "provider": "none",
        "model": "",
        "api_key": "",
        "base_url": "",
        "temperature": 0.2,
        "max_tokens": 900,
        "timeout": 60,
        "providers": {},       # per-provider overrides: {name: {api_key, model, base_url}}
    },
    "market": {
        # The watchlist is no longer forex-only: anything your broker lists
        # (Deriv volatility / boom / crash / step / jump / range-break indices,
        # forex, metals, crypto, commodities, stock indices, equities…) can be
        # added from the broker catalogue.  Names are stored exactly as the
        # broker spells them.
        "watchlist": [
            "Volatility 75 Index", "Volatility 100 (1s) Index", "Volatility 10 Index",
            "Volatility 25 Index", "Boom 1000 Index", "Crash 500 Index",
            "Step Index", "EURUSD", "GBPUSD", "USDJPY", "XAUUSD", "BTCUSD",
        ],
        "presets": {},              # named saved watchlists {name: [symbols]}
        "max_scan_symbols": 24,     # safety cap per scan (MCP calls are serial)
        "htf": "M15",
        "ltf": "M1",
        "candles_htf": 300,
        "candles_ltf": 180,
        "min_confidence": 62,       # analyst score threshold (0-100)
        "max_spread_atr": 0.35,     # reject when spread > 0.35 x ATR(M15)
        "min_atr_pct": 0.02,        # dead market filter (% of price)
        "sessions": ["any"],        # any | london | newyork | london_ny | asia
        "asset_classes": ["any"],   # any | volatility | crashboom | step | forex | ...
    },
    "risk": {
        "risk_per_trade_pct": 1.0,
        "max_daily_loss_pct": 3.0,
        "max_drawdown_pct": 8.0,
        "max_open_trades": 3,
        "max_positions_per_symbol": 1,
        "min_rr": 1.5,
        "breakeven_at_r": 1.0,
        "partial_tp_pct": 0,        # 0 = disabled
        "max_spread_multiple": 0.45,
        "margin_buffer_pct": 25.0,
        "leverage_cap": 0,          # 0 = broker value
    },
    # ------------------------------------------------------------------
    # STRATEGY MODE — the user's own step-by-step playbook + own risk
    # (see playbook.py: a step can never be skipped; no steps = no trade)
    # ------------------------------------------------------------------
    "strategy": {
        "engine": "playbook",       # playbook = strict step gate | ensemble = legacy engines
        "active": [
            "trend_pullback", "breakout_retest", "liquidity_sweep",
            "orderblock_fvg", "ema_stack_momentum", "mean_reversion_bb",
        ],
        "custom_text": "",
        "custom_rules": {},
        "interpretation": "",       # plain-English reading of the strategy (LLM)
        "entry_tf": "M15",
        "confirm_tf": "H1",
        "symbols": [],              # empty = use the watchlist
        "playbook": {
            "name": "H1 engulfing → M15 FVG retest",
            "direction": "BOTH",           # BOTH | BUY | SELL
            "entry_tf": "M15",
            "step_expiry_bars": 12,        # a step may stay armed this many bars
            "sequence_timeout_min": 240,   # whole sequence lifetime
            "invalidate_break": True,      # reset if price closes through the trigger candle
            "sl": {"mode": "atr", "value": 1.5},
            "steps": [
                {"id": "s1", "name": "H1 bullish engulfing above the 20 EMA", "tf": "H1",
                 "condition": "engulfing_bull", "params": {"ema": 20}, "max_bars": 6,
                 "note": "Bias: buyers took control on the higher timeframe."},
                {"id": "s2", "name": "15m bullish FVG forms after the H1 close", "tf": "M15",
                 "condition": "fvg_bull_formed", "params": {"min_atr": 0.15, "within": 3},
                 "max_bars": 8, "note": "Displacement leaves an imbalance behind."},
                {"id": "s3", "name": "Price retests the 15m FVG", "tf": "M15",
                 "condition": "fvg_bull_retest", "params": {"tolerance_atr": 0.25, "look": 60},
                 "max_bars": 12, "note": "Entry on the retest, stop under the gap."},
            ],
        },
        "risk": {
            "risk_per_trade_pct": 0.5,
            "max_daily_loss_pct": 2.0,
            "max_drawdown_pct": 6.0,
            "max_open_trades": 1,
            "max_positions_per_symbol": 1,
            "min_rr": 2.0,
            "max_trades_per_day": 3,
            "max_trades_per_hour": 1,
            "cooldown_minutes": 30,
            "max_spread_multiple": 0.45,
            "breakeven_at_r": 1.0,
        },
    },
    # ------------------------------------------------------------------
    # AGENT MODE — replaces the old "Auto" mode.
    # trader type → interview → AI-curated strategies → the user picks ONE
    # (see agentmode.py).  The chosen strategy is a hard playbook gate.
    # ------------------------------------------------------------------
    "agent_mode": {
        "persona": "scalper",       # scalper | intraday | daytrader | swing
        "interview_done": False,
        "answers": {},              # {question_id: option_id}
        "candidates": [],           # curated strategies waiting for the user
        "curated_at": 0,
        "selected_id": "",          # which curated strategy the user chose
        "selected": {},             # the full curated strategy (playbook + risk)
        "symbols": [],              # empty = use the watchlist
        "risk": {
            "risk_per_trade_pct": 0.5,
            "max_daily_loss_pct": 2.5,
            "max_drawdown_pct": 7.0,
            "max_open_trades": 1,
            "max_positions_per_symbol": 1,
            "min_rr": 1.6,
            "max_trades_per_day": 5,
            "max_trades_per_hour": 2,
            "cooldown_minutes": 15,
            "max_spread_multiple": 0.45,
            "breakeven_at_r": 1.0,
        },
    },
    "grind": {
        "enabled": False,
        "profit_target_usd": 50.0,
        "profit_target_pct": 0.0,
        "aggression": 5,            # 1..10 -> lot multiplier curve
        "risk_per_trade_pct": 1.5,
        "max_trades_per_minute": 1,
        "max_trades_per_hour": 6,
        "max_trades_per_day": 20,
        "max_concurrent": 4,
        "compound": True,           # True: risk % of LIVE equity (compounds) | False: fixed stake off start equity
        "trail_to_breakeven": True, # True: move stop to BE at +1R (risk.breakeven_at_r) | False: leave the stop alone
        "time_stop_minutes": 45,
        "target_rr": 1.5,           # take-profit distance in R for grind trades
        "stop_on_target": True,
        "daily_loss_limit_pct": 5.0,
        # ---- Grind strategy library (grindlib.py) ----
        "strategy_id": "grind_volatility_surge",   # the strategy the user picked
        "backtests": {},                           # {strategy_id: {symbol, stats…}}
        "min_backtest_trades": 8,                  # refuse a strategy whose backtest is too thin
        "min_backtest_pf": 1.05,                   # refuse a strategy with no recorded edge
        "require_backtest": False,                 # True: cannot start without a passing backtest
        "symbols": [],                             # empty = use the watchlist
    },
    # ------------------------------------------------------------------
    # AGENT O — the AI trader
    # ------------------------------------------------------------------
    "agent_o": {
        "persona": "scalper",          # scalper | intraday | daytrader | swing
        "enabled": False,              # the Agent O section is "armed"
        "auto_execute": True,          # Agent O may send the order itself
        "brain": "llm",                # llm | quant  (llm falls back to quant on error)
        "mind": "fast",                # fast = thinking off (~2s) | deep = full reasoning (slow, costly)
        "model": "",                   # optional override, e.g. deepseek-v4-pro
        "temperature": 0.25,
        "max_tokens": 1100,
        "min_conviction": 62,          # 0-100, below this the AI's idea is ignored
        "risk_per_trade_pct": 0.75,    # overrides risk.risk_per_trade_pct for Agent O
        "max_open": 3,
        "max_trades_per_day": 25,
        "max_trades_per_hour": 8,
        "max_llm_calls_per_min": 10,
        "scan_interval": 20,           # seconds between AI scans
        "manage_interval": 6,          # seconds between position management ticks
        "review_open_positions": True, # let the AI re-read the chart of open trades
        "close_on_invalidation": True, # AI may close a trade that broke its thesis
        "paper": True,                 # paper by default — flip for demo/live orders
        "use_watchlist": True,         # scan the active watchlist
        "symbols": [],                 # optional Agent-O-only symbol list
        "persona_overrides": {},       # {persona: {risk_per_trade_pct: ..., ...}}
        "mandate": "",                 # optional strategy text the AI must follow
        "last_thought": "",
        "last_decision_at": 0,
    },
    # ------------------------------------------------------------------
    # TOKEN VAULT — LLM consumption profile, budgets and price overrides
    # (see tokens.py; every LLM call is metered into data/token_usage.jsonl)
    # ------------------------------------------------------------------
    "tokens": {
        "profile": "medium",            # low (Sipper) | medium (Balanced) | high (Max Power) | custom
        "daily_token_budget": 12000000, # 0 = no token cap
        "daily_usd_budget": 5.0,        # 0 = no $ cap
        "monthly_usd_budget": 120.0,    # 0 = no monthly cap
        "warn_pct": 80,                 # warn when this % of any budget is used
        "on_limit": "quant",            # warn | slow | quant  (what happens when the budget is hit)
        "custom": {},                   # custom-profile knob overrides (max_candidates, mind, …)
        "prices": {},                   # {"provider/model": {"in": $/1M, "out": $/1M}} user overrides
        "last_profile_change": 0,
    },
    "engine": {
        "mode": "idle",             # idle | strategy | grind | agent_o  (auto was removed in 2.3.0)
        "paper": True,              # SAFETY: paper trading default
        "scan_interval": 12,        # seconds between scans
        "manage_interval": 5,       # seconds between position management ticks
        "auto_execute": True,       # supervisor may execute without asking
        "max_signals_per_scan": 2,
    },
    "ui": {"port": 8770, "open_browser": True},
}

_LOCK = threading.RLock()
_CACHE = None


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _chmod_private(path: str) -> None:
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass


def load_settings() -> dict:
    """Load settings.json (merged over defaults)."""
    global _CACHE
    with _LOCK:
        disk = {}
        if os.path.exists(SETTINGS_FILE):
            try:
                with open(SETTINGS_FILE, "r", encoding="utf-8") as fh:
                    disk = json.load(fh)
            except Exception:
                disk = {}
        merged = _deep_merge(DEFAULT_SETTINGS, disk)
        _CACHE = merged
        return copy.deepcopy(merged)


def save_settings(new_settings: dict) -> dict:
    """Merge + persist settings atomically. Secrets file gets 0600."""
    global _CACHE
    with _LOCK:
        merged = _deep_merge(DEFAULT_SETTINGS, new_settings)
        tmp = SETTINGS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(merged, fh, indent=2)
        os.replace(tmp, SETTINGS_FILE)
        _chmod_private(SETTINGS_FILE)
        _CACHE = merged
        return copy.deepcopy(merged)


def patch_settings(partial: dict) -> dict:
    current = _CACHE or load_settings()
    return save_settings(_deep_merge(current, partial))


def settings(refresh: bool = False) -> dict:
    global _CACHE
    with _LOCK:
        if _CACHE is None or refresh:
            return load_settings()
        return copy.deepcopy(_CACHE)


def redact(settings_dict: dict) -> dict:
    """Return a copy safe to send to the UI (secrets masked)."""
    out = copy.deepcopy(settings_dict)
    if out.get("mt5", {}).get("password"):
        out["mt5"]["password"] = "••••••••"
    if out.get("llm", {}).get("api_key"):
        out["llm"]["api_key"] = "••••••••"
    provs = out.get("llm", {}).get("providers", {}) or {}
    for p in provs.values():
        if isinstance(p, dict) and p.get("api_key"):
            p["api_key"] = "••••••••"
    return out


def write_cred_file(login: str, password: str, server: str) -> str:
    """Write the shell credentials file consumed by the ARIA launcher."""
    path = os.path.join(DATA_DIR, ".mt5_credentials.env")

    def q(v: str) -> str:
        return "'" + str(v).replace("'", "'\"'\"'") + "'"

    with open(path, "w", encoding="utf-8") as fh:
        fh.write(f"MT5_LOGIN={q(login)}\nMT5_PASSWORD={q(password)}\nMT5_SERVER={q(server)}\n")
    _chmod_private(path)
    return path


def journal(entry: dict) -> None:
    """Append a line to the audit journal."""
    try:
        entry = dict(entry)
        entry.setdefault("ts", time.time())
        with open(JOURNAL_FILE, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, default=str) + "\n")
    except Exception:
        pass


def read_journal(limit: int = 200) -> list:
    if not os.path.exists(JOURNAL_FILE):
        return []
    out = []
    with open(JOURNAL_FILE, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except Exception:
                continue
    return out[-limit:]


# ---------------------------------------------------------------------------
# per-mode journals (Strategy / Agent / Grind keep their own books)
# ---------------------------------------------------------------------------
def mode_journal_file(mode: str) -> str:
    """Journal path for a mode. Unknown modes fall back to the main journal."""
    m = str(mode or "").lower()
    alias = {"agent_o": "agent", "agentmode": "agent", "agent_mode": "agent"}
    m = alias.get(m, m)
    return JOURNAL_FILES.get(m, JOURNAL_FILE)


def mode_journal(mode: str, entry: dict) -> None:
    """Append one JSON line to that mode's journal (never raises)."""
    try:
        entry = dict(entry or {})
        entry.setdefault("ts", time.time())
        entry.setdefault("time", time.strftime("%Y-%m-%d %H:%M:%S"))
        path = mode_journal_file(mode)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, default=str) + "\n")
    except Exception:
        pass


def read_mode_journal(mode: str, limit: int = 200) -> list:
    """The last ``limit`` entries of a mode's journal, newest last."""
    path = mode_journal_file(mode)
    if not os.path.exists(path):
        return []
    out = []
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except Exception:
                    continue
    except Exception:
        return []
    return out[-int(limit):]


# ---------------------------------------------------------------------------
# per-mode risk management
# ---------------------------------------------------------------------------
def risk_cfg_for_mode(settings_dict: dict, mode: str) -> dict:
    """The risk block that applies to ``mode``.

    Every mode owns its own numbers (2.3.0): Strategy Mode uses
    ``strategy.risk``, Agent Mode uses ``agent_mode.risk``, Grind Mode uses its
    own ``grind`` block, and only an unknown/legacy mode falls back to the
    global ``risk`` block.  The global block still provides any key a mode does
    not override, so a half-filled block can never disable a guard rail.
    """
    base = dict(settings_dict.get("risk") or {})
    m = str(mode or "").lower()
    block: dict = {}
    if m == "strategy":
        block = dict((settings_dict.get("strategy") or {}).get("risk") or {})
    elif m in ("agent", "agent_mode", "agentmode", "agent_o"):
        block = dict((settings_dict.get("agent_mode") or {}).get("risk") or {})
    elif m == "grind":
        g = settings_dict.get("grind") or {}
        block = {
            "risk_per_trade_pct": g.get("risk_per_trade_pct"),
            "max_daily_loss_pct": g.get("daily_loss_limit_pct"),
            "min_rr": g.get("target_rr"),
        }
    out = dict(base)
    for k, v in block.items():
        if v not in (None, ""):
            out[k] = v
    out["_mode"] = m
    return out


def mode_risk_summary(settings_dict: dict, mode: str) -> dict:
    """Small UI-friendly view of the risk that will be applied for ``mode``."""
    r = risk_cfg_for_mode(settings_dict, mode)
    return {k: r.get(k) for k in (
        "risk_per_trade_pct", "max_daily_loss_pct", "max_drawdown_pct", "max_open_trades",
        "max_positions_per_symbol", "min_rr", "max_trades_per_day", "max_trades_per_hour",
        "cooldown_minutes", "max_spread_multiple", "breakeven_at_r")}
