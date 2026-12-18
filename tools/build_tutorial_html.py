#!/usr/bin/env python3
"""Build docs/TUTORIAL.html from docs/TUTORIAL.md (AYT ATM 2.0 operator manual).

Usage:  python3 tools/build_tutorial_html.py
Needs:  pip install markdown   (only for this build step — the trading app itself
        uses the Python standard library only)
"""
from __future__ import annotations

import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SRC = os.path.join(ROOT, "docs", "TUTORIAL.md")
OUT = os.path.join(ROOT, "docs", "TUTORIAL.html")

CSS = """
:root{
  --bg:#0b0f14; --bg2:#0f1520; --panel:#121a26; --panel2:#0d131d;
  --line:#1e2a3a; --line2:#26374d;
  --txt:#dbe6f3; --dim:#8ea3bd; --faint:#5f748d;
  --acc:#4aa8ff; --acc2:#22d3a6; --warn:#ffb020; --bad:#ff5d6c; --good:#25d07a;
  --code:#0a1017;
}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{margin:0;background:var(--bg);color:var(--txt);
  font:15.5px/1.65 -apple-system,BlinkMacSystemFont,"SF Pro Text","Helvetica Neue",Arial,sans-serif;
  -webkit-font-smoothing:antialiased}
a{color:var(--acc);text-decoration:none}
a:hover{text-decoration:underline}
.layout{display:flex;min-height:100vh}
/* ---------- sidebar ---------- */
.side{width:330px;flex:0 0 330px;background:linear-gradient(180deg,var(--bg2),var(--bg));
  border-right:1px solid var(--line);position:sticky;top:0;height:100vh;overflow-y:auto;padding:18px 14px 40px}
.side h1{font-size:15px;margin:0 0 2px;letter-spacing:.3px}
.side .sub{color:var(--faint);font-size:11.5px;margin-bottom:12px}
.side input{width:100%;padding:8px 10px;border-radius:9px;border:1px solid var(--line2);
  background:var(--panel2);color:var(--txt);font-size:13px;outline:none;margin-bottom:10px}
.side input:focus{border-color:var(--acc)}
.toc ul{list-style:none;margin:0;padding-left:12px}
.toc > ul{padding-left:0}
.toc li{margin:1px 0}
.toc a{display:block;padding:3px 6px;border-radius:6px;color:var(--dim);font-size:12.6px;line-height:1.35}
.toc a:hover{background:var(--panel);color:var(--txt);text-decoration:none}
.toc > ul > li > a{color:var(--txt);font-weight:650;font-size:13.2px;margin-top:8px}
.toc ul ul ul a{font-size:12.2px;color:var(--faint)}
.toc a.active{background:#16283c;color:var(--acc)}
.side .tools{display:flex;gap:8px;margin-top:14px}
.side .tools button{flex:1;padding:7px 8px;font-size:12px;border-radius:8px;border:1px solid var(--line2);
  background:var(--panel);color:var(--dim);cursor:pointer}
.side .tools button:hover{color:var(--txt);border-color:var(--acc)}
/* ---------- content ---------- */
.main{flex:1;min-width:0;padding:34px 46px 120px;max-width:1180px}
.hero{border:1px solid var(--line);background:linear-gradient(135deg,#101a27,#0c121b);
  border-radius:16px;padding:22px 24px;margin-bottom:26px}
.hero .tag{display:inline-block;font-size:11px;letter-spacing:1.2px;text-transform:uppercase;
  color:var(--acc2);border:1px solid #1c4a41;background:#0d201c;border-radius:999px;padding:2px 10px;margin-bottom:10px}
.hero .meta{color:var(--faint);font-size:12.5px}
h1{font-size:30px;line-height:1.2;margin:44px 0 14px;padding-bottom:10px;border-bottom:1px solid var(--line);
  letter-spacing:-.3px}
h1:first-of-type{margin-top:8px}
h2{font-size:22px;margin:34px 0 10px;letter-spacing:-.2px;color:#eaf2fb}
h3{font-size:17.5px;margin:26px 0 8px;color:#d7e6f7}
h4{font-size:15px;margin:20px 0 6px;color:var(--dim);text-transform:uppercase;letter-spacing:.8px}
p{margin:10px 0}
ul,ol{margin:10px 0 10px 22px;padding:0}
li{margin:4px 0}
strong{color:#f2f7fd}
em{color:#c9d8ea}
hr{border:0;border-top:1px solid var(--line);margin:34px 0}
blockquote{margin:16px 0;padding:12px 16px;border-left:3px solid var(--acc);
  background:#0e1a26;border-radius:0 10px 10px 0;color:#c8d8ea}
blockquote p{margin:6px 0}
code{font-family:"SF Mono",ui-monospace,Menlo,Consolas,monospace;font-size:13px;
  background:var(--code);border:1px solid var(--line);border-radius:6px;padding:1px 5px;color:#a8d5ff}
pre{background:var(--code);border:1px solid var(--line);border-radius:12px;padding:14px 16px;
  overflow-x:auto;margin:14px 0}
pre code{background:none;border:0;padding:0;color:#cfe3f7;font-size:12.8px;line-height:1.55}
table{border-collapse:collapse;width:100%;margin:14px 0;font-size:13.4px;display:block;overflow-x:auto}
th,td{border:1px solid var(--line);padding:7px 10px;text-align:left;vertical-align:top}
th{background:#131e2c;color:#cfe0f2;font-weight:650;white-space:nowrap}
tr:nth-child(even) td{background:#0d141d}
td.num,th.num{text-align:right}
.top{position:fixed;right:22px;bottom:22px;width:42px;height:42px;border-radius:50%;
  background:var(--panel);border:1px solid var(--line2);color:var(--dim);cursor:pointer;font-size:16px}
.top:hover{color:var(--acc);border-color:var(--acc)}
.foot{color:var(--faint);font-size:12px;margin-top:50px;border-top:1px solid var(--line);padding-top:16px}
@media (max-width:1000px){
  .side{display:none} .main{padding:22px 18px 80px}
}
@media print{
  .side,.top{display:none} body{background:#fff;color:#000}
  .main{max-width:none;padding:0}
  h1,h2,h3{color:#000} th{background:#eee;color:#000} tr:nth-child(even) td{background:#fafafa}
  pre,code{background:#f5f5f5;color:#000} a{color:#000}
}
"""

