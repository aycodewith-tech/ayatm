/* ═══════════════════════════════════════════════════════════════════
   tokens.js — the TOKEN VAULT pane (AYT ATM 2.1.0)

   Everything the LLM burns is metered on the server (aytalgo/tokens.py):
   tokens in/out, $ cost, burn rate, budgets.  This file renders it and
   lets the user pick a consumption profile (low / medium / high / custom),
   set the budget, price models and project the bill with the calculator.
   ═══════════════════════════════════════════════════════════════════ */
const TV = { data: null, calc: null, busy: false, calcTimer: null, loadedAt: 0 };

/* ── formatting helpers ───────────────────────────────────────── */
function tvTok(v) {
  if (v === null || v === undefined || isNaN(v)) return '—';
  const n = Number(v);
  if (Math.abs(n) >= 1e9) return (n / 1e9).toFixed(2) + 'B';
  if (Math.abs(n) >= 1e6) return (n / 1e6).toFixed(2) + 'M';
  if (Math.abs(n) >= 1e4) return (n / 1e3).toFixed(1) + 'k';
  if (Math.abs(n) >= 1e3) return (n / 1e3).toFixed(2) + 'k';
  return String(Math.round(n));
}
function tvUsd(v) {
  if (v === null || v === undefined || isNaN(v)) return '—';
  const n = Number(v);
  if (n === 0) return '$0.00';
  if (Math.abs(n) >= 100) return '$' + n.toFixed(2);
  if (Math.abs(n) >= 1) return '$' + n.toFixed(2);
  if (Math.abs(n) >= 0.01) return '$' + n.toFixed(3);
  return '$' + n.toFixed(5);
}
const TV_KIND_ICON = { decision: '🧠', review: '🔍', research: '🔭', strategy: '🎯', test: '🔌', other: '•' };

/* ── hook into the app.js render loop (agent_o.js already owns the hook) ── */
(function () {
  const prev = window.AYT_AFTER_RENDER;
  window.AYT_AFTER_RENDER = function (st) {
    if (typeof prev === 'function') { try { prev(st); } catch (e) { console.warn(e); } }
    try { tvOnState(st); } catch (e) { console.warn('tv', e); }
  };
})();

function tvOnState(st) {
  const tv = st.token_vault;
  if (tv && tv.ok) {
    tvLive(st);
    if (!TV.data) tvLoad();
  }
  if (S.pane === 'tokens' && !TV.data) tvLoad();
}

/* ═══════════════════════════════════════════════════════════════
   LIVE PART — gauges / burn chart / breakdown tables (every state push)
   ═══════════════════════════════════════════════════════════════ */
