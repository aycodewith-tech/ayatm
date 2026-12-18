/* ═══════════════════════════════════════════════════════════════════
   agent_o.js — the AGENT O pane
   persona cards · live AI status · config · AI decision diary ·
   AI-managed positions · per-persona performance · market read
   ═══════════════════════════════════════════════════════════════════ */
const AO = { hydrated: false, persona: null, lastDiaryTs: 0, busy: false, selTrade: null };

const AO_SIDE_COLOR = { BUY: 'buy', SELL: 'sell', WAIT: 'wait' };

/* ── top-level render hook (called by app.js after every state push) ── */
window.AYT_AFTER_RENDER = function (st) {
  const ao = st.agent_o;
  if (!ao) return;
  aoRenderHero(ao, st);
  aoRenderPersonas(ao);
  aoRenderStats(ao);
  aoRenderCounters(ao);
  aoRenderPositions(ao);
  aoRenderDiary(ao);
  aoRenderMarket(ao);
  if (!AO.hydrated) { aoHydrate(ao, st); AO.hydrated = true; }
  if (AO.persona !== ao.persona && AO.hydrated) { aoHydrate(ao, st); }
  AO.persona = ao.persona;
};

/* ── hero ─────────────────────────────────────────────────────── */
function aoRenderHero(ao, st) {
  const meta = ao.persona_meta || {}, p = ao.persona || 'scalper';
  const running = !!ao.running;
  const startB = $('#ao-start'), stopB = $('#ao-stop');
  if (startB) startB.classList.toggle('hidden', running);
  if (stopB) stopB.classList.toggle('hidden', !running);

  const personas = ao.personas || [];
  const cur = personas.find(x => x.key === p) || {};
  $('#ao-persona-badge').innerHTML = `${cur.icon || '🧠'} ${esc(cur.label || p)}${running ? ' <span class="live-dot on"></span>' : ''}`;
  $('#ao-sub').textContent = running
    ? `${cur.tagline || ''} — running · ${ao.counters?.scans || 0} scans · ${ao.counters?.llm_calls || 0} AI calls`
    : `${cur.tagline || 'idle'}`;
  const b = ao.brain || {};
  $('#ao-brain-badge').textContent = `brain: ${b.state || '—'}${b.model ? ' · ' + b.model : ''}`;
  const paper = ao.config?.paper !== false;
  const eb = $('#ao-exec-badge');
  eb.textContent = paper ? 'PAPER' : `LIVE · ${(st.account?.server || st.link?.server_info?.name || 'broker')}`;
  eb.className = 'ao-badge ' + (paper ? 'alt' : 'live');
  const th = $('#ao-thought');
  th.textContent = ao.thought || ao.last_message || 'Agent O is idle.';
  th.className = 'ao-thought ' + (running ? 'on' : '');
}

/* ── persona cards ────────────────────────────────────────────── */
function aoRenderPersonas(ao) {
  const box = $('#ao-personas'); if (!box) return;
  const cur = ao.persona || 'scalper';
  box.innerHTML = (ao.personas || []).map(p => `
    <div class="ao-persona ${p.key === cur ? 'on' : ''}" data-persona="${esc(p.key)}">
      <div class="ao-persona-ico">${p.icon}</div>
      <div class="ao-persona-name">${esc(p.label)}</div>
      <div class="ao-persona-tag">${esc(p.tagline)}</div>
      <div class="ao-persona-spec">
        <span>${esc(p.entry_tf)} → ${esc(p.confirm_tf)} → ${esc(p.context_tf)}</span>
        <span>risk <b>${p.risk_pct}%</b></span>
        <span>min <b>${p.min_rr}R</b> / target ${p.tp_rr}R</span>
        <span>${p.max_trades_day}/day max</span>
        <span>conviction ≥ ${p.min_conviction}</span>
      </div>
    </div>`).join('');
  $$('#ao-personas .ao-persona').forEach(el => el.addEventListener('click', async () => {
    if (AO.busy) return;
    AO.busy = true;
    const r = await api('/api/agent_o/persona', { persona: el.dataset.persona });
    AO.busy = false;
    if (r.ok) { toast('Persona → ' + (ao.personas.find(x => x.key === r.persona) || {}).label, 'ok'); AO.hydrated = false; refresh(); }
  }));
}

