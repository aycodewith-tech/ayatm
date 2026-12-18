"""
tokens.py — TOKEN VAULT: real LLM token accounting, cost control and
consumption profiles for AYT ATM.

Every LLM request that leaves the app (Agent O decisions, AI position reviews,
pipeline research notes, strategy understanding, connection tests) is metered
here:

  * prompt / completion / total tokens — taken from the provider's own `usage`
    block when it returns one, otherwise a conservative estimate that is
    clearly flagged (`estimated: true`)
  * $ cost from a pricing table (USD per 1M tokens in / out), user-editable
  * attribution: kind (decision / review / research / strategy / test),
    provider, model, symbol, persona, latency, ok / error

On top of the ledger sits a BUDGET GOVERNOR and three CONSUMPTION PROFILES:

  low    "Sipper"     — leanest burn: 1 chart read per scan, fast mind, the
                        LLM is only asked when the quant ensemble sees
                        something worth a second opinion, slow reviews,
                        small completion caps, tight daily budget
  medium "Balanced"   — the default: 2 candidates per scan, normal pacing
  high   "Max Power"  — full throttle: 3 candidates, deep thinking, frequent
                        AI reviews, large caps, big budget
  custom              — any combination of the individual knobs

Before every call the governor answers one question:

    gate(settings, kind) -> {"allowed": bool, "state": "ok|warn|slow|blocked",
                             "reason": str}

When the daily token or $ budget (or the monthly $ budget) is reached it can
warn, slow down (halve the cadence) or switch the brain to quant-only until
the day rolls over.

Stdlib only.
"""
from __future__ import annotations

import json
import math
import os
import threading
import time

from . import config

# ---------------------------------------------------------------------------
# Pricing table — USD per 1,000,000 tokens (in / out)
# These are public list prices at the time this build was written.  They are
# DEFAULTS only: the Token Vault pane lets the user override any of them (and
# the overrides live in settings.json under tokens.prices).
# ---------------------------------------------------------------------------
PRICES: dict[str, dict] = {
    # OpenAI
    "openai/gpt-5": {"in": 1.25, "out": 10.0},
    "openai/gpt-5-mini": {"in": 0.25, "out": 2.0},
    "openai/gpt-4.1": {"in": 2.0, "out": 8.0},
    "openai/gpt-4.1-mini": {"in": 0.40, "out": 1.60},
    "openai/gpt-4o": {"in": 2.50, "out": 10.0},
    "openai/gpt-4o-mini": {"in": 0.15, "out": 0.60},
    "openai/o4-mini": {"in": 1.10, "out": 4.40},
    "openai/o3": {"in": 2.0, "out": 8.0},
    # Anthropic
    "anthropic/claude-sonnet-4-5-20250929": {"in": 3.0, "out": 15.0},
    "anthropic/claude-opus-4-1-20250805": {"in": 15.0, "out": 75.0},
    "anthropic/claude-haiku-4-5-20251001": {"in": 1.0, "out": 5.0},
    "anthropic/claude-3-7-sonnet-latest": {"in": 3.0, "out": 15.0},
    "anthropic/claude-3-5-haiku-latest": {"in": 0.80, "out": 4.0},
    # Google Gemini
    "gemini/gemini-2.5-pro": {"in": 1.25, "out": 10.0},
    "gemini/gemini-2.5-flash": {"in": 0.30, "out": 2.50},
    "gemini/gemini-2.0-flash": {"in": 0.10, "out": 0.40},
    "gemini/gemini-1.5-pro": {"in": 1.25, "out": 5.0},
    "gemini/gemini-1.5-flash": {"in": 0.075, "out": 0.30},
    # DeepSeek
    "deepseek/deepseek-chat": {"in": 0.27, "out": 1.10},
    "deepseek/deepseek-reasoner": {"in": 0.55, "out": 2.19},
    "deepseek/deepseek-v4-pro": {"in": 0.55, "out": 2.19},
    # Groq
    "groq/llama-3.3-70b-versatile": {"in": 0.59, "out": 0.79},
    "groq/llama-3.1-8b-instant": {"in": 0.05, "out": 0.08},
    "groq/qwen-2.5-32b": {"in": 0.29, "out": 0.39},
    "groq/mixtral-8x7b-32768": {"in": 0.24, "out": 0.24},
    "groq/gemma2-9b-it": {"in": 0.20, "out": 0.20},
    "groq/deepseek-r1-distill-llama-70b": {"in": 0.75, "out": 0.99},
    # Qwen (DashScope international)
    "qwen/qwen-max": {"in": 1.60, "out": 6.40},
    "qwen/qwen-plus": {"in": 0.40, "out": 1.20},
    "qwen/qwen-turbo": {"in": 0.05, "out": 0.20},
    "qwen/qwen3-235b-a22b": {"in": 0.70, "out": 2.80},
    "qwen/qwq-32b": {"in": 0.60, "out": 2.40},
    # Mistral
    "mistral/mistral-large-latest": {"in": 2.0, "out": 6.0},
    "mistral/mistral-small-latest": {"in": 0.10, "out": 0.30},
    "mistral/codestral-latest": {"in": 0.30, "out": 0.90},
    "mistral/open-mixtral-8x22b": {"in": 2.0, "out": 6.0},
    # xAI
    "xai/grok-4": {"in": 3.0, "out": 15.0},
    "xai/grok-3": {"in": 3.0, "out": 15.0},
    "xai/grok-3-mini": {"in": 0.30, "out": 0.50},
    "xai/grok-2-1212": {"in": 2.0, "out": 10.0},
    # Others
    "together/meta-llama/llama-3.3-70b-instruct-turbo": {"in": 0.88, "out": 0.88},
    "together/deepseek-ai/deepseek-r1": {"in": 3.0, "out": 7.0},
    "together/qwen/qwen2.5-72b-instruct-turbo": {"in": 1.20, "out": 1.20},
    "perplexity/sonar": {"in": 1.0, "out": 1.0},
    "perplexity/sonar-pro": {"in": 3.0, "out": 15.0},
    "perplexity/sonar-reasoning": {"in": 1.0, "out": 5.0},
    "fireworks/accounts/fireworks/models/llama-v3p3-70b-instruct": {"in": 0.90, "out": 0.90},
    "fireworks/accounts/fireworks/models/deepseek-r1": {"in": 3.0, "out": 8.0},
}
# local models are free; OpenRouter routes to whatever model you name (their
# dashboard is the source of truth) — both get a zero / placeholder price.
PRICE_WILDCARDS = {
    "ollama/": {"in": 0.0, "out": 0.0},
    "lmstudio/": {"in": 0.0, "out": 0.0},
    "openrouter/": {"in": 0.0, "out": 0.0},
    "none/": {"in": 0.0, "out": 0.0},
}
DEFAULT_PRICE = {"in": 0.50, "out": 1.50}