function tvLive(st) {
  const tv = st.token_vault || {}; const s = tv.status || {}; const sm = tv.summary || {};
  if (!s.today) return;
  const today = s.today || {}, month = s.month || {};

  /* Agent O hero badge */
  const tb = $('#ao-token-badge');
  if (tb) {
    tb.textContent = `🪙 ${tvTok(today.total_tokens)} tok · ${tvUsd(today.cost_usd)} today`;
    tb.title = `Token Vault · profile ${s.label || s.profile} · ${s.used_pct}% of budget used · ${s.calls_today || today.calls} calls today`;
    tb.className = 'ao-badge ' + (s.state === 'hit' ? 'live' : 'alt');
  }

  /* hero badges */
  const pb = $('#tv-profile-badge');
  if (pb) pb.innerHTML = `${esc(s.icon || '🪙')} ${esc(s.label || s.profile)} <span class="muted tiny">· ${esc(s.profile)}</span>`;
  const sb = $('#tv-state-badge');
  if (sb) {
    const stt = s.state || 'ok';
    sb.textContent = stt === 'hit' ? `⛔ budget reached · ${s.on_limit_label || ''}`
      : stt === 'warn' ? `⚠ ${s.used_pct}% of budget used` : `✓ within budget · ${s.used_pct}%`;
    sb.className = 'ao-badge ' + (stt === 'hit' ? 'live' : 'alt');
    sb.style.color = stt === 'warn' ? '#fcd34d' : '';
  }
  const sub = $('#tv-sub');
  if (sub) sub.textContent = `${tvTok(today.total_tokens)} tokens · ${tvUsd(today.cost_usd)} today · ` +
    `${today.calls} calls · burn ${tvTok(s.burn_tokens_per_min)} tok/min · profile ${s.label || s.profile}`;

  /* gauge 1 — tokens today */
  const tokEl = $('#tv-tok-today'); if (tokEl) tokEl.textContent = tvTok(today.total_tokens);
  const tbar = $('#tv-tok-bar'); if (tbar) tbar.style.width = Math.min(100, s.pct_tokens || 0) + '%';
  const tsub = $('#tv-tok-sub');
  if (tsub) tsub.textContent = s.budget_tokens ? `${s.pct_tokens}% of ${tvTok(s.budget_tokens)} daily budget` : 'no token cap set';

  /* gauge 2 — spend today */
  const usdEl = $('#tv-usd-today');
  if (usdEl) { usdEl.textContent = tvUsd(today.cost_usd); usdEl.className = 'stat-val'; }
  const ubar = $('#tv-usd-bar'); if (ubar) ubar.style.width = Math.min(100, s.pct_usd || 0) + '%';
  const usub = $('#tv-usd-sub');
  if (usub) {
    const m = s.budget_month_usd ? ` · month ${tvUsd(month.cost_usd)} of $${nf(s.budget_month_usd, 0)} (${s.pct_month}%)` : '';
    usub.textContent = (s.budget_usd ? `${s.pct_usd}% of $${nf(s.budget_usd, 2)} daily` : 'no $ cap set') + m;
  }

  /* gauge 3 — burn rate */
  const burnEl = $('#tv-burn');
  if (burnEl) burnEl.textContent = tvTok(s.burn_tokens_per_min) + '/min';
  const bsub = $('#tv-burn-sub');
  if (bsub) {
    const bits = [`${tvUsd(s.burn_usd_per_hour)}/h`];
    if (s.eta_minutes !== null && s.eta_minutes !== undefined) bits.push(`budget in ${s.eta_minutes >= 60 ? (s.eta_minutes / 60).toFixed(1) + ' h' : s.eta_minutes + ' min'} at this pace`);
    bits.push(`projected today ${tvTok(s.projected_tokens_today)} · ${tvUsd(s.projected_usd_today)}`);
    bsub.textContent = bits.join(' · ');
  }

  /* gauge 4 — calls today */
  const callsEl = $('#tv-calls'); if (callsEl) callsEl.textContent = today.calls || 0;
  const csub = $('#tv-calls-sub');
  if (csub) {
    csub.textContent = `${today.errors || 0} error(s) · avg ${tvTok(today.avg_tokens_per_call)} tok / ${tvUsd(today.avg_cost_per_call)} · ${today.avg_latency || 0}s avg · ${sm.calls_last_min || 0} in the last min`;
  }

  /* burn chart (only while visible) */
  if (S.pane === 'tokens') {
    tvBurnChart(sm);
    tvKinds(sm);
    tvDays(sm);
    tvModels(sm);
  }
  /* budget governor inputs are filled from the static loader; keep the note live */
  const gn = $('#tv-gov-note');
  if (gn) gn.textContent = s.state === 'hit' ? `⛔ budget reached → ${s.on_limit_label}` :
    (s.state === 'warn' ? `⚠ ${s.used_pct}% of budget used` : `${s.used_pct}% of budget used`);
}

function tvBurnChart(sm) {
  const cv = $('#tv-burn-chart'); if (!cv || !window.prepCanvas) return;
  const vals = (sm.by_hour_today || []).map(v => Number(v) || 0);
  const cost = sm.cost_hour_today || [];
  const nowH = new Date().getHours();
  const { ctx, w, h } = prepCanvas(cv, 170);
  ctx.clearRect(0, 0, w, h);
  const pad = { l: 6, r: 6, t: 14, b: 20 };
  const iw = w - pad.l - pad.r, ih = h - pad.t - pad.b;
  const max = Math.max(1, ...vals);
  const bw = iw / 24;
  ctx.strokeStyle = 'rgba(36,52,79,.45)'; ctx.lineWidth = 1;
  for (let i = 0; i <= 3; i++) { const yy = pad.t + (ih / 3) * i; ctx.beginPath(); ctx.moveTo(pad.l, yy); ctx.lineTo(w - pad.r, yy); ctx.stroke(); }
  vals.forEach((v, i) => {
    const bh = Math.max(v > 0 ? 2 : 0, (v / max) * ih);
    const x = pad.l + i * bw + 1.5, y = pad.t + ih - bh;
    const grad = ctx.createLinearGradient(0, y, 0, pad.t + ih);
    if (i === nowH) { grad.addColorStop(0, '#22d3ee'); grad.addColorStop(1, 'rgba(34,211,238,.25)'); }
    else { grad.addColorStop(0, '#3b82f6'); grad.addColorStop(1, 'rgba(59,130,246,.18)'); }
    ctx.fillStyle = grad; ctx.fillRect(x, y, Math.max(1, bw - 3), bh);
  });
  ctx.fillStyle = '#5b6c86'; ctx.font = '10px ui-monospace,monospace'; ctx.textAlign = 'left';
  ctx.fillText(tvTok(max), pad.l + 2, pad.t - 3);
  for (let hh = 0; hh < 24; hh += 6) ctx.fillText(String(hh).padStart(2, '0') + 'h', pad.l + hh * bw, h - 5);
  ctx.textAlign = 'right'; ctx.fillText('now ' + String(nowH).padStart(2, '0') + 'h', w - pad.r, h - 5);
  const meta = $('#tv-chart-meta');
  if (meta) meta.textContent = `tokens per hour today · ${tvTok(vals.reduce((a, b) => a + b, 0))} so far · ${tvUsd((cost || []).reduce((a, b) => a + (Number(b) || 0), 0))}`;
}

