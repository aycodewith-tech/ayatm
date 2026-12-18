"""
symbols.py — the broker symbol catalogue and the watchlist manager.

WHY THIS EXISTS
---------------
The first AYTalgo build only ever traded a hard-coded list of FX pairs: you
could type a symbol into a box, but nothing knew what your broker actually
offers, and nothing knew the contract specification of a symbol
(minimum lot, lot step, value of a 1.0 price move, the broker's minimum
stop distance…).  Deriv's synthetic indices (Volatility 75, Boom 1000,
Step Index …) were therefore impossible to trade properly:

  * Volatility 100 (1s) has min lot 1.00 — a "0.01 lot" request is rejected
  * Step Index pays 10 USD per 1.0 price move per lot — a "1 USD" assumption
    over-sizes every position by 10x
  * Volatility 75 has a 107.7 price-unit minimum stop distance — an ATR stop
    of 40 is rejected by the broker ("Invalid stops")

This module fixes all of that:

  * SymbolCatalog — every symbol the broker lists (synced from MT5), with
    its asset class, trading spec and searchable metadata
  * watchlist helpers — add / remove / add-my-whole-category / saved presets,
    always validated against the broker catalogue so you can only add what
    your broker really offers
"""
from __future__ import annotations

import difflib
import json
import os
import re
import threading
import time

from . import config

# ---------------------------------------------------------------------------
# asset classes (display order matters)
# ---------------------------------------------------------------------------
CATEGORIES = [
    ("volatility",  "Volatility Indices",   "📈", ("volatility indices", "volatility crash/boom",
                                                   "volatility switch", "laddered volatility",
                                                   "volatility control")),
    ("crashboom",   "Crash / Boom",         "💥", ("crash boom", "crash boom flip")),
    ("step",        "Step & Skewed Step",   "🪜", ("step indices", "skewed step", "multi step")),
    ("jump",        "Jump Indices",         "🦘", ("jump indices",)),
    ("rangebreak",  "Range Break · Drift · DEX", "🌊", ("range break", "drift switching", "dex indices",
                                                        "trek indices", "snap indices",
                                                        "exponential growth", "basket indices", "indices")),
    ("forex",       "Forex",                "💱", ("forex major", "forex minor", "forex micro", "forex exotic")),
    ("metals",      "Metals",               "🥇", ("metals",)),
    ("crypto",      "Crypto",               "₿",  ("crypto", "conversions")),
    ("commodities", "Commodities",          "🛢", ("energies", "soft commodities")),
    ("stocks_idx",  "Stock Indices",        "🏛", ("stock indices",)),
    ("stocks",      "Stocks & ETFs",        "🏢", ("equities", "etfs")),
    ("other",       "Other",                "•",  ()),
]
CATEGORY_LABELS = {k: (label, icon) for k, label, icon, _ in CATEGORIES}
SYNTHETIC_CLASSES = ("volatility", "crashboom", "step", "jump", "rangebreak")

_PATH_TO_CLASS = {}
for _key, _label, _icon, _prefixes in CATEGORIES:
    for _p in _prefixes:
        _PATH_TO_CLASS[_p] = _key


def classify(path: str, name: str = "") -> str:
    """Map an MT5 symbol path ("Volatility Indices\\Volatility 75 Index") to an asset class."""
    p = (path or "").split("\\")[0].strip().lower()
    if p in _PATH_TO_CLASS:
        return _PATH_TO_CLASS[p]
    n = (name or "").lower()
    for key, label, icon, _ in CATEGORIES:
        if label.lower() in n:
            return key
    for pref in ("volatility", "boom", "crash", "step index", "jump", "range break", "dex ", "drift switch"):
        if n.startswith(pref):
            return "volatility" if pref == "volatility" else (
                "crashboom" if pref in ("boom", "crash") else
                "step" if pref.startswith("step") else
                "jump" if pref == "jump" else "rangebreak")
    return "other"


