/* ═══════════════════════════════════════════════════════════════════
   AYTalgo dashboard — client
   ═══════════════════════════════════════════════════════════════════ */
const $  = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));

const S = {
  state: null, events: [], pane: 'overview', selSymbol: null,
  candles: null, charts: { equity: [], price: null }, backtest: null,
  actFilter: 'all', formsReady: false, llmProviders: [], rules: null,
  lastStateTs: 0, connected: false, health: null,
};

/* ── formatting ─────────────────────────────────────────────── */
const nf = (v, d = 2) => (v === null || v === undefined || isNaN(v)) ? '—' : Number(v).toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
const usd = (v, d = 2) => (v === null || v === undefined || isNaN(v)) ? '—' : (v >= 0 ? '$' : '−$') + nf(Math.abs(v), d);
const pct = (v, d = 1) => (v === null || v === undefined || isNaN(v)) ? '—' : `${Number(v) >= 0 ? '+' : '−'}${nf(Math.abs(v), d)}%`;
const px = (v) => { if (v === null || v === undefined || isNaN(v)) return '—'; const n = Math.abs(Number(v)); const d = n >= 1000 ? 2 : n >= 100 ? 3 : n >= 10 ? 3 : 5; return Number(v).toFixed(d); };
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

function toast(msg, kind = '') {
  const t = $('#toast'); t.textContent = msg; t.className = 'toast show ' + kind;
  clearTimeout(t._h); t._h = setTimeout(() => { t.className = 'toast ' + kind; }, 3200);
}

async function api(path, body) {
  const opt = body === undefined ? { cache: 'no-store' } : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
  try {
    const r = await fetch(path, opt);
    return await r.json();
  } catch (e) { return { ok: false, error: String(e) }; }
}

/* ═══════════════════════════════════════════════════════════════
   BACKEND / DASHBOARD VERSION GUARD
   ───────────────────────────────────────────────────────────────
   The dashboard files are read from disk on every request, but the Python
   backend lives on in memory for as long as its process runs.  So after an
   upgrade the browser can be running 2.3.x JavaScript against a 2.2.0
   backend — every new endpoint 404s and the mode panes render BLANK
   (that is exactly how Strategy Mode "had no steps and no timeframe").
   We compare /api/health against the version these files belong to and say
   so loudly instead of showing an empty page.
   ═══════════════════════════════════════════════════════════════ */
const UI_VERSION = '2.4.0';

function apiBanner(html) {
  const el = $('#api-banner');
  if (!el) return;
  if (!html) { el.hidden = true; el.innerHTML = ''; return; }
  el.innerHTML = html;
  el.hidden = false;
}

async function checkBackendVersion() {
  const h = await api('/api/health');
  if (!h || !h.ok) {
    apiBanner('⚠ <b>Cannot reach the AYT ATM backend.</b> <span class="muted tiny">Is the app still running? '
      + 'Restart it with <code>python3 AYT_ATM.py</code>.</span>');
    return;
  }
  S.health = h;
  if (String(h.version) !== UI_VERSION) {
    apiBanner(`<b>⚠ Restart needed — this dashboard is ${esc(UI_VERSION)} but the running backend is ${esc(h.version)}.</b>
      <span class="muted tiny">The old process still has the previous code in memory, so new endpoints return 404
      and the mode panes would stay empty. Quit the app (Ctrl+C in its terminal) and start it again with
      <code>python3 AYT_ATM.py</code> — the launcher now restarts a stale desk by itself.</span>
      <button class="btn tiny" id="banner-reload">Reload</button>`);
    const r = $('#banner-reload');
    if (r) r.addEventListener('click', () => location.reload());
    console.error(`[AYT ATM] version mismatch: UI ${UI_VERSION} vs backend ${h.version}`);
  } else {
    apiBanner('');
  }
}

/* ═══════════════════════════════════════════════════════════════
   NAVIGATION
   ═══════════════════════════════════════════════════════════════ */
function showPane(p) {
  S.pane = p;
  $$('.nav-item').forEach(b => b.classList.toggle('active', b.dataset.pane === p));
  $$('.pane').forEach(el => el.classList.toggle('active', el.id === 'pane-' + p));
}

$$('.nav-item').forEach(b => b.addEventListener('click', () => showPane(b.dataset.pane)));

/* ═══════════════════════════════════════════════════════════════
   LOGIN
   ═══════════════════════════════════════════════════════════════ */
let LOGIN_DONE = false;

async function doConnect() {
  const status = $('#lg-status');
  status.className = 'login-status'; status.textContent = 'Connecting to MetaTrader 5…';
  $('#lg-connect').disabled = true;
  const res = await api('/api/connect', {
    login: $('#lg-login').value.trim(), password: $('#lg-pass').value, server: $('#lg-server').value.trim(),
    backend: $('#lg-backend').value, mode: 'auto',
  });
  $('#lg-connect').disabled = false;
  if (res.ok) {
    status.className = 'login-status ok';
    status.textContent = `Connected — ${res.account ? 'balance ' + usd(res.account.balance) + ' · ' + (res.account.currency || '') : res.mode}`;
    LOGIN_DONE = true;
    setTimeout(closeLogin, 700);
  } else {
    status.className = 'login-status err';
    status.textContent = 'Failed: ' + (res.error || 'unknown error').slice(0, 220);
  }
}

function closeLogin() {
  $('#login').classList.add('gone');
  S.formsReady = false;      // re-sync forms from server settings
  refresh();
}

$('#lg-connect').addEventListener('click', doConnect);
$('#lg-pass').addEventListener('keydown', e => { if (e.key === 'Enter') doConnect(); });
$('#lg-sim').addEventListener('click', async () => {
  const res = await api('/api/connect', { backend: 'sim' });
  if (res.ok) { $('#lg-status').className = 'login-status ok'; $('#lg-status').textContent = 'Simulator online — paper trading sandbox'; LOGIN_DONE = true; setTimeout(closeLogin, 500); }
});

/* ═══════════════════════════════════════════════════════════════
   LIVE STREAM (SSE)
   ═══════════════════════════════════════════════════════════════ */
function connectStream() {
  if (!window.EventSource) return;
  const es = new EventSource('/api/stream');
  es.addEventListener('state', e => { try { S.state = JSON.parse(e.data); render(); } catch (err) { } });
  es.addEventListener('activity', e => {
    try {
      const ev = JSON.parse(e.data);
      S.events.push(ev); if (S.events.length > 400) S.events.shift();
      renderActivity();
    } catch (err) { }
  });
  es.onerror = () => { es.close(); setTimeout(connectStream, 2500); };
}

async function refresh() {
  const st = await api('/api/state');
  if (st && st.app) { S.state = st; if (!S.events.length && st.events) S.events = st.events.slice(); render(); }
}

/* ═══════════════════════════════════════════════════════════════
   RENDER
   ═══════════════════════════════════════════════════════════════ */
