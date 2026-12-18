/* ═══════════════════════════════════════════════════════════════════
   watchlist.js — broker symbol browser + watchlist manager
   Anything the broker lists can be found, inspected (min lot / min stop /
   $ per point) and added.  Works for Volatility 75, Boom 1000, Step Index,
   EURUSD, XAUUSD, BTCUSD … all 730 symbols of the connected account.
   ═══════════════════════════════════════════════════════════════════ */
const WL = {
  catalog: [], groups: [], meta: {}, q: '', cat: '', loaded: false,
  watchlist: [], presets: {}, loading: false,
};

function wlFmt(v, d = 2) {
  if (v === null || v === undefined || isNaN(v)) return '—';
  const n = Number(v);
  if (Math.abs(n) >= 1000) return n.toLocaleString('en-US', { maximumFractionDigits: 1 });
  if (Math.abs(n) >= 1) return n.toFixed(Math.min(3, d)).replace(/\.?0+$/, '');
  return Number(n.toPrecision(3)).toString();
}

async function wlLoad(force) {
  if (WL.loading) return;
  WL.loading = true;
  try {
    if (!WL.catalog.length || force) {
      const r = await api('/api/broker/symbols?limit=900');
      if (r && r.ok) {
        WL.catalog = r.symbols || [];
        WL.groups = r.groups || [];
        WL.meta = r.meta || {};
        WL.loaded = true;
        const dl = $('#broker-symbol-list');
        if (dl) dl.innerHTML = WL.catalog.map(s => `<option value="${esc(s.symbol)}">`).join('');
      }
    }
    const w = await api('/api/watchlist');
    if (w && w.ok) {
      WL.watchlist = w.watchlist || [];
      WL.presets = w.presets || {};
    }
  } finally { WL.loading = false; }
  wlRenderAll();
}

function wlHas(sym) { return WL.watchlist.some(x => (x.symbol || x).toLowerCase() === String(sym).toLowerCase()); }

function wlRenderAll() { wlRenderChips(); wlRenderPresets(); wlRenderCats(); wlRenderList(); }

function wlRenderChips() {
  const box = $('#watchlist-chips'); if (!box) return;
  const wl = WL.watchlist.length ? WL.watchlist : (S.state?.settings?.market?.watchlist || []).map(s => ({ symbol: s }));
  box.innerHTML = wl.map(w => {
    const m = (typeof w === 'object') ? w : { symbol: w };
    const spec = m.min_lot !== undefined
      ? `min lot ${wlFmt(m.min_lot)} · step ${wlFmt(m.lot_step)} · min stop ${wlFmt(m.min_stop === 0 ? 0 : m.min_stop)}`
      : '';
    return `<span class="sym-chip" title="${esc(spec)}">
      <span class="wl-ic">${esc(m.icon || '•')}</span>${esc(m.symbol)}
      ${m.cls_label ? `<em class="wl-cls">${esc(m.cls_label)}</em>` : ''}
      <button data-rm="${esc(m.symbol)}">×</button></span>`;
  }).join('') || '<span class="muted tiny">empty — pick symbols from the broker list below</span>';
  $$('#watchlist-chips [data-rm]').forEach(b => b.addEventListener('click', async () => {
    const r = await api('/api/watchlist/remove', { symbol: b.dataset.rm });
    if (r.ok) { toast('Removed ' + b.dataset.rm); WL.watchlist = WL.watchlist.filter(x => (x.symbol || x) !== b.dataset.rm); wlLoad(); }
  }));
}

function wlRenderPresets() {
  const box = $('#wl-presets'); if (!box) return;
  const names = Object.keys(WL.presets || {});
  box.innerHTML = `
    <div class="wl-preset-row">
      <span class="muted tiny">Saved watchlists:</span>
      ${names.map(n => `<span class="preset-chip" data-preset="${esc(n)}">${esc(n)} <small>${(WL.presets[n] || []).length}</small>
         <button data-load="${esc(n)}" title="Load">↧</button><button data-del="${esc(n)}" title="Delete">×</button></span>`).join('') || '<span class="muted tiny">none yet</span>'}
    </div>
    <div class="inline-form small">
      <input id="wl-preset-name" placeholder="Save current watchlist as…">
      <button class="btn tiny" id="wl-preset-save">Save preset</button>
    </div>`;
  $$('#wl-presets [data-load]').forEach(b => b.addEventListener('click', async () => {
    const r = await api('/api/watchlist/preset', { action: 'load', name: b.dataset.load });
    if (r.ok) { toast('Loaded ' + b.dataset.load, 'ok'); wlLoad(true); }
  }));
  $$('#wl-presets [data-del]').forEach(b => b.addEventListener('click', async () => {
    const r = await api('/api/watchlist/preset', { action: 'delete', name: b.dataset.del });
    if (r.ok) { WL.presets = r.presets || {}; wlRenderPresets(); toast('Preset deleted'); }
  }));
  const sv = $('#wl-preset-save');
  if (sv) sv.addEventListener('click', async () => {
    const name = ($('#wl-preset-name') || {}).value?.trim(); if (!name) { toast('Name it first', 'err'); return; }
    const r = await api('/api/watchlist/preset', { action: 'save', name });
    if (r.ok) { WL.presets = r.presets || {}; wlRenderPresets(); toast('Saved preset ' + name, 'ok'); }
  });
}

