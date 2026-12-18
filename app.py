#!/usr/bin/env python3
"""
AYT ATM — AI Trading Desk for MetaTrader 5
==========================================
Run:   python3 AYT_ATM.py
Then:  the dashboard opens in a browser window (or a native webview with --webview)

Options
-------
  --port 8770        dashboard port
  --no-browser       headless (server only — for tests / automation)
  --webview          open in a native pywebview window instead of the browser
  --backend auto|mcp|direct|sim   MT5 connection backend for the initial connect
  --host 127.0.0.1
  --no-connect       do not auto-connect on boot (the login prompt handles it)

Works identically on macOS and Windows (stdlib only at runtime).
"""
from __future__ import annotations

import argparse
import atexit
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from aytalgo import config  # noqa: E402


def _free_port(start: int) -> int:
    for p in range(start, start + 25):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    return start


def _banner(url: str, port: int, st: dict) -> None:
    line = "═" * 64
    print(f"\n{line}\n  AYT ATM {config.VERSION} — AI Trading Desk (MetaTrader 5)\n{line}")
    print(f"  Dashboard : {url}", flush=True)
    print(f"  MT5 link  : {st.get('mode')} · connected={st.get('connected')}")
    if st.get("error"):
        print(f"  link note : {str(st['error'])[:140]}")
    print(f"  Data      : {config.DATA_DIR}")
    print(f"  Stop      : Ctrl+C\n{line}\n", flush=True)


def _open_window(url: str, webview: bool = False) -> bool:
    """Try pywebview first (when asked), then the system browser."""
    if webview:
        try:
            import webview  # type: ignore
            webview.create_window("AYT ATM — AI Trading Desk", url, width=1480, height=960,
                                  min_size=(1080, 700), confirm_close=False)
            webview.start()
            return True
        except Exception as exc:
            print(f"[aytatm] webview unavailable ({exc}); falling back to the browser")
    try:
        webbrowser.open(url)
        return True
    except Exception as exc:
        print(f"[aytatm] could not open a browser automatically: {exc}")
        return False



# ---------------------------------------------------------------------------
# single instance  (fix: a second launch used to start a second desk on the next
# free port — two engines, one account, one data folder, silent divergence)
# ---------------------------------------------------------------------------
LOCK_FILE = os.path.join(config.DATA_DIR, "app.lock")


def _read_lock() -> dict:
    try:
        with open(LOCK_FILE, "r", encoding="utf-8") as fh:
            return json.load(fh) or {}
    except Exception:
        return {}


def _write_lock(port: int) -> None:
    try:
        os.makedirs(config.DATA_DIR, exist_ok=True)
        with open(LOCK_FILE, "w", encoding="utf-8") as fh:
            json.dump({"pid": os.getpid(), "port": int(port), "host": "127.0.0.1",
                       "started": time.time()}, fh)
    except Exception as exc:  # pragma: no cover
        print(f"[aytatm] could not write {LOCK_FILE}: {exc}")


def _drop_lock() -> None:
    try:
        if int(_read_lock().get("pid") or 0) == os.getpid():
            os.remove(LOCK_FILE)
    except Exception:
        pass


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return False


def _health(host: str, port: int, timeout: float = 1.5) -> dict | None:
    """The /api/health payload of an AYT ATM server, or None."""
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/api/health", timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
        return data if isinstance(data, dict) and data.get("ok") else None
    except Exception:
        return None


def _same_install(health: dict | None) -> bool:
    """True when a /api/health payload came from the desk in THIS folder.

    Two copies of AYT ATM can live side by side (e.g. "AYT ATM" and
    "upgrade ayt").  They share the same default port, so 'something healthy is
    listening there' is NOT proof that it is *our* desk — the payload must name
    this installation's root (added to /api/health in 2.0.1).
    """
    if not isinstance(health, dict):
        return False
    root = str(health.get("root") or "").strip()
    return bool(root) and os.path.realpath(root) == os.path.realpath(config.ROOT)


def _same_version(health: dict | None) -> bool:
    """True when the running desk was booted from the SAME code as this folder.

    A desk keeps its Python modules in memory for as long as it lives.  After
    the files on disk are upgraded, a process started BEFORE the upgrade still
    answers with the OLD API while the browser loads the NEW dashboard files
    (static files are read from disk per request).

    In 2.3.0 that is exactly what broke Strategy Mode: modes.js asked a 2.2.0
    backend for /api/strategy/state, got 404 "unknown endpoint", and the whole
    step builder — timeframe dropdowns, step cards, everything — rendered
    EMPTY.  Reusing a process whose version differs is never right: the code
    on disk is the truth, so we retire the stale desk and boot a fresh one.
    """
    if not isinstance(health, dict):
        return False
    return str(health.get("version") or "").strip() == str(config.VERSION).strip()


def _instance_from(host: str, port: int) -> dict | None:
    h = _health(host, port)
    if h and _same_install(h):
        return {"pid": int(h.get("pid") or 0), "port": int(port), "health": h}
    return None


def _live_instance(host: str, want_port: int = 0) -> dict | None:
    """{"pid", "port", "health"} of THIS installation's running desk — same
    installation AND same code version — else None."""
    info = _read_lock()
    pid = int(info.get("pid") or 0)
    port = int(info.get("port") or 0)
    if pid and pid != os.getpid() and port and _pid_alive(pid):
        live = _instance_from(host, port)
        if live and _same_version(live["health"]):
            return live
    if want_port:                       # this folder's desk, started before the lock existed
        live = _instance_from(host, want_port)
        if live and _same_version(live["health"]):
            return live
    return None