function render() {
  const st = S.state; if (!st) return;
  S.lastStateTs = Date.now();
  const acc = st.account || {}, link = st.link || {}, eng = st.engine || {};

  /* sidebar + topbar */
  const on = !!link.connected;
  S.connected = on;
  $('#live-dot').classList.toggle('on', on);
  $('#live-dot').title = on ? 'live' : 'offline';
  $('#link-dot').className = 'dot ' + (on ? 'on' : 'err');
  $('#link-text').textContent = on ? `${link.mode.toUpperCase()} · live` : 'disconnected';
  $('#link-sub').textContent = on ? `${(link.server_info || {}).name || ''} ${(link.server_info || {}).version || ''}`.trim() : (link.error || 'not connected').slice(0, 60);
  $('#brand-sub').textContent = on ? `AI Desk · ${link.mode.toUpperCase()}` : 'AI Trading Desk';

  const running = eng.status === 'running';
  $('#engine-pill').textContent = running ? 'RUNNING' : (eng.status || 'idle').toUpperCase();
  $('#engine-pill').className = 'pill ' + (running ? 'on' : 'off');
  $('#engine-mode').textContent = running ? (eng.mode || '').toUpperCase() + ' mode' : '—';
  $('#btn-start').classList.toggle('hidden', running);
  $('#btn-stop').classList.toggle('hidden', !running);
  $$('#mode-chips .chip').forEach(c => c.classList.toggle('active', running && c.dataset.mode === eng.mode));
  const paper = st.settings?.engine?.paper !== false;
  $('#toggle-paper').checked = paper;
  $('#paper-label').textContent = paper ? 'Paper trading' : 'LIVE trading';
  $('#paper-label').style.color = paper ? '' : '#fda4b4';

  /* KPIs */
  $('#k-equity').textContent = usd(acc.equity);
  $('#k-balance').textContent = usd(acc.balance);
  const fl = Number(acc.profit || 0);
  const kp = $('#k-profit'); kp.textContent = usd(fl); kp.className = 'kpi-val ' + (fl > 0 ? 'pos' : fl < 0 ? 'neg' : '');
  $('#k-margin').textContent = usd(acc.free_margin);
  $('#k-lev').textContent = acc.leverage ? `1:${acc.leverage}` : '—';
  const ts = st.trades?.stats || {};
  const kn = $('#k-net'); kn.textContent = usd(ts.net_pnl || 0); kn.className = 'kpi-val ' + ((ts.net_pnl || 0) > 0 ? 'pos' : (ts.net_pnl || 0) < 0 ? 'neg' : '');
  $('#clock-utc').textContent = (st.clock?.utc || '').slice(11);
  $('#session-pill').textContent = st.clock?.session_label || '—';

  /* account type — DEMO / REAL / CONTEST (normalised server-side, see mt5link) */
  const ab = $('#acct-badge');
  if (ab) {
    const kind = String(acc.account_type || '').toLowerCase();
    if (!on || !kind) { ab.textContent = '—'; ab.className = 'acct-badge'; ab.title = 'not connected'; }
    else {
      ab.textContent = kind.toUpperCase() + ' ACCOUNT';
      ab.className = 'acct-badge ' + (['demo', 'real', 'contest'].includes(kind) ? kind : '');
      const src = acc.account_type_source ? ` (source: ${acc.account_type_source})` : '';
      const ev = acc.account_type_evidence ? `\n${acc.account_type_evidence}` : '';
      const note = acc.account_type_note ? `\n${acc.account_type_note}` : '';
      ab.title = `${kind.toUpperCase()} account${src}${ev}${note}`;
    }
  }

  /* overview stats */
  $('#s-winrate').textContent = `${ts.win_rate || 0}%`;
  $('#s-winrate-bar').style.width = `${ts.win_rate || 0}%`;
  $('#s-pf').textContent = nf(ts.profit_factor || 0, 2);
  $('#s-trades').textContent = ts.trades || 0;
  $('#s-trades-sub').textContent = `${(st.trades?.open || []).length} open · ${ts.wins || 0}W / ${ts.losses || 0}L`;
  const exp = ts.trades ? (ts.net_pnl / ts.trades) : 0;
  const se = $('#s-exp'); se.textContent = usd(exp); se.className = 'stat-val ' + (exp > 0 ? 'pos' : exp < 0 ? 'neg' : '');

  renderDeskState(st);
  renderEquity(st);
  renderWatch(st);
  renderPositions(st);
  renderSetups(st);
  renderPipeline(st);
  renderPlans(st);
  renderGrind(st);
  renderAgents(st);
  renderActivity();

  if (!S.formsReady) { hydrateForms(st); S.formsReady = true; }
  if (S.selSymbol && S.pane === 'overview' && !S.candles) loadCandles(S.selSymbol);
  if (window.AYT_AFTER_RENDER) { try { window.AYT_AFTER_RENDER(st); } catch (e) { console.warn('AYT_AFTER_RENDER', e); } }
}

/* ── overview: desk state runes ─────────────────────────────── */
function renderDeskState(st) {
  const eng = st.engine || {}, rs = st.risk_state || {}, g = eng.grind || {}, acc = st.account || {};
  const rows = [
    ['Engine', eng.status === 'running' ? `${(eng.mode || '').toUpperCase()} · scan #${eng.scans}` : 'idle'],
    ['Scans', eng.scans || 0],
    ['Last scan', eng.last_scan_at ? new Date(eng.last_scan_at * 1000).toLocaleTimeString() + ` (${eng.last_scan_ms} ms)` : '—'],
    ['Open positions', String((st.positions || []).length)],
    ['Desk open trades', String((st.trades?.open || []).length)],
    ['Daily loss', `${nf(rs.daily_loss_pct || 0, 2)}%`],
    ['Drawdown', `${nf(rs.drawdown_pct || 0, 2)}%`],
    ['Session start equity', usd(rs.start_equity || acc.equity || 0)],
    ['Paper mode', (st.settings?.engine?.paper !== false) ? 'ON (safe)' : 'LIVE ORDERS'],
    ['Free margin', usd(acc.free_margin)],
  ];
  $('#desk-state').innerHTML = rows.map(([k, v]) => `<div class="rune"><span>${esc(k)}</span><span>${esc(v)}</span></div>`).join('');
}

/* ── charts ─────────────────────────────────────────────────── */
function prepCanvas(cv, h) {
  const dpr = window.devicePixelRatio || 1;
  const w = cv.clientWidth || cv.parentElement.clientWidth || 600;
  const H = h || cv.height || 220;
  cv.width = w * dpr; cv.height = H * dpr; cv.style.height = H + 'px';
  const ctx = cv.getContext('2d'); ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  return { ctx, w, h: H };
}