JS = """
document.addEventListener('DOMContentLoaded', function(){
  var links = Array.prototype.slice.call(document.querySelectorAll('.toc a'));
  var filter = document.getElementById('tocfilter');
  if (filter) {
    filter.addEventListener('input', function(){
      var q = this.value.trim().toLowerCase();
      links.forEach(function(a){
        var li = a.parentElement;
        var match = !q || a.textContent.toLowerCase().indexOf(q) >= 0;
        li.style.display = match ? '' : 'none';
      });
    });
  }
  var heads = Array.prototype.slice.call(document.querySelectorAll('.main h1, .main h2'));
  var byId = {};
  links.forEach(function(a){ byId[decodeURIComponent(a.hash.slice(1))] = a; });
  function spy(){
    var best = null, bestTop = -1e9;
    heads.forEach(function(h){
      var t = h.getBoundingClientRect().top;
      if (t < 140 && t > bestTop) { bestTop = t; best = h; }
    });
    links.forEach(function(a){ a.classList.remove('active'); });
    if (best && byId[best.id]) {
      byId[best.id].classList.add('active');
      var box = document.querySelector('.side');
      var a = byId[best.id];
      if (a && box) {
        var r = a.getBoundingClientRect(), b = box.getBoundingClientRect();
        if (r.top < b.top + 40 || r.bottom > b.bottom - 40) a.scrollIntoView({block:'center'});
      }
    }
  }
  window.addEventListener('scroll', spy, {passive:true}); spy();
  var btn = document.querySelector('.top');
  if (btn) btn.addEventListener('click', function(){ window.scrollTo({top:0, behavior:'smooth'}); });
});
"""

TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AYT ATM 2.0 — Operator's Manual</title>
<meta name="description" content="AYT ATM 2.0 — how the AI trading desk really works and how to run it profitably.">
<style>%(css)s</style>
</head>
<body>
<div class="layout">
  <aside class="side">
    <h1>AYT ATM 2.0</h1>
    <div class="sub">Operator's Manual · AI Trading Desk · MetaTrader 5</div>
    <input id="tocfilter" placeholder="Filter the contents…" autocomplete="off">
    <nav class="toc">%(toc)s</nav>
    <div class="tools">
      <button onclick="window.print()">Print / PDF</button>
      <button onclick="window.scrollTo({top:0,behavior:'smooth'})">Top</button>
    </div>
  </aside>
  <main class="main">
    <div class="hero">
      <div class="tag">AYT ATM 2.0 · Operator's Manual</div>
      <div class="meta">How the machine really works — and how to run it like a professional desk.
      Built from the live source code and the live Deriv-Demo account (login 5856944) on 18 December 2026.
      Companion file: <code>docs/TUTORIAL.md</code>.</div>
    </div>
    %(body)s
    <div class="foot">AYT ATM 2.0 · generated from <code>docs/TUTORIAL.md</code> by <code>tools/build_tutorial_html.py</code>.
    Trading involves risk. Past performance and paper results are not indicative of future results.</div>
  </main>
</div>
<button class="top" title="Back to top">↑</button>
<script>%(js)s</script>
</body>
</html>
"""

MANUAL_TOC_RE = re.compile(r"^## Table of Contents\s*$.*?^---\s*$", re.S | re.M)


def main() -> int:
    try:
        import markdown  # type: ignore
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: python-markdown is required to build the HTML ({exc}).\n"
              f"       pip3 install markdown", file=sys.stderr)
        return 2
    with open(SRC, "r", encoding="utf-8") as fh:
        md_text = fh.read()
    # the Markdown keeps its own manual TOC for GitHub; the HTML uses the generated one
    body_md = MANUAL_TOC_RE.sub("", md_text, count=1)
    # GitHub renders "- [ ] task" as a task list; in HTML we make it a visible box
    body_md = re.sub(r"^(\s*)[-*] \[ \] ", lambda m: m.group(1) + "- \u2610 ", body_md, flags=re.M)
    md = markdown.Markdown(extensions=["toc", "tables", "fenced_code", "sane_lists", "attr_list"],
                           extension_configs={"toc": {"toc_depth": "1-3", "permalink": False}})
    body = md.convert(body_md)
    toc = md.toc
    html = TEMPLATE % {"css": CSS, "toc": toc, "body": body, "js": JS}
    with open(OUT, "w", encoding="utf-8") as fh:
        fh.write(html)
    print(f"wrote {OUT} ({len(html):,} bytes) — {len(md.toc_tokens)} top-level sections")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