/* ── stats ────────────────────────────────────────────────────── */
function aoRenderStats(ao) {
  const s = ao.stats || {};
  const box = $('#ao-stats'); if (!box) return;
  const cards = [
    ['Trades', s.trades || 0, ''],
    ['Win rate', `${s.win_rate || 0}%`, (s.win_rate || 0) >= 50 ? 'pos' : ''],
    ['Net P&L', usd(s.net_pnl || 0), (s.net_pnl || 0) >= 0 ? 'pos' : 'neg'],
    ['Profit factor', nf(s.profit_factor || 0, 2), (s.profit_factor || 0) >= 1 ? 'pos' : 'neg'],
    ['Expectancy', `${s.expectancy_r >= 0 ? '+' : ''}${nf(s.expectancy_r || 0, 2)}R`, (s.expectancy_r || 0) >= 0 ? 'pos' : 'neg'],
    ['Open / floating', `${s.open || 0} · ${usd(s.floating || 0)}`, (s.floating || 0) >= 0 ? 'pos' : 'neg'],
    ['Best', usd(s.best || 0), 'pos'],
    ['Worst', usd(s.worst || 0), 'neg'],
  ];
  box.innerHTML = cards.map(([k, v, c]) => `<div class="ao-stat"><span class="ao-stat-l">${k}</span><span class="ao-stat-v ${c}">${v}</span></div>`).join('');
  $('#ao-stats-meta').textContent = `${s.trades || 0} closed · ${s.wins || 0}W / ${s.losses || 0}L`;
  const tb = $('#ao-by-persona tbody');
  if (tb) {
    const rows = Object.entries(s.by_persona || {});
    const names = {};
    (ao.personas || []).forEach(p => { names[p.key] = p.icon + ' ' + p.label; });
    tb.innerHTML = rows.length ? rows.map(([k, v]) => `<tr>
      <td class="sym">${esc(names[k] || k)}</td><td class="num">${v.trades}</td>
      <td class="num">${v.win_rate}%</td><td class="num ${v.avg_r >= 0 ? 'pos' : 'neg'}">${v.avg_r >= 0 ? '+' : ''}${v.avg_r}R</td>
      <td class="num">${nf(v.profit_factor, 2)}</td>
      <td class="num ${v.net_pnl >= 0 ? 'pos' : 'neg'}">${usd(v.net_pnl)}</td></tr>`).join('')
      : '<tr><td colspan="6" class="empty">no closed Agent O trades yet</td></tr>';
  }
}

function aoRenderCounters(ao) {
  const c = ao.counters || {};
  const rows = [
    ['Scans', c.scans || 0], ['AI calls', c.llm_calls || 0], ['AI errors', c.llm_errors || 0],
    ['AI position reviews', c.reviews || 0], ['WAIT decisions', c.waits || 0],
    ['Ideas vetoed by risk', c.vetoed || 0],
    ['Last scan', c.last_scan_at ? new Date(c.last_scan_at * 1000).toLocaleTimeString() : '—'],
    ['Last AI call', c.last_llm_at ? new Date(c.last_llm_at * 1000).toLocaleTimeString() : '—'],
    ['Calls last minute', (ao.brain || {}).calls_min ?? 0],
    ['Risk governor', (ao.governor && ao.governor.note) || '—'],
    ['Rolling 10 trades', ao.governor ? `${ao.governor.roll_r >= 0 ? '+' : ''}${ao.governor.roll_r}R · risk ×${ao.governor.factor}${ao.governor.paused ? ' · PAUSED' : ''}` : '—'],
  ];
  const box = $('#ao-counters'); if (box) box.innerHTML = rows.map(([k, v]) => `<div class="rune"><span>${esc(k)}</span><span>${esc(v)}</span></div>`).join('');
}