function tvKinds(sm) {
  const tb = $('#tv-kinds tbody'); if (!tb) return;
  const kinds = sm.by_kind || {};
  const total = Object.values(kinds).reduce((a, k) => a + (k.total_tokens || 0), 0) || 1;
  const label = (TV.data && TV.data.kind_label) || {};
  const keys = Object.keys(kinds);
  if (!keys.length) { tb.innerHTML = `<tr><td colspan="5" class="muted tiny">No LLM calls metered yet.</td></tr>`; return; }
  tb.innerHTML = keys.map(k => {
    const r = kinds[k];
    const share = (100 * (r.total_tokens || 0) / total).toFixed(1);
    return `<tr><td>${TV_KIND_ICON[k] || '•'} ${esc(label[k] || k)}</td><td class="num">${r.calls}${r.errors ? ` <span class="muted tiny">(${r.errors} err)</span>` : ''}</td>
      <td class="num">${tvTok(r.total_tokens)}</td><td class="num">${tvUsd(r.cost_usd)}</td>
      <td class="num"><div class="bar" style="width:70px;display:inline-block;vertical-align:middle"><i style="width:${share}%"></i></div> ${share}%</td></tr>`;
  }).join('');
}

function tvDays(sm) {
  const tb = $('#tv-days tbody'); if (!tb) return;
  const days = (sm.by_day || []).slice().reverse();
  if (!days.length) { tb.innerHTML = `<tr><td colspan="5" class="muted tiny">No days yet.</td></tr>`; return; }
  tb.innerHTML = days.map(d => `<tr><td>${esc(d.day)}</td><td class="num">${d.calls}</td><td class="num">${tvTok(d.total_tokens)}</td>
    <td class="num">${tvUsd(d.cost_usd)}</td><td class="num">${tvTok(d.avg_tokens_per_call)}</td></tr>`).join('');
}

function tvModels(sm) {
  const tb = $('#tv-models tbody'); if (!tb) return;
  const models = sm.by_model || {};
  const keys = Object.keys(models);
  if (!keys.length) { tb.innerHTML = `<tr><td colspan="4" class="muted tiny">No calls yet.</td></tr>`; return; }
  tb.innerHTML = keys.map(k => {
    const r = models[k];
    return `<tr><td>${esc(k)}</td><td class="num">${r.calls}</td><td class="num">${tvTok(r.total_tokens)}</td><td class="num">${tvUsd(r.cost_usd)}</td></tr>`;
  }).join('');
}

/* ═══════════════════════════════════════════════════════════════
   STATIC PART — loaded from /api/tokens (profiles, budget, calc, prices)
   ═══════════════════════════════════════════════════════════════ */
async function tvLoad() {
  const d = await api('/api/tokens');
  if (!d || !d.ok) { toast('Token Vault: ' + ((d && d.error) || 'could not load'), 'err'); return; }
  TV.data = d; TV.loadedAt = Date.now();
  if (!TV.calc) TV.calc = d.calc;
  tvRenderProfiles();
  tvRenderBudget();
  tvRenderCalcInputs();
  tvRenderPrices();
  tvRenderRecent();
  if (TV.calc) tvRenderCalc(TV.calc);
}

