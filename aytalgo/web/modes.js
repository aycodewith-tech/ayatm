/* ═══════════════════════════════════════════════════════════════════
   modes.js — AYT ATM 2.3.0 mode UIs

   Three modes, three separate workflows (they used to share one):

     Strategy Mode : a STEP BUILDER. The trader writes the entry sequence
                     themselves — add / edit / delete / reorder steps — plus
                     this mode's own risk block and its own journal.
     Agent Mode    : trader type → interview → curated strategies → pick ONE.
                     That one becomes the hard gate.
     Grind Mode    : a library of 20 strategies. Back-test any of them, then
                     pick the one Grind Mode is allowed to run.

   Every request below hits an endpoint that exists in server.py; nothing here
   invents state.
   ═══════════════════════════════════════════════════════════════════ */
(function () {
  'use strict';

  const q  = (s, r = document) => r.querySelector(s);
  const qa = (s, r = document) => Array.from(r.querySelectorAll(s));
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const num = (v, d = 2) => (v === null || v === undefined || isNaN(v)) ? '—' : Number(v).toFixed(d);
  const money = (v) => (v === null || v === undefined || isNaN(v)) ? '—'
    : (Number(v) >= 0 ? '$' : '−$') + Math.abs(Number(v)).toFixed(2);

  function say(msg, kind = '') {
    if (typeof toast === 'function') { toast(msg, kind); return; }
    if (kind === 'err') console.error(msg); else console.log(msg);
  }

  async function req(path, body) {
    const opt = body === undefined
      ? { cache: 'no-store' }
      : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
    try {
      const r = await fetch(path, opt);
      return await r.json();
    } catch (e) { return { ok: false, error: String(e) }; }
  }

  /* A mode endpoint that fails must SAY so. Before 2.3.1 the refresh functions
     simply returned on !ok, so a stale backend (which 404s the 2.3 endpoints)
     left the whole pane empty and looked like "Strategy Mode has no settings". */
  function failPane(boxSel, st, what) {
    const box = q(boxSel); if (!box) return;
    const err = (st && st.error) ? String(st.error) : 'no response from the backend';
    const stale = /unknown endpoint|404/i.test(err);
    box.innerHTML = `<div class="mode-error">
      <b>⚠ ${esc(what)} could not load.</b>
      <div class="tiny">backend said: <code>${esc(err)}</code></div>
      <div class="tiny">${stale
        ? 'That means the app is running an OLD build in memory. Quit it (Ctrl+C) and start it again with <code>python3 AYT_ATM.py</code> — the launcher retires a stale desk automatically.'
        : 'Reload the page. If it persists, check the terminal running AYT ATM.'}</div>
    </div>`;
  }

  function when(ts) {
    if (!ts) return '';
    try { return new Date(ts * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }); }
    catch (e) { return ''; }
  }

  const RISK_FIELDS = [
    ['risk_per_trade_pct', 'Risk per trade (%)', 0.05],
    ['max_daily_loss_pct', 'Max daily loss (%)', 0.1],
    ['max_drawdown_pct', 'Max drawdown (%)', 0.1],
    ['max_open_trades', 'Max open trades', 1],
    ['max_positions_per_symbol', 'Max positions per symbol', 1],
    ['min_rr', 'Minimum R:R', 0.1],
    ['max_trades_per_day', 'Max trades / day', 1],
    ['max_trades_per_hour', 'Max trades / hour', 1],
    ['cooldown_minutes', 'Cooldown (minutes)', 1],
    ['max_spread_multiple', 'Max spread × ATR', 0.05],
    ['breakeven_at_r', 'Move stop to breakeven at R', 0.1],
  ];

  /* ═══════════════════════════════════════════════════════════════
     1. STRATEGY MODE — the step builder
     ═══════════════════════════════════════════════════════════════ */
  /* dirty     -> steps / strategy settings have unsaved edits
     riskDirty -> the risk block has unsaved edits (saved by its own button) */
  const ST = { state: null, catalog: [], tfs: [], steps: [], risk: {},
               dirty: false, riskDirty: false };

  const catById = (id) => ST.catalog.find(c => c.id === id);
  function catGroups() {
    const g = {};
    ST.catalog.forEach(c => { (g[c.group] = g[c.group] || []).push(c); });
    return g;
  }
  function newStep() {
    const c = catById('engulfing_bull') || ST.catalog[0] || { id: 'engulfing_bull', label: 'Step', params: [] };
    const params = {};
    (c.params || []).forEach(p => { params[p.name] = p.default; });
    return { id: 's' + (ST.steps.length + 1), name: c.label, tf: 'M15', condition: c.id,
             params, max_bars: 6, note: '', enabled: true };
  }
  function stepLabel(st) {
    const c = catById(st.condition);
    let name = st.name || (c && c.label) || st.condition;
    /* A custom step is best identified by the rule itself, so the chain reads
       "Custom: close > ema(20)" unless the trader renamed the step. */
    if (st.condition === 'custom') {
      const expr = String(((st.params || {}).expr) || '').trim();
      if (expr && (!st.name || st.name === (c && c.label))) name = 'Custom: ' + expr;
    }
    return name + ' · ' + (st.tf || '');
  }

  function paramInputs(st) {
    const c = catById(st.condition);
    if (!c) return '';
    return (c.params || []).map(p => {
      const v = (st.params && st.params[p.name] !== undefined) ? st.params[p.name] : p.default;
      /* Free-text parameter — used by the "Custom condition" step, where the
         trader writes the rule (close > ema(20) and rsi(14) < 30). Before
         2.4.0 there was no text branch, so such a param fell through to a
         number input and no rule could ever be typed. */
      if (p.type === 'text') {
        const ml = p.maxlen ? ` maxlength="${Number(p.maxlen)}"` : '';
        return `<div class="field wide"><label>${esc(p.label)}</label>`
          + `<input type="text" data-param="${esc(p.name)}" value="${esc(v ?? '')}"${ml}`
          + ` placeholder="${esc(p.hint || 'e.g. close > ema(20) and rsi(14) < 30')}"`
          + ` spellcheck="false" autocomplete="off" autocapitalize="off"></div>`;
      }
      if (p.type === 'select') {
        const opts = (p.options || []).map(op => {
          const val = Array.isArray(op) ? op[0] : (op.id !== undefined ? op.id : op);
          const lab = Array.isArray(op) ? op[1] : (op.label !== undefined ? op.label : op);
          return `<option value="${esc(val)}"${String(val) === String(v) ? ' selected' : ''}>${esc(lab)}</option>`;
        }).join('');
        return `<div class="field"><label>${esc(p.label)}</label><select data-param="${esc(p.name)}">${opts}</select></div>`;
      }
      if (p.type === 'multi') {
        const val = Array.isArray(v) ? v.join(', ') : String(v ?? '');
        return `<div class="field"><label>${esc(p.label)}</label><input data-param="${esc(p.name)}" value="${esc(val)}" placeholder="comma separated"></div>`;
      }
      const step = p.type === 'float' ? '0.05' : '1';
      const extra = `${p.min !== undefined && p.min !== null ? ` min="${p.min}"` : ''}${p.max !== undefined && p.max !== null ? ` max="${p.max}"` : ''}`;
      return `<div class="field"><label>${esc(p.label)}</label><input type="number" step="${step}"${extra} data-param="${esc(p.name)}" value="${v === null || v === undefined ? '' : esc(v)}"></div>`;
    }).join('');
  }

  function stepCard(st, i) {
    const groups = catGroups();
    const condOpts = Object.keys(groups).map(g =>
      `<optgroup label="${esc(g)}">` +
      groups[g].map(c => `<option value="${esc(c.id)}"${c.id === st.condition ? ' selected' : ''}>${esc(c.label)}</option>`).join('') +
      `</optgroup>`).join('');
    const tfOpts = ST.tfs.map(t => `<option${t === st.tf ? ' selected' : ''}>${esc(t)}</option>`).join('');
    const help = (catById(st.condition) || {}).help || '';
    return `<div class="step-card${st.enabled === false ? ' off' : ''}" data-i="${i}">
      <div class="step-head">
        <span class="step-n">${i + 1}</span>
        <input class="step-name" data-k="name" value="${esc(st.name)}" placeholder="Step name">
        <label class="switch-row inline" title="Disable this step without deleting it"><input type="checkbox" data-k="enabled"${st.enabled === false ? '' : ' checked'}><span class="switch"></span><span class="tiny">on</span></label>
        <button class="btn tiny ghost" data-act="up" title="Move up">↑</button>
        <button class="btn tiny ghost" data-act="down" title="Move down">↓</button>
        <button class="btn tiny danger" data-act="del" title="Delete this step">✕</button>
      </div>
      <div class="step-grid">
        <div class="field"><label>Timeframe</label><select data-k="tf">${tfOpts}</select></div>
        <div class="field"><label>Condition</label><select data-k="condition">${condOpts}</select></div>
        ${paramInputs(st)}
        <div class="field"><label>Within (bars · 0 = no limit)</label><input type="number" min="0" step="1" data-k="max_bars" value="${Number(st.max_bars) || 0}"></div>
        <div class="field wide"><label>Note (for you only)</label><input data-k="note" value="${esc(st.note || '')}" placeholder="why this step matters"></div>
      </div>
      ${help ? `<div class="muted tiny step-help">${esc(help)}</div>` : ''}
    </div>`;
  }

  function syncChain() {
    const chain = q('#strat-chain'); if (!chain) return;
    const live = ST.steps.filter(s => s.enabled !== false);
    chain.innerHTML = live.length
      ? live.map((s, i) => `<span class="chain-node"><b>${i + 1}</b> ${esc(stepLabel(s))}</span>`)
            .join('<span class="chain-arrow">→</span>')
      : '<span class="muted tiny">no enabled steps</span>';
    const ready = q('#strat-ready');
    if (ready) ready.textContent = live.length
      ? `${live.length} active step(s)` : '⚠ no active step — Strategy Mode will not trade';

    /* A custom rule has no built-in side (just like Doji, Inside bar, ADX…),
       so when it is the LAST step and Direction is "Both ways" the signal side
       falls back to SHORT. Say so plainly instead of letting it surprise you. */
    const dirSel = q('#strat-meta-form [data-pbk="direction"]');
    const dir = (dirSel && dirSel.value) || ((ST.state && ST.state.playbook) || {}).direction || 'BOTH';
    const customLast = live.length && live[live.length - 1].condition === 'custom';
    const warn = q('#strat-custom-dir-warn');
    if (warn) warn.textContent = (customLast && dir === 'BOTH')
      ? '⚠ Your last step is a custom rule and Direction is "Both ways". A custom rule cannot pick a side, '
        + 'so the desk would default to SHORT — set Direction to Long only / Short only, or let an earlier step define it.'
      : '';
  }

  function renderSteps() {
    const box = q('#strat-steps'); if (!box) return;
    box.innerHTML = ST.steps.map(stepCard).join('');
    const empty = q('#strat-steps-empty');
    if (empty) empty.style.display = ST.steps.length ? 'none' : '';
    bindSteps();
    syncChain();
  }

  function bindSteps() {
    qa('#strat-steps .step-card').forEach(card => {
      const i = Number(card.dataset.i);
      const st = ST.steps[i];
      if (!st) return;

      /* Both events are wired: a text field only fires `input`, while a
         <select> (timeframe, condition, dropdown params) is guaranteed to fire
         `change` — listening to just one of them silently dropped the pick. */
      const sync = (ev) => {
        const t = ev.target;
        ST.dirty = true;
        if (t.dataset.k) {
          if (t.type === 'checkbox') st[t.dataset.k] = t.checked;
          else if (t.dataset.k === 'max_bars') st[t.dataset.k] = Number(t.value) || 0;
          else st[t.dataset.k] = t.value;
        } else if (t.dataset.param) {
          st.params[t.dataset.param] = t.type === 'number' ? Number(t.value) : t.value;
        }
        syncChain();
      };
      card.addEventListener('input', sync);
      card.addEventListener('change', (ev) => {
        if (ev.target && ev.target.dataset && ev.target.dataset.k === 'condition') return;  // has its own handler
        sync(ev);
      });

      const cond = card.querySelector('[data-k="condition"]');
      if (cond) cond.addEventListener('change', () => {
        ST.dirty = true;
        st.condition = cond.value;
        const c = catById(st.condition);
        st.params = {};
        (c && c.params || []).forEach(p => { st.params[p.name] = p.default; });
        st.name = (c && c.label) || st.name;
        renderSteps();
        if (st.condition === 'custom') {
          const box = qa('#strat-steps .step-card')[i];
          const inp = box && box.querySelector('[data-param="expr"]');
          if (inp) inp.focus();
        }
      });

      card.addEventListener('click', (ev) => {
        const act = ev.target && ev.target.dataset && ev.target.dataset.act;
        if (!act) return;
        ST.dirty = true;
        if (act === 'del') { ST.steps.splice(i, 1); renderSteps(); }
        if (act === 'up' && i > 0) { [ST.steps[i - 1], ST.steps[i]] = [ST.steps[i], ST.steps[i - 1]]; renderSteps(); }
        if (act === 'down' && i < ST.steps.length - 1) { [ST.steps[i + 1], ST.steps[i]] = [ST.steps[i], ST.steps[i + 1]]; renderSteps(); }
      });
    });
  }

  /* Playbook-level settings (added 2.3.1 — they existed in the backend but had
     no UI, so the trader could not set the timeframe, direction or stop-loss). */
  const SL_MODES = [['atr', 'ATR multiple'], ['structure', 'Structure (swing)'], ['percent', '% of price']];

  function renderMeta() {
    const box = q('#strat-meta-form'); if (!box || !ST.state) return;
    const pb = ST.state.playbook || {};
    const tfs = ST.tfs && ST.tfs.length ? ST.tfs : ['M1', 'M5', 'M15', 'M30', 'H1', 'H4', 'D1'];
    const etf = pb.entry_tf || (ST.steps.length ? ST.steps[ST.steps.length - 1].tf : 'M15');
    const sl = pb.sl || { mode: 'atr', value: 1.5 };
    box.innerHTML = `
      <div class="field"><label>Strategy name</label>
        <input data-pbk="name" value="${esc(pb.name || '')}" placeholder="My strategy"></div>
      <div class="field"><label>Entry timeframe</label>
        <select data-pbk="entry_tf">${tfs.map(t => `<option${t === etf ? ' selected' : ''}>${esc(t)}</option>`).join('')}</select></div>
      <div class="field"><label>Direction</label>
        <select data-pbk="direction">${[['BOTH', 'Both ways'], ['BUY', 'Long only'], ['SELL', 'Short only']]
          .map(([v, l]) => `<option value="${v}"${(pb.direction || 'BOTH') === v ? ' selected' : ''}>${l}</option>`).join('')}</select></div>
      <div class="field"><label>Stop-loss mode</label>
        <select data-pbk="sl_mode">${SL_MODES.map(([v, l]) =>
          `<option value="${v}"${(sl.mode || 'atr') === v ? ' selected' : ''}>${esc(l)}</option>`).join('')}</select></div>
      <div class="field"><label>Stop-loss value</label>
        <input type="number" step="0.05" min="0.05" data-pbk="sl_value" value="${esc(sl.value ?? 1.5)}"></div>
      <div class="field"><label>Step expires after (bars · 0 = never)</label>
        <input type="number" step="1" min="0" data-pbk="step_expiry_bars" value="${Number(pb.step_expiry_bars ?? 12)}"></div>
      <div class="field"><label>Whole sequence expires after (minutes · 0 = never)</label>
        <input type="number" step="5" min="0" data-pbk="sequence_timeout_min" value="${Number(pb.sequence_timeout_min ?? 240)}"></div>
      <div class="field"><label>If the sequence breaks</label>
        <select data-pbk="invalidate_break">
          <option value="1"${pb.invalidate_break === false ? '' : ' selected'}>Cancel the setup</option>
          <option value="0"${pb.invalidate_break === false ? ' selected' : ''}>Keep waiting</option>
        </select></div>`;
    const st = q('#strat-meta-state');
    if (st) st.textContent = `${pb.entry_tf || '—'} · ${pb.direction || 'BOTH'} · SL ${(sl.mode || 'atr')} ${sl.value}`;
  }

  function readMeta() {
    const v = (k) => { const el = q(`#strat-meta-form [data-pbk="${k}"]`); return el ? el.value : undefined; };
    return {
      name: String(v('name') || 'My strategy').slice(0, 120),
      entry_tf: String(v('entry_tf') || '').toUpperCase(),
      direction: String(v('direction') || 'BOTH').toUpperCase(),
      sl: { mode: String(v('sl_mode') || 'atr'), value: Number(v('sl_value') || 1.5) },
      step_expiry_bars: Number(v('step_expiry_bars') || 0),
      sequence_timeout_min: Number(v('sequence_timeout_min') || 0),
      invalidate_break: String(v('invalidate_break') === '0' ? '0' : '1') === '1',
    };
  }

  function renderRiskForm(boxSel, risk, saveId) {
    const box = q(boxSel); if (!box) return;
    box.innerHTML = RISK_FIELDS.map(([k, lab, step]) =>
      `<div class="field"><label>${esc(lab)}</label><input type="number" step="${step}" data-risk="${k}" value="${risk && risk[k] !== undefined ? esc(risk[k]) : ''}"></div>`
    ).join('');
  }
  function readRiskForm(boxSel) {
    const out = {};
    qa(boxSel + ' [data-risk]').forEach(inp => { out[inp.dataset.risk] = Number(inp.value); });
    return out;
  }

  function renderTraces() {
    const box = q('#strat-traces'); if (!box) return;
    const rows = (ST.state && ST.state.traces) || [];
    const empty = q('#strat-traces-empty');
    if (empty) empty.style.display = rows.length ? 'none' : '';
    box.innerHTML = rows.map(t => {
      const badge = t.status === 'complete' ? 'ok' : (t.status === 'error' ? 'err' : 'warn');
      return `<div class="list-row">
        <span class="pill ${badge}">${esc(t.status || '—')}</span>
        <b>${esc(t.symbol || '')}</b>
        <span class="muted tiny">step ${esc(t.step ?? 0)}/${esc(t.steps_total ?? 0)}${t.step_name ? ' · ' + esc(t.step_name) : ''}${t.detail ? ' · ' + esc(String(t.detail).slice(0, 70)) : ''}</span>
      </div>`;
    }).join('');
  }

  function renderJournal(boxSel, emptySel, rows) {
    const box = q(boxSel); if (!box) return;
    const empty = q(emptySel);
    if (empty) empty.style.display = (rows && rows.length) ? 'none' : '';
    box.innerHTML = (rows || []).slice().reverse().map(r => {
      const parts = Object.keys(r)
        .filter(k => !['ts', 'time', 'event'].includes(k))
        .map(k => `${k}: ${typeof r[k] === 'object' ? JSON.stringify(r[k]) : r[k]}`);
      return `<div class="list-row">
        <span class="muted tiny">${esc(r.time ? String(r.time).slice(11, 19) : when(r.ts))}</span>
        <span class="pill">${esc(r.event || '')}</span>
        <span class="tiny">${esc(parts.join(' · ').slice(0, 160))}</span>
      </div>`;
    }).join('');
  }

  async function refreshStrategy() {
    if (!q('#pane-strategy')) return;
    const st = await req('/api/strategy/state');
    if (!st || !st.ok) { failPane('#strat-steps', st, 'Strategy Mode'); return; }
    ST.state = st;
    ST.catalog = st.catalog || [];
    ST.tfs = st.timeframes || [];
    ST.risk = st.risk || {};
    /* Unsaved edits win — per form. Every refresh (nav click, or the one that
       follows saving the risk block) re-reads the playbook from disk. Before
       2.3.2 that silently discarded steps the trader had just added; it did the
       same to a half-typed strategy name / direction because only the step
       cards set ST.dirty. Hence two flags:
           ST.dirty     -> steps + strategy settings (the two buttons save it)
           ST.riskDirty -> the risk block (its own Save button saves it)
       A save of one must never wipe the other. */
    if (!ST.dirty) {
      ST.steps = ((st.playbook || {}).steps || []).map(s => JSON.parse(JSON.stringify(s)));
      renderSteps();
      renderMeta();
    }
    if (!ST.riskDirty) renderRiskForm('#strat-risk-form', ST.risk);
    renderTraces();
    renderJournal('#strat-journal', '#strat-journal-empty', st.journal || []);
    if (st.ready && st.ready.message) { const r = q('#strat-ready'); if (r && !ST.steps.length) r.textContent = '⚠ ' + st.ready.message; }
  }

  async function saveStrategy() {
    if (!ST.state) return;
    const pb = Object.assign({}, ST.state.playbook, readMeta(), { steps: ST.steps });
    pb.id = undefined;
    const before = q('#strat-save'); if (before) { before.disabled = true; before.textContent = 'saving…'; }
    const r = await req('/api/strategy/save', { playbook: pb });
    if (before) { before.disabled = false; before.textContent = '💾 Save strategy'; }
    if (r && r.ok) { ST.dirty = false; say('Strategy saved — ' + (r.ready ? r.ready.steps : ST.steps.length) + ' active step(s)', 'ok'); await refreshStrategy(); }
    else say('Could not save: ' + (r.error || 'unknown'), 'err');
  }

  async function saveStrategyRisk() {
    const risk = readRiskForm('#strat-risk-form');
    const r = await req('/api/strategy/save', { risk });
    if (r && r.ok) { ST.risk = r.risk || risk; ST.riskDirty = false; say('Strategy Mode risk saved', 'ok'); await refreshStrategy(); }
    else say('Could not save risk: ' + (r.error || 'unknown'), 'err');
  }

  function bindStrategy() {
    const add = q('#strat-add');
    if (add) add.addEventListener('click', () => { ST.steps.push(newStep()); ST.dirty = true; renderSteps(); });
    const save = q('#strat-save');
    if (save) save.addEventListener('click', saveStrategy);
    const rs = q('#strat-risk-save');
    if (rs) rs.addEventListener('click', saveStrategyRisk);
    const ms = q('#strat-meta-save');
    if (ms) ms.addEventListener('click', saveStrategy);

    /* Both containers stay put while their innerHTML is re-rendered, so the
       listeners survive. Without these, typing a name/timeframe and then
       pressing any other button reverted the field to the value on disk. */
    const mf = q('#strat-meta-form');
    if (mf) {
      const markMeta = () => { ST.dirty = true; syncChain(); };
      mf.addEventListener('input', markMeta);
      mf.addEventListener('change', markMeta);
    }
    const rf = q('#strat-risk-form');
    if (rf) {
      const markRisk = () => { ST.riskDirty = true; };
      rf.addEventListener('input', markRisk);
      rf.addEventListener('change', markRisk);
    }
  }

  /* ═══════════════════════════════════════════════════════════════
     2. AGENT MODE — trader type → interview → curated → pick ONE
     ═══════════════════════════════════════════════════════════════ */
  const AM = { state: null, answers: {}, candidates: [] };

  function renderAmTypes() {
    const box = q('#am-types'); if (!box || !AM.state) return;
    const cur = AM.state.persona;
    box.innerHTML = (AM.state.trader_types || []).map(t => `
      <button class="am-type${t.key === cur ? ' on' : ''}" data-persona="${esc(t.key)}">
        <span class="am-type-ico">${esc(t.icon)}</span>
        <span class="am-type-name">${esc(t.label)}</span>
        <span class="am-type-tag">${esc(t.tagline)}</span>
        <span class="am-type-meta">${esc(t.entry_tf)} entry · min ${esc(t.min_rr)}R · max ${esc(t.max_open)} open</span>
      </button>`).join('');
    qa('#am-types .am-type').forEach(b => b.addEventListener('click', async () => {
      const r = await req('/api/agentmode/persona', { persona: b.dataset.persona });
      if (r && r.ok) { AM.state = r; AM.answers = {}; AM.candidates = []; renderAgent(); say('Trader type: ' + (r.persona_label || b.dataset.persona), 'ok'); }
      else say('Could not set trader type: ' + (r.error || 'unknown'), 'err');
    }));
  }

  function renderAmQuestions() {
    const box = q('#am-questions'); if (!box || !AM.state) return;
    const qs = AM.state.questions || [];
    if (!qs.length) { box.innerHTML = '<div class="muted tiny">Choose a trader type first.</div>'; return; }
    box.innerHTML = qs.map(qu => {
      const cur = AM.answers[qu.id] !== undefined ? AM.answers[qu.id] : (AM.state.answers || {})[qu.id];
      const opts = (qu.options || []).map(o =>
        `<option value="${esc(o.id)}"${String(o.id) === String(cur) ? ' selected' : ''}>${esc(o.label)}</option>`).join('');
      return `<div class="field">
        <label>${esc(qu.label)}</label>
        <select data-answer="${esc(qu.id)}">${opts}</select>
        ${qu.help ? `<span class="muted tiny">${esc(qu.help)}</span>` : ''}
      </div>`;
    }).join('');
    qa('#am-questions [data-answer]').forEach(sel => {
      sel.addEventListener('change', () => { AM.answers[sel.dataset.answer] = sel.value; });
      if (AM.answers[sel.dataset.answer] === undefined) AM.answers[sel.dataset.answer] = sel.value;
    });
    const meta = q('#am-q-meta');
    if (meta) meta.textContent = `· ${qs.length} questions for a ${AM.state.persona_label || AM.state.persona}`;
  }

  function renderAmCands() {
    const box = q('#am-cands'); if (!box) return;
    const empty = q('#am-cands-empty');
    const cands = AM.state ? (AM.state.candidates || []) : [];
    if (empty) empty.style.display = cands.length ? 'none' : '';
    const sel = (AM.state && AM.state.selected_id) || '';
    box.innerHTML = cands.map(c => `
      <div class="cand-card${c.id === sel ? ' on' : ''}">
        <div class="cand-head">
          <span class="cand-rank">#${esc(c.rank)}</span>
          <b>${esc(c.name)}</b>
          <span class="pill ${c.side === 'short' ? 'warn' : 'on'}">${esc((c.playbook || {}).direction || (c.side === 'short' ? 'SELL' : 'BUY'))}</span>
          <span class="muted tiny">${esc(c.entry_tf)} entry</span>
          <span class="pill" title="deterministic fit score of your answers against this template">fit ${esc(c.match_score)}</span>
        </div>
        <div class="muted tiny">${esc(c.summary || '')}</div>
        <ol class="cand-steps">${(c.steps_preview || []).map(s => `<li>${esc(s)}</li>`).join('')}</ol>
        <div class="cand-foot">
          <span class="muted tiny">risk ${esc((c.risk || {}).risk_per_trade_pct)}% · ${esc((c.risk || {}).max_trades_per_day)} trades/day · min ${esc((c.risk || {}).min_rr)}R</span>
          <button class="btn ${c.id === sel ? '' : 'primary'} tiny" data-pick="${esc(c.id)}">${c.id === sel ? '✓ selected' : 'Use this strategy'}</button>
        </div>
        ${(c.why || []).length ? `<div class="muted tiny">why: ${esc((c.why || []).join(' · '))}</div>` : ''}
      </div>`).join('');
    qa('#am-cands [data-pick]').forEach(b => b.addEventListener('click', async () => {
      b.disabled = true;
      const r = await req('/api/agentmode/select', { strategy_id: b.dataset.pick });
      b.disabled = false;
      if (r && r.ok) { say(r.message || 'Strategy locked in', 'ok'); await refreshAgent(); }
      else say('Could not select: ' + (r.message || r.error || 'unknown'), 'err');
    }));
    const meta = q('#am-pick-meta');
    if (meta) meta.textContent = cands.length ? `· ${cands.length} candidates, ranked by fit` : '';
  }

  function renderAmRisk() {
    const box = q('#am-risk'); if (!box || !AM.state) return;
    const r = AM.state.risk || {};
    const rows = RISK_FIELDS.map(([k, lab]) => [lab, r[k] === undefined ? '—' : r[k]]);
    box.innerHTML = rows.map(([k, v]) =>
      `<div class="rune"><span>${esc(k)}</span><span>${esc(v)}</span></div>`).join('');
    const meta = q('#am-risk-meta');
    if (meta) {
      const s = AM.state.selected || {};
      meta.textContent = AM.state.selected_id
        ? `· locked to "${s.name || AM.state.selected_id}"`
        : '· no strategy locked in yet';
    }
  }

  function renderAgent() {
    if (!q('#pane-agento')) return;
    renderAmTypes();
    renderAmQuestions();
    renderAmCands();
    renderAmRisk();
    const cm = q('#am-curate-meta');
    if (cm && AM.state) {
      const st = AM.state.selected_id ? `locked: ${(AM.state.selected || {}).name || AM.state.selected_id}`
        : (AM.state.interview_done ? 'strategies curated — pick one' : 'not curated yet');
      cm.textContent = st;
    }
  }

  async function refreshAgent() {
    if (!q('#pane-agento')) return;
    const st = await req('/api/agentmode/state');
    if (!st || !st.ok) { failPane('#am-types', st, 'Agent Mode'); return; }
    AM.state = st;
    if (!Object.keys(AM.answers).length) AM.answers = Object.assign({}, st.answers || {});
    renderAgent();
  }

  async function curate() {
    if (!AM.state) return;
    const btn = q('#am-curate');
    if (btn) { btn.disabled = true; btn.textContent = 'curating…'; }
    const answers = Object.assign({}, AM.answers);
    qa('#am-questions [data-answer]').forEach(sel => { answers[sel.dataset.answer] = sel.value; });
    const r = await req('/api/agentmode/curate', { persona: AM.state.persona, answers });
    if (btn) { btn.disabled = false; btn.textContent = '✨ Curate my strategies'; }
    if (r && r.ok) {
      say(`Curated ${r.candidates ? r.candidates.length : 0} strategies — pick one to run`, 'ok');
      await refreshAgent();
    } else say('Could not curate: ' + (r.error || r.message || 'unknown'), 'err');
  }

  function bindAgent() {
    const b = q('#am-curate');
    if (b) b.addEventListener('click', curate);
  }

  /* ═══════════════════════════════════════════════════════════════
     3. GRIND MODE — 20 strategies, back-test, then pick one
     ═══════════════════════════════════════════════════════════════ */
  const GR = { state: null, busy: {} };

  function btCell(bt) {
    if (!bt || !bt.trades && bt.trades !== 0) return '<span class="muted tiny">not back-tested yet</span>';
    if (bt.trades === 0) return '<span class="muted tiny">back-tested · 0 trades on this data</span>';
    const good = Number(bt.net_pnl) > 0;
    return `<span class="pill ${good ? 'on' : 'off'}">${esc(bt.trades)} trades</span>
      <span class="pill">WR ${esc(bt.win_rate)}%</span>
      <span class="pill">PF ${esc(num(bt.profit_factor, 2))}</span>
      <span class="pill ${good ? 'on' : 'off'}">${esc(bt.return_pct > 0 ? '+' : '')}${esc(num(bt.return_pct, 1))}%</span>
      <span class="muted tiny">DD ${esc(num(bt.max_drawdown_pct, 1))}% · ${esc(bt.symbol || '')}</span>`;
  }

  function renderGrindGrid() {
    const box = q('#gr-grid'); if (!box || !GR.state) return;
    const needle = (q('#gr-search') && q('#gr-search').value || '').trim().toLowerCase();
    const rows = (GR.state.strategies || []).filter(s => {
      if (!needle) return true;
      return (s.name + ' ' + s.blurb + ' ' + (s.tags || []).join(' ') + ' ' + s.id).toLowerCase().includes(needle);
    });
    const meta = q('#gr-meta');
    if (meta) {
      const sel = GR.state.selected || {};
      meta.textContent = `${rows.length}/${(GR.state.strategies || []).length} strategies`
        + (sel.id ? ` · selected: "${sel.name}"` : ' · none selected');
    }
    box.innerHTML = rows.map(s => `
      <div class="gr-card${s.selected ? ' on' : ''}">
        <div class="gr-head">
          <b>${esc(s.name)}</b>
          <span class="pill">${esc(s.entry_tf)}</span>
          ${s.tp_rr ? `<span class="pill" title="target in R">${esc(s.tp_rr)}R</span>` : ''}
          <span class="muted tiny">${esc(s.step_count)} steps · ${esc(s.speed)}</span>
          ${s.selected ? '<span class="pill on">✓ SELECTED</span>' : ''}
        </div>
        <div class="muted tiny">${esc(s.blurb)}</div>
        <ol class="cand-steps">${(s.steps_preview || []).map(x => `<li>${esc(x)}</li>`).join('')}</ol>
        <div class="gr-tags">${(s.tags || []).map(t => `<span class="tag">${esc(t)}</span>`).join('')}</div>
        <div class="gr-bt">${btCell(s.backtest)}</div>
        <div class="row">
          <button class="btn tiny" data-bt="${esc(s.id)}" ${GR.busy[s.id] ? 'disabled' : ''}>${GR.busy[s.id] ? 'back-testing…' : '🧪 Back-test'}</button>
          <button class="btn ${s.selected ? '' : 'primary'} tiny" data-gr-pick="${esc(s.id)}">${s.selected ? '✓ selected' : 'Use this strategy'}</button>
        </div>
      </div>`).join('') || '<div class="empty">No strategy matches that filter.</div>';

    qa('#gr-grid [data-bt]').forEach(b => b.addEventListener('click', () => runGrindBacktest(b.dataset.bt)));
    qa('#gr-grid [data-gr-pick]').forEach(b => b.addEventListener('click', async () => {
      b.disabled = true;
      const r = await req('/api/grind/select', { strategy_id: b.dataset.grPick });
      b.disabled = false;
      if (r && r.ok) { say(r.message || 'Grind strategy selected', 'ok'); await refreshGrind(); }
      else say('Could not select: ' + (r.message || r.error || 'unknown'), 'err');
    }));
  }

  async function runGrindBacktest(id) {
    if (GR.busy[id]) return;
    GR.busy[id] = true; renderGrindGrid();
    say('Back-testing… this pulls real candles from your broker, give it a moment.');
    const r = await req('/api/grind/backtest', { strategy_id: id, bars: 800 });
    delete GR.busy[id];
    if (r && r.ok) {
      say(`Backtest done — ${r.trades} trades · WR ${r.win_rate}% · PF ${r.profit_factor} · ${r.return_pct > 0 ? '+' : ''}${Number(r.return_pct).toFixed(1)}%`, 'ok');
    } else {
      say('Back-test failed: ' + (r.error || 'unknown'), 'err');
    }
    await refreshGrind();
  }

  async function refreshGrind() {
    if (!q('#pane-grind')) return;
    const st = await req('/api/grind/state');
    if (!st || !st.ok) { failPane('#gr-grid', st, 'Grind Mode'); return; }
    GR.state = st;
    renderGrindGrid();
  }

  function bindGrind() {
    const s = q('#gr-search');
    if (s) s.addEventListener('input', renderGrindGrid);
  }

  /* ═══════════════════════════════════════════════════════════════
     4. MetaTrader 5 terminal detection
     ═══════════════════════════════════════════════════════════════ */
  async function detectMt5() {
    const out = q('#mt5-detect-out');
    const btn = q('#btn-mt5-detect');
    if (btn) { btn.disabled = true; btn.textContent = '🔍 searching…'; }
    const r = await req('/api/mt5/detect');
    if (btn) { btn.disabled = false; btn.textContent = '🔍 Detect MetaTrader 5'; }
    if (!out) return;
    if (!r || !r.ok) { out.textContent = 'detection failed: ' + ((r && r.error) || 'unknown'); return; }
    if (!r.count) {
      out.innerHTML = `<span class="pill off">none found</span> ${esc(r.hint || '')}`;
      return;
    }
    out.innerHTML = `<span class="pill on">${esc(r.count)} terminal(s) found</span> ` +
      (r.terminals || []).map(t =>
        `<div class="mt5-row"><b>${esc(t.path)}</b><span class="muted tiny">${esc(t.exe)} · ${esc(t.sources.join(', '))}</span></div>`).join('') +
      (r.best ? `<div class="muted tiny">best: ${esc(r.best)}</div>` : '');
  }

  async function useDetectedMt5() {
    const out = q('#mt5-detect-out');
    const r = await req('/api/mt5/autodetect', { reconnect: false });
    if (r && r.ok) {
      say('Terminal path saved: ' + r.terminal_path, 'ok');
      if (out) out.insertAdjacentHTML('beforeend', `<div class="muted tiny">saved as active path: ${esc(r.terminal_path)}</div>`);
    } else {
      say('Could not save: ' + (r.error || r.message || 'unknown'), 'err');
    }
  }

  function bindMt5() {
    const d = q('#btn-mt5-detect');
    if (d) d.addEventListener('click', detectMt5);
    const u = q('#btn-mt5-use');
    if (u) u.addEventListener('click', useDetectedMt5);
  }

  /* ═══════════════════════════════════════════════════════════════
     wiring
     ═══════════════════════════════════════════════════════════════ */
  function refreshAll() {
    refreshStrategy();
    refreshAgent();
    refreshGrind();
  }

  function boot() {
    bindStrategy();
    bindAgent();
    bindGrind();
    bindMt5();
    refreshAll();
    // refresh the pane you are looking at when the nav is used
    document.addEventListener('click', (ev) => {
      const nav = ev.target && ev.target.closest && ev.target.closest('.nav-item');
      if (!nav) return;
      const p = nav.dataset.pane;
      setTimeout(() => {
        if (p === 'strategy') refreshStrategy();
        else if (p === 'agento') refreshAgent();
        else if (p === 'grind') refreshGrind();
      }, 40);
    });
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();

  window.AYTModes = { refreshAll, refreshStrategy, refreshAgent, refreshGrind };
})();