/* ── open positions (AI managed) ──────────────────────────────── */
function aoRenderPositions(ao) {
  const tb = $('#ao-pos tbody'); if (!tb) return;
  const rows = ao.positions || [];
  const empty = $('#ao-pos-empty');
  if (empty) empty.classList.toggle('hidden', rows.length > 0);
  tb.innerHTML = rows.map(t => {
    const r = Number(t.r_now || 0), pnl = Number(t.floating_pnl ?? t.pnl ?? 0);
    const ai = t.last_ai_action ? `<span class="badge ai-${String(t.last_ai_action).toLowerCase()}" title="${esc(t.last_ai_reason || '')}">${esc(t.last_ai_action)}</span>` : '<span class="muted tiny">—</span>';
    return `<tr class="ao-pos-row" data-trade="${esc(t.id)}">
      <td class="sym">${esc(t.symbol)}<br><small class="muted">${esc(t.persona || '')} · ${esc(t.ai?.source || '')} ${esc(t.ai?.model || '')}</small></td>
      <td><span class="badge ${t.side === 'BUY' ? 'buy' : 'sell'}">${esc(t.side)}</span></td>
      <td class="num">${t.volume}</td><td class="num">${px(t.entry)}</td>
      <td class="num">${px(t.sl)}</td><td class="num">${px(t.tp)}</td>
      <td class="num ${r >= 0 ? 'pos' : 'neg'}">${r >= 0 ? '+' : ''}${nf(r, 2)}R</td>
      <td class="num ${pnl >= 0 ? 'pos' : 'neg'}">${usd(pnl)}</td>
      <td>${ai}</td>
      <td><button class="btn tiny danger" data-close="${esc(t.id)}">Close</button></td>
    </tr>`;
  }).join('');
  $$('#ao-pos [data-close]').forEach(b => b.addEventListener('click', async () => {
    b.disabled = true; b.textContent = '…';
    const r = await api('/api/agent_o/close', { trade_id: b.dataset.close });
    toast(r.ok ? 'Agent O closed the trade' : (r.message || 'close failed'), r.ok ? 'ok' : 'err');
    refresh();
  }));
  $$('.ao-pos-row').forEach(tr => tr.addEventListener('click', (e) => {
    if (e.target.dataset.close) return;
    AO.selTrade = AO.selTrade === tr.dataset.trade ? null : tr.dataset.trade;
    aoRenderPosDetail(rows);
  }));
  aoRenderPosDetail(rows);
}

function aoRenderPosDetail(rows) {
  const box = $('#ao-pos-detail'); if (!box) return;
  const t = (rows || []).find(x => x.id === AO.selTrade);
  if (!t) {
    const first = (rows || [])[0];
    if (!first) { box.innerHTML = ''; return; }
    box.innerHTML = `<div class="ao-thesis-head">${esc(first.symbol)} ${esc(first.side)} — AI thesis</div>
      <p><b>Thesis:</b> ${esc(first.thesis || '—')}</p>
      <p><b>Invalidation:</b> ${esc(first.invalidation || '—')}</p>
      <p><b>Management plan:</b> ${esc(first.manage_plan || '—')}</p>
      ${(first.ai_reviews || []).length ? `<div class="ao-reviews">${first.ai_reviews.slice(-3).map(r => `<div class="ao-review"><span class="badge ai-${esc(String(r.action).toLowerCase())}">${esc(r.action)}</span> <small>${esc(r.time)} · ${nf(r.r, 2)}R</small> ${esc(r.reason)}</div>`).join('')}</div>` : ''}
      <div class="muted tiny">click a row to pin its thesis here</div>`;
    return;
  }
  box.innerHTML = `<div class="ao-thesis-head">${esc(t.symbol)} ${esc(t.side)} @ ${px(t.entry)} — full AI record</div>
    <p><b>AI analysis:</b> ${esc(t.ai?.analysis || '—')}</p>
    <p><b>Thesis:</b> ${esc(t.thesis || '—')}</p>
    <p><b>Invalidation:</b> ${esc(t.invalidation || '—')}</p>
    <p><b>Management plan:</b> ${esc(t.manage_plan || '—')}</p>
    <p><b>Conviction:</b> ${t.ai?.conviction ?? '—'}% · <b>Setup:</b> ${esc(t.ai?.setup || '—')} · <b>Source:</b> ${esc(t.ai?.source || '—')} ${esc(t.ai?.model || '')}</p>
    ${(t.ai_reviews || []).length ? `<div class="ao-reviews">${t.ai_reviews.slice(-4).map(r => `<div class="ao-review"><span class="badge ai-${esc(String(r.action).toLowerCase())}">${esc(r.action)}</span> <small>${esc(r.time)} · ${nf(r.r, 2)}R</small> ${esc(r.reason)}</div>`).join('')}</div>` : '<div class="muted tiny">no AI review yet</div>'}`;
}