function drawLineChart(cv, values, opts = {}) {
  const { ctx, w, h } = prepCanvas(cv, opts.height || 220);
  ctx.clearRect(0, 0, w, h);
  const pad = { l: 8, r: 8, t: 12, b: 20 };
  const iw = w - pad.l - pad.r, ih = h - pad.t - pad.b;
  if (!values || values.length < 2) {
    ctx.fillStyle = '#5b6c86'; ctx.font = '12px -apple-system,Segoe UI,sans-serif'; ctx.textAlign = 'center';
    ctx.fillText(opts.empty || 'No data yet', w / 2, h / 2); return;
  }
  const min = Math.min(...values), max = Math.max(...values);
  const span = (max - min) || Math.abs(max) * 0.01 || 1;
  const x = i => pad.l + (i / (values.length - 1)) * iw;
  const y = v => pad.t + ih - ((v - min) / span) * ih;
  // grid
  ctx.strokeStyle = 'rgba(36,52,79,.45)'; ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i++) { const yy = pad.t + (ih / 4) * i; ctx.beginPath(); ctx.moveTo(pad.l, yy); ctx.lineTo(w - pad.r, yy); ctx.stroke(); }
  // area
  const positive = values[values.length - 1] >= values[0];
  const col = opts.color || (positive ? '#10b981' : '#f43f5e');
  const grad = ctx.createLinearGradient(0, pad.t, 0, h - pad.b);
  grad.addColorStop(0, positive ? 'rgba(16,185,129,.28)' : 'rgba(244,63,94,.24)'); grad.addColorStop(1, 'rgba(16,185,129,0)');
  ctx.beginPath(); ctx.moveTo(x(0), y(values[0]));
  values.forEach((v, i) => ctx.lineTo(x(i), y(v)));
  ctx.lineTo(x(values.length - 1), pad.t + ih); ctx.lineTo(x(0), pad.t + ih); ctx.closePath();
  ctx.fillStyle = grad; ctx.fill();
  // line
  ctx.beginPath(); ctx.moveTo(x(0), y(values[0]));
  values.forEach((v, i) => ctx.lineTo(x(i), y(v)));
  ctx.strokeStyle = col; ctx.lineWidth = 2; ctx.lineJoin = 'round'; ctx.stroke();
  // last dot
  const lx = x(values.length - 1), ly = y(values[values.length - 1]);
  ctx.beginPath(); ctx.arc(lx, ly, 3.5, 0, Math.PI * 2); ctx.fillStyle = col; ctx.fill();
  // labels
  ctx.fillStyle = '#5b6c86'; ctx.font = '10px ui-monospace,monospace'; ctx.textAlign = 'left';
  ctx.fillText(nf(max, 2), pad.l + 2, pad.t - 2);
  ctx.fillText(nf(min, 2), pad.l + 2, h - 4);
}

function renderEquity(st) {
  const closed = st.trades?.closed || [];
  const curve = [0]; let run = 0;
  closed.forEach(t => { run += Number(t.pnl || 0); curve.push(run); });
  const eq = curve.map(v => 10000 + v);
  S.charts.equity = curve;
  drawLineChart($('#equity-chart'), eq, { height: 220, empty: 'Close a trade to build the curve' });
  $('#eq-meta').textContent = `${closed.length} closed trades · ${usd(run)}`;
}

function drawCandles(cv, candles) {
  const { ctx, w, h } = prepCanvas(cv, 220);
  ctx.clearRect(0, 0, w, h);
  if (!candles || !candles.length) { ctx.fillStyle = '#5b6c86'; ctx.font = '12px sans-serif'; ctx.textAlign = 'center'; ctx.fillText('Click a symbol in the watch table', w / 2, h / 2); return; }
  const pad = { l: 6, r: 54, t: 10, b: 16 };
  const iw = w - pad.l - pad.r, ih = h - pad.t - pad.b;
  const highs = candles.map(c => c.high), lows = candles.map(c => c.low);
  const max = Math.max(...highs), min = Math.min(...lows); const span = (max - min) || 1;
  const y = v => pad.t + ih - ((v - min) / span) * ih;
  const cw = Math.max(1.5, iw / candles.length * 0.66);
  const step = iw / candles.length;
  // price grid + labels
  ctx.font = '10px ui-monospace,monospace'; ctx.textAlign = 'left';
  for (let i = 0; i <= 4; i++) {
    const val = max - (span / 4) * i, yy = y(val);
    ctx.strokeStyle = 'rgba(36,52,79,.4)'; ctx.beginPath(); ctx.moveTo(pad.l, yy); ctx.lineTo(w - pad.r, yy); ctx.stroke();
    ctx.fillStyle = '#5b6c86'; ctx.fillText(px(val), w - pad.r + 4, yy + 3);
  }
  candles.forEach((c, i) => {
    const x = pad.l + i * step + step / 2;
    const up = c.close >= c.open;
    ctx.strokeStyle = up ? '#10b981' : '#f43f5e'; ctx.fillStyle = up ? 'rgba(16,185,129,.85)' : 'rgba(244,63,94,.85)';
    ctx.beginPath(); ctx.moveTo(x, y(c.high)); ctx.lineTo(x, y(c.low)); ctx.lineWidth = 1; ctx.stroke();
    const y1 = y(Math.max(c.open, c.close)), y2 = y(Math.min(c.open, c.close));
    ctx.fillRect(x - cw / 2, y1, cw, Math.max(1, y2 - y1));
  });
  // EMA20
  const closes = candles.map(c => c.close), k = 2 / 21; let ema = closes[0]; const emas = [];
  closes.forEach((c, i) => { ema = i === 0 ? c : c * k + ema * (1 - k); emas.push(ema); });
  ctx.beginPath(); emas.forEach((v, i) => { const xx = pad.l + i * step + step / 2; i ? ctx.lineTo(xx, y(v)) : ctx.moveTo(xx, y(v)); });
  ctx.strokeStyle = 'rgba(34,211,238,.9)'; ctx.lineWidth = 1.4; ctx.stroke();
}

async function loadCandles(sym) {
  S.selSymbol = sym;
  const r = await api(`/api/candles?symbol=${encodeURIComponent(sym)}&tf=M15&count=140`);
  if (r && r.ok) {
    S.candles = r.candles; drawCandles($('#price-chart'), r.candles);
    const last = r.candles[r.candles.length - 1];
    $('#chart-meta').textContent = `${sym} · M15 · last ${px(last.close)} · ${r.candles.length} bars`;
  } else {
    S.candles = null; drawCandles($('#price-chart'), null);
    $('#chart-meta').textContent = (r && r.error) || 'no data';
  }
}