def is_synthetic(symbol_or_class: str) -> bool:
    c = symbol_or_class if symbol_or_class in CATEGORY_LABELS else None
    if c:
        return c in SYNTHETIC_CLASSES
    return classify("", symbol_or_class) in SYNTHETIC_CLASSES


# ---------------------------------------------------------------------------
# spec helpers
# ---------------------------------------------------------------------------
def _num(x, default=0.0):
    try:
        if x is None or x == "":
            return default
        return float(x)
    except (TypeError, ValueError):
        return default


def fallback_spec(symbol: str) -> dict:
    """Reasonable spec for a symbol we have never seen from the broker."""
    c = classify("", symbol)
    s = {"symbol": symbol, "path": "", "cls": c, "digits": 2, "point": 0.01, "contract": 1.0,
         "value_per_unit": 1.0, "vol_min": 0.01, "vol_max": 100.0, "vol_step": 0.01,
         "min_stop": 0.0, "freeze": 0.0, "spread_points": 0, "ccy": "USD", "trade_mode": 4,
         "filling_mode": 0, "filling": "unknown", "known": False}
    u = symbol.upper()
    if len(u) == 6 and u.isalpha() and c == "forex":
        s.update({"digits": 5 if "JPY" not in u else 3, "point": 1e-05 if "JPY" not in u else 0.001,
                  "contract": 100000.0, "value_per_unit": 100000.0 / (160.0 if "JPY" in u else 1.0)})
    elif u.startswith("XAU"):
        s.update({"digits": 2, "point": 0.01, "contract": 100.0, "value_per_unit": 100.0})
    elif u.startswith("XAG"):
        s.update({"digits": 3, "point": 0.001, "contract": 5000.0, "value_per_unit": 5000.0})
    return s


def _row_to_spec(row: dict) -> dict:
    digits = int(_num(row.get("digits"), 2))
    point = _num(row.get("point"), 10 ** (-digits))
    contract = _num(row.get("contract"), 1.0) or 1.0
    vpu = _num(row.get("value_per_unit"), 0.0)
    if vpu <= 0:
        vpu = contract
    stops_pts = _num(row.get("stops_level"), 0.0)
    freeze_pts = _num(row.get("freeze_level"), 0.0)
    return {
        "symbol": row.get("name", ""),
        "path": row.get("path", ""),
        "cls": row.get("cls") or classify(row.get("path", ""), row.get("name", "")),
        "digits": digits,
        "point": point or 10 ** (-digits),
        "contract": contract,
        "value_per_unit": vpu,
        "vol_min": _num(row.get("vol_min"), 0.01) or 0.01,
        "vol_max": _num(row.get("vol_max"), 100.0) or 100.0,
        "vol_step": _num(row.get("vol_step"), 0.01) or 0.01,
        "min_stop": round(stops_pts * (point or 10 ** (-digits)), 10),
        "stops_points": stops_pts,
        "freeze": round(freeze_pts * (point or 10 ** (-digits)), 10),
        "spread_points": _num(row.get("spread"), 0.0),
        "ccy": row.get("currency_profit") or "USD",
        "trade_mode": int(_num(row.get("trade_mode"), 4)),
        "tradable": int(_num(row.get("trade_mode"), 4)) in (1, 2, 3, 4),
        "filling_mode": int(_num(row.get("filling_mode"), 0)),
        "filling": filling_label(_num(row.get("filling_mode"), 0)),
        "known": True,
    }


def filling_label(mask) -> str:
    """Human label for a symbol's filling bitmask (1=FOK 2=IOC 4=RETURN)."""
    try:
        m = int(mask or 0)
    except (TypeError, ValueError):
        return "unknown"
    names = [n for bit, n in ((1, "FOK"), (2, "IOC"), (4, "RETURN")) if m & bit]
    return "+".join(names) if names else "unknown"


