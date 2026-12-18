"""tests/test_mt5locate.py — FIX 4: find MetaTrader 5 on Windows (and anywhere else).

The user's complaint: "it doesn't detect Metatrader 5 on windows I guess its because
of the name or path, windows mostly use 'Metatrader 5' instead of 'metatrader5'".

The old client only probed three hard-coded paths and used the wrong exe name, so
real installs like these were invisible:

    C:\\Program Files\\MetaTrader 5\\terminal.exe            (32-bit exe name)
    C:\\Program Files\\MetaTrader 5 EXNESS\\terminal64.exe   (broker-named folder)
    D:\\MetaTrader 5\\terminal64.exe                        (another drive)
    %LOCALAPPDATA%\\Programs\\MetaTrader 5\\terminal64.exe   (per-user install)

These tests pin:
  * every spelling of the folder name and both exe names are probed
  * a terminal is found from direct paths, registry, origin.txt or a broker-folder scan
  * the same terminal found twice is reported once
  * the 64-bit build wins over the 32-bit one
  * a stale/missing configured path falls back to the detected terminal instead of
    leaving the MCP server without a --path (the actual "cannot find MT5" failure)
  * the MCP command carries --path and MT5_PATH
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

if "AYTATM_DATA_DIR" not in os.environ:
    os.environ["AYTATM_DATA_DIR"] = tempfile.mkdtemp(prefix="aytatm_mt5locate_")

from aytalgo import mt5locate as loc  # noqa: E402


def _touch(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"MZ")
    return path


def reset_cache():
    loc._CACHE.update({"ts": 0.0, "data": None})


class _FakeFS(unittest.TestCase):
    """Base: build a fake install tree and make it the only thing the finder sees."""

    def setUp(self):
        reset_cache()
        self.root = tempfile.mkdtemp(prefix="mt5fake_")

    def tearDown(self):
        reset_cache()

    def patch_sources(self, direct=(), registry=(), origin=(), scan=()):
        return [
            mock.patch.object(loc, "_direct_paths", lambda: list(direct)),
            mock.patch.object(loc, "_registry_paths", lambda: list(registry)),
            mock.patch.object(loc, "_origin_txt_paths", lambda: list(origin)),
            mock.patch.object(loc, "_scan_roots_for_broker_dirs", lambda: list(scan)),
        ]


# ---------------------------------------------------------------------------
# 1. the names and paths that were being missed
# ---------------------------------------------------------------------------
class NamingTest(unittest.TestCase):
    def test_both_executable_names_are_known(self):
        self.assertIn("terminal64.exe", loc.TERMINAL_EXES)
        self.assertIn("terminal.exe", loc.TERMINAL_EXES)

    def test_the_bare_names_are_known_too(self):
        self.assertIn("terminal64", loc.TERMINAL_EXES)
        self.assertIn("terminal", loc.TERMINAL_EXES)

    def test_every_spelling_of_the_folder_name_matches(self):
        hints = tuple(h.lower() for h in loc._NAME_HINTS)
        for spelling in ("metatrader 5", "metatrader5", "meta trader 5", "mt5"):
            self.assertTrue(any(h in spelling for h in hints) or spelling in hints,
                            f"'{spelling}' would not be recognised as a MetaTrader folder")

    def test_direct_paths_cover_the_windows_spelling_and_the_32bit_exe(self):
        paths = [p.replace("\\", "/").lower() for p, _s in loc._direct_paths()]
        self.assertTrue(paths, "no direct paths were generated at all")
        joined = "\n".join(paths)
        self.assertIn("metatrader 5/terminal64.exe", joined,
                      "'MetaTrader 5\\terminal64.exe' is not probed")
        self.assertIn("metatrader 5/terminal.exe", joined,
                      "'MetaTrader 5\\terminal.exe' (the 32-bit name) is not probed")
        self.assertIn("metatrader5/terminal64.exe", joined,
                      "'MetaTrader5\\terminal64.exe' (no space) is not probed")

    def test_direct_paths_are_deduplicated(self):
        rows = [p for p, _s in loc._direct_paths()]
        self.assertEqual(len(rows), len(set(p.lower() for p in rows)))


# ---------------------------------------------------------------------------
# 2. finding a terminal
# ---------------------------------------------------------------------------
class FindTest(_FakeFS):
    def test_a_direct_hit_is_found(self):
        exe = _touch(os.path.join(self.root, "MetaTrader 5", "terminal64.exe"))
        patches = self.patch_sources(direct=[(exe, "%ProgramFiles% (env)")])
        with patches[0], patches[1], patches[2], patches[3]:
            rows = loc.find_terminals(force=True)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["path"], exe)
        self.assertTrue(rows[0]["is_64"])
        self.assertEqual(rows[0]["folder_name"], "MetaTrader 5")

    def test_a_broker_named_folder_is_found(self):
        exe = _touch(os.path.join(self.root, "MetaTrader 5 EXNESS", "terminal64.exe"))
        patches = self.patch_sources(scan=[(exe, "broker folder scan")])
        with patches[0], patches[1], patches[2], patches[3]:
            rows = loc.find_terminals(force=True)
        self.assertEqual([r["path"] for r in rows], [exe])
        self.assertEqual(rows[0]["folder_name"], "MetaTrader 5 EXNESS")

    def test_a_registry_hit_is_found(self):
        exe = _touch(os.path.join(self.root, "MT5", "terminal.exe"))
        patches = self.patch_sources(registry=[(exe, "registry HKLM\\MetaQuotes")])
        with patches[0], patches[1], patches[2], patches[3]:
            rows = loc.find_terminals(force=True)
        self.assertEqual([r["path"] for r in rows], [exe])
        self.assertFalse(rows[0]["is_64"], "terminal.exe was reported as a 64-bit build")

    def test_an_origin_txt_hit_is_found(self):
        exe = _touch(os.path.join(self.root, "MetaTrader 5", "terminal64.exe"))
        patches = self.patch_sources(origin=[(exe, "origin.txt")])
        with patches[0], patches[1], patches[2], patches[3]:
            rows = loc.find_terminals(force=True)
        self.assertEqual(len(rows), 1)
        self.assertIn("origin.txt", rows[0]["sources"][0])

    def test_a_missing_file_is_not_reported(self):
        patches = self.patch_sources(direct=[(os.path.join(self.root, "nope", "terminal64.exe"),
                                              "%ProgramFiles% (env)")])
        with patches[0], patches[1], patches[2], patches[3]:
            rows = loc.find_terminals(force=True)
        self.assertEqual(rows, [], "a path that does not exist was reported as a terminal")

    def test_something_that_is_not_a_terminal_exe_is_ignored(self):
        exe = _touch(os.path.join(self.root, "MetaTrader 5", "readme.txt"))
        patches = self.patch_sources(direct=[(exe, "%ProgramFiles% (env)")])
        with patches[0], patches[1], patches[2], patches[3]:
            rows = loc.find_terminals(force=True)
        self.assertEqual(rows, [], "a non-terminal file was accepted as a terminal")

    def test_the_same_terminal_found_twice_is_reported_once(self):
        exe = _touch(os.path.join(self.root, "MetaTrader 5", "terminal64.exe"))
        patches = self.patch_sources(direct=[(exe, "%ProgramFiles% (env)")],
                                     registry=[(exe, "registry HKLM\\MetaQuotes")],
                                     origin=[(exe, "origin.txt")])
        with patches[0], patches[1], patches[2], patches[3]:
            rows = loc.find_terminals(force=True)
        self.assertEqual(len(rows), 1, "the same terminal was listed more than once")
        self.assertGreaterEqual(len(rows[0]["sources"]), 2)

    def test_the_64_bit_build_wins_over_the_32_bit_one(self):
        exe32 = _touch(os.path.join(self.root, "MetaTrader 5", "terminal.exe"))
        exe64 = _touch(os.path.join(self.root, "MetaTrader 5", "terminal64.exe"))
        patches = self.patch_sources(direct=[(exe32, "%ProgramFiles% (env)"),
                                             (exe64, "%ProgramFiles% (env)")])
        with patches[0], patches[1], patches[2], patches[3]:
            rows = loc.find_terminals(force=True)
        self.assertEqual(rows[0]["path"], exe64, "the 32-bit exe was preferred")
        self.assertEqual(loc.best_terminal(), exe64)

    def test_the_result_is_cached(self):
        exe = _touch(os.path.join(self.root, "MetaTrader 5", "terminal64.exe"))
        patches = self.patch_sources(direct=[(exe, "%ProgramFiles% (env)")])
        with patches[0], patches[1], patches[2], patches[3]:
            loc.find_terminals(force=True)
            self.assertIsNotNone(loc._CACHE["data"])
            again = loc.find_terminals()          # served from the cache
        self.assertEqual([r["path"] for r in again], [exe])

    def test_no_terminal_returns_nothing_rather_than_a_bogus_path(self):
        patches = self.patch_sources()
        with patches[0], patches[1], patches[2], patches[3]:
            self.assertEqual(loc.find_terminals(force=True), [])
            self.assertEqual(loc.best_terminal(), "")


# ---------------------------------------------------------------------------
# 3. resolving and wiring into the MCP command
# ---------------------------------------------------------------------------
class ResolveTest(_FakeFS):
    def _with_sources(self, **kw):
        patches = self.patch_sources(**kw)
        return patches

    def test_a_configured_file_that_exists_wins(self):
        exe = _touch(os.path.join(self.root, "Custom", "terminal64.exe"))
        patches = self.patch_sources()
        with patches[0], patches[1], patches[2], patches[3]:
            self.assertEqual(loc.resolve_terminal({"terminal_path": exe}), exe)

    def test_a_configured_folder_resolves_to_the_exe_inside_it(self):
        folder = os.path.join(self.root, "MetaTrader 5")
        exe = _touch(os.path.join(folder, "terminal64.exe"))
        patches = self.patch_sources()
        with patches[0], patches[1], patches[2], patches[3]:
            self.assertEqual(loc.resolve_terminal({"terminal_path": folder}), exe)

    def test_a_stale_configured_path_falls_back_to_the_detected_terminal(self):
        """The user moved from another PC: the old path is gone, detection must still work."""
        found = _touch(os.path.join(self.root, "MetaTrader 5", "terminal64.exe"))
        patches = self.patch_sources(direct=[(found, "%ProgramFiles% (env)")])
        with patches[0], patches[1], patches[2], patches[3]:
            got = loc.resolve_terminal({"terminal_path": "/no/such/place/terminal64.exe"})
        self.assertEqual(got, found, "a stale configured path blocked auto-detection")

    def test_an_empty_config_uses_the_best_terminal(self):
        found = _touch(os.path.join(self.root, "MetaTrader 5", "terminal64.exe"))
        patches = self.patch_sources(direct=[(found, "%ProgramFiles% (env)")])
        with patches[0], patches[1], patches[2], patches[3]:
            self.assertEqual(loc.resolve_terminal({}), found)

    def test_the_mcp_command_carries_the_detected_path(self):
        exe = _touch(os.path.join(self.root, "MetaTrader 5", "terminal64.exe"))
        patches = self.patch_sources(direct=[(exe, "%ProgramFiles% (env)")])
        with patches[0], patches[1], patches[2], patches[3]:
            argv, env = loc.mcp_command({"login": 123, "password": "pw", "server": "Deriv-Demo"})
        self.assertIn("--path", argv, "the MCP server was launched without --path")
        self.assertEqual(argv[argv.index("--path") + 1], exe)
        self.assertEqual(env.get("MT5_PATH"), exe)
        self.assertIn("--server", argv)
        self.assertEqual(argv[argv.index("--server") + 1], "Deriv-Demo")

    def test_the_mcp_command_still_works_with_no_terminal(self):
        patches = self.patch_sources()
        with patches[0], patches[1], patches[2], patches[3]:
            argv, env = loc.mcp_command({"login": 1, "password": "x", "server": "S"})
        self.assertNotIn("--path", argv)
        self.assertNotIn("MT5_PATH", env)
        self.assertIn("stdio", argv)

    def test_the_report_is_dashboard_shaped(self):
        exe = _touch(os.path.join(self.root, "MetaTrader 5", "terminal64.exe"))
        patches = self.patch_sources(direct=[(exe, "%ProgramFiles% (env)")])
        with patches[0], patches[1], patches[2], patches[3]:
            rep = loc.report({})
        for k in ("platform", "terminals", "count", "best", "configured",
                  "configured_exists", "mcp_argv", "hint"):
            self.assertIn(k, rep, f"report() is missing {k}")
        self.assertEqual(rep["count"], 1)
        self.assertEqual(rep["best"], exe)
        self.assertEqual(rep["terminals"][0]["path"], exe)

    def test_the_report_explains_itself_when_nothing_is_found(self):
        patches = self.patch_sources()
        with patches[0], patches[1], patches[2], patches[3]:
            rep = loc.report({})
        self.assertEqual(rep["count"], 0)
        self.assertTrue(rep["hint"], "no hint was given when no terminal was found")
        self.assertIn("MetaTrader 5", rep["hint"])

    def test_the_report_flags_a_configured_path_that_does_not_exist(self):
        patches = self.patch_sources()
        with patches[0], patches[1], patches[2], patches[3]:
            rep = loc.report({"terminal_path": "/ghost/terminal64.exe"})
        self.assertEqual(rep["configured"], "/ghost/terminal64.exe")
        self.assertFalse(rep["configured_exists"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