/* ── watch table ────────────────────────────────────────────── */
function renderWatch(st) {
  const mkt = st.market || {}, q = st.quotes || {};
  const tbody = $('#tbl-watch tbody');
  const syms = Object.keys(mkt).length ? Object.keys(mkt) : Object.keys(q);
  if (!syms.length) { tbody.innerHTML = `<tr><td colspan="8" class="empty">No market data — connect MT5 and run a scan</td></tr>`; $('#watch-meta').textContent = '—'; return; }
  const trendBadge = t => t === 'bullish' ? '<span class="badge buy">▲ up</span>' : t === 'bearish' ? '<span class="badge sell">▼ down</span>' : '<span class="badge neutral">↔ range</span>';
  tbody.innerHTML = syms.map(sym => {
    const m = mkt[sym] || {}, qq = q[sym] || {};
    const bid = m.bid || qq.bid, spread = m.spread ?? qq.spread;
    const cond = m.status === 'ok' ? ((m.spread_atr !== null && m.spread_atr !== undefined && m.spread_atr > (st.settings?.market?.max_spread_atr || 0.35)) ? '<span class="badge veto">wide</span>' : '<span class="badge ok">ok</span>') : `<span class="badge neutral">${esc(m.status || 'n/a')}</span>`;
    return `<tr class="clickable" data-sym="${esc(sym)}">
      <td class="sym">${esc(sym)}</td>
      <td class="num">${px(bid)}</td>
      <td class="num">${spread !== undefined && spread !== null ? px(spread) : '—'}</td>
      <td class="num">${m.atr_pct !== undefined ? nf(m.atr_pct, 3) + '%' : '—'}</td>
      <td>${trendBadge(m.trend_htf)}</td>
      <td class="num">${m.rsi_ltf !== undefined && m.rsi_ltf !== null ? nf(m.rsi_ltf, 1) : '—'}</td>
      <td class="num">${m.adx_htf !== undefined && m.adx_htf !== null ? nf(m.adx_htf, 1) : '—'}</td>
      <td>${cond}</td></tr>`;
  }).join('');
  $$('#tbl-watch tbody tr.clickable').forEach(tr => tr.addEventListener('click', () => loadCandles(tr.dataset.sym)));
  const okN = Object.values(mkt).filter(m => m.status === 'ok').length;
  $('#watch-meta').textContent = `${syms.length} symbols · ${okN} tradable · ${st.clock?.session_label || ''}`;
}

/* ── positions ──────────────────────────────────────────────── */
function renderPositions(st) {
  const pos = st.positions || [];
  const deskOpen = st.trades?.open || [];
  const tbody = $('#tbl-pos tbody');
  const rows = [];
  pos.forEach(p => rows.push({ id: p.id, broker: true, symbol: p.symbol, side: p.type, vol: p.volume, entry: p.open, sl: p.sl, tp: p.tp, pnl: p.profit }));
  deskOpen.filter(t => t.paper).forEach(t => rows.push({ id: t.id, broker: false, symbol: t.symbol, side: t.side, vol: t.volume, entry: t.entry, sl: t.sl, tp: t.tp, pnl: t.pnl }));
  if (!rows.length) { tbody.innerHTML = ''; $('#pos-empty').classList.remove('hidden'); return; }
  $('#pos-empty').classList.add('hidden');
  tbody.innerHTML = rows.map(r => `<tr>
    <td class="sym">${esc(r.symbol)} ${r.broker ? '' : '<span class="badge paper">paper</span>'}</td>
    <td><span class="badge ${r.side === 'BUY' ? 'buy' : 'sell'}">${esc(r.side)}</span></td>
    <td class="num">${nf(r.vol, 2)}</td>
    <td class="num">${px(r.entry)}</td>
    <td class="num">${px(r.sl)}</td>
    <td class="num">${px(r.tp)}</td>
    <td class="num ${Number(r.pnl) >= 0 ? 'pos' : 'neg'}">${usd(r.pnl)}</td>
    <td>${r.broker ? `<button class="btn tiny danger" data-close="${r.id}">close</button>` : `<span class="muted tiny">auto</span>`}</td>
  </tr>`).join('');
  $$('#tbl-pos [data-close]').forEach(b => b.addEventListener('click', async () => {
    if (!confirm('Close position ' + b.dataset.close + '?')) return;
    const r = await api('/api/close', { id: Number(b.dataset.close) }); toast(r.ok ? 'Close sent' : (r.error || 'failed'), r.ok ? 'ok' : 'err'); refresh();
  }));
}

/* ── setups ─────────────────────────────────────────────────── */
function renderSetups(st) {
  const setups = (st.engine?.last_setups || []).slice().reverse();
  const box = $('#setups-list');
  if (!setups.length) { box.innerHTML = ''; $('#setups-empty').classList.remove('hidden'); $('#setups-meta').textContent = '—'; return; }
  $('#setups-empty').classList.add('hidden');
  $('#setups-meta').textContent = `${setups.length} latest`;
  box.innerHTML = setups.map(s => `<div class="item">
    <div class="item-top"><b>${esc(s.symbol)}</b><span class="badge ${s.side === 'BUY' ? 'buy' : 'sell'}">${esc(s.side)}</span>
      <span class="muted tiny">${esc(s.strategy_label || s.strategy)}</span><span class="score">${nf(s.confidence, 0)}%</span></div>
    <div class="conf-bar"><i style="width:${Math.min(100, s.confidence)}%"></i></div>
    <div class="kv"><span>entry <b>${px(s.entry)}</b></span><span>SL <b>${px(s.sl)}</b></span><span>RSI <b>${nf(s.rsi, 1)}</b></span><span>ADX <b>${nf(s.adx, 1)}</b></span></div>
    <div class="reasons">${esc((s.reasons || []).slice(0, 3).join(' · '))}</div>
  </div>`).join('');
}

/* ── pipeline + plans ───────────────────────────────────────── */
function renderPipeline(st) {
  const eng = st.engine || {}, brief = eng.last_brief || {};
  $('#p-scanned').textContent = brief.ok ?? 0;
  $('#p-setups').textContent = (eng.last_setups || []).length;
  const plans = eng.last_plans || [];
  $('#p-plans').textContent = plans.filter(p => p.approved).length;
  $('#p-exec').textContent = (st.trades?.open || []).length + (st.trades?.closed || []).length;
  $('#pipe-meta').textContent = eng.last_scan_at ? `last scan ${new Date(eng.last_scan_at * 1000).toLocaleTimeString()} · ${eng.last_scan_ms} ms` : 'no scan yet';
}

function renderPlans(st) {
  const plans = (st.engine?.last_plans || []).slice().reverse();
  const pending = st.engine?.pending_approval || [];
  const box = $('#plans-list');
  if (!plans.length) { box.innerHTML = ''; $('#plans-empty').classList.remove('hidden'); $('#plans-meta').textContent = '—'; return; }
  $('#plans-empty').classList.add('hidden');
  $('#plans-meta').textContent = `${plans.filter(p => p.approved).length} approved / ${plans.length}`;
  let html = '';
  pending.forEach((p, i) => {
    html += `<div class="item" style="border-color:rgba(245,158,11,.5)">
      <div class="item-top"><b>${esc(p.symbol)}</b><span class="badge ${p.side === 'BUY' ? 'buy' : 'sell'}">${esc(p.side)}</span>
        <span class="badge neutral">awaiting you</span><span class="score">${nf(p.confidence, 0)}%</span></div>
      <div class="kv"><span>vol <b>${nf(p.volume, 2)}</b></span><span>SL <b>${px(p.sl)}</b></span><span>TP <b>${px(p.tp)}</b></span><span>risk <b>${usd(p.risk_amount)}</b></span></div>
      <div class="row" style="margin-top:8px"><button class="btn tiny primary" data-approve="${i}">Approve &amp; execute</button><button class="btn tiny danger" data-reject="${i}">Reject</button></div>
    </div>`;
  });
  plans.forEach(p => {
    const ok = p.approved;
    html += `<div class="item">
      <div class="item-top"><b>${esc(p.symbol)}</b><span class="badge ${p.side === 'BUY' ? 'buy' : 'sell'}">${esc(p.side)}</span>
        <span class="badge ${ok ? 'ok' : 'veto'}">${ok ? 'approved' : 'vetoed'}</span><span class="score">${nf(p.confidence, 0)}%</span></div>
      <div class="kv"><span>vol <b>${nf(p.volume, 2)}</b></span><span>SL <b>${px(p.sl)}</b></span><span>TP <b>${px(p.tp)}</b></span>
        <span>${nf(p.tp_rr, 1)}R</span><span>risk <b>${usd(p.risk_amount)}</b> (${nf(p.risk_pct, 2)}%)</span><span>margin <b>${usd(p.margin_estimate)}</b></span></div>
      ${ok ? '' : `<div class="reasons" style="margin-top:6px;color:#fda4b4">${esc((p.veto_reasons || []).join(' · '))}</div>`}
    </div>`;
  });
  box.innerHTML = html;
  $$('#plans-list [data-approve]').forEach(b => b.addEventListener('click', async () => {
    const r = await api('/api/engine/approve', { index: Number(b.dataset.approve) });
    toast(r.ok ? 'Executed' : (r.error || 'failed'), r.ok ? 'ok' : 'err'); refresh();
  }));
  $$('#plans-list [data-reject]').forEach(b => b.addEventListener('click', async () => {
    await api('/api/engine/reject', { index: Number(b.dataset.reject) }); refresh();
  }));
}