# ---------------------------------------------------------------------------
# Consumption profiles — the knobs that decide how much the AI is allowed to
# burn.  Everything here is enforced by Agent O at runtime (see agento.py).
# ---------------------------------------------------------------------------
PROFILE_ORDER = ["low", "medium", "high"]

PROFILES: dict[str, dict] = {
    "low": {
        "key": "low", "label": "Sipper", "icon": "🍃",
        "tagline": "Leanest burn — AI only when it counts",
        "detail": ("1 chart read per scan · LLM asked only when the quant ensemble "
                   "sees a setup (score ≥ 40) · fast mind · reviews every 2× the "
                   "persona interval · 700/350 token caps · paced at 4 calls/min"),
        "max_candidates": 1,
        "llm_min_quant": 40.0,
        "scan_interval_mult": 1.5,
        "review_mult": 2.0,
        "max_llm_calls_per_min": 4,
        "decide_max_tokens": 700,
        "review_max_tokens": 350,
        "mind": "fast",
        "daily_token_budget": 5_000_000,
        "daily_usd_budget": 2.00,
        "monthly_usd_budget": 45.0,
        "warn_pct": 80,
        "on_limit": "quant",
        "est_prompt_tokens": 2600, "est_completion_tokens": 240,
        "est_review_prompt_tokens": 1800, "est_review_completion_tokens": 110,
    },
    "medium": {
        "key": "medium", "label": "Balanced", "icon": "⚖️",
        "tagline": "The default — full Agent O, sane bill",
        "detail": ("2 chart reads per scan · LLM consulted on every prefiltered "
                   "candidate · mind as set in Agent O (default fast) · normal "
                   "review cadence · 1100/500 token caps · 8 calls/min"),
        "max_candidates": 2,
        "llm_min_quant": 0.0,
        "scan_interval_mult": 1.0,
        "review_mult": 1.0,
        "max_llm_calls_per_min": 8,
        "decide_max_tokens": 1100,
        "review_max_tokens": 500,
        "mind": None,
        "daily_token_budget": 12_000_000,
        "daily_usd_budget": 5.00,
        "monthly_usd_budget": 120.0,
        "warn_pct": 80,
        "on_limit": "quant",
        "est_prompt_tokens": 2800, "est_completion_tokens": 300,
        "est_review_prompt_tokens": 1900, "est_review_completion_tokens": 130,
    },
    "high": {
        "key": "high", "label": "Max Power", "icon": "🔥",
        "tagline": "Full throttle — deep reasoning, every candidate",
        "detail": ("3 chart reads per scan · LLM on every candidate regardless of "
                   "quant score · deep mind (chain-of-thought) · reviews at 0.6× "
                   "the persona interval · 4000/800 token caps · 15 calls/min"),
        "max_candidates": 3,
        "llm_min_quant": 0.0,
        "scan_interval_mult": 0.8,
        "review_mult": 0.6,
        "max_llm_calls_per_min": 15,
        "decide_max_tokens": 4000,
        "review_max_tokens": 800,
        "mind": "deep",
        "daily_token_budget": 24_000_000,
        "daily_usd_budget": 16.00,
        "monthly_usd_budget": 350.0,
        "warn_pct": 80,
        "on_limit": "quant",
        "est_prompt_tokens": 3100, "est_completion_tokens": 900,
        "est_review_prompt_tokens": 2000, "est_review_completion_tokens": 260,
    },
}
PROFILES["custom"] = {
    "key": "custom", "label": "Custom", "icon": "🎛️",
    "tagline": "You set every knob",
    "detail": "Every number below is yours to set.",
}
# the knobs a user may override in "custom" mode
CUSTOM_KEYS = ["max_candidates", "llm_min_quant", "scan_interval_mult", "review_mult",
               "max_llm_calls_per_min", "decide_max_tokens", "review_max_tokens", "mind",
               "est_prompt_tokens", "est_completion_tokens",
               "est_review_prompt_tokens", "est_review_completion_tokens"]
BUDGET_KEYS = ["daily_token_budget", "daily_usd_budget", "monthly_usd_budget", "warn_pct", "on_limit"]
ON_LIMIT_LABEL = {"warn": "Warn only", "slow": "Slow down (halve cadence)",
                  "quant": "Switch to quant-only (LLM off)"}
KIND_LABEL = {"decision": "Chart decisions", "review": "Open-trade reviews",
              "research": "Research notes", "strategy": "Strategy understanding",
              "test": "Connection tests", "other": "Other"}

_LOCK = threading.RLock()


