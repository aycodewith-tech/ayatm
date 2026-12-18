"""
mt5locate.py — find the MetaTrader 5 terminal (and the MCP server) on this box.

Why this module exists (2.3.0)
-------------------------------
"It doesn't detect MetaTrader 5 on Windows" had one root cause: nothing in the
app ever looked for the terminal, and the upstream MCP client only probes three
hard-coded paths:

    C:\\Program Files\\MetaTrader 5\\terminal64.exe
    C:\\Program Files (x86)\\MetaTrader 5\\terminal.exe
    %APPDATA%\\MetaQuotes\\Terminal\\*\\terminal64.exe

Real Windows installs are named and placed differently all the time:

    C:\\Program Files\\MetaTrader 5\\terminal.exe            32-bit exe name  → missed
    C:\\Program Files\\MetaTrader 5 EXNESS\\terminal64.exe   broker-named dir  → missed
    C:\\Program Files (x86)\\MetaTrader 5\\terminal64.exe    x86 dir + 64 exe → missed
    %LOCALAPPDATA%\\Programs\\MetaTrader 5\\terminal64.exe   per-user install  → missed
    D:\\MetaTrader 5\\terminal64.exe                         another drive     → missed

and folders are spelled "MetaTrader 5", "MetaTrader5", "Meta Trader 5" or "MT5"
— not "metatrader5".  So this module searches properly:

  * the Windows registry (MetaQuotes terminal keys + the Uninstall entries),
  * `origin.txt` inside every %APPDATA%\\MetaQuotes\\Terminal\\<instance> folder
    (it contains the real install directory),
  * every drive root and Program Files variant, case-insensitively,
  * broker-named folders ("MetaTrader 5 <Broker>", "MT5 <Broker>", …),
  * both `terminal64.exe` and `terminal.exe`,
  * Wine prefixes on macOS/Linux for completeness.

It also resolves the MCP server command: on Windows the console script is
`metatrader-mcp-server.exe` inside the Python `Scripts` folder, which is often
NOT on PATH — so we fall back to `python -m metatrader_mcp.cli`, and we always
pass `--path <detected terminal>` so the server never has to guess.
"""
from __future__ import annotations

import glob
import os
import shutil
import sys
import time

TERMINAL_EXES = ("terminal64.exe", "terminal.exe", "terminal64", "terminal")
_NAME_HINTS = ("metatrader", "meta trader", "mt5", "mt 5")


def _exists(path: str) -> bool:
    try:
        return bool(path) and os.path.isfile(path)
    except OSError:
        return False


def _isdir(path: str) -> bool:
    try:
        return bool(path) and os.path.isdir(path)
    except OSError:
        return False


def _norm(path: str) -> str:
    try:
        return os.path.normpath(os.path.expandvars(os.path.expanduser(str(path))))
    except Exception:
        return str(path)