/* ── grind ──────────────────────────────────────────────────── */
/* mirrors risk.aggression_multiplier() in aytalgo/risk.py */
function aggMult(a) {
  const table = {1: 0.5, 2: 0.7, 3: 0.85, 4: 1.0, 5: 1.15, 6: 1.35, 7: 1.6, 8: 1.9, 9: 2.3, 10: 2.8};
  return table[Math.max(1, Math.min(10, parseInt(a || 5, 10)))] ?? 1.0;
}
function renderGrind(st) {
  const g = st.engine?.grind || {}, cfg = st.settings?.grind || {};
  const prog = g.progress_pct ?? 0;
  const C = 2 * Math.PI * 52;
  const ring = $('#grind-ring');
  ring.style.strokeDasharray = C; ring.style.strokeDashoffset = C * (1 - Math.min(100, prog) / 100);
  $('#grind-pct').textContent = `${nf(prog, 0)}%`;
  $('#grind-state-label').textContent = g.started_at ? (g.hit ? 'target hit' : (st.engine?.status === 'running' && st.engine?.mode === 'grind' ? 'grinding' : 'stopped')) : 'not running';
  const eqNow = Number(g.equity || st.account?.equity || 0);
  const effPct = Number(cfg.risk_per_trade_pct || 0) * aggMult(cfg.aggression);
  const rows = [
    ['Start equity', usd(g.start_equity || 0)],
    ['Current equity', usd(g.equity || st.account?.equity || 0)],
    ['Gain', usd(g.gain_usd || 0) + (g.gain_pct !== undefined ? ` (${pct(g.gain_pct, 2)})` : '')],
    ['Target', usd(g.target_usd || 0)],
    ['Realised desk P&L', usd(g.realised || 0)],
    ['Aggression', `${cfg.aggression || 5}/10`],
    ['Risk per trade', `${nf(cfg.risk_per_trade_pct || 0, 2)}% × ${nf(aggMult(cfg.aggression), 2)} agg = ${nf(effPct, 2)}%`],
    ['Effective risk / trade', `${usd(eqNow * effPct / 100)} of ${usd(eqNow)} equity${effPct > 5 ? ' ⚠️ very aggressive' : ''}`],
    ['Compounding', cfg.compound === false ? 'off — fixed stake (start equity)' : 'on — risk % of live equity'],
    ['Breakeven move', cfg.trail_to_breakeven === false ? 'off — stop stays where it is' : `stop → BE at +${nf(st.settings?.risk?.breakeven_at_r ?? 1, 1)}R`],
    ['Trades / min · hour · day', `${(st.engine?.trade_counts || {}).per_minute || 0} · ${(st.engine?.trade_counts || {}).per_hour || 0} · ${(st.engine?.trade_counts || {}).per_day || 0}`],
    ['Stop reason', g.stopped_reason || '—'],
  ];
  $('#grind-runes').innerHTML = rows.map(([k, v]) => `<div class="rune"><span>${esc(k)}</span><span>${esc(v)}</span></div>`).join('');
}

/* ── agents ─────────────────────────────────────────────────── */
function renderAgents(st) {
  const grid = $('#agents-grid');
  const agents = st.agents || [];
  if (!agents.length) { grid.innerHTML = '<div class="empty">no agents</div>'; return; }
  grid.innerHTML = agents.map(a => `<div class="agent ${a.status}">
    <div class="agent-head"><div class="agent-ico">${a.icon}</div><div><b>${esc(a.name)}</b><small>${esc(a.key)}</small></div>
      <span class="agent-status ${a.status}">${esc(a.status)}</span></div>
    <div class="agent-msg">${esc(a.last_message)}</div>
    <div class="agent-meta"><span>runs <b>${a.runs}</b></span><span>latency <b>${nf(a.latency, 2)}s</b></span><span>errors <b>${a.errors}</b></span></div>
  </div>`).join('');
}

/* ── activity feed ──────────────────────────────────────────── */
function renderActivity() {
  const feed = $('#activity-feed'); if (!feed) return;
  const list = S.events.filter(e => S.actFilter === 'all' || e.agent === S.actFilter).slice(-160).reverse();
  if (!list.length) { feed.innerHTML = '<div class="empty">No activity yet — start the engine</div>'; return; }
  feed.innerHTML = list.map(e => `<div class="ev ${esc(e.level)}">
    <span class="ev-time">${esc(e.time)}</span>
    <span class="ev-agent">${esc(e.agent)}</span>
    <span class="ev-msg">${esc(e.msg)}${e.data && Object.keys(e.data).length ? `<details><summary>data</summary><pre>${esc(JSON.stringify(e.data, null, 1)).slice(0, 4000)}</pre></details>` : ''}</span>
  </div>`).join('');
}

$$('#act-filters .chip').forEach(c => c.addEventListener('click', () => {
  S.actFilter = c.dataset.f; $$('#act-filters .chip').forEach(x => x.classList.toggle('active', x === c)); renderActivity();
}));

/* ═══════════════════════════════════════════════════════════════
   FORMS HYDRATION (once per connect)
   ═══════════════════════════════════════════════════════════════ */