function wlRenderCats() {
  const box = $('#wl-cats'); if (!box) return;
  const all = `<button class="chip ${WL.cat === '' ? 'active' : ''}" data-cat="">All ${WL.catalog.length}</button>`;
  box.innerHTML = all + WL.groups.map(g =>
    `<button class="chip ${WL.cat === g.key ? 'active' : ''}" data-cat="${esc(g.key)}">${g.icon} ${esc(g.label)} <small>${g.count}</small></button>`).join('')
    + (WL.cat && WL.cat !== 'all' ? `<button class="btn tiny primary" id="wl-add-cat">+ Add top 8 of this class</button>` : '');
  $$('#wl-cats [data-cat]').forEach(b => b.addEventListener('click', () => { WL.cat = b.dataset.cat; wlRenderCats(); wlRenderList(); }));
  const ac = $('#wl-add-cat');
  if (ac) ac.addEventListener('click', async () => {
    ac.disabled = true; ac.textContent = 'adding…';
    const r = await api('/api/watchlist/group', { cat: WL.cat, limit: 8 });
    if (r.ok) { toast(`Added ${(r.added || []).length} ${WL.cat} symbols`, 'ok'); wlLoad(true); }
    else toast(r.error || 'failed', 'err');
  });
}

function wlRenderList() {
  const box = $('#wl-list'); if (!box) return;
  const q = WL.q.toLowerCase();
  const rows = WL.catalog.filter(s =>
    (!WL.cat || s.cls === WL.cat) &&
    (!q || s.symbol.toLowerCase().includes(q) || (s.path || '').toLowerCase().includes(q)));
  const cnt = $('#wl-count');
  if (cnt) cnt.textContent = `${rows.length} of ${WL.catalog.length} symbols${WL.meta && WL.meta.broker ? ' · ' + WL.meta.broker : ''}`;
  if (!WL.catalog.length) { box.innerHTML = '<div class="empty">catalogue not loaded — press ⟳ Sync broker</div>'; return; }
  box.innerHTML = rows.slice(0, 260).map(s => {
    const has = wlHas(s.symbol);
    return `<div class="wl-row ${has ? 'in' : ''}">
      <span class="wl-ic">${esc(s.icon || '•')}</span>
      <span class="wl-name">${esc(s.symbol)}</span>
      <span class="wl-spec" title="minimum lot / lot step / broker minimum stop distance / value of a 1.0 price move per lot">
        lot ${wlFmt(s.min_lot)}–${wlFmt(s.max_lot)} (step ${wlFmt(s.lot_step)}) · min stop ${wlFmt(s.min_stop)} · $${wlFmt(s.value_per_unit, 4)}/pt${s.filling && s.filling !== 'unknown' ? ` · fill ${esc(s.filling)}` : ''}
      </span>
      <button class="btn tiny ${has ? 'ghost' : ''}" data-add="${esc(s.symbol)}" ${has ? 'disabled' : ''}>${has ? '✓ in list' : '+ Add'}</button>
    </div>`;
  }).join('') || '<div class="empty">no symbol matches that search</div>';
  if (rows.length > 260) box.innerHTML += `<div class="muted tiny pad">…${rows.length - 260} more — narrow the search</div>`;
  $$('#wl-list [data-add]').forEach(b => b.addEventListener('click', async () => {
    b.disabled = true; b.textContent = '…';
    const r = await api('/api/watchlist/add', { symbol: b.dataset.add });
    if (r.added && r.added.length) { toast('Added ' + r.added[0], 'ok'); await wlLoad(true); }
    else { b.disabled = false; b.textContent = '+ Add'; toast('Could not add ' + b.dataset.add, 'err'); }
  }));
}

/* called by app.js renderWatchlist() */
window.WL_RENDER = function () {
  if (!WL.loaded) { wlLoad(); return; }
  if (!WL.watchlist.length) wlLoad(true);
  wlRenderChips();
};

document.addEventListener('DOMContentLoaded', () => {
  const s = $('#wl-search');
  if (s) s.addEventListener('input', () => { WL.q = s.value.trim(); wlRenderList(); });
  const sync = $('#wl-sync');
  if (sync) sync.addEventListener('click', async () => {
    sync.disabled = true; sync.textContent = '⟳ syncing…';
    const r = await api('/api/broker/sync', { with_specs: true });
    sync.disabled = false; sync.textContent = '⟳ Sync broker';
    if (r.ok) {
      toast(`Broker synced — ${r.total} symbols${r.specs ? ' · ' + r.specs + ' contract specs' : ''}`, 'ok');
      WL.catalog = []; WL.loaded = false; wlLoad(true);
    } else toast('Sync failed: ' + (r.error || r.errors?.join('; ') || 'unknown'), 'err');
  });
});
