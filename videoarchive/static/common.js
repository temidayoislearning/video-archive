// Shared helpers: API calls with the CSRF token, copy buttons, the queue badge.
window.VA = (() => {
  const csrf = document.querySelector('meta[name=csrf]').content;

  async function api(url, {method = 'GET', json, body, headers = {}} = {}) {
    const opts = {method, headers: {'X-CSRF-Token': csrf, ...headers}, credentials: 'same-origin'};
    if (json !== undefined) { opts.body = JSON.stringify(json); opts.headers['Content-Type'] = 'application/json'; }
    else if (body !== undefined) opts.body = body;
    const res = await fetch(url, opts);
    let data = null;
    try { data = await res.json(); } catch (e) {}
    if (!res.ok) { const err = new Error((data && data.error) || `Server error (${res.status})`); err.status = res.status; err.data = data; throw err; }
    return data;
  }

  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));

  document.addEventListener('click', e => {
    const b = e.target.closest('[data-copy]');
    if (!b) return;
    navigator.clipboard.writeText(b.dataset.copy).then(() => {
      const t = b.textContent; b.textContent = 'Copied'; setTimeout(() => b.textContent = t, 1200);
    }).catch(() => window.prompt('Copy this:', b.dataset.copy));
  });

  // Keep the "Import (n)" badge current while work is in progress.
  const pill = document.getElementById('queue-pill');
  async function refreshPill() {
    try {
      const d = await api('/api/jobs');
      const n = (d.counts.queued || 0) + (d.counts.running || 0);
      pill.textContent = n; pill.hidden = !n;
      return n;
    } catch (e) { return 0; }
  }
  if (pill && !pill.hidden && !document.getElementById('queue')) {
    const t = setInterval(async () => { if (!(await refreshPill())) clearInterval(t); }, 5000);
  }

  return {api, esc, pill, refreshPill};
})();