function hydrateForms(st) {
  const s = st.settings || {}, m = s.market || {}, r = s.risk || {}, g = s.grind || {}, e = s.engine || {};
  $('#st-login').value = (s.mt5 || {}).login || '';
  $('#st-server').value = (s.mt5 || {}).server || '';
  $('#st-backend').value = (s.mt5 || {}).mode || 'auto';
  $('#st-risk').value = r.risk_per_trade_pct ?? 1; $('#st-daily').value = r.max_daily_loss_pct ?? 3;
  $('#st-dd').value = r.max_drawdown_pct ?? 8; $('#st-maxopen').value = r.max_open_trades ?? 3;
  $('#st-minrr').value = r.min_rr ?? 1.5; $('#st-be').value = r.breakeven_at_r ?? 1;
  $('#st-maxsig').value = e.max_signals_per_scan ?? 2; $('#st-spread').value = r.max_spread_multiple ?? 0.45;
  $('#st-autoexec').checked = e.auto_execute !== false;
  $('#f-conf').value = m.min_confidence ?? 62; $('#v-conf').textContent = m.min_confidence ?? 62;
  $('#f-spread').value = m.max_spread_atr ?? 0.35; $('#v-spread').textContent = m.max_spread_atr ?? 0.35;
  $('#f-atr').value = m.min_atr_pct ?? 0.02; $('#v-atr').textContent = m.min_atr_pct ?? 0.02;
  $('#f-int').value = e.scan_interval ?? 12; $('#v-int').textContent = e.scan_interval ?? 12;
  $('#g-target').value = g.profit_target_usd ?? 50; $('#g-target-pct').value = g.profit_target_pct ?? 0;
  $('#g-risk').value = g.risk_per_trade_pct ?? 1.5; $('#g-concurrent').value = g.max_concurrent ?? 4;
  $('#g-tpm').value = g.max_trades_per_minute ?? 1; $('#g-tph').value = g.max_trades_per_hour ?? 6;
  $('#g-tpd').value = g.max_trades_per_day ?? 20; $('#g-loss').value = g.daily_loss_limit_pct ?? 5;
  $('#g-timestop').value = g.time_stop_minutes ?? 45; $('#g-rr').value = g.target_rr ?? 1.5;
  $('#g-agg').value = g.aggression ?? 5; $('#v-agg').textContent = g.aggression ?? 5;
  $('#g-compound').checked = g.compound !== false; $('#g-stop-target').checked = g.stop_on_target !== false;
  $('#g-be').checked = g.trail_to_breakeven !== false;
  $('#strat-text').value = (s.strategy || {}).custom_text || '';
  $('#bt-symbol').value = (m.watchlist || ['EURUSD'])[0];
  if (S.rules) renderRules(S.rules);
  renderWatchlist((m.watchlist || []));
  renderEngines((s.strategy || {}).active || [], st.strategies || []);
  hydrateLlm(s, st);
  $('#set-link').textContent = st.link?.connected ? `${st.link.mode} · ${st.link.server_info?.name || ''}` : 'not connected';
}

function renderWatchlist(wl) {
  if (window.WL_RENDER) { window.WL_RENDER(wl); return; }
  $('#watchlist-chips').innerHTML = wl.map(s => `<span class="sym-chip">${esc(s)}<button data-rm="${esc(s)}">×</button></span>`).join('') || '<span class="muted tiny">empty — add a symbol</span>';
}

function renderEngines(active, meta) {
  const box = $('#engines-list');
  box.innerHTML = (meta || []).map(e => `<div class="engine ${active.includes(e.id) ? 'on' : ''}" data-eng="${e.id}">
    <div class="eng-head"><span>${e.icon}</span><b>${esc(e.label)}</b><span class="tick">✓</span></div>
    <p>${esc(e.desc)}</p><div class="tags">${(e.tags || []).map(t => `<span class="tag">${esc(t)}</span>`).join('')}</div>
  </div>`).join('');
  $$('#engines-list .engine').forEach(el => el.addEventListener('click', async () => {
    el.classList.toggle('on');
    const now = $$('#engines-list .engine.on').map(x => x.dataset.eng);
    await api('/api/settings', { strategy: { active: now } });
    toast(`Engines: ${now.length} active`);
  }));
}

function renderRules(rules, interpretation) {
  const box = $('#rules-out'); if (!box) return;
  const entries = Object.entries(rules || {});
  const head = interpretation ? `<div class="rule-interp"><b>Desk interpretation</b><p>${esc(interpretation)}</p></div>` : '';
  box.innerHTML = head + (entries.length
    ? entries.map(([k, v]) => `<span class="rule-chip"><b>${esc(k)}</b> ${esc(Array.isArray(v) ? v.join(', ') : v)}</span>`).join('')
    : '<span class="muted tiny">No explicit rules parsed — the full ensemble will be used.</span>');
}

/* ═══════════════════════════════════════════════════════════════
   ACTIONS
   ═══════════════════════════════════════════════════════════════ */
$$('#mode-chips .chip').forEach(c => c.addEventListener('click', () => {
  $$('#mode-chips .chip').forEach(x => x.classList.toggle('active', x === c));
  if (S.state?.engine?.status === 'running') startEngine(c.dataset.mode);
}));

async function startEngine(mode) {
  const r = await api('/api/engine/start', { mode });
  if (r.ok) {
    toast(mode === 'agent_o' ? '🧠 Agent O online' : `${mode.toUpperCase()} mode running`, 'ok');
    showPane(mode === 'grind' ? 'grind' : mode === 'strategy' ? 'strategy' : 'agento');
  } else toast(r.message || 'could not start', 'err');
  refresh();
}
$('#btn-start').addEventListener('click', () => {
  const sel = $('#mode-chips .chip.active');
  startEngine(sel ? sel.dataset.mode : 'strategy');
});
$('#btn-stop').addEventListener('click', async () => { const r = await api('/api/engine/stop', {}); toast(r.message || 'stopping'); refresh(); });
$('#btn-scan-now').addEventListener('click', async () => {
  $('#btn-scan-now').disabled = true; $('#btn-scan-now').textContent = 'scanning…';
  const r = await api('/api/engine/scan', { mode: S.state?.engine?.mode || 'strategy' });
  $('#btn-scan-now').disabled = false; $('#btn-scan-now').textContent = '⤳ Scan now';
  if (r.ok) toast(`Scan done · ${r.setups} setups · ${r.executed} executed`, 'ok'); else toast(r.message || 'scan failed', 'err');
  refresh();
});
$('#toggle-paper').addEventListener('change', async (e) => {
  const paper = e.target.checked;
  if (!paper && !confirm('Switch to LIVE trading? Real orders will be sent to your MT5 account.')) { e.target.checked = true; return; }
  await api('/api/settings', { engine: { paper } });
  toast(paper ? 'Paper trading ON' : 'LIVE ORDERS ARMED', paper ? '' : 'err'); refresh();
});

/* slider live labels */
[['#f-conf', '#v-conf', 0], ['#f-spread', '#v-spread', 2], ['#f-atr', '#v-atr', 2], ['#f-int', '#v-int', 0]].forEach(([a, b, d]) => {
  $(a).addEventListener('input', e => { $(b).textContent = d ? Number(e.target.value).toFixed(d) : e.target.value; });
});
const AGG_LABEL = { 1: 'very conservative', 2: 'conservative', 3: 'cautious', 4: 'measured', 5: 'balanced', 6: 'assertive', 7: 'aggressive', 8: 'very aggressive', 9: 'extreme', 10: 'maximum aggression' };
$('#g-agg').addEventListener('input', e => { $('#v-agg').textContent = e.target.value; $('#agg-label').textContent = '· ' + AGG_LABEL[e.target.value]; });