# ---------------------------------------------------------------------------
# the catalogue
# ---------------------------------------------------------------------------
class SymbolCatalog:
    def __init__(self):
        self._lock = threading.RLock()
        self._rows: list[dict] = []
        self._by_name: dict[str, dict] = {}
        self._by_lower: dict[str, str] = {}
        self.meta: dict = {}
        self.source = ""

    # ---- io --------------------------------------------------------------
    def load(self, force: bool = False) -> "SymbolCatalog":
        with self._lock:
            if self._rows and not force:
                return self
            path = ""
            for cand in (config.CATALOG_FILE, config.BUNDLED_CATALOG):
                if os.path.exists(cand):
                    path = cand
                    break
            rows, meta = [], {}
            if path:
                try:
                    with open(path, "r", encoding="utf-8") as fh:
                        blob = json.load(fh)
                    rows = blob.get("symbols") or []
                    meta = blob.get("meta") or {}
                    self.source = path
                except Exception:
                    rows, meta = [], {}
            self._ingest(rows)
            self.meta = meta
            return self

    def _ingest(self, rows: list[dict]) -> None:
        clean = []
        for r in rows:
            name = (r.get("name") or r.get("symbol") or "").strip()
            if not name:
                continue
            r = dict(r)
            r["name"] = name
            r["cls"] = r.get("cls") or classify(r.get("path", ""), name)
            clean.append(r)
        with self._lock:
            self._rows = clean
            self._by_name = {r["name"]: r for r in clean}
            self._by_lower = {r["name"].lower(): r["name"] for r in clean}

    def save(self, rows: list[dict], meta: dict | None = None) -> str:
        blob = {
            "meta": {**(meta or {}), "count": len(rows), "saved_at": time.time(),
                     "saved_iso": time.strftime("%Y-%m-%d %H:%M:%S")},
            "symbols": rows,
        }
        tmp = config.CATALOG_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(blob, fh, separators=(",", ":"))
        os.replace(tmp, config.CATALOG_FILE)
        self._ingest(rows)
        self.meta = blob["meta"]
        self.source = config.CATALOG_FILE
        return config.CATALOG_FILE

    # ---- queries ---------------------------------------------------------
    def __len__(self) -> int:
        return len(self._rows)

    def names(self) -> list[str]:
        return [r["name"] for r in self._rows]

    def resolve(self, symbol: str) -> str | None:
        """Canonical broker spelling for a symbol (case-insensitive)."""
        if not symbol:
            return None
        s = str(symbol).strip()
        self.load()
        with self._lock:
            if s in self._by_name:
                return s
            return self._by_lower.get(s.lower())

    def spec(self, symbol: str) -> dict:
        """Full trading spec for a symbol (falls back to a sane heuristic)."""
        self.load()
        name = self.resolve(symbol)
        if name:
            return _row_to_spec(self._by_name[name])
        return fallback_spec(str(symbol or ""))

    def row(self, symbol: str) -> dict | None:
        self.load()
        name = self.resolve(symbol)
        return self._by_name.get(name) if name else None

    def groups(self) -> list[dict]:
        self.load()
        counts: dict[str, int] = {}
        for r in self._rows:
            counts[r["cls"]] = counts.get(r["cls"], 0) + 1
        out = []
        for key, label, icon, _ in CATEGORIES:
            if counts.get(key):
                out.append({"key": key, "label": label, "icon": icon, "count": counts[key],
                            "synthetic": key in SYNTHETIC_CLASSES})
        return out

    def list(self, q: str = "", cat: str = "", limit: int = 400, offset: int = 0,
             tradable_only: bool = True) -> list[dict]:
        self.load()
        q = (q or "").strip().lower()
        cat = (cat or "").strip().lower()
        out = []
        for r in self._rows:
            if tradable_only and int(r.get("trade_mode", 4)) not in (1, 2, 3, 4):
                continue
            if cat and cat != "all" and r.get("cls") != cat:
                continue
            if q and q not in r["name"].lower() and q not in (r.get("path") or "").lower():
                continue
            out.append(self._brief(r))
        out.sort(key=lambda x: (x["cls"], x["symbol"]))
        return out[offset:offset + limit] if limit else out[offset:]

    @staticmethod
    def _brief(r: dict) -> dict:
        label, icon = CATEGORY_LABELS.get(r.get("cls", "other"), ("Other", "•"))
        return {
            "symbol": r["name"], "cls": r.get("cls", "other"), "cls_label": label, "icon": icon,
            "path": r.get("path", ""), "digits": r.get("digits", 2),
            "min_lot": r.get("vol_min", 0.01), "lot_step": r.get("vol_step", 0.01),
            "max_lot": r.get("vol_max", 100), "contract": r.get("contract", 1),
            "value_per_unit": r.get("value_per_unit", 1.0),
            "min_stop": _row_to_spec(r)["min_stop"],
            "spread_points": r.get("spread", 0), "tradable": int(r.get("trade_mode", 4)) in (1, 2, 3, 4),
            "filling_mode": int(_num(r.get("filling_mode"), 0)),
            "filling": filling_label(r.get("filling_mode")),
        }

    def suggest(self, symbol: str, n: int = 5) -> list[str]:
        self.load()
        pool = self.names()
        return difflib.get_close_matches(str(symbol or ""), pool, n=n, cutoff=0.35)

    # ---- sync ------------------------------------------------------------
    def merge_broker_names(self, names: list[str], source: str = "mcp") -> dict:
        """Add any broker symbol the catalogue has never seen (keeps known specs)."""
        self.load()
        added, known = [], 0
        with self._lock:
            for raw in names or []:
                nm = str(raw).strip().strip("',")
                if not nm or nm.lower().startswith("symbol"):
                    continue
                if nm in self._by_name:
                    known += 1
                    continue
                row = {"name": nm, "path": "", "digits": 2, "point": 0.01, "spread": 0,
                       "trade_mode": 4, "contract": 1.0, "vol_min": 0.01, "vol_max": 100.0,
                       "vol_step": 0.01, "stops_level": 0, "freeze_level": 0, "currency_profit": "USD",
                       "cls": classify("", nm), "synced": source}
                self._rows.append(row)
                self._by_name[nm] = row
                self._by_lower[nm.lower()] = nm
                added.append(nm)
        return {"known": known, "added": len(added), "total": len(self._rows),
                "added_symbols": added[:40]}


