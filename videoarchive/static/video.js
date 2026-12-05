// Video page: click a transcript line to jump there, find in transcript,
// start at ?t=, add description fields, refresh when processing finishes.
(() => {
  const player = document.getElementById('player');
  // If the browser can't decode this file, show the download fallback instead.
  if (player) {
    const fail = () => {
      player.remove();
      document.getElementById('no-play').hidden = false;
      const list = document.getElementById('transcript');
      if (list) list.classList.remove('seekable');
    };
    player.addEventListener('error', fail);
    player.addEventListener('loadedmetadata', () => {
      // Some files "load" but have no decodable picture (e.g. ProRes in Chrome).
      if (player.tagName === 'VIDEO' && player.videoWidth === 0) fail();
    });
  }
  const list = document.getElementById('transcript');
  const params = new URLSearchParams(location.search);

  if (player && params.get('t')) {
    const t = +params.get('t');
    player.addEventListener('loadedmetadata', () => { player.currentTime = t; }, {once: true});
  }

  if (list) {
    const items = [...list.children];
    if (player && list.classList.contains('seekable')) {
      list.addEventListener('click', e => {
        const li = e.target.closest('li');
        if (li && player.isConnected) { player.currentTime = +li.dataset.t; player.play(); }
      });
      player.addEventListener('timeupdate', () => {
        const t = player.currentTime;
        items.forEach((li, i) => li.classList.toggle('now',
          +li.dataset.t <= t && (i === items.length - 1 || +items[i + 1].dataset.t > t)));
      });
    }
    const f = document.getElementById('tfilter');
    const apply = () => {
      const words = f.value.toLowerCase().replace(/"/g, '').split(/\s+/).filter(Boolean);
      let first = null;
      items.forEach(li => {
        const hit = words.length > 0 && words.some(w => li.querySelector('.tx').textContent.toLowerCase().includes(w));
        li.classList.toggle('hit', hit);
        if (hit && !first) first = li;
      });
      const target = params.get('t') ? items.findLast(li => +li.dataset.t <= +params.get('t')) : first;
      if (target) list.scrollTop = target.offsetTop - list.offsetTop - 40;
    };
    f.addEventListener('input', () => { params.delete('t'); apply(); });
    apply();
  }

  const add = document.getElementById('add-field');
  if (add) add.addEventListener('click', () => {
    const row = document.querySelector('#meta .kv:last-child').cloneNode(true);
    row.querySelectorAll('input').forEach(i => { i.value = ''; });
    document.getElementById('meta').appendChild(row);
    row.querySelector('input').focus();
  });

  const job = document.getElementById('job');
  if (job) {
    const id = +job.dataset.job;
    const t = setInterval(async () => {
      try {
        const d = await VA.api('/api/jobs');
        const j = d.jobs.find(x => x.id === id);
        if (!j || !['queued', 'running'].includes(j.status)) { clearInterval(t); location.reload(); return; }
        document.getElementById('job-stage').textContent = j.status === 'queued' ? 'waiting in line' : j.stage;
        job.querySelector('progress').value = j.progress;
      } catch (e) {}
    }, 2000);
  }
})();