/* watchlist add */
$('#wl-add-btn').addEventListener('click', async () => {
  const sym = $('#wl-add').value.trim(); if (!sym) return;
  const r = await api('/api/watchlist/add', { symbol: sym });
  if (r.added && r.added.length) { $('#wl-add').value = ''; renderWatchlist(r.watchlist); toast('Added ' + r.added[0], 'ok'); }
  else if (r.rejected && r.rejected.length) toast('Not offered by your broker: ' + sym + (r.rejected[0].suggestions?.length ? ' — did you mean ' + r.rejected[0].suggestions.slice(0, 3).join(', ') + '?' : ''), 'err');
  else toast('Already in the watchlist', '');
});
$('#wl-add').addEventListener('keydown', e => { if (e.key === 'Enter') $('#wl-add-btn').click(); });

/* auto-mode save */
$('#btn-save-auto').addEventListener('click', async () => {
  await api('/api/settings', {
    market: { min_confidence: Number($('#f-conf').value), max_spread_atr: Number($('#f-spread').value), min_atr_pct: Number($('#f-atr').value) },
    engine: { scan_interval: Number($('#f-int').value) },
  });
  toast('Auto settings saved', 'ok');
});

/* strategy mode */
$('#btn-parse').addEventListener('click', async () => {
  const text = $('#strat-text').value.trim(); if (!text) { toast('Write your strategy first', 'err'); return; }
  $('#btn-parse').disabled = true; $('#btn-parse').textContent = 'parsing…';
  const r = await api('/api/strategy/parse', { text, use_llm: $('#parse-llm').checked });
  $('#btn-parse').disabled = false; $('#btn-parse').textContent = 'Parse strategy';
  if (r.ok) { S.rules = r.rules; renderRules(r.rules, r.interpretation); toast('Strategy understood' + (r.llm ? ' (LLM assisted)' : ''), 'ok'); }
  else toast(r.error || 'parse failed', 'err');
});
$('#btn-strat-start').addEventListener('click', () => startEngine('strategy'));

/* grind */
$('#btn-grind-save').addEventListener('click', async () => {
  await api('/api/settings', {
    grind: {
      profit_target_usd: Number($('#g-target').value), profit_target_pct: Number($('#g-target-pct').value),
      risk_per_trade_pct: Number($('#g-risk').value), max_concurrent: Number($('#g-concurrent').value),
      max_trades_per_minute: Number($('#g-tpm').value), max_trades_per_hour: Number($('#g-tph').value),
      max_trades_per_day: Number($('#g-tpd').value), daily_loss_limit_pct: Number($('#g-loss').value),
      time_stop_minutes: Number($('#g-timestop').value), target_rr: Number($('#g-rr').value),
      aggression: Number($('#g-agg').value), compound: $('#g-compound').checked,
      stop_on_target: $('#g-stop-target').checked, trail_to_breakeven: $('#g-be').checked,
    },
  });
  toast('Grind settings saved', 'ok'); refresh();
});
$('#btn-grind-start').addEventListener('click', async () => { await $('#btn-grind-save').click(); startEngine('grind'); });

/* backtest */
$('#btn-backtest').addEventListener('click', async () => {
  const body = {
    symbol: $('#bt-symbol').value.trim(), ltf: $('#bt-ltf').value, htf: $('#bt-htf').value,
    candles: Number($('#bt-candles').value), min_confidence: Number($('#bt-conf').value), tp_rr: Number($('#bt-rr').value),
  };
  if ($('#bt-use-strategy').checked) body.strategy_text = $('#strat-text').value;
  $('#btn-backtest').disabled = true; $('#bt-status').textContent = 'running backtest…';
  const r = await api('/api/backtest', body);
  $('#btn-backtest').disabled = false;
  if (!r.ok) { $('#bt-status').textContent = r.error || 'failed'; toast(r.error || 'backtest failed', 'err'); return; }
  S.backtest = r; renderBacktest(r);
  $('#bt-status').textContent = `done in ${r.elapsed_s}s · ${r.bars} bars · ${r.trades} trades`;
  toast(`Backtest done: ${r.return_pct >= 0 ? '+' : ''}${r.return_pct}%`, r.net_pnl >= 0 ? 'ok' : '');
});

function renderBacktest(r) {
  $('#bt-results').classList.remove('hidden');
  const ret = $('#bt-ret'); ret.textContent = pct(r.return_pct, 2); ret.className = 'stat-val ' + (r.return_pct >= 0 ? 'pos' : 'neg');
  $('#bt-pnl').textContent = `${usd(r.net_pnl)} · ${usd(r.start_equity, 0)} → ${usd(r.end_equity, 0)}`;
  $('#bt-wr').textContent = `${r.win_rate}%`;
  $('#bt-trades').textContent = `${r.trades} trades · ${r.wins}W / ${r.losses}L · skipped ${r.skipped_no_room}`;
  $('#bt-pf').textContent = nf(r.profit_factor, 2);
  $('#bt-exp').textContent = `expectancy ${r.expectancy_r >= 0 ? '+' : ''}${r.expectancy_r}R`;
  $('#bt-dd').textContent = `${r.max_drawdown_pct}%`;
  $('#bt-sharpe').textContent = `sharpe ${r.sharpe}`;
  $('#bt-meta').textContent = `${r.symbol} · ${r.ltf}/${r.htf} · ${r.from} → ${r.to}`;
  drawLineChart($('#bt-chart'), r.equity_curve.map(c => c.eq), { height: 230, color: r.net_pnl >= 0 ? '#10b981' : '#f43f5e' });
  const bs = Object.entries(r.by_strategy || {});
  $('#bt-by-strat tbody').innerHTML = bs.length ? bs.map(([k, v]) => `<tr><td class="sym">${esc(k)}</td><td class="num">${v.trades}</td><td class="num">${v.win_rate}%</td><td class="num ${v.pnl >= 0 ? 'pos' : 'neg'}">${usd(v.pnl)}</td></tr>`).join('') : '<tr><td colspan="4" class="empty">no trades</td></tr>';
  $('#bt-log-meta').textContent = `${r.trades} trades · showing last ${(r.trade_log || []).length}`;
  $('#bt-log tbody').innerHTML = (r.trade_log || []).slice().reverse().map((t, i) => `<tr>
    <td>${i + 1}</td><td>${esc(String(t.entry_time).slice(5, 16))}</td>
    <td><span class="badge ${t.side === 'BUY' ? 'buy' : 'sell'}">${esc(t.side)}</span></td>
    <td>${esc(t.strategy)}</td><td class="num">${px(t.entry)}</td><td class="num">${px(t.sl)}</td><td class="num">${px(t.tp)}</td>
    <td class="num ${t.r >= 0 ? 'pos' : 'neg'}">${t.r >= 0 ? '+' : ''}${t.r}</td>
    <td class="num ${t.pnl >= 0 ? 'pos' : 'neg'}">${usd(t.pnl)}</td><td>${esc(t.result)}</td></tr>`).join('') || '<tr><td colspan="10" class="empty">no trades</td></tr>';
}