# ---------------------------------------------------------------------------
# direct probes
# ---------------------------------------------------------------------------
def _direct_paths() -> list[tuple[str, str]]:
    """Well-known install locations, both exe names, every plausible folder name."""
    out: list[tuple[str, str]] = []
    folders = ["MetaTrader 5", "MetaTrader5", "Meta Trader 5", "MetaTrader 5 Terminal", "MT5"]

    def add(root: str, source: str) -> None:
        if not root:
            return
        for folder in folders:
            for exe in ("terminal64.exe", "terminal.exe"):
                out.append((_norm(os.path.join(root, folder, exe)), source))

    if sys.platform.startswith("win"):
        for env, label in (("ProgramFiles", "%ProgramFiles%"), ("ProgramFiles(x86)", "%ProgramFiles(x86)%"),
                           ("ProgramW6432", "%ProgramW6432%")):
            add(os.environ.get(env, ""), f"{label} (env)")
        add(os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs"), "%LOCALAPPDATA%\\Programs (per-user install)")
        add(os.environ.get("LOCALAPPDATA", ""), "%LOCALAPPDATA%")
        add(os.environ.get("APPDATA", ""), "%APPDATA%")
        add(os.environ.get("ProgramData", ""), "%ProgramData%")
        # every drive root, e.g. D:\MetaTrader 5\terminal64.exe
        for drive in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            root = f"{drive}:\\"
            if _isdir(root):
                add(root, f"{drive}:\\ (drive root)")
                add(os.path.join(root, "Program Files"), f"{drive}:\\Program Files")
                add(os.path.join(root, "Program Files (x86)"), f"{drive}:\\Program Files (x86)")
    else:
        home = os.path.expanduser("~")
        prefixes = [
            os.path.join(home, "Library", "Application Support", "wine"),
            os.path.join(home, "Library", "Application Support", "Wine"),
            os.path.join(home, ".wine"),
        ]
        for pat in (os.path.join(home, "Library", "Application Support", "*wine*"),):
            try:
                prefixes.extend(glob.glob(pat))
            except Exception:
                pass
        for prefix in dict.fromkeys(prefixes):
            drv = os.path.join(prefix, "drive_c")
            add(os.path.join(drv, "Program Files"), "wine prefix")
            add(os.path.join(drv, "Program Files (x86)"), "wine prefix")
            add(drv, "wine prefix")
    # a prefix can be reached by more than one glob (e.g. "wine" and "*wine*") —
    # probe each path once, keeping the first source that produced it
    seen: set[str] = set()
    uniq: list[tuple[str, str]] = []
    for path, source in out:
        key = path.lower()
        if key in seen:
            continue
        seen.add(key)
        uniq.append((path, source))
    return uniq


# ---------------------------------------------------------------------------
# Windows registry + MetaQuotes origin.txt
# ---------------------------------------------------------------------------
def _registry_paths() -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if not sys.platform.startswith("win"):
        return out
    try:
        import winreg  # type: ignore
    except Exception:
        return out

    def read_tree(root, subkey: str, source: str) -> None:
        try:
            key = winreg.OpenKey(root, subkey)
        except Exception:
            return
        try:
            n_sub, n_val, _ = winreg.QueryInfoKey(key)
            for i in range(n_val):
                try:
                    name, value, _t = winreg.EnumValue(key, i)
                except Exception:
                    continue
                text = str(value or "")
                low = text.lower()
                if low.endswith(".exe") and _exists(text):
                    out.append((_norm(text), f"registry {source}\\{subkey} ({name})"))
                elif _isdir(text) and ("meta" in low or "mt5" in low):
                    for exe in ("terminal64.exe", "terminal.exe"):
                        out.append((_norm(os.path.join(text, exe)),
                                    f"registry {source}\\{subkey} ({name})"))
            for i in range(n_sub):
                try:
                    child = winreg.EnumKey(key, i)
                except Exception:
                    continue
                read_tree(root, subkey + "\\" + child, source)
        finally:
            try:
                key.Close()
            except Exception:
                pass

    read_tree(winreg.HKEY_CURRENT_USER, r"Software\MetaQuotes\Terminal", "HKCU")
    read_tree(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\MetaQuotes\Terminal", "HKLM")
    read_tree(winreg.HKEY_LOCAL_MACHINE,
              r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", "HKLM")
    read_tree(winreg.HKEY_LOCAL_MACHINE,
              r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall", "HKLM")
    read_tree(winreg.HKEY_CURRENT_USER,
              r"Software\Microsoft\Windows\CurrentVersion\Uninstall", "HKCU")
    return out


def _origin_txt_paths() -> list[tuple[str, str]]:
    """%APPDATA%\\MetaQuotes\\Terminal\\<instance>\\origin.txt → the install dir."""
    out: list[tuple[str, str]] = []
    roots = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        roots.append(os.path.join(appdata, "MetaQuotes", "Terminal"))
        roots.append(os.path.join(appdata, "MetaQuotes", "Terminal", "Common"))
    home = os.path.expanduser("~")
    for pat in (os.path.join(home, "Library", "Application Support", "*wine*", "drive_c",
                             "users", "*", "AppData", "Roaming", "MetaQuotes", "Terminal"),
                os.path.join(home, ".wine", "drive_c", "users", "*", "AppData", "Roaming",
                             "MetaQuotes", "Terminal")):
        try:
            roots.extend(glob.glob(pat))
        except Exception:
            pass
    for root in roots:
        try:
            instances = glob.glob(os.path.join(root, "*"))
        except Exception:
            continue
        for inst in instances:
            origin = os.path.join(inst, "origin.txt")
            if not _exists(origin):
                continue
            try:
                with open(origin, "r", encoding="utf-16", errors="ignore") as fh:
                    raw = fh.read()
                if not raw.strip():
                    raise ValueError
            except Exception:
                try:
                    with open(origin, "r", encoding="utf-8", errors="ignore") as fh:
                        raw = fh.read()
                except Exception:
                    continue
            for line in str(raw).replace("\x00", "").splitlines():
                line = line.strip().strip('"')
                if not line:
                    continue
                if _exists(line):
                    out.append((_norm(line), "origin.txt (MetaQuotes instance)"))
                    continue
                for exe in ("terminal64.exe", "terminal.exe"):
                    cand = _norm(os.path.join(line, exe))
                    if _exists(cand):
                        out.append((cand, "origin.txt (MetaQuotes instance)"))
    return out


# ---------------------------------------------------------------------------
# broker-named folder scan
# ---------------------------------------------------------------------------
def _scan_roots_for_broker_dirs() -> list[tuple[str, str]]:
    """Look for 'MetaTrader 5 <Broker>' / 'MT5 <Broker>' folders one level down."""
    out: list[tuple[str, str]] = []
    roots: list[str] = []
    if sys.platform.startswith("win"):
        for env in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
            v = os.environ.get(env)
            if v:
                roots.append(v)
        la = os.environ.get("LOCALAPPDATA")
        if la:
            roots.append(os.path.join(la, "Programs"))
        for drive in "CDEFGH":
            if _isdir(f"{drive}:\\"):
                roots.append(f"{drive}:\\")
    else:
        home = os.path.expanduser("~")
        for pat in (os.path.join(home, "Library", "Application Support", "*wine*"),
                    "~/.wine", "~/.local/share/wineprefixes/*", "~/.PlayOnLinux/wineprefix/*"):
            try:
                for prefix in glob.glob(os.path.expanduser(pat)) or []:
                    roots.append(os.path.join(prefix, "drive_c", "Program Files"))
                    roots.append(os.path.join(prefix, "drive_c", "Program Files (x86)"))
            except Exception:
                continue
    seen = set()
    for root in roots:
        root = _norm(root)
        if root in seen or not _isdir(root):
            continue
        seen.add(root)
        try:
            entries = os.listdir(root)
        except OSError:
            continue
        for name in entries:
            low = name.lower()
            if not any(h in low for h in _NAME_HINTS):
                continue
            folder = os.path.join(root, name)
            if not _isdir(folder):
                continue
            for exe in ("terminal64.exe", "terminal.exe"):
                cand = os.path.join(folder, exe)
                if _exists(cand):
                    out.append((_norm(cand), f"broker folder scan ({root})"))
    return out


# ---------------------------------------------------------------------------
# public API
# ---------------------------------------------------------------------------
_CACHE = {"ts": 0.0, "data": None}
_TTL = 20.0


def find_terminals(force: bool = False) -> list[dict]:
    """Every MetaTrader 5 terminal executable found on this machine."""
    if not force and _CACHE["data"] is not None and time.time() - _CACHE["ts"] < _TTL:
        return list(_CACHE["data"])
    bundle: dict[str, dict] = {}

    def add(path: str, source: str) -> None:
        p = _norm(path)
        if not _exists(p):
            return
        base = os.path.basename(p).lower()
        if not any(base == e for e in TERMINAL_EXES):
            return
        row = bundle.get(p.lower())
        if row:
            if source not in row["sources"]:
                row["sources"].append(source)
            return
        try:
            mtime = os.path.getmtime(p)
        except OSError:
            mtime = 0.0
        folder = os.path.dirname(p)
        bundle[p.lower()] = {
            "path": p, "exe": os.path.basename(p), "folder": folder,
            "folder_name": os.path.basename(folder), "sources": [source],
            "mtime": mtime, "size": (os.path.getsize(p) if _exists(p) else 0),
            "is_64": "terminal64" in base,
        }

    for path, source in _direct_paths():
        add(path, source)
    for path, source in _registry_paths():
        add(path, source)
    for path, source in _origin_txt_paths():
        add(path, source)
    for path, source in _scan_roots_for_broker_dirs():
        add(path, source)

    rows = list(bundle.values())
    # preferred: 64-bit exe, then registry/origin evidence, then the newest install
    def rank(r: dict) -> tuple:
        ev = 2 if any("registry" in s or "origin" in s for s in r["sources"]) else 1
        return (1 if r["is_64"] else 0, ev, r["mtime"])

    rows.sort(key=rank, reverse=True)
    _CACHE.update({"ts": time.time(), "data": rows})
    return rows


def best_terminal() -> str:
    rows = find_terminals()
    return rows[0]["path"] if rows else ""


def resolve_terminal(cfg: dict | None = None) -> str:
    """The terminal to use: the configured one when it exists, else the best found."""
    cfg = cfg or {}
    configured = str(cfg.get("terminal_path") or "").strip()
    if configured:
        p = _norm(configured)
        if _exists(p):
            return p
        # a folder was given instead of the exe — try the usual names inside it
        if _isdir(p):
            for exe in ("terminal64.exe", "terminal.exe"):
                cand = os.path.join(p, exe)
                if _exists(cand):
                    return _norm(cand)
    return best_terminal()


# ---------------------------------------------------------------------------
# the MCP server command
# ---------------------------------------------------------------------------
def find_mcp_argv() -> list[str]:
    """How to launch the metatrader-mcp-server on this machine."""
    for name in ("metatrader-mcp-server", "metatrader-mcp-server.exe"):
        exe = shutil.which(name)
        if exe:
            return [exe]
    # the console script lives next to the interpreter that installed it
    exe_dir = os.path.dirname(sys.executable)
    for cand in (os.path.join(exe_dir, "metatrader-mcp-server.exe"),
                 os.path.join(exe_dir, "metatrader-mcp-server"),
                 os.path.join(os.path.dirname(exe_dir), "Scripts", "metatrader-mcp-server.exe"),
                 os.path.join(os.path.dirname(exe_dir), "Scripts", "metatrader-mcp-server")):
        if _exists(cand):
            return [_norm(cand)]
    # last resort: run the module with this interpreter — works even without PATH
    return [sys.executable, "-m", "metatrader_mcp.cli"]


def mcp_command(cfg: dict | None = None) -> tuple[list[str], dict]:
    """Full argv + env for the MCP stdio server.

    The upstream CLI declares --login/--password/--server as REQUIRED, so they
    are always passed when we have them; and --path is filled with the terminal
    we detected, which is what fixes "MetaTrader 5 not found" on Windows.
    """
    cfg = cfg or {}
    argv = find_mcp_argv()
    login = cfg.get("login") or ""
    password = cfg.get("password") or ""
    server = cfg.get("server") or ""
    if login:
        argv += ["--login", str(login), "--password", str(password), "--server", str(server)]
    argv += ["--transport", "stdio"]
    terminal = resolve_terminal(cfg)
    if terminal:
        argv += ["--path", terminal]
    env: dict = {}
    if terminal:
        env["MT5_PATH"] = terminal
    return argv, env


# ---------------------------------------------------------------------------
# report for the dashboard
# ---------------------------------------------------------------------------
def report(cfg: dict | None = None) -> dict:
    cfg = cfg or {}
    rows = find_terminals()
    best = resolve_terminal(cfg)
    configured = str(cfg.get("terminal_path") or "")
    hint = ""
    if not rows:
        if sys.platform.startswith("win"):
            hint = ("No MetaTrader 5 terminal found. Install it, or set the terminal path manually "
                    "(e.g. C:\\Program Files\\MetaTrader 5\\terminal64.exe).")
        else:
            hint = ("No MetaTrader 5 terminal found on this machine. On macOS the terminal runs "
                    "inside a Wine prefix — set the path manually if you use one.")
    return {
        "platform": sys.platform,
        "terminals": [{"path": r["path"], "folder": r["folder_name"], "exe": r["exe"],
                       "is_64": r["is_64"], "sources": r["sources"],
                       "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(r["mtime"]))}
                      for r in rows],
        "count": len(rows),
        "best": best,
        "configured": configured,
        "configured_exists": _exists(_norm(configured)) if configured else False,
        "mcp_argv": find_mcp_argv(),
        "uses_module_fallback": "-m" in find_mcp_argv()[1:2],
        "hint": hint,
    }