# ---------------------------------------------------------------------------
# settings helpers
# ---------------------------------------------------------------------------
def tcfg(settings: dict | None = None) -> dict:
    """The tokens.* block of the settings, merged over the defaults."""
    base = dict(config.DEFAULT_SETTINGS.get("tokens") or {})
    s = settings if settings is not None else config.settings()
    t = (s or {}).get("tokens") or {}
    out = dict(base)
    out.update({k: v for k, v in t.items() if v is not None})
    out["custom"] = dict(base.get("custom") or {}, **(t.get("custom") or {}))
    out["prices"] = dict(base.get("prices") or {}, **(t.get("prices") or {}))
    return out


def effective(settings: dict | None = None) -> dict:
    """The operational knobs after the active profile + custom overrides."""
    t = tcfg(settings)
    name = str(t.get("profile") or "medium").lower()
    if name not in PROFILES:
        name = "medium"
    if name == "custom":
        base = dict(PROFILES["medium"])
        base.pop("label", None), base.pop("icon", None), base.pop("tagline", None), base.pop("detail", None)
        over = t.get("custom") or {}
        for k in CUSTOM_KEYS:
            if over.get(k) not in (None, ""):
                base[k] = over[k]
        base["profile"] = "custom"
        base["label"] = PROFILES["custom"]["label"]
        base["icon"] = PROFILES["custom"]["icon"]
        base["tagline"] = PROFILES["custom"]["tagline"]
    else:
        base = dict(PROFILES[name])
        base["profile"] = name
    # explicit budget fields win over the profile suggestion
    for k in BUDGET_KEYS:
        if t.get(k) not in (None, ""):
            base[k] = t[k]
    # clamp every knob to a sane range (custom values come from the UI)
    base["max_candidates"] = min(10, max(1, int(base.get("max_candidates") or 1)))
    base["max_llm_calls_per_min"] = min(60, max(1, int(base.get("max_llm_calls_per_min") or 1)))
    base["decide_max_tokens"] = min(8000, max(120, int(base.get("decide_max_tokens") or 1100)))
    base["review_max_tokens"] = min(4000, max(80, int(base.get("review_max_tokens") or 500)))
    base["scan_interval_mult"] = min(10.0, max(0.25, float(base.get("scan_interval_mult") or 1.0)))
    base["review_mult"] = min(10.0, max(0.25, float(base.get("review_mult") or 1.0)))
    base["est_prompt_tokens"] = min(200000, max(100, int(base.get("est_prompt_tokens") or 2800)))
    base["est_completion_tokens"] = min(50000, max(20, int(base.get("est_completion_tokens") or 300)))
    base["llm_min_quant"] = max(0.0, float(base.get("llm_min_quant") or 0.0))
    base["daily_token_budget"] = max(0, int(base.get("daily_token_budget") or 0))
    base["daily_usd_budget"] = max(0.0, float(base.get("daily_usd_budget") or 0.0))
    base["monthly_usd_budget"] = max(0.0, float(base.get("monthly_usd_budget") or 0.0))
    base["warn_pct"] = min(99, max(10, int(base.get("warn_pct") or 80)))
    if base.get("on_limit") not in ON_LIMIT_LABEL:
        base["on_limit"] = "quant"
    if base.get("mind") not in (None, "", "fast", "deep"):
        base["mind"] = None
    return base


def apply_profile(name: str, custom: dict | None = None, settings: dict | None = None) -> dict:
    """Switch consumption profile; budgets follow the profile's suggestion."""
    name = str(name or "").lower()
    if name not in PROFILES:
        return {"ok": False, "error": f"unknown profile '{name}' — use low | medium | high | custom"}
    cur = effective(settings)
    patch: dict = {"profile": name, "last_profile_change": time.time()}
    if name == "custom":
        # start from what is active right now, so nothing jumps unexpectedly
        base_custom = {k: cur.get(k) for k in CUSTOM_KEYS}
        if custom:
            base_custom.update({k: v for k, v in custom.items() if k in CUSTOM_KEYS and v is not None})
        patch["custom"] = base_custom
        # keep today's budgets as-is when switching to custom (edit them below)
        patch.update({k: cur.get(k) for k in BUDGET_KEYS})
    else:
        p = PROFILES[name]
        patch.update({"daily_token_budget": p["daily_token_budget"],
                      "daily_usd_budget": p["daily_usd_budget"],
                      "monthly_usd_budget": p["monthly_usd_budget"],
                      "warn_pct": p["warn_pct"], "on_limit": p["on_limit"]})
    config.patch_settings({"tokens": patch})
    eff = effective()
    config.journal({"event": "tokens_profile", "profile": name})
    return {"ok": True, "profile": name, "effective": eff, "message": f"Consumption profile → {eff['label']} ({name})"}


def set_budget(body: dict, settings: dict | None = None) -> dict:
    """Update budget fields (used by the Token Vault budget box)."""
    patch: dict = {}
    for k, cast in (("daily_token_budget", int), ("daily_usd_budget", float),
                    ("monthly_usd_budget", float), ("warn_pct", int)):
        if k in body and body[k] not in (None, ""):
            try:
                patch[k] = max(0, cast(float(body[k])))
            except (TypeError, ValueError):
                return {"ok": False, "error": f"{k} must be a number"}
    if "on_limit" in body:
        if body["on_limit"] not in ON_LIMIT_LABEL:
            return {"ok": False, "error": "on_limit must be warn | slow | quant"}
        patch["on_limit"] = body["on_limit"]
    if not patch:
        return {"ok": False, "error": "nothing to update"}
    config.patch_settings({"tokens": patch})
    return {"ok": True, "effective": effective(settings), "status": status(settings)}


