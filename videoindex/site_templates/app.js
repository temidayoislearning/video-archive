// Search page. Browsing (no search words) works from catalog.json; searching
// words uses Pagefind, which downloads only the index chunks it needs.
const PAGE = 30;
const $ = id => document.getElementById(id);
const form = $('search'), resultsEl = $('results'), moreBtn = $('more'), summary = $('summary');

const esc = s => String(s ?? '').replace(/[&<>"']/g, c =>
  ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const dur = sec => {
  if (sec == null) return '—';
  sec = Math.round(sec);
  const h = Math.floor(sec / 3600), m = Math.floor(sec % 3600 / 60), s = sec % 60;
  return h ? `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}` : `${m}:${String(s).padStart(2, '0')}`;
};
const size = n => {
  if (!n) return '—';
  for (const u of ['B', 'KB', 'MB', 'GB', 'TB']) {
    if (n < 1024 || u === 'TB') return u === 'B' ? `${n} B` : `${n.toFixed(1)} ${u}`;
    n /= 1024;
  }
};
const fdate = iso => iso ? iso.replace('T', ' ').slice(0, 16) : '—';

let catalog = null, bySlug = new Map(), info = {};
let pagefind = null;
let run = 0;           // increments per search so stale async results are dropped
let pending = null;    // function that loads the next page of the current search

async function loadCatalog() {
  const res = await fetch('catalog.json', {cache: 'no-cache'});
  const data = await res.json();
  catalog = data.videos; info = data.info;
  catalog.forEach(v => bySlug.set(v.s, v));
  if (info.generated) $('generated').textContent = `updated ${info.generated.slice(0, 10)}`;
}

async function getPagefind() {
  if (!pagefind) {
    pagefind = await import('./pagefind/pagefind.js');
    await pagefind.options({excerptLength: 26});
    pagefind.init();
  }
  return pagefind;
}

function params() {
  const p = new URLSearchParams(location.search);
  return {q: (p.get('q') || '').trim(), from: p.get('from') || '', to: p.get('to') || '',
          only: p.get('only') || '', sort: p.get('sort') || ''};
}

function syncForm(s) {
  for (const k of ['q', 'from', 'to', 'only']) form.elements[k].value = s[k];
  form.elements.sort.value = s.sort || (s.q ? 'relevance' : 'date_desc');
  form.elements.sort.querySelector('[value=relevance]').disabled = !s.q;
  $('clear').hidden = !(s.q || s.from || s.to || s.only);
}

function inRange(v, s) {
  const d = (v.t || '').slice(0, 10);
  if (s.from && (!d || d < s.from)) return false;
  if (s.to && (!d || d > s.to)) return false;
  return true;
}

function matchesOnly(v, only) {
  if (only === 'transcribed') return !!v.tx;
  if (only === 'undescribed') return !v.d;
  if (only === 'missing') return !!v.m;
  return true;
}

function card(v, s, excerpt) {
  const href = `v/${encodeURIComponent(v.s)}.html` + (s.q ? `?q=${encodeURIComponent(s.q)}` : '');
  return `<li class="${v.m ? 'missing' : ''}">
    <a class="thumb" href="${href}" tabindex="-1">
      ${v.th ? `<img src="thumbs/${esc(v.s)}.jpg" alt="" loading="lazy">` : ''}
      <span class="dur">${dur(v.du)}</span>
    </a>
    <div class="info">
      <a class="code" href="${href}">${esc(v.c)}</a>
      ${v.m ? '<span class="badge warn">not found at last scan</span>' : ''}
      ${v.tx ? '<span class="badge">transcript</span>' : ''}
      <div class="desc">${v.d ? esc(v.d) : '<span class="muted">No description</span>'}</div>
      ${excerpt ? `<div class="snip">${excerpt}</div>` : ''}
      <div class="meta">${fdate(v.t)} · ${v.w || '?'}×${v.h || '?'} · ${size(v.sz)}</div>
      <div class="path"><code>${esc(v.p)}</code> <button type="button" class="link" data-copy="${esc(v.p)}">Copy</button></div>
    </div>
  </li>`;
}

function libraryLine() {
  if (!info.count) return '';
  let s = ` · library: ${info.count} videos, ${dur(info.duration)}, ${size(info.size)}, ${info.transcribed} transcribed`;
  if (info.first) s += `, ${info.first.slice(0, 10)} → ${info.last.slice(0, 10)}`;
  return s;
}

function browse(s, id) {
  const sorters = {
    date_desc: (a, b) => (b.t || '').localeCompare(a.t || ''),
    date_asc: (a, b) => (a.t || '￿').localeCompare(b.t || '￿'),
    code: (a, b) => a.c.localeCompare(b.c, undefined, {numeric: true, sensitivity: 'base'}),
    duration: (a, b) => (b.du || 0) - (a.du || 0),
  };
  const list = catalog.filter(v => inRange(v, s) && matchesOnly(v, s.only))
                      .sort(sorters[s.sort] || sorters.date_desc);
  summary.textContent = `${list.length} video${list.length === 1 ? '' : 's'}` + libraryLine();
  let shown = 0;
  pending = () => {
    resultsEl.insertAdjacentHTML('beforeend', list.slice(shown, shown + PAGE).map(v => card(v, s)).join(''));
    shown += PAGE;
    moreBtn.hidden = shown >= list.length;
  };
  pending();
}

function monthsBetween(from, to) {
  // Pagefind filters on month; exact day boundaries are checked afterwards.
  const start = (from || info.first || '').slice(0, 7), end = (to || info.last || '').slice(0, 7);
  if (!start || !end) return null;
  const out = [];
  let [y, m] = start.split('-').map(Number);
  const [ey, em] = end.split('-').map(Number);
  while ((y < ey || (y === ey && m <= em)) && out.length < 1200) {
    out.push(`${y}-${String(m).padStart(2, '0')}`);
    if (++m > 12) { m = 1; y++; }
  }
  return out;
}

async function search(s, id) {
  summary.textContent = 'Searching…';
  let pf;
  try { pf = await getPagefind(); } catch (e) {
    summary.textContent = 'Search index is missing. Re-run the export.'; return;
  }
  const filters = {};
  if (s.only) filters.status = s.only;
  if (s.from || s.to) {
    const months = monthsBetween(s.from, s.to);
    if (months) filters.month = {any: months};
  }
  const sortMap = {date_desc: {date: 'desc'}, date_asc: {date: 'asc'}, code: {code: 'asc'}, duration: {duration: 'desc'}};
  const opts = {filters};
  if (sortMap[s.sort]) opts.sort = sortMap[s.sort];
  const res = await pf.search(s.q, opts);
  if (id !== run) return;
  const hits = res.results;
  const exactDates = !!(s.from || s.to);
  summary.textContent = `${exactDates ? 'Up to ' : ''}${hits.length} result${hits.length === 1 ? '' : 's'}` + libraryLine();
  let idx = 0, total = 0;
  pending = async () => {
    moreBtn.disabled = true;
    let added = 0;
    while (added < PAGE && idx < hits.length) {
      const batch = hits.slice(idx, idx + 10);
      idx += batch.length;
      const datas = await Promise.all(batch.map(r => r.data()));
      if (id !== run) return;
      const html = [];
      for (const d of datas) {
        const m = d.url.match(/\/v\/([^/?#]+?)(?:\.html)?(?:[?#]|$)/);
        const v = m && bySlug.get(decodeURIComponent(m[1]));
        if (!v || !inRange(v, s)) continue;
        html.push(card(v, s, d.excerpt));
        added++; total++;
      }
      resultsEl.insertAdjacentHTML('beforeend', html.join(''));
    }
    moreBtn.disabled = false;
    moreBtn.hidden = idx >= hits.length;
    if (exactDates && idx >= hits.length)   // every hit checked: the count is now exact
      summary.textContent = `${total} result${total === 1 ? '' : 's'}` + libraryLine();
    if (!resultsEl.children.length) resultsEl.innerHTML = '<li class="empty">Nothing matched.</li>';
  };
  await pending();
}

async function render() {
  const s = params(), id = ++run;
  syncForm(s);
  resultsEl.innerHTML = '';
  moreBtn.hidden = true;
  if (!catalog.length) {
    summary.textContent = '';
    resultsEl.innerHTML = '<li class="empty">No videos have been exported yet. Run the scanner and the export, then publish.</li>';
    return;
  }
  if (s.q) await search(s, id); else browse(s, id);
  if (!resultsEl.children.length && !s.q) resultsEl.innerHTML = '<li class="empty">Nothing matched.</li>';
}

function navigate(replace) {
  const p = new URLSearchParams();
  for (const [k, v] of new FormData(form)) if (v) p.set(k, v);
  if (p.get('sort') === 'relevance' && !p.get('q')) p.delete('sort');
  if (p.get('sort') === 'date_desc' && !p.get('q')) p.delete('sort');
  const url = location.pathname + (p.toString() ? '?' + p : '');
  history[replace ? 'replaceState' : 'pushState'](null, '', url);
  render();
}

let typing;
form.addEventListener('submit', e => { e.preventDefault(); clearTimeout(typing); navigate(false); });
form.elements.q.addEventListener('input', () => { clearTimeout(typing); typing = setTimeout(() => navigate(true), 300); });
form.addEventListener('change', e => { if (e.target.name !== 'q') navigate(false); });
moreBtn.addEventListener('click', () => pending && pending());
window.addEventListener('popstate', render);
document.addEventListener('click', e => {
  const b = e.target.closest('[data-copy]');
  if (!b) return;
  navigator.clipboard.writeText(b.dataset.copy).then(() => {
    const t = b.textContent; b.textContent = 'Copied'; setTimeout(() => b.textContent = t, 1200);
  });
});

loadCatalog().then(render).catch(() => { summary.textContent = 'Could not load the video list.'; });