/* settings */
$('#btn-reconnect').addEventListener('click', async () => {
  const r = await api('/api/connect', {
    login: $('#st-login').value.trim(), password: $('#st-pass').value, server: $('#st-server').value.trim(),
    backend: $('#st-backend').value, mode: 'auto',
  });
  if (r.ok) { toast(`Connected (${r.mode})`, 'ok'); $('#set-link').textContent = `${r.mode} · ${r.server_info?.name || ''}`; }
  else toast(r.error || 'connect failed', 'err');
  refresh();
});
$('#btn-disconnect').addEventListener('click', async () => { await api('/api/disconnect', {}); toast('Disconnected'); refresh(); });
$('#btn-save-risk').addEventListener('click', async () => {
  await api('/api/settings', {
    risk: {
      risk_per_trade_pct: Number($('#st-risk').value), max_daily_loss_pct: Number($('#st-daily').value),
      max_drawdown_pct: Number($('#st-dd').value), max_open_trades: Number($('#st-maxopen').value),
      min_rr: Number($('#st-minrr').value), breakeven_at_r: Number($('#st-be').value),
      max_spread_multiple: Number($('#st-spread').value),
    },
    engine: { max_signals_per_scan: Number($('#st-maxsig').value), auto_execute: $('#st-autoexec').checked },
  });
  toast('Risk settings saved', 'ok');
});

/* ── LLM settings ───────────────────────────────────────────── */
async function hydrateLlm(s, st) {
  const provs = (await api('/api/llm/providers')).providers || [];
  S.llmProviders = provs;
  const sel = $('#llm-provider');
  sel.innerHTML = provs.map(p => `<option value="${p.id}">${esc(p.label)}</option>`).join('');
  const l = s.llm || {};
  sel.value = l.provider || 'none';
  fillLlmProvider(l.provider || 'none', l);
  $('#llm-enabled').checked = !!l.enabled;
  $('#llm-temp').value = l.temperature ?? 0.2; $('#llm-maxtok').value = l.max_tokens ?? 900;
  $('#llm-state').textContent = l.enabled ? `active: ${l.provider} / ${l.model || 'default'}` : 'off — quant engine only';
}

function fillLlmProvider(pid, l) {
  const p = S.llmProviders.find(x => x.id === pid) || {};
  const per = (l && l.providers && l.providers[pid]) || {};
  $('#llm-base').value = per.base_url || (pid === (l.provider || '') ? l.base_url : '') || p.base_url || '';
  $('#llm-model').value = per.model || (pid === (l.provider || '') ? l.model : '') || (p.models || [])[0] || '';
  $('#llm-key').value = per.api_key ? '••••••••' : (pid === (l.provider || '') && l.api_key ? '••••••••' : '');
  $('#llm-model').placeholder = (p.models || [])[0] || 'model name';
  $('#llm-docs').innerHTML = p.docs ? `Get a key: <a href="${esc(p.docs)}" target="_blank" style="color:#7dd3fc">${esc(p.docs)}</a>` : '';
  const dl = $('#llm-models'); dl.innerHTML = (p.models || []).map(m => `<option value="${esc(m)}">`).join('');
  $('#llm-result').innerHTML = '';
}

$('#llm-provider').addEventListener('change', e => {
  const pid = e.target.value; const l = S.state?.settings?.llm || {};
  fillLlmProvider(pid, l);
  const p = S.llmProviders.find(x => x.id === pid) || {};
  if (p.keyless) $('#llm-key').placeholder = 'not required (local)';
});

function llmCfg() {
  const pid = $('#llm-provider').value;
  return { provider: pid, api_key: $('#llm-key').value, model: $('#llm-model').value.trim(), base_url: $('#llm-base').value.trim() };
}

$('#btn-llm-test').addEventListener('click', async () => {
  const c = llmCfg(); const box = $('#llm-result');
  if (c.api_key === '••••••••') c.api_key = '';
  box.innerHTML = '<span class="muted">Testing…</span>';
  const r = await api('/api/llm/test', { ...c, timeout: 45 });
  if (r.ok) {
    box.innerHTML = `<span class="ok">✓ Connected</span> · ${esc(r.provider)} / ${esc(r.model)} · ${r.latency}s · reply: <code>${esc(r.reply || 'ok')}</code>`
      + (r.models && r.models.length ? `<br><span class="muted tiny">${r.models.length} models available</span>` : '');
    toast('AI provider connected', 'ok');
  } else {
    box.innerHTML = `<span class="err">✗ Failed</span> · ${esc(r.error || 'unknown error').slice(0, 500)}`;
    toast('AI test failed', 'err');
  }
});

$('#btn-llm-models').addEventListener('click', async () => {
  const c = llmCfg(); if (c.api_key === '••••••••') c.api_key = '';
  const r = await api('/api/llm/models', c);
  if (r.ok && r.models && r.models.length) {
    $('#llm-models').innerHTML = r.models.map(m => `<option value="${esc(m)}">`).join('');
    $('#llm-result').innerHTML = `<span class="ok">${r.models.length} models loaded</span> — pick one from the dropdown`;
    toast(`${r.models.length} models loaded`, 'ok');
  } else { $('#llm-result').innerHTML = `<span class="err">Could not load models</span> · ${esc(r.error || '')}`; }
});

$('#btn-llm-save').addEventListener('click', async () => {
  const c = llmCfg();
  const patch = { llm: { enabled: $('#llm-enabled').checked, provider: c.provider, model: c.model, base_url: c.base_url, temperature: Number($('#llm-temp').value), max_tokens: Number($('#llm-maxtok').value) } };
  if (c.api_key && c.api_key !== '••••••••') { patch.llm.api_key = c.api_key; patch.llm.providers = { [c.provider]: { api_key: c.api_key, model: c.model, base_url: c.base_url } }; }
  else if (c.provider !== 'none') { patch.llm.providers = { [c.provider]: { model: c.model, base_url: c.base_url } }; }
  await api('/api/settings', patch);
  toast('AI configuration saved', 'ok'); refresh();
});

/* ── boot ───────────────────────────────────────────────────── */
async function boot() {
  await checkBackendVersion();
  const st = await api('/api/state');
  if (st && st.app) {
    S.state = st; S.events = (st.events || []).slice();
    if (st.link && st.link.connected) { LOGIN_DONE = true; $('#login').classList.add('gone'); }
    else {
      const m = st.settings?.mt5 || {};
      $('#lg-login').value = m.login || ''; $('#lg-server').value = m.server || '';
    }
    render();
  }
  connectStream();
  setInterval(() => { if (Date.now() - S.lastStateTs > 6000) refresh(); }, 5000);
  window.addEventListener('resize', () => {
    if (S.state) { renderEquity(S.state); }
    if (S.candles) drawCandles($('#price-chart'), S.candles);
    if (S.backtest) drawLineChart($('#bt-chart'), S.backtest.equity_curve.map(c => c.eq), { height: 230 });
  });
}
boot();