def set_price(body: dict, settings: dict | None = None) -> dict:
    """Override (or remove the override of) a model price.  $ per 1M tokens.

    Read-modify-write on the full settings: config.patch_settings deep-merges
    dicts, so an empty dict could never delete a key.
    """
    key = str(body.get("key") or "").strip().lower()
    if not key:
        return {"ok": False, "error": "key required (e.g. 'deepseek/deepseek-chat')"}
    s_now = config.settings()
    if settings is not None and isinstance(settings, dict) and settings.get("tokens") is not None \
            and settings is not s_now and settings is not None:
        # explicit settings passed (tests): work on a copy of them
        s_now = json.loads(json.dumps(settings, default=str))
    s_now.setdefault("tokens", {})
    prices = dict(s_now["tokens"].get("prices") or {})
    if body.get("remove"):
        prices.pop(key, None)
        s_now["tokens"]["prices"] = prices
        config.save_settings(s_now)
        return {"ok": True, "removed": key}
    try:
        pin = max(0.0, float(body.get("in")))
        pout = max(0.0, float(body.get("out")))
    except (TypeError, ValueError):
        return {"ok": False, "error": "in/out must be numbers ($ per 1M tokens)"}
    prices[key] = {"in": pin, "out": pout}
    s_now["tokens"]["prices"] = prices
    config.save_settings(s_now)
    return {"ok": True, "key": key, "price": prices[key]}


# ---------------------------------------------------------------------------
# pricing
# ---------------------------------------------------------------------------
def price_for(provider: str, model: str, settings: dict | None = None) -> dict:
    """USD per 1M tokens for this provider/model (+ the user's overrides)."""
    provider = str(provider or "").lower()
    model = str(model or "")
    key = f"{provider}/{model}".lower()
    table = dict(PRICES)
    try:
        for k, v in (tcfg(settings).get("prices") or {}).items():
            if isinstance(v, dict):
                table[str(k).lower()] = {"in": float(v.get("in") or 0.0), "out": float(v.get("out") or 0.0)}
    except Exception:
        pass
    if key in table:
        return {**table[key], "key": key, "known": True}
    for pre, p in PRICE_WILDCARDS.items():
        if key.startswith(pre):
            return {**p, "key": key, "known": True, "wildcard": True}
    # last chance: a provider-level entry ("deepseek/*")
    base = f"{provider}/*"
    if base in table:
        return {**table[base], "key": key, "known": True, "wildcard": True}
    return {**DEFAULT_PRICE, "key": key, "known": False}


def cost_usd(prompt_tokens: int, completion_tokens: int, price: dict) -> float:
    return round(prompt_tokens / 1e6 * float(price.get("in") or 0.0)
                 + completion_tokens / 1e6 * float(price.get("out") or 0.0), 8)


def estimate_tokens(text) -> int:
    """~4 characters per token (English / JSON).  Only used when the provider
    does not report usage — the ledger flags those rows as `estimated`."""
    if not text:
        return 0
    return max(1, int(math.ceil(len(str(text)) / 4.0)))


# ---------------------------------------------------------------------------
# the ledger
# ---------------------------------------------------------------------------
def ledger_file() -> str:
    return os.path.join(config.DATA_DIR, "token_usage.jsonl")


_CACHE: dict = {"sig": None, "rows": []}


def _ensure_cache() -> list:
    path = ledger_file()
    try:
        st = os.stat(path)
        sig = (st.st_size, st.st_mtime_ns)
    except OSError:
        sig = None
    with _LOCK:
        if sig == _CACHE["sig"] and _CACHE["sig"] is not None:
            return _CACHE["rows"]
        rows: list = []
        if sig is not None:
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    for line in fh:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            rows.append(json.loads(line))
                        except Exception:
                            continue
            except OSError:
                rows = []
        _CACHE.update({"sig": sig, "rows": rows})
        return rows


