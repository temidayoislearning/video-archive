// Import page: chunked, resumable uploads; server folder picker; live progress table.
(() => {
  const {api, esc} = VA;
  const CHUNK = 8 * 1024 * 1024;
  const VIDEO = /\.(mp4|mov|m4v|mts|m2ts|avi|mkv|mxf|wmv|mpg|mpeg|webm|3gp|insv|lrv|dv|flv)$/i;
  const SIDECAR = /\.xml$/i;

  // ------------------------------------------------------------- uploads
  const list = document.getElementById('uploads');
  const dest = document.getElementById('dest');
  const queue = [];
  let busy = false;

  function add(files) {
    const picked = files.filter(f => VIDEO.test(f.name) || SIDECAR.test(f.name))
      // Camera XML files first, so each video's real recording date is there when it's read.
      .sort((a, b) => (SIDECAR.test(b.name) - SIDECAR.test(a.name)) || a.relpath.localeCompare(b.relpath));
    const skipped = files.length - picked.length;
    if (!picked.length) { note(skipped ? `None of those ${skipped} files are videos.` : 'No files chosen.'); return; }
    if (skipped) note(`Skipped ${skipped} file${skipped > 1 ? 's' : ''} that aren't videos.`);
    const folder = dest.value.trim();
    for (const f of picked) {
      const li = document.createElement('li');
      li.innerHTML = `<span class="name">${esc(f.relpath)}</span><progress max="1" value="0"></progress><span class="state muted small">waiting</span>`;
      list.appendChild(li);
      queue.push({file: f, folder, li});
    }
    window.addEventListener('beforeunload', warn);
    pump();
  }

  function note(msg) {
    const li = document.createElement('li');
    li.className = 'muted small';
    li.textContent = msg;
    list.appendChild(li);
  }

  function warn(e) { if (busy || queue.length) { e.preventDefault(); e.returnValue = ''; } }

  async function pump() {
    if (busy) return;
    busy = true;
    while (queue.length) {
      const item = queue.shift();
      try { await upload(item); }
      catch (e) { setState(item, 'failed: ' + e.message, 'error'); }
    }
    busy = false;
    window.removeEventListener('beforeunload', warn);
  }

  function setState(item, text, cls) {
    const s = item.li.querySelector('.state');
    s.textContent = text;
    s.className = 'state small ' + (cls || 'muted');
  }

  async function upload(item) {
    const {file} = item, bar = item.li.querySelector('progress');
    setState(item, 'starting');
    const start = await api('/api/upload/start', {method: 'POST', json: {
      name: file.name, relpath: file.relpath, folder: item.folder, size: file.size, lastModified: file.lastModified}});
    if (start.done) { bar.value = 1; setState(item, 'already on the server', 'ok'); refreshJobs(); return; }
    let offset = start.offset, failures = 0;
    const t0 = Date.now(), from = offset;
    while (offset < file.size) {
      try {
        const r = await api(`/api/upload/${start.id}`, {method: 'POST', body: file.slice(offset, offset + CHUNK),
          headers: {'X-Offset': String(offset), 'Content-Type': 'application/octet-stream'}});
        offset = r.offset; failures = 0;
      } catch (e) {
        if (e.status === 409 && e.data && e.data.offset != null) { offset = e.data.offset; continue; }
        if (++failures > 6) throw e;
        setState(item, `connection problem, retrying (${failures})…`);
        await new Promise(r => setTimeout(r, 1000 * 2 ** failures));
        continue;
      }
      bar.value = offset / file.size;
      const rate = (offset - from) / Math.max(1, (Date.now() - t0) / 1000);
      setState(item, `${Math.round(100 * offset / file.size)}% · ${(rate / 1048576).toFixed(1)} MB/s`);
    }
    const done = await api(`/api/upload/${start.id}/finish`, {method: 'POST', json: {}});
    bar.value = 1;
    setState(item, done.job ? 'uploaded, queued for processing' : 'uploaded', 'ok');
    refreshJobs();
  }

  const withPath = (f, p) => { f.relpath = p || f.webkitRelativePath || f.name; return f; };
  document.getElementById('pick-files').addEventListener('change', e => { add([...e.target.files].map(f => withPath(f))); e.target.value = ''; });
  document.getElementById('pick-folder').addEventListener('change', e => { add([...e.target.files].map(f => withPath(f))); e.target.value = ''; });

  // Drag and drop, including whole folders.
  const drop = document.getElementById('drop');
  ['dragenter', 'dragover'].forEach(t => drop.addEventListener(t, e => { e.preventDefault(); drop.classList.add('over'); }));
  ['dragleave', 'drop'].forEach(t => drop.addEventListener(t, () => drop.classList.remove('over')));
  drop.addEventListener('drop', async e => {
    e.preventDefault();
    const entries = [...e.dataTransfer.items].map(i => i.webkitGetAsEntry && i.webkitGetAsEntry()).filter(Boolean);
    if (!entries.length) { add([...e.dataTransfer.files].map(f => withPath(f))); return; }
    const files = [];
    async function walk(entry, prefix) {
      if (entry.isFile) {
        files.push(withPath(await new Promise((ok, no) => entry.file(ok, no)), prefix + entry.name));
      } else if (entry.isDirectory) {
        const reader = entry.createReader();
        for (;;) {
          const batch = await new Promise((ok, no) => reader.readEntries(ok, no));
          if (!batch.length) break;
          for (const child of batch) await walk(child, prefix + entry.name + '/');
        }
      }
    }
    for (const entry of entries) await walk(entry, '');
    add(files);
  });

  // -------------------------------------------------------- folder picker
  const crumbs = document.getElementById('crumbs'), folders = document.getElementById('folders');
  const scanBtn = document.getElementById('scan');
  let current = '';

  async function browse(path) {
    let d;
    try { d = await api('/api/folders?path=' + encodeURIComponent(path)); }
    catch (e) { folders.innerHTML = `<li class="error">${esc(e.message)}</li>`; return; }
    current = d.path;
    scanBtn.disabled = !current;
    crumbs.innerHTML = current
      ? `<button type="button" class="link" data-path="${esc(d.parent ?? '')}">↑ Up</button> <code>${esc(current)}</code>` +
        (d.videos ? ` <span class="muted small">${d.videos} video${d.videos > 1 ? 's' : ''} here</span>` : '')
      : '<span class="muted small">Choose a folder:</span>';
    folders.innerHTML = d.folders.map(f => `<li><button type="button" class="link" data-path="${esc(f.path)}">📁 ${esc(f.name)}</button></li>`).join('')
      || '<li class="muted small">No sub-folders.</li>';
  }
  document.querySelector('.picker').addEventListener('click', e => {
    const b = e.target.closest('[data-path]');
    if (b) browse(b.dataset.path);
  });
  scanBtn.addEventListener('click', async () => {
    scanBtn.disabled = true;
    try { await api('/api/scan', {method: 'POST', json: {path: current}}); refreshJobs(); }
    catch (e) { alert(e.message); }
    scanBtn.disabled = false;
  });
  browse('');

  // ------------------------------------------------------------ progress
  const tbody = document.querySelector('#queue tbody'), counts = document.getElementById('counts');
  const LABEL = {queued: 'waiting', running: 'working', done: 'done', failed: 'failed', cancelled: 'cancelled'};
  let timer = null;

  async function refreshJobs() {
    clearTimeout(timer);
    let d;
    try { d = await api('/api/jobs'); } catch (e) { timer = setTimeout(refreshJobs, 5000); return; }
    const c = d.counts, open = (c.queued || 0) + (c.running || 0);
    counts.textContent = [open && `${open} to do`, c.done && `${c.done} done`, c.failed && `${c.failed} failed`].filter(Boolean).join(' · ');
    if (VA.pill) { VA.pill.textContent = open; VA.pill.hidden = !open; }
    tbody.innerHTML = d.jobs.length ? d.jobs.map(j => {
      const name = j.kind === 'scan' ? `📁 ${esc(j.path)}` :
        (j.video_id ? `<a href="/video/${j.video_id}">${esc(j.name)}</a>` : esc(j.name));
      const status = j.status === 'running' ? esc(j.stage || 'working') : LABEL[j.status];
      const msg = j.message ? `<div class="small ${j.status === 'failed' ? 'error' : 'muted'}">${esc(j.message)}</div>` : '';
      const prog = j.status === 'running' ? `<progress max="1" value="${j.progress}"></progress>` :
        j.status === 'queued' ? '' : '';
      const act = ['queued', 'running'].includes(j.status) ? `<button type="button" class="link" data-cancel="${j.id}">Cancel</button>` : '';
      return `<tr class="st-${j.status}"><td>${name}</td><td>${status}${msg}</td><td>${prog}</td><td>${act}</td></tr>`;
    }).join('') : '<tr><td colspan="4" class="muted">Nothing yet. Uploaded files and folder scans show up here.</td></tr>';
    timer = setTimeout(refreshJobs, open ? 2000 : 8000);
  }
  tbody.addEventListener('click', async e => {
    const b = e.target.closest('[data-cancel]');
    if (b) { await api(`/api/jobs/${b.dataset.cancel}/cancel`, {method: 'POST'}); refreshJobs(); }
  });
  document.getElementById('clear').addEventListener('click', async () => { await api('/api/jobs/clear', {method: 'POST'}); refreshJobs(); });
  refreshJobs();
})();