function tvRenderProfiles() {
  const d = TV.data; if (!d) return;
  const box = $('#tv-profiles'); if (!box) return;
  const eff = d.effective || {};
  box.innerHTML = (d.profiles || []).map(p => {
    const on = p.key === d.profile;
    if (p.key === 'custom') {
      return `<div class="tv-prof ${on ? 'on' : ''}" data-tv-prof="custom">
        <div class="tv-prof-ico">${p.icon}</div><div class="tv-prof-name">${esc(p.label)}</div>
        <div class="tv-prof-tag">${esc(p.tagline)}</div>
        <div class="tv-prof-detail">${esc(p.detail || '')}</div>
        <div class="tv-prof-spec"><span>max ${eff.max_candidates} reads/scan</span><span>cap ${eff.max_llm_calls_per_min}/min</span>
          <span>${eff.decide_max_tokens}/${eff.review_max_tokens} tok</span><span>mind ${eff.mind || 'Agent O'}</span></div></div>`;
    }
    return `<div class="tv-prof ${on ? 'on' : ''}" data-tv-prof="${p.key}">
      <div class="tv-prof-ico">${p.icon}</div>
      <div class="tv-prof-name">${esc(p.label)} <span class="muted tiny">· ${esc(p.key)}</span></div>
      <div class="tv-prof-tag">${esc(p.tagline)}</div>
      <div class="tv-prof-detail">${esc(p.detail || '')}</div>
      <div class="tv-prof-spec">
        <span>${p.max_candidates} read/scan</span>
        <span>scan ×${p.scan_interval_mult}</span>
        <span>reviews ×${p.review_mult}</span>
        <span>${p.max_llm_calls_per_min}/min cap</span>
        <span>${p.decide_max_tokens}/${p.review_max_tokens} tok</span>
        <span>mind ${p.mind || 'Agent O'}</span>
        <span>${tvTok(p.daily_token_budget)} tok/day</span>
        <span>$${nf(p.daily_usd_budget, 2)}/day</span>
        <span>on limit: ${esc((d.on_limit_label || {})[p.on_limit] || p.on_limit)}</span>
      </div></div>`;
  }).join('');
  $$('#tv-profiles .tv-prof').forEach(el => el.addEventListener('click', () => tvSetProfile(el.dataset.tvProf)));
  $('#tv-custom').classList.toggle('hidden', d.profile !== 'custom');
  if (d.profile === 'custom') {
    const set = (id, v) => { const el = $(id); if (el) el.value = (v === null || v === undefined) ? '' : v; };
    set('#tvc-cands', eff.max_candidates); set('#tvc-minq', eff.llm_min_quant);
    set('#tvc-scan', eff.scan_interval_mult); set('#tvc-rev', eff.review_mult);
    set('#tvc-cap', eff.max_llm_calls_per_min); set('#tvc-mind', eff.mind || '');
    set('#tvc-dtok', eff.decide_max_tokens); set('#tvc-rtok', eff.review_max_tokens);
    set('#tvc-ep', eff.est_prompt_tokens); set('#tvc-ec', eff.est_completion_tokens);
  }
}

function tvRenderBudget() {
  const d = TV.data; if (!d) return;
  const s = d.status || {}, eff = d.effective || {};
  const set = (id, v) => { const el = $(id); if (el) el.value = v; };
  set('#tvb-tok', eff.daily_token_budget || 0);
  set('#tvb-usd', eff.daily_usd_budget || 0);
  set('#tvb-mon', eff.monthly_usd_budget || 0);
  set('#tvb-warn', eff.warn_pct || 80);
  const lim = $('#tvb-limit'); if (lim) lim.value = eff.on_limit || 'quant';
  const gm = $('#tv-gov-meta');
  if (gm) gm.textContent = `today ${tvTok(s.today?.total_tokens || 0)} / ${tvTok(s.budget_tokens || 0)} tok · ${tvUsd(s.today?.cost_usd || 0)} / $${nf(s.budget_usd || 0, 2)} · month ${tvUsd(s.month?.cost_usd || 0)} / $${nf(s.budget_month_usd || 0, 0)}`;
}