/* ── AI decision diary ────────────────────────────────────────── */
function aoRenderDiary(ao) {
  const box = $('#ao-diary'); if (!box) return;
  const list = (ao.decisions || []).slice().reverse();
  if (!list.length) { box.innerHTML = '<div class="empty">No decisions yet — press “Scan now” or start Agent O.</div>'; return; }
  box.innerHTML = list.slice(0, 40).map(d => {
    const cls = AO_SIDE_COLOR[d.decision] || 'wait';
    const statusCls = d.status === 'executed' ? 'ok' : d.status === 'error' ? 'err' : d.status === 'rejected' || d.status === 'skipped' ? 'warn' : '';
    const lvls = d.setup ? `<em>${esc(d.setup)}</em>` : '';
    return `<div class="diary-row ${cls}">
      <div class="diary-top">
        <span class="diary-time">${esc(d.time || '')}</span>
        <span class="badge ${cls}">${esc(d.decision || 'WAIT')}</span>
        <b class="diary-sym">${esc(d.symbol || '')}</b>
        <span class="diary-conv">${d.conviction ? Math.round(d.conviction) + '%' : ''}</span>
        ${lvls}
        <span class="diary-status ${statusCls}">${esc(d.status || '')}</span>
        <span class="diary-src muted tiny">${esc(d.source || '')}${d.model ? ' · ' + esc(d.model) : ''}${d.latency ? ' · ' + nf(d.latency, 1) + 's' : ''}</span>
      </div>
      ${d.analysis ? `<div class="diary-text">${esc(d.analysis)}</div>` : ''}
      ${d.thesis ? `<div class="diary-thesis"><b>Thesis:</b> ${esc(d.thesis)}${d.invalidation ? ` <span class="muted">· invalidation: ${esc(d.invalidation)}</span>` : ''}</div>` : ''}
      ${d.status === 'executed' ? `<div class="diary-plan">${esc(d.volume)} lot @ ${px(d.entry)} · SL ${px(d.sl)} · TP ${px(d.tp)} · ${nf(d.rr, 2)}R · risk ${usd(d.risk_amount || 0)}</div>` : ''}
      ${d.reason && d.status !== 'executed' ? `<div class="diary-reason">${esc(d.reason)}</div>` : ''}
    </div>`;
  }).join('');
}

/* ── market read ──────────────────────────────────────────────── */
function aoRenderMarket(ao) {
  const tb = $('#ao-market tbody'); if (!tb) return;
  const rows = Object.values(ao.market || {}).sort((a, b) => (b.atr_pct || 0) - (a.atr_pct || 0));
  tb.innerHTML = rows.length ? rows.map(m => `
    <tr>
      <td class="sym">${esc(m.symbol)}</td>
      <td>${esc(m.tf || '')}</td>
      <td class="num">${px(m.price)}</td>
      <td class="num">${wlFmt(m.spread, 4)}</td>
      <td class="num">${m.atr_pct !== undefined && m.atr_pct !== null ? nf(m.atr_pct, 3) + '%' : '—'}</td>
      <td>${esc(m.trend || '—')}</td>
      <td class="num">${m.rsi !== null && m.rsi !== undefined ? nf(m.rsi, 1) : '—'}</td>
      <td class="num">${m.adx !== null && m.adx !== undefined ? nf(m.adx, 1) : '—'}</td>
      <td>${m.quant_side ? `<span class="badge ${m.quant_side === 'BUY' ? 'buy' : 'sell'}">${esc(m.quant_side)}</span> ${m.quant_conf || 0}%` : '<span class="muted tiny">—</span>'}</td>
      <td>${m.status === 'ok' ? '<span class="diary-status ok">ready</span>' : `<span class="diary-status warn">${esc(m.status)}</span> <small class="muted">${esc(m.note || '')}</small>`}</td>
    </tr>`).join('') : '<tr><td colspan="10" class="empty">Agent O has not read the market yet</td></tr>';
}