def _stale_instance(host: str, want_port: int = 0) -> dict | None:
    """This installation's desk holding the port, but running OLDER code.

    Returns it so the launcher can retire it instead of handing the browser a
    dashboard whose calls the old backend does not implement.
    """
    info = _read_lock()
    pid = int(info.get("pid") or 0)
    port = int(info.get("port") or 0)
    for cand_pid, cand_port in ((pid, port), (0, want_port)):
        if not cand_port:
            continue
        if cand_pid and (cand_pid == os.getpid() or not _pid_alive(cand_pid)):
            continue
        live = _instance_from(host, cand_port)
        if live and not _same_version(live["health"]):
            return live
    return None


def _stop_instance(pid: int, timeout: float = 10.0) -> bool:
    """Terminate one of OUR OWN stale desk processes. True when it is gone."""
    pid = int(pid or 0)
    if pid <= 0 or pid == os.getpid() or not _pid_alive(pid):
        return False
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           capture_output=True, timeout=15)
        except Exception:
            pass
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except Exception:
            return not _pid_alive(pid)
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _pid_alive(pid):
            return True
        time.sleep(0.15)
    if os.name != "nt":                       # still alive — insist
        try:
            os.kill(pid, signal.SIGKILL)
        except Exception:
            pass
        time.sleep(0.4)
    return not _pid_alive(pid)


def _port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sk:
        try:
            sk.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sk.bind((host, port))
            return True
        except OSError:
            return False


def _wait_port_free(host: str, port: int, timeout: float = 8.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sk:
            try:
                sk.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sk.bind((host, port))
                return True
            except OSError:
                time.sleep(0.2)
    return False


def _foreign_instance(host: str, port: int) -> dict | None:
    """A desk of a DIFFERENT installation holding the port (left alone), or None."""
    if not port:
        return None
    h = _health(host, port, timeout=0.8)
    if h and not _same_install(h):
        return h
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description="AYT ATM — AI Trading Desk for MetaTrader 5")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--webview", action="store_true")
    ap.add_argument("--backend", default="", choices=["", "auto", "mcp", "direct", "sim"])
    ap.add_argument("--no-connect", action="store_true")
    ap.add_argument("--force-new", action="store_true",
                    help="start another instance even if a desk is already running")
    args = ap.parse_args()

    s = config.settings()
    want_port = args.port or int(s.get("ui", {}).get("port") or 8770)

    # A desk from an OLDER build of this same folder is worse than none at all:
    # the browser loads the new dashboard while the backend still speaks the
    # old API (that is what made Strategy Mode render empty in 2.3.0).
    stale = _stale_instance(args.host, want_port)
    if stale:
        old_ver = str((stale.get("health") or {}).get("version") or "?")
        print(f"[aytatm] desk pid {stale['pid']} on port {stale['port']} is running "
              f"{old_ver} but this folder is {config.VERSION} — restarting it")
        if _stop_instance(stale["pid"]):
            print(f"[aytatm] retired the stale desk (pid {stale['pid']})")
            if stale["port"] == want_port:
                _wait_port_free(args.host, want_port)
        else:
            print(f"[aytatm] could not stop pid {stale['pid']} — starting a fresh desk instead")

    # one desk per machine: reuse the running one instead of spawning a twin
    if not args.force_new:
        live = _live_instance(args.host, want_port)
        if live:
            url = f"http://{args.host}:{live['port']}"
            who = f"pid {live['pid']}" if live.get("pid") else "another launch"
            print(f"[aytatm] already running ({who}) → {url}")
            print("[aytatm] reusing that instance (use --force-new to start another)")
            if not args.no_browser:
                try:
                    webbrowser.open(url)
                except Exception:
                    pass
            return 0

    other = _foreign_instance(args.host, want_port)
    if other:
        print(f"[aytatm] {args.host}:{want_port} is a different AYT ATM installation "
              f"({other.get('root') or 'unknown path'}) — leaving it alone")
    port = _free_port(want_port)
    if port != want_port and stale and stale.get("port") and _port_free(args.host, stale["port"]):
        # the desk we just retired held the port the browser already has open —
        # staying there means a simple Refresh works, no new URL to hunt for
        port = int(stale["port"])
        print(f"[aytatm] port {want_port} busy → reusing the freed port {port}")
    elif port != want_port:
        print(f"[aytatm] port {want_port} busy → using {port}")
    _write_lock(port)
    atexit.register(_drop_lock)

    from aytalgo.mt5link import LINK
    from aytalgo import server

    st = {"mode": "disconnected", "connected": False}
    if not args.no_connect:
        backend = args.backend or s.get("mt5", {}).get("mode") or "auto"
        try:
            st = LINK.connect(mode=backend)
        except Exception as exc:  # pragma: no cover
            st = {"mode": "disconnected", "connected": False, "error": str(exc)}

    httpd = server.serve(port, args.host)
    t = threading.Thread(target=httpd.serve_forever, name="aytatm-http", daemon=True)
    t.start()

    url = f"http://{args.host}:{port}"
    _banner(url, port, st)
    print(f"  Backend   : {LINK.mode}  ({LINK.server_info.get('name', 'n/a')} "
          f"{LINK.server_info.get('version', '')})")
    try:
        from aytalgo import symbols
        cat = symbols.CATALOG.load()
        print(f"  Catalogue : {len(cat)} broker symbols in {len(cat.groups())} asset classes")
    except Exception:
        pass

    if not args.no_browser:
        if not _open_window(url, webview=args.webview):
            print(f"[aytatm] open {url} manually in your browser")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n[aytatm] shutting down…")

    try:
        httpd.shutdown()
    except Exception:
        pass
    try:
        LINK.disconnect()
    except Exception:
        pass
    _drop_lock()
    return 0


if __name__ == "__main__":
    sys.exit(main())