function tvRenderCalcInputs() {
  const d = TV.data; if (!d) return;
  const c = d.calc || {}; const a = c.assumptions || {};
  const setv = (id, v) => { const el = $(id); if (el && (el.value === '' || el.dataset.filled !== '1')) { el.value = v; el.dataset.filled = '1'; } };
  const persona = $('#tvc-persona'); if (persona && c.persona) persona.value = c.persona;
  const prof = $('#tvc-profile'); if (prof) prof.value = d.profile || 'medium';
  setv('#tvc-hours', 8); setv('#tvc-open', 2); setv('#tvc-lat', 4);
  const modelEl = $('#tvc-model');
  if (modelEl && !modelEl.value) {
    const l = d.llm || {};
    modelEl.value = (l.provider && l.provider !== 'none' && l.model) ? `${l.provider}/${l.model}` : '';
  }
  const dl = $('#tvc-models');
  if (dl) dl.innerHTML = (d.prices || []).map(p => `<option value="${esc(p.key)}">`).join('');
  /* the "auto" placeholders show what the server uses when left empty */
  const ph = (id, txt) => { const el = $(id); if (el) el.placeholder = txt; };
  ph('#tvc-scans', 'auto ' + (a.scans_per_hour || ''));
  ph('#tvc-cands2', 'auto ' + (a.candidates_per_scan || ''));
  ph('#tvc-revs', 'auto ' + (a.reviews_per_hour || ''));
  ph('#tvc-pin', 'auto ' + (c.price ? '$' + c.price.in : ''));
  ph('#tvc-pout', 'auto ' + (c.price ? '$' + c.price.out : ''));
}

function tvRenderCalc(res) {
  if (!res) return;
  const box = $('#tv-calc-out');
  const fit = v => v === true ? '<span class="tv-fit ok">fits</span>' : v === false ? '<span class="tv-fit no">over</span>' : '<span class="tv-fit na">no cap</span>';
  if (box) {
    box.innerHTML = `
      <div class="tv-calc-grid">
        <div class="tv-calc-cell"><span>Calls / day</span><b>${nf(res.calls_per_day, 0)}</b></div>
        <div class="tv-calc-cell"><span>Tokens / day</span><b>${tvTok(res.tokens_per_day)}</b></div>
        <div class="tv-calc-cell"><span>Tokens / month</span><b>${tvTok(res.tokens_per_month)}</b></div>
        <div class="tv-calc-cell"><span>$ / day</span><b>${tvUsd(res.usd_per_day)}</b></div>
        <div class="tv-calc-cell"><span>$ / month</span><b>${usd(res.usd_per_month)}</b></div>
        <div class="tv-calc-cell"><span>$ / year</span><b>${usd(res.usd_per_year)}</b></div>
        <div class="tv-calc-cell"><span>Per LLM call</span><b>${tvUsd(res.per_call?.cost_usd || 0)}</b></div>
        <div class="tv-calc-cell"><span>Tokens / call</span><b>${tvTok(res.per_call?.total_tokens || 0)}</b></div>
      </div>
      <ul class="tv-calc-notes">${(res.notes || []).map(n => `<li>${esc(n)}</li>`).join('')}</ul>`;
  }
  const tb = $('#tv-calc-rows tbody');
  if (tb) {
    tb.innerHTML = (res.rows || []).map(r => `<tr>
      <td>${r.icon || ''} ${esc(r.label || r.profile)} <span class="muted tiny">· ${esc(r.profile)}</span></td>
      <td class="num">${nf(r.calls_per_day, 0)}${r.capped ? ' <span class="muted tiny">cap</span>' : ''}</td>
      <td class="num">${tvTok(r.tokens_per_day)}</td>
      <td class="num">${tvUsd(r.usd_per_day)}</td>
      <td class="num">${usd(r.usd_per_month)}</td>
      <td class="num">${r.budget_tokens ? tvTok(r.budget_tokens) : '—'} ${fit(r.fits_tokens)}</td>
      <td class="num">${r.budget_usd ? '$' + nf(r.budget_usd, 2) : '—'} ${fit(r.fits_usd)}</td>
      <td>${(r.fits_tokens === false || r.fits_usd === false) ? '<span class="tv-fit no">over budget</span>' : '<span class="tv-fit ok">ok</span>'}</td>
    </tr>`).join('');
  }
}