CATALOG = SymbolCatalog()


# ---------------------------------------------------------------------------
# watchlist management (validated against the broker catalogue)
# ---------------------------------------------------------------------------
def _market() -> dict:
    return config.settings().get("market", {}) or {}


def get_watchlist() -> list[str]:
    return list(_market().get("watchlist") or [])


def set_watchlist(symbols: list[str]) -> list[str]:
    seen, out = set(), []
    for s in symbols:
        key = str(s).strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(str(s).strip())
    config.patch_settings({"market": {"watchlist": out}})
    return out


def add_symbols(symbols, strict: bool = False) -> dict:
    """Add one or many symbols.  Accepts broker spelling (any case).

    Returns {"ok", "added", "rejected": [{symbol, reason, suggestions}], "watchlist"}.
    """
    if isinstance(symbols, str):
        symbols = [symbols]
    wl = get_watchlist()
    added, rejected = [], []
    for raw in symbols or []:
        s = str(raw).strip()
        if not s:
            continue
        canon = CATALOG.resolve(s)
        if not canon:
            # try a case-insensitive / space-insensitive match before rejecting
            alt = next((n for n in CATALOG.names() if n.lower().replace(" ", "") == s.lower().replace(" ", "")), None)
            canon = alt
        if not canon:
            if strict:
                rejected.append({"symbol": s, "reason": "not offered by your broker",
                                 "suggestions": CATALOG.suggest(s)})
                continue
            canon = s  # free-form (e.g. offline simulator / custom symbol)
        if any(x.lower() == canon.lower() for x in wl):
            continue
        wl.append(canon)
        added.append(canon)
    wl = set_watchlist(wl) if added else wl
    return {"ok": True, "added": added, "rejected": rejected, "watchlist": wl}