/* ── hydrate config inputs (once per persona change) ──────────── */
function aoHydrate(ao, st) {
  const c = ao.config || {};
  const set = (id, v) => { const el = $(id); if (el && document.activeElement !== el) el.value = v; };
  set('#ao-risk', c.risk_per_trade_pct ?? 0.75);
  set('#ao-conv', c.min_conviction ?? 62);
  set('#ao-maxopen', c.max_open ?? 3);
  set('#ao-maxday', c.max_trades_per_day ?? 25);
  set('#ao-scan-iv', c.scan_interval ?? 20);
  set('#ao-man-iv', c.manage_interval ?? 6);
  set('#ao-model', c.model || '');
  set('#ao-temp', c.temperature ?? 0.3);
  set('#ao-llmcalls', c.max_llm_calls_per_min ?? 10);
  const setSel = (id, v) => { const el = $(id); if (el) el.value = v; };
  setSel('#ao-brain', c.brain || 'llm');
  setSel('#ao-mind', c.mind || 'fast');
  setSel('#ao-paper', c.paper === false ? 'live' : 'paper');
  const mt = $('#ao-mandate'); if (mt && document.activeElement !== mt) mt.value = c.mandate || '';
  const chk = (id, v) => { const el = $(id); if (el) el.checked = !!v; };
  chk('#ao-autoexec', c.auto_execute !== false);
  chk('#ao-review-open', c.review_open_positions !== false);
  chk('#ao-closeinv', c.close_on_invalidation !== false);
}

/* ── actions ──────────────────────────────────────────────────── */
async function aoStart() {
  const r = await api('/api/agent_o/start', {});
  toast(r.ok ? '🧠 Agent O online — ' + (r.message || '') : (r.message || 'could not start'), r.ok ? 'ok' : 'err');
  refresh();
}
async function aoStop() {
  const r = await api('/api/agent_o/stop', {});
  toast(r.message || 'stopping', '');
  refresh();
}
async function aoScanNow() {
  const b = $('#ao-scan'); if (!b) return;
  b.disabled = true; b.textContent = '🧠 reading charts…';
  const r = await api('/api/agent_o/scan', {});
  b.disabled = false; b.textContent = '⤳ Scan now';
  if (r.ok) toast(r.message || 'scan done', 'ok'); else toast(r.message || r.error || 'scan failed', 'err');
  refresh();
}
async function aoSave() {
  const num = id => Number(($(id) || {}).value);
  const patch = {
    agent_o: {
      risk_per_trade_pct: num('#ao-risk'), min_conviction: num('#ao-conv'),
      max_open: num('#ao-maxopen'), max_trades_per_day: num('#ao-maxday'),
      scan_interval: num('#ao-scan-iv'), manage_interval: num('#ao-man-iv'),
      brain: ($('#ao-brain') || {}).value, mind: ($('#ao-mind') || {}).value,
      model: (($('#ao-model') || {}).value || '').trim(),
      temperature: num('#ao-temp'), max_llm_calls_per_min: num('#ao-llmcalls'),
      paper: (($('#ao-paper') || {}).value || 'paper') === 'paper',
      mandate: (($('#ao-mandate') || {}).value || '').trim(),
      auto_execute: !!($('#ao-autoexec') || {}).checked,
      review_open_positions: !!($('#ao-review-open') || {}).checked,
      close_on_invalidation: !!($('#ao-closeinv') || {}).checked,
    },
  };
  const r = await api('/api/settings', patch);
  if (r.ok) { toast('Agent O settings saved', 'ok'); refresh(); }
  else toast(r.error || 'save failed', 'err');
}

document.addEventListener('DOMContentLoaded', () => {
  const on = (id, ev, fn) => { const el = $(id); if (el) el.addEventListener(ev, fn); };
  on('#ao-start', 'click', aoStart);
  on('#ao-stop', 'click', aoStop);
  on('#ao-scan', 'click', aoScanNow);
  on('#ao-save', 'click', aoSave);
  on('#ao-review', 'click', aoReviewNow);
});

async function aoReviewNow() {
  const b = $('#ao-review'); if (!b) return;
  b.disabled = true; b.textContent = '🔍 reviewing…';
  const r = await api('/api/agent_o/review', {});
  b.disabled = false; b.textContent = '🔍 AI review now';
  toast(r.ok ? `AI reviewed ${r.reviews || 0} open trade(s)` : (r.error || 'review failed'), r.ok ? 'ok' : 'err');
  refresh();
}