function tvRenderPrices() {
  const d = TV.data; if (!d) return;
  const tb = $('#tv-prices tbody'); if (!tb) return;
  const rows = (d.prices || []);
  tb.innerHTML = rows.map(p => `<tr class="clickable" data-pkey="${esc(p.key)}">
      <td>${esc(p.key)}${p.overridden ? '<span class="tv-ovr">OVERRIDE</span>' : ''}</td>
      <td class="num">${nf(p.in, 2)}</td><td class="num">${nf(p.out, 2)}</td>
      <td class="num muted tiny">${p.in === 0 && p.out === 0 ? 'free / pass-through' : ''}</td></tr>`).join('');
  const dl = $('#tvp-keys'); if (dl) dl.innerHTML = rows.map(p => `<option value="${esc(p.key)}">`).join('');
  $$('#tv-prices tbody tr').forEach(tr => tr.addEventListener('click', () => {
    const k = tr.dataset.pkey; const p = rows.find(x => x.key === k); if (!p) return;
    $('#tvp-key').value = k; $('#tvp-in').value = p.in; $('#tvp-out').value = p.out;
  }));
}

function tvRenderRecent() {
  const d = TV.data; if (!d) return;
  const tb = $('#tv-recent tbody'); if (!tb) return;
  const rows = d.recent || [];
  const meta = $('#tv-recent-meta');
  if (meta) meta.textContent = `${rows.length} of ${d.summary?.ledger_rows || rows.length} ledger rows · file: ${(d.ledger_file || '').split('/').slice(-1)[0]}`;
  if (!rows.length) { tb.innerHTML = `<tr><td colspan="9" class="muted tiny">No LLM calls metered yet — start Agent O (or hit "Test connection") and they will show up here.</td></tr>`; return; }
  tb.innerHTML = rows.map(r => {
    const t = new Date((r.ts || 0) * 1000);
    const hh = t.toTimeString().slice(0, 8);
    return `<tr>
      <td class="num" title="${esc(r.day || '')}">${hh}</td>
      <td>${TV_KIND_ICON[r.kind] || '•'} ${esc(r.kind || '')}</td>
      <td title="${esc(r.provider + '/' + r.model)}">${esc((r.model || '').slice(0, 22))}</td>
      <td>${esc((r.symbol || r.persona || '').slice(0, 22))}</td>
      <td class="num" title="${r.estimated ? 'estimated (provider gave no usage)' : 'provider usage'}">${r.estimated ? '≈' : ''}${tvTok(r.prompt_tokens)}</td>
      <td class="num">${tvTok(r.completion_tokens)}</td>
      <td class="num">${tvUsd(r.cost_usd)}</td>
      <td class="num">${r.latency || 0}</td>
      <td>${r.ok === false ? `<span class="tv-fit no" title="${esc(r.error || '')}">error</span>` : (r.price_known === false ? '<span class="tv-fit na" title="no list price for this model — using the fallback price">?</span>' : '')}</td>
    </tr>`;
  }).join('');
}

/* ═══════════════════════════════════════════════════════════════
   ACTIONS
   ═══════════════════════════════════════════════════════════════ */
async function tvSetProfile(key) {
  if (TV.busy) return; TV.busy = true;
  const r = await api('/api/tokens/profile', { profile: key });
  TV.busy = false;
  if (r.ok) { toast(r.message || ('profile → ' + key), 'ok'); TV.calc = null; await tvLoad(); refresh(); }
  else toast(r.error || 'could not switch profile', 'err');
}

async function tvSaveCustom() {
  const num = id => { const el = $(id); return el && el.value !== '' ? Number(el.value) : undefined; };
  const custom = {
    max_candidates: num('#tvc-cands'), llm_min_quant: num('#tvc-minq'),
    scan_interval_mult: num('#tvc-scan'), review_mult: num('#tvc-rev'),
    max_llm_calls_per_min: num('#tvc-cap'), mind: $('#tvc-mind').value || null,
    decide_max_tokens: num('#tvc-dtok'), review_max_tokens: num('#tvc-rtok'),
    est_prompt_tokens: num('#tvc-ep'), est_completion_tokens: num('#tvc-ec'),
  };
  Object.keys(custom).forEach(k => { if (custom[k] === undefined) delete custom[k]; });
  const r = await api('/api/tokens/profile', { profile: 'custom', custom });
  if (r.ok) { toast('Custom knobs saved', 'ok'); TV.calc = null; await tvLoad(); refresh(); }
  else toast(r.error || 'save failed', 'err');
}