def record(entry: dict, settings: dict | None = None) -> dict:
    """Append one metered call to the ledger and return the stored row."""
    now = float(entry.get("ts") or time.time())
    row = {
        "ts": now,
        "day": time.strftime("%Y-%m-%d", time.localtime(now)),
        "hour": time.strftime("%Y-%m-%dT%H", time.localtime(now)),
        "provider": str(entry.get("provider") or ""),
        "model": str(entry.get("model") or ""),
        "kind": str(entry.get("kind") or "other"),
        "symbol": entry.get("symbol") or "",
        "persona": entry.get("persona") or "",
        "prompt_tokens": int(entry.get("prompt_tokens") or 0),
        "completion_tokens": int(entry.get("completion_tokens") or 0),
        "estimated": bool(entry.get("estimated")),
        "latency": round(float(entry.get("latency") or 0.0), 2),
        "ok": bool(entry.get("ok", True)),
        "error": str(entry.get("error") or "")[:160],
    }
    row["total_tokens"] = row["prompt_tokens"] + row["completion_tokens"]
    price = entry.get("price") or price_for(row["provider"], row["model"], settings)
    row["price_in"] = float(price.get("in") or 0.0)
    row["price_out"] = float(price.get("out") or 0.0)
    row["price_known"] = bool(price.get("known"))
    row["cost_usd"] = cost_usd(row["prompt_tokens"], row["completion_tokens"], price) if row["ok"] else 0.0
    # failed calls burn no billable tokens even if the provider echoed some
    if not row["ok"]:
        row["prompt_tokens"] = row["completion_tokens"] = row["total_tokens"] = 0
        row["cost_usd"] = 0.0
    try:
        with _LOCK:
            with open(ledger_file(), "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, default=str) + "\n")
            _CACHE["sig"] = None          # force a re-read on the next query
    except Exception:
        pass
    return row


def meter(provider: str, model: str, prompt_tokens: int, completion_tokens: int,
          prompt_text: str = "", completion_text: str = "", meta: dict | None = None,
          ok: bool = True, error: str = "", latency: float = 0.0,
          settings: dict | None = None) -> dict:
    """The single entry point used by llm.chat(): fill the gaps, price it,
    write the ledger line and return the usage dict that goes back to the caller."""
    meta = dict(meta or {})
    estimated = False
    p, c = int(prompt_tokens or 0), int(completion_tokens or 0)
    if not p and prompt_text:
        p, estimated = estimate_tokens(prompt_text), True
    if not c and completion_text:
        c, estimated = (c or estimate_tokens(completion_text)), True
    row = record({**meta, "provider": provider, "model": model, "prompt_tokens": p,
                  "completion_tokens": c, "estimated": estimated, "ok": ok,
                  "error": error, "latency": latency}, settings=settings)
    return {"prompt_tokens": row["prompt_tokens"], "completion_tokens": row["completion_tokens"],
            "total_tokens": row["total_tokens"], "cost_usd": row["cost_usd"],
            "usage_estimated": row["estimated"], "price_known": row["price_known"]}


def clear_ledger() -> dict:
    """Wipe the token ledger (the Token Vault 'reset counters' button)."""
    try:
        if os.path.exists(ledger_file()):
            os.remove(ledger_file())
        _CACHE.update({"sig": None, "rows": []})
        return {"ok": True, "message": "token ledger cleared"}
    except OSError as exc:
        return {"ok": False, "error": str(exc)}


# ---------------------------------------------------------------------------
# aggregates
# ---------------------------------------------------------------------------
def _blank() -> dict:
    return {"calls": 0, "ok": 0, "errors": 0, "prompt_tokens": 0, "completion_tokens": 0,
            "total_tokens": 0, "cost_usd": 0.0, "estimated_calls": 0, "latency_sum": 0.0}


def _acc(agg: dict, r: dict) -> None:
    agg["calls"] += 1
    if not r.get("ok", True):
        agg["errors"] += 1
        return
    agg["ok"] += 1
    agg["prompt_tokens"] += int(r.get("prompt_tokens") or 0)
    agg["completion_tokens"] += int(r.get("completion_tokens") or 0)
    agg["total_tokens"] += int(r.get("total_tokens") or 0)
    agg["cost_usd"] = round(agg["cost_usd"] + float(r.get("cost_usd") or 0.0), 8)
    if r.get("estimated"):
        agg["estimated_calls"] += 1
    agg["latency_sum"] = round(agg["latency_sum"] + float(r.get("latency") or 0.0), 3)


def _finish(agg: dict) -> dict:
    out = dict(agg)
    n = agg.get("ok") or 0
    out["avg_tokens_per_call"] = round(agg["total_tokens"] / n, 1) if n else 0.0
    out["avg_cost_per_call"] = round(agg["cost_usd"] / n, 6) if n else 0.0
    out["avg_latency"] = round(agg["latency_sum"] / n, 2) if n else 0.0
    out["cost_usd"] = round(agg["cost_usd"], 6)
    out.pop("latency_sum", None)
    return out


def summary(now: float | None = None, settings: dict | None = None) -> dict:
    """Everything the Token Vault dashboard needs, from the ledger on disk."""
    now = float(now or time.time())
    rows = _ensure_cache()
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    month = day[:7]
    hour_key = time.strftime("%Y-%m-%dT%H", time.localtime(now))

    today, hour, minute, month_a, all_a = _blank(), _blank(), _blank(), _blank(), _blank()
    burn = _blank()                # last 10 minutes
    by_model: dict = {}
    by_kind: dict = {}
    by_day: dict = {}
    by_hour_today = [0] * 24
    cost_hour_today = [0.0] * 24
    for r in rows:
        _acc(all_a, r)
        rday = r.get("day") or ""
        ts = float(r.get("ts") or 0.0)
        if rday == day:
            _acc(today, r)
            try:
                hh = time.localtime(ts).tm_hour
                by_hour_today[hh] += int(r.get("total_tokens") or 0)
                cost_hour_today[hh] = round(cost_hour_today[hh] + float(r.get("cost_usd") or 0.0), 6)
            except Exception:
                pass
        if r.get("hour") == hour_key:
            _acc(hour, r)
        if now - ts <= 60:
            _acc(minute, r)
        if now - ts <= 600:
            _acc(burn, r)
        if rday[:7] == month:
            _acc(month_a, r)
        if r.get("ok", True):
            k = f"{r.get('provider') or '?'}/{r.get('model') or '?'}"
            _acc(by_model.setdefault(k, _blank()), r)
            by_kind.setdefault(str(r.get("kind") or "other"), _blank())
            _acc(by_kind[str(r.get("kind") or "other")], r)
            by_day.setdefault(rday, _blank())
            _acc(by_day[rday], r)

    days = sorted(by_day.keys())[-14:]
    return {
        "ts": now,
        "day": day,
        "today": _finish(today),
        "hour": _finish(hour),
        "minute": _finish(minute),
        "month": _finish(month_a),
        "all_time": _finish(all_a),
        "burn_tokens_per_min": round(burn["total_tokens"] / 10.0, 1),
        "burn_usd_per_hour": round(burn["cost_usd"] * 6.0, 4),
        "calls_last_min": minute["calls"],
        "by_model": {k: _finish(v) for k, v in sorted(by_model.items(), key=lambda kv: -kv[1]["total_tokens"])},
        "by_kind": {k: _finish(v) for k, v in sorted(by_kind.items(), key=lambda kv: -kv[1]["total_tokens"])},
        "by_day": [{"day": d, **_finish(by_day[d])} for d in days],
        "by_hour_today": by_hour_today,
        "cost_hour_today": cost_hour_today,
        "recent": list(reversed(rows[-40:])),
        "ledger_rows": len(rows),
    }


# ---------------------------------------------------------------------------
# budget governor
# ---------------------------------------------------------------------------
def status(settings: dict | None = None, now: float | None = None) -> dict:
    """Budget usage + burn rate + projection for the active profile."""
    s = settings if settings is not None else config.settings()
    eff = effective(s)
    sm = summary(now, s)
    today = sm["today"]
    now = sm["ts"]
    b_tok = int(eff.get("daily_token_budget") or 0)
    b_usd = float(eff.get("daily_usd_budget") or 0.0)
    b_month = float(eff.get("monthly_usd_budget") or 0.0)
    pct_tok = round(100.0 * today["total_tokens"] / b_tok, 1) if b_tok else 0.0
    pct_usd = round(100.0 * today["cost_usd"] / b_usd, 1) if b_usd else 0.0
    pct_month = round(100.0 * sm["month"]["cost_usd"] / b_month, 1) if b_month else 0.0
    used_pct = max(pct_tok, pct_usd, pct_month)
    warn_pct = int(eff.get("warn_pct") or 80)
    state = "hit" if used_pct >= 100.0 else ("warn" if used_pct >= warn_pct else "ok")

    burn = float(sm["burn_tokens_per_min"] or 0.0)
    # minutes left until the daily token budget is reached at the current pace
    eta = None
    if b_tok and burn > 0:
        remaining = max(0, b_tok - today["total_tokens"])
        eta = int(round(remaining / burn))
    # projection: today's spend so far + the current pace for the rest of the day
    lt = time.localtime(now)
    mins_left_today = max(0, int((24 * 60) - (lt.tm_hour * 60 + lt.tm_min)))
    proj_tok = int(today["total_tokens"] + burn * mins_left_today) if burn > 0 else today["total_tokens"]
    usd_per_min = sm["burn_usd_per_hour"] / 60.0 if sm["burn_usd_per_hour"] else 0.0
    proj_usd = round(today["cost_usd"] + usd_per_min * mins_left_today, 4)

    return {
        "profile": eff["profile"], "label": eff.get("label"), "icon": eff.get("icon"),
        "state": state, "used_pct": used_pct,
        "pct_tokens": pct_tok, "pct_usd": pct_usd, "pct_month": pct_month,
        "budget_tokens": b_tok, "budget_usd": b_usd, "budget_month_usd": b_month,
        "warn_pct": warn_pct, "on_limit": eff.get("on_limit"),
        "on_limit_label": ON_LIMIT_LABEL.get(eff.get("on_limit"), ""),
        "today": today, "month": sm["month"], "hour": sm["hour"],
        "burn_tokens_per_min": burn, "burn_usd_per_hour": sm["burn_usd_per_hour"],
        "eta_minutes": eta, "projected_tokens_today": proj_tok,
        "projected_usd_today": proj_usd,
        "remaining_tokens": max(0, b_tok - today["total_tokens"]) if b_tok else None,
        "remaining_usd": round(max(0.0, b_usd - today["cost_usd"]), 4) if b_usd else None,
        "effective": eff,
    }


def gate(settings: dict | None = None, kind: str = "decision") -> dict:
    """May we spend tokens on another LLM call right now?

    Returns {"allowed": bool, "state": "ok|warn|slow|blocked", "reason": str}.
    """
    st = status(settings)
    state = st["state"]
    if state == "ok":
        return {"allowed": True, "state": "ok", "reason": ""}
    if state == "warn":
        return {"allowed": True, "state": "warn",
                "reason": f"token budget {st['used_pct']}% used today ({st['today']['total_tokens']:,} tok · ${st['today']['cost_usd']:.3f})"}
    # the budget is reached
    action = st["on_limit"] or "quant"
    detail = (f"budget reached — {st['today']['total_tokens']:,} tok / ${st['today']['cost_usd']:.3f} today "
              f"({st['used_pct']}%)")
    if action == "warn":
        return {"allowed": True, "state": "warn", "reason": detail + " · warn only"}
    if action == "slow":
        return {"allowed": kind in ("decision", "review"), "state": "slow",
                "reason": detail + " · pacing halved"}
    return {"allowed": False, "state": "blocked", "reason": detail + " · LLM paused, quant engine only"}


def brief(settings: dict | None = None) -> dict:
    """Compact block embedded in /api/state for the Agent O badge."""
    st = status(settings)
    return {"profile": st["profile"], "label": st["label"], "icon": st["icon"],
            "state": st["state"], "used_pct": st["used_pct"],
            "tokens_today": st["today"]["total_tokens"], "budget_tokens": st["budget_tokens"],
            "cost_today": st["today"]["cost_usd"], "budget_usd": st["budget_usd"],
            "calls_today": st["today"]["calls"], "burn_tokens_per_min": st["burn_tokens_per_min"],
            "on_limit": st["on_limit"]}


# ---------------------------------------------------------------------------
# the calculator
# ---------------------------------------------------------------------------
def _observed_avg(rows: list, kind: str) -> tuple[float, float] | None:
    """Average prompt / completion tokens of recent successful calls of a kind."""
    pts, cts = [], []
    for r in rows[-400:]:
        if r.get("ok", True) and r.get("kind") == kind:
            pts.append(float(r.get("prompt_tokens") or 0))
            cts.append(float(r.get("completion_tokens") or 0))
    pts = [p for p in pts if p > 0]
    if len(pts) < 3:
        return None
    return sum(pts) / len(pts), sum(cts) / len(cts)


def _estimate_one(s: dict, params: dict, profile_name: str) -> dict:
    """Estimate the burn for one profile (persona-aware)."""
    from .agento import PERSONAS            # local import: agento imports tokens

    p = dict(params or {})
    llm_s = s.get("llm", {}) or {}
    ao = s.get("agent_o", {}) or {}
    persona_key = p.get("persona") or ao.get("persona") or "intraday"
    persona = PERSONAS.get(persona_key, PERSONAS["intraday"])

    if profile_name == "custom":
        eff = effective(s)
        if eff.get("profile") != "custom":
            eff = dict(eff)
            eff.update({k: v for k, v in (tcfg(s).get("custom") or {}).items() if k in CUSTOM_KEYS and v not in (None, "")})
    else:
        eff = dict(PROFILES[profile_name])
        eff["profile"] = profile_name

    provider = p.get("provider") or llm_s.get("provider") or "none"
    model = p.get("model") or ao.get("model") or llm_s.get("model") or ""
    reference = False
    if str(provider).lower() in ("", "none") or not model:
        # nothing configured: price the projection with a reference model so the
        # calculator still shows a meaningful number (and says so)
        provider, model, reference = "deepseek", "deepseek-chat", True
    price = price_for(provider, model, s)
    try:
        if p.get("price_in") not in (None, ""):
            price["in"] = max(0.0, float(p["price_in"]))
        if p.get("price_out") not in (None, ""):
            price["out"] = max(0.0, float(p["price_out"]))
    except (TypeError, ValueError):
        pass

    # --- cadence -----------------------------------------------------------
    def num(key, default, lo=None, hi=None):
        v = p.get(key)
        try:
            v = float(v) if v not in (None, "") else float(default)
        except (TypeError, ValueError):
            v = float(default)
        if lo is not None:
            v = max(lo, v)
        if hi is not None:
            v = min(hi, v)
        return v

    hours = num("hours_per_day", 8, 0.25, 24)
    open_trades = num("open_trades", 2, 0, 20)
    llm_latency = num("llm_latency_sec", 4.0, 0.2, 120.0)
    scan_iv = max(5.0, float(persona.get("scan_interval") or 20) * float(eff.get("scan_interval_mult") or 1.0))
    candidates = num("candidates_per_scan", min(float(persona.get("max_candidates") or 3),
                                                float(eff.get("max_candidates") or 1)), 0.0, 20.0)
    # one loop = the wait + the chart reads + one LLM round-trip per candidate
    cycle = scan_iv + candidates * llm_latency + 2.0
    scans_per_hour = num("scans_per_hour", 3600.0 / cycle, 0.0, 720.0)
    review_iv = max(30.0, float(persona.get("ai_review_sec") or 60) * float(eff.get("review_mult") or 1.0))
    reviews_per_hour = num("reviews_per_hour", open_trades * 3600.0 / review_iv, 0.0, 720.0)
    cap_per_hour = num("max_calls_per_hour", float(eff.get("max_llm_calls_per_min") or 8) * 60.0, 0.0, 100000.0)

    raw_decision_calls = scans_per_hour * candidates
    raw_review_calls = reviews_per_hour
    raw_calls = raw_decision_calls + raw_review_calls
    calls_per_hour = min(raw_calls, cap_per_hour) if cap_per_hour > 0 else raw_calls
    share = (raw_decision_calls / raw_calls) if raw_calls > 0 else 1.0

    # --- tokens per call ---------------------------------------------------
    rows = _ensure_cache()
    obs_d = _observed_avg(rows, "decision")
    obs_r = _observed_avg(rows, "review")
    source = "profile estimate"
    if obs_d and obs_r:
        source = "observed (your ledger)"
    dp, dc = obs_d if obs_d else (float(eff.get("est_prompt_tokens") or 2800), float(eff.get("est_completion_tokens") or 300))
    rp, rc = obs_r if obs_r else (float(eff.get("est_review_prompt_tokens") or 1900), float(eff.get("est_review_completion_tokens") or 130))
    # a provider that just ignores the cap still cannot exceed it
    dc = min(dc, float(eff.get("decide_max_tokens") or dc))
    rc = min(rc, float(eff.get("review_max_tokens") or rc))
    dp = num("prompt_tokens", dp, 100.0, 200000.0) if p.get("prompt_tokens") not in (None, "") else dp
    dc = num("completion_tokens", dc, 20.0, 100000.0) if p.get("completion_tokens") not in (None, "") else dc
    blend_p = dp * share + rp * (1.0 - share)
    blend_c = dc * share + rc * (1.0 - share)
    per_call_usd = cost_usd(int(round(blend_p)), int(round(blend_c)), price)
    tokens_per_call = int(round(blend_p + blend_c))

    calls_per_day = calls_per_hour * hours
    tokens_per_day = int(round(calls_per_day * tokens_per_call))
    usd_per_day = calls_per_day * per_call_usd
    return {
        "profile": profile_name, "label": eff.get("label"), "icon": eff.get("icon"),
        "persona": persona_key, "persona_label": persona.get("label"),
        "model": f"{provider}/{model}" if model else provider, "price": price,
        "reference_model": reference,
        "assumptions": {
            "hours_per_day": hours, "scans_per_hour": round(scans_per_hour, 2),
            "candidates_per_scan": candidates, "open_trades": open_trades,
            "reviews_per_hour": round(reviews_per_hour, 2),
            "cap_calls_per_hour": cap_per_hour,
            "prompt_tokens": int(round(blend_p)), "completion_tokens": int(round(blend_c)),
            "decision_calls_share": round(share, 2), "data_source": source,
            "scan_interval_sec": round(scan_iv, 1), "review_interval_sec": round(review_iv, 1),
            "llm_latency_sec": llm_latency, "scan_cycle_sec": round(cycle, 1),
        },
        "per_call": {"prompt_tokens": int(round(blend_p)), "completion_tokens": int(round(blend_c)),
                     "total_tokens": tokens_per_call, "cost_usd": round(per_call_usd, 6)},
        "calls_per_hour": round(calls_per_hour, 2),
        "calls_per_day": round(calls_per_day, 1),
        "tokens_per_hour": int(round(calls_per_hour * tokens_per_call)),
        "tokens_per_day": tokens_per_day,
        "tokens_per_month": tokens_per_day * 30,
        "usd_per_hour": round(calls_per_hour * per_call_usd, 4),
        "usd_per_day": round(usd_per_day, 4),
        "usd_per_month": round(usd_per_day * 30, 2),
        "usd_per_year": round(usd_per_day * 365, 2),
        "budget": {"daily_tokens": int(eff.get("daily_token_budget") or 0),
                   "daily_usd": float(eff.get("daily_usd_budget") or 0.0),
                   "monthly_usd": float(eff.get("monthly_usd_budget") or 0.0)},
        "fits": {
            "tokens": bool(tokens_per_day <= eff.get("daily_token_budget")) if eff.get("daily_token_budget") else None,
            "usd": bool(usd_per_day <= eff.get("daily_usd_budget")) if eff.get("daily_usd_budget") else None,
            "month": bool((usd_per_day * 30) <= eff.get("monthly_usd_budget")) if eff.get("monthly_usd_budget") else None,
        },
        "capped_by_rate_limit": raw_calls > cap_per_hour > 0,
    }


def estimate(settings: dict | None = None, params: dict | None = None) -> dict:
    """Token + $ projection for the active profile, plus a comparison table
    across all three profiles (same persona, model, hours)."""
    s = settings if settings is not None else config.settings()
    p = dict(params or {})
    prof = str(p.get("profile") or effective(s).get("profile") or "medium").lower()
    if prof not in PROFILES:
        prof = "medium"
    main = _estimate_one(s, p, prof)
    rows = []
    active_custom = effective(s).get("profile") == "custom"
    for name in PROFILE_ORDER + ["custom"]:
        if name == "custom" and not active_custom:
            continue
        e = _estimate_one(s, p, name)
        rows.append({"profile": name, "label": e["label"], "icon": e["icon"],
                     "calls_per_day": e["calls_per_day"], "tokens_per_day": e["tokens_per_day"],
                     "usd_per_day": e["usd_per_day"], "usd_per_month": e["usd_per_month"],
                     "budget_tokens": e["budget"]["daily_tokens"],
                     "budget_usd": e["budget"]["daily_usd"],
                     "fits_tokens": e["fits"]["tokens"], "fits_usd": e["fits"]["usd"],
                     "capped": e["capped_by_rate_limit"]})
    main["rows"] = rows
    main["notes"] = _notes(main)
    return main


def _notes(e: dict) -> list[str]:
    out = []
    a = e["assumptions"]
    out.append(f"Pacing: 1 scan every {a['scan_interval_sec']:.0f}s → {a['scans_per_hour']:.1f} scans/h, "
               f"{a['candidates_per_scan']:.0f} chart read(s) each → {e['calls_per_hour']:.1f} LLM call(s)/h.")
    if e.get("capped_by_rate_limit"):
        out.append(f"The rate cap ({a['cap_calls_per_hour']:.0f} calls/h) is the binding limit, not the scan cadence.")
    if e.get("reference_model"):
        out.append(f"No AI model configured — priced with the reference model {e['model']} "
                   "($0.27 / $1.10 per 1M). Pick your real model in the calculator for exact numbers.")
    if e["price"]["in"] == 0 and e["price"]["out"] == 0:
        out.append("This model is priced at $0 (local model or OpenRouter pass-through) — tokens are still metered.")
    elif not e["price"].get("known"):
        out.append(f"No list price known for {e['model']} — using the generic ${DEFAULT_PRICE['in']:.2f}/${DEFAULT_PRICE['out']:.2f} "
                   "per 1M fallback. Set the real price in the pricing table for an exact number.")
    if e["fits"]["tokens"] is False:
        out.append(f"⚠ At this cadence the day needs {e['tokens_per_day']:,} tokens — more than the "
                   f"{e['budget']['daily_tokens']:,} budget. Raise the budget or lower the profile.")
    if e["fits"]["usd"] is False:
        out.append(f"⚠ At this cadence the day costs ${e['usd_per_day']:.2f} — more than the "
                   f"${e['budget']['daily_usd']:.2f} daily $ budget.")
    if hours_warn := (a["hours_per_day"] < 23.5):
        out.append(f"Assumes {a['hours_per_day']:.1f} h of running per day — Agent O runs 24/7 if you leave it on; "
                   "set hours = 24 for the full-day number.")
    if a["data_source"].startswith("observed"):
        out.append("Per-call token sizes come from the average of your own ledger rows — the most accurate source.")
    else:
        out.append("Per-call token sizes are profile estimates (no 3+ decision calls in the ledger yet).")
    return out


# ---------------------------------------------------------------------------
# dashboard payload
# ---------------------------------------------------------------------------
def dashboard(settings: dict | None = None) -> dict:
    s = settings if settings is not None else config.settings()
    eff = effective(s)
    st = status(s)
    sm = summary(settings=s)
    t = tcfg(s)
    prices = []
    for k, v in sorted(PRICES.items()):
        ov = (t.get("prices") or {}).get(k) or {}
        prices.append({"key": k, "in": ov.get("in", v["in"]), "out": ov.get("out", v["out"]),
                       "overridden": k in (t.get("prices") or {})})
    for k, v in sorted((t.get("prices") or {}).items()):
        if k not in PRICES:
            prices.append({"key": k, "in": v.get("in", 0), "out": v.get("out", 0), "overridden": True})
    return {
        "ok": True,
        "profile": eff["profile"],
        "profiles": [{"key": k, **{kk: vv for kk, vv in PROFILES[k].items() if kk != "key"},
                      "active": k == eff["profile"]} for k in PROFILE_ORDER + ["custom"]],
        "effective": eff,
        "custom_keys": CUSTOM_KEYS,
        "budget_keys": BUDGET_KEYS,
        "on_limit_label": ON_LIMIT_LABEL,
        "kind_label": KIND_LABEL,
        "status": st,
        "summary": {k: v for k, v in sm.items() if k != "recent"},
        "recent": sm["recent"][:30],
        "prices": prices,
        "default_price": DEFAULT_PRICE,
        "calc": estimate(s, {}),
        "ledger_file": ledger_file(),
        "llm": {"provider": (s.get("llm") or {}).get("provider"),
                "model": (s.get("llm") or {}).get("model"),
                "enabled": bool((s.get("llm") or {}).get("enabled"))},
    }