def remove_symbol(symbol: str) -> list[str]:
    s = str(symbol or "").strip().lower()
    wl = [w for w in get_watchlist() if w.lower() != s]
    return set_watchlist(wl)


def add_group(cat: str, limit: int = 8) -> dict:
    """Add the most tradable symbols of a broker category (e.g. all Volatility indices)."""
    cat = (cat or "").strip().lower()
    rows = CATALOG.list(cat=cat, limit=0)
    # prefer tight-spread, low minimum lot symbols -> actually executable
    rows.sort(key=lambda r: (r["min_lot"], r["spread_points"]))
    picked = [r["symbol"] for r in rows[:max(1, int(limit or 8))]]
    res = add_symbols(picked)
    res["picked"] = picked
    return res


def presets() -> dict:
    return dict(_market().get("presets") or {})


def _write_presets(p: dict) -> None:
    """Persist the preset map (save_settings replaces dicts; patch deep-merges,
    which cannot delete a key)."""
    s = config.settings()
    s.setdefault("market", {})["presets"] = dict(p)
    config.save_settings(s)


def save_preset(name: str, symbols: list[str] | None = None) -> dict:
    name = (name or "").strip()
    if not name:
        return {"ok": False, "error": "preset name required"}
    p = presets()
    p[name] = list(symbols) if symbols is not None else get_watchlist()
    _write_presets(p)
    return {"ok": True, "presets": p}


def load_preset(name: str) -> dict:
    p = presets()
    if name not in p:
        return {"ok": False, "error": f"no preset named {name}"}
    wl = set_watchlist(p[name])
    return {"ok": True, "watchlist": wl}


def delete_preset(name: str) -> dict:
    p = presets()
    p.pop(name, None)
    _write_presets(p)
    return {"ok": True, "presets": p}


def watchlist_meta() -> list[dict]:
    """Watchlist entries enriched with their broker spec (for the UI)."""
    CATALOG.load()
    out = []
    for s in get_watchlist():
        spec = CATALOG.spec(s)
        label, icon = CATEGORY_LABELS.get(spec.get("cls", "other"), ("Other", "•"))
        out.append({"symbol": s, "cls": spec.get("cls"), "cls_label": label, "icon": icon,
                    "digits": spec.get("digits"), "min_lot": spec.get("vol_min"),
                    "lot_step": spec.get("vol_step"), "max_lot": spec.get("vol_max"),
                    "value_per_unit": spec.get("value_per_unit"),
                    "min_stop": spec.get("min_stop"), "known": spec.get("known", False)})
    return out


# ---------------------------------------------------------------------------
# syncing the catalogue with the live broker
# ---------------------------------------------------------------------------
WINE_APP_WINE = "/Applications/MetaTrader 5.app/Contents/SharedSupport/wine"
DEFAULT_WINEPREFIX = os.path.expanduser(
    "~/Library/Application Support/net.metaquotes.wine.metatrader5")
WIN_PYTHON = r"C:\aria-mcp\Python311\python.exe"


def _wine_env() -> dict:
    env = dict(os.environ)
    env["WINEPREFIX"] = os.environ.get("MT5_WINEPREFIX") or DEFAULT_WINEPREFIX
    env["WINEDEBUG"] = "-all"
    env["WINELOADER"] = os.path.join(WINE_APP_WINE, "bin", "wine")
    env["WINEDLLPATH"] = os.path.join(WINE_APP_WINE, "lib", "wine")
    return env


def _wine_path(host_path: str) -> str:
    """Host path → Windows path visible inside the bottle (Z: = /)."""
    return "Z:" + os.path.abspath(host_path).replace("/", "\\")


