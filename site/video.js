// Video page: copy location, transcript find-as-you-type, click-to-seek when a player exists.
(function () {
  document.addEventListener('click', e => {
    const b = e.target.closest('[data-copy]');
    if (!b) return;
    navigator.clipboard.writeText(b.dataset.copy).then(() => {
      const t = b.textContent; b.textContent = 'Copied'; setTimeout(() => b.textContent = t, 1200);
    });
  });

  // Return to the same search the visitor came from.
  const back = document.getElementById('back');
  if (back && document.referrer) {
    try {
      const r = new URL(document.referrer);
      if (r.origin === location.origin && !r.pathname.includes('/v/')) back.href = r.pathname + r.search;
    } catch (e) {}
  }

  const list = document.getElementById('transcript');
  if (!list) return;
  const player = document.getElementById('player');
  const items = [...list.children];
  if (player) {
    list.classList.add('seekable');
    list.addEventListener('click', e => {
      const li = e.target.closest('li');
      if (li) { player.currentTime = +li.dataset.t; player.play(); }
    });
    player.addEventListener('timeupdate', () => {
      const t = player.currentTime;
      items.forEach((li, i) => li.classList.toggle('now',
        +li.dataset.t <= t && (i === items.length - 1 || +items[i + 1].dataset.t > t)));
    });
    const start = new URLSearchParams(location.search).get('t');
    if (start) player.currentTime = +start;
  }

  const f = document.getElementById('tfilter');
  const apply = scroll => {
    const words = f.value.toLowerCase().replace(/"/g, '').split(/\s+/).filter(Boolean);
    let first = null;
    items.forEach(li => {
      const txt = li.querySelector('.tx').textContent.toLowerCase();
      const hit = words.length > 0 && words.some(w => txt.includes(w));
      li.classList.toggle('hit', hit);
      if (hit && !first) first = li;
    });
    if (scroll && first) list.scrollTop = first.offsetTop - list.offsetTop - 40;
  };
  f.addEventListener('input', () => apply(true));
  const q = new URLSearchParams(location.search).get('q');
  if (q) { f.value = q; apply(true); }
})();