async function tvSaveBudget() {
  const num = id => Number(($(id) || {}).value || 0);
  const body = {
    daily_token_budget: num('#tvb-tok'), daily_usd_budget: num('#tvb-usd'),
    monthly_usd_budget: num('#tvb-mon'), warn_pct: num('#tvb-warn'),
    on_limit: ($('#tvb-limit') || {}).value || 'quant',
  };
  const r = await api('/api/tokens/budget', body);
  if (r.ok) { toast('Budget saved', 'ok'); TV.calc = null; await tvLoad(); refresh(); }
  else toast(r.error || 'save failed', 'err');
}

function tvCalcParams() {
  const val = id => { const el = $(id); return el && String(el.value).trim() !== '' ? el.value.trim() : undefined; };
  const p = {
    persona: val('#tvc-persona'), profile: val('#tvc-profile'),
    hours_per_day: val('#tvc-hours'), open_trades: val('#tvc-open'),
    llm_latency_sec: val('#tvc-lat'), scans_per_hour: val('#tvc-scans'),
    candidates_per_scan: val('#tvc-cands2'), reviews_per_hour: val('#tvc-revs'),
    price_in: val('#tvc-pin'), price_out: val('#tvc-pout'),
  };
  const m = val('#tvc-model');
  if (m && m.includes('/')) { const i = m.indexOf('/'); p.provider = m.slice(0, i); p.model = m.slice(i + 1); }
  Object.keys(p).forEach(k => { if (p[k] === undefined) delete p[k]; });
  return p;
}

async function tvRunCalc() {
  const btn = $('#tv-calc'); if (btn) { btn.disabled = true; btn.textContent = '…'; }
  const r = await api('/api/tokens/calc', tvCalcParams());
  if (btn) { btn.disabled = false; btn.textContent = 'Calculate'; }
  if (!r || !r.ok) { toast('calculator: ' + ((r && r.error) || 'failed'), 'err'); return; }
  TV.calc = r;
  tvRenderCalc(r);
  tvRenderCalcInputs();
}

function tvCalcSoon() { clearTimeout(TV.calcTimer); TV.calcTimer = setTimeout(() => { if (S.pane === 'tokens' && TV.data) tvRunCalc(); }, 450); }

async function tvSavePrice() {
  const key = ($('#tvp-key').value || '').trim();
  if (!key) { toast('enter a model key like deepseek/deepseek-chat', 'err'); return; }
  const r = await api('/api/tokens/prices', { key, in: Number($('#tvp-in').value || 0), out: Number($('#tvp-out').value || 0) });
  if (r.ok) { toast('Price saved for ' + key, 'ok'); TV.calc = null; await tvLoad(); }
  else toast(r.error || 'save failed', 'err');
}

async function tvRemovePrice() {
  const key = ($('#tvp-key').value || '').trim();
  if (!key) return;
  const r = await api('/api/tokens/prices', { key, remove: true });
  if (r.ok) { toast('Override removed for ' + key, 'ok'); TV.calc = null; await tvLoad(); }
  else toast(r.error || 'failed', 'err');
}

async function tvReset() {
  if (!confirm('Wipe the token ledger? All counters (tokens, spend, history) go back to zero. Settings, trades and Agent O are untouched.')) return;
  const r = await api('/api/tokens/reset', { confirm: true });
  if (r.ok) { toast('Token ledger cleared', 'ok'); TV.calc = null; await tvLoad(); refresh(); }
  else toast(r.error || 'failed', 'err');
}

/* ── wiring ───────────────────────────────────────────────────── */
document.addEventListener('DOMContentLoaded', () => {
  const on = (id, ev, fn) => { const el = $(id); if (el) el.addEventListener(ev, fn); };
  on('#tv-refresh', 'click', async () => { TV.calc = null; await tvLoad(); refresh(); toast('Token Vault refreshed', 'ok'); });
  on('#tv-reset', 'click', tvReset);
  on('#tv-custom-save', 'click', tvSaveCustom);
  on('#tv-budget-save', 'click', tvSaveBudget);
  on('#tv-calc', 'click', tvRunCalc);
  on('#tvp-save', 'click', tvSavePrice);
  on('#tvp-remove', 'click', tvRemovePrice);
  ['#tvc-persona', '#tvc-profile', '#tvc-hours', '#tvc-open', '#tvc-model', '#tvc-lat',
    '#tvc-pin', '#tvc-pout', '#tvc-scans', '#tvc-cands2', '#tvc-revs'].forEach(id => on(id, 'change', tvCalcSoon));
  $$('.nav-item').forEach(b => b.addEventListener('click', () => { if (b.dataset.pane === 'tokens') tvLoad(); }));
});