def wine_terminal_available() -> bool:
    return (os.path.exists(os.path.join(WINE_APP_WINE, "bin", "wine"))
            and os.path.isdir(os.environ.get("MT5_WINEPREFIX") or DEFAULT_WINEPREFIX))


def sync_specs_from_terminal(timeout: int = 420) -> dict:
    """Ask the MT5 terminal (inside Wine) for the full symbol specification table.

    This is the only way to obtain *real* contract specs on macOS: the MCP
    server exposes symbol names but not volume_min / value-per-point / stops
    level.  Requires the terminal to be running (the MCP connection keeps it up).
    """
    import subprocess

    tool = os.path.join(config.ROOT, "tools", "mt5_specs_dump.py")
    out_file = os.path.join(config.DATA_DIR, ".catalog_sync.json")
    if not os.path.exists(tool):
        return {"ok": False, "error": "tools/mt5_specs_dump.py missing"}
    if not wine_terminal_available():
        return {"ok": False, "error": "wine MT5 runtime not found (spec sync needs the MetaTrader 5.app bottle)"}
    cmd = [os.path.join(WINE_APP_WINE, "bin", "wine"), WIN_PYTHON, _wine_path(tool), _wine_path(out_file)]
    try:
        proc = subprocess.run(cmd, env=_wine_env(), capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"terminal sync timed out after {timeout}s"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    if not os.path.exists(out_file):
        tail = (proc.stderr or proc.stdout or "").strip()[-300:]
        return {"ok": False, "error": f"no catalogue written — {tail or 'terminal unavailable'}"}
    try:
        with open(out_file, "r", encoding="utf-8") as fh:
            blob = json.load(fh)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"bad catalogue file: {exc}"}
    rows = blob.get("symbols") or []
    meta = dict(blob.get("meta") or {})
    merged = merge_rows(rows)
    CATALOG.save(merged, meta)
    try:
        os.remove(out_file)
    except OSError:
        pass
    return {"ok": True, "count": len(merged), "meta": meta}


def merge_rows(new_rows: list[dict]) -> list[dict]:
    """Merge freshly dumped broker rows into the in-memory catalogue."""
    CATALOG.load()
    by_name = {r["name"]: dict(r) for r in CATALOG._rows}  # noqa: SLF001
    added = 0
    for nr in new_rows or []:
        nm = (nr.get("name") or "").strip()
        if not nm:
            continue
        row = dict(nr)
        row["cls"] = row.get("cls") or classify(row.get("path", ""), nm)
        if nm in by_name:
            keep = by_name[nm]
            if row.get("value_per_unit") is None and keep.get("value_per_unit"):
                row["value_per_unit"] = keep["value_per_unit"]
            by_name[nm] = {**keep, **row}
        else:
            by_name[nm] = row
            added += 1
    return list(by_name.values())


def sync_from_broker(link=None, with_specs: bool = True) -> dict:
    """Full catalogue sync: broker symbol list (MCP/direct) + terminal specs (Wine)."""
    out: dict = {"ok": False, "names": 0, "specs": 0, "errors": []}
    if link is not None and getattr(link, "connected", False):
        try:
            names = link.symbols()
            res = CATALOG.merge_broker_names(names, source="broker")
            out["names"] = res.get("total", 0)
            out["new_names"] = res.get("added", 0)
        except Exception as exc:  # noqa: BLE001
            out["errors"].append(f"symbol list: {exc}")
    if with_specs and os.name == "posix" and wine_terminal_available():
        r = sync_specs_from_terminal()
        if r.get("ok"):
            out["specs"] = r.get("count", 0)
            out["meta"] = r.get("meta", {})
        else:
            out["errors"].append(r.get("error", "spec sync failed"))
    out["total"] = len(CATALOG.load(force=True))
    out["ok"] = bool(out["total"])
    return out
