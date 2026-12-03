// Cleaner calendar: open on today, load two-week chunks as you scroll, and make the
// "Šiandien" button come alive (with an arrow) once today is out of view.
(function () {
  const root = document.documentElement;
  const appbar = document.getElementById('appbar');
  const setBarHeight = () => root.style.setProperty('--appbar-h', (appbar ? appbar.offsetHeight : 0) + 'px');
  setBarHeight();
  window.addEventListener('resize', setBarHeight);

  const box = document.getElementById('c2');
  const sheets = document.getElementById('c2-sheets');
  const btn = document.getElementById('go-today');
  if (!box) return;
  const DAY = 864e5;
  const iso = d => d.toISOString().slice(0, 10);
  const addDays = (s, n) => iso(new Date(Date.parse(s + 'T12:00:00Z') + n * DAY));
  const calm = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  const colWidth = () => { const d = box.querySelector('.c2-day'); return d ? d.offsetWidth : 52; };
  const nameWidth = () => { const n = box.querySelector('.c2-corner'); return n ? n.offsetWidth : 0; };
  const todayCell = () => box.querySelector('.c2-day.today');

  function goToday(animate) {
    const cell = todayCell();
    if (!cell) return;
    // Keep yesterday visible on the left, so today reads as "now".
    const x = cell.getBoundingClientRect().left - box.getBoundingClientRect().left + box.scrollLeft - nameWidth() - colWidth();
    box.scrollTo({ left: Math.max(0, x), behavior: animate && !calm ? 'smooth' : 'auto' });
  }
  if (btn) btn.addEventListener('click', () => goToday(true));

  // ---- "Šiandien" state: calm while today is visible, active with an arrow when it isn't ----
  let wasAway = false;
  function updateToday() {
    const cell = todayCell();
    if (!btn || !cell) return;
    const r = cell.getBoundingClientRect(), b = box.getBoundingClientRect();
    const left = b.left + nameWidth();
    const away = r.right < left + 8 || r.left > b.right - 8;
    btn.classList.toggle('away', away);
    btn.classList.toggle('left', away && r.right < left + 8);
    btn.classList.toggle('right', away && r.left > b.right - 8);
    if (away && !wasAway) {           // nudge once each time today leaves the screen
      btn.classList.remove('nudge'); void btn.offsetWidth; btn.classList.add('nudge');
    }
    wasAway = away;
  }

  // ---- month + year of the leftmost visible day, in the top bar ----
  const monthEl = document.getElementById('cal-month');
  function updateMonth() {
    if (!monthEl) return;
    const edge = box.getBoundingClientRect().left + nameWidth() + 2;
    let label = null;
    for (const d of box.querySelectorAll('.c2-head .c2-day')) {
      if (d.getBoundingClientRect().right > edge) { label = d.dataset.month; break; }
    }
    if (label && monthEl.textContent !== label) {
      monthEl.classList.remove('swap'); void monthEl.offsetWidth;
      monthEl.textContent = label;
      monthEl.classList.add('swap');
    }
  }

  // ---- lazy loading: fetch the next two weeks when the scroll nears an edge ----
  let loading = false;
  const chunkDays = +box.dataset.chunk || 14;
  const firstStart = () => box.querySelector('.c2-hchunk').dataset.start;
  const lastStart = () => { const all = box.querySelectorAll('.c2-hchunk'); return all[all.length - 1].dataset.start; };

  async function load(side) {
    if (loading) return;
    const start = side === 'prev' ? addDays(firstStart(), -chunkDays) : addDays(lastStart(), chunkDays);
    if (start < box.dataset.min || start > box.dataset.max) return;
    loading = true;
    box.classList.add('loading-' + side);
    try {
      const res = await fetch((box.dataset.src || '/kalendorius/dalis?nuo=') + start, { credentials: 'same-origin' });
      if (res.status !== 200) return;
      const tpl = document.createElement('template');
      tpl.innerHTML = await res.text();
      const before = box.scrollWidth;
      tpl.content.querySelectorAll('template[data-row]').forEach(t => {
        if (t.dataset.row === 'sheets') { sheets.append(t.content); return; }
        const row = box.querySelector('.c2-row[data-row="' + CSS.escape(t.dataset.row) + '"] .c2-tracks');
        if (!row) return;
        if (side === 'prev') row.prepend(t.content); else row.append(t.content);
      });
      // One bar per stay: keep the leftmost (it runs to the stay's end), drop repeats.
      box.querySelectorAll('.c2-row[data-row]').forEach(row => {
        const seen = new Set();
        row.querySelectorAll('.c2-bar[data-stay]').forEach(b => {
          if (seen.has(b.dataset.stay)) b.remove(); else seen.add(b.dataset.stay);
        });
      });
      // Prepending widens the grid on the left: shift the scroll so nothing jumps.
      if (side === 'prev') box.scrollLeft += box.scrollWidth - before;
    } catch (e) { /* offline: try again on the next scroll */ }
    finally { loading = false; box.classList.remove('loading-' + side); }
  }

  let raf = 0;
  box.addEventListener('scroll', () => {
    cancelAnimationFrame(raf);
    raf = requestAnimationFrame(() => {
      updateToday();
      updateMonth();
      const margin = colWidth() * 10;
      if (box.scrollLeft < margin) load('prev');
      else if (box.scrollLeft + box.clientWidth > box.scrollWidth - margin) load('next');
    });
  }, { passive: true });

  // ---- sheets (reservation details, legend) ----
  function openSheet(id) { const s = document.getElementById(id); if (s) s.classList.add('open'); }
  document.addEventListener('click', e => {
    const a = e.target.closest('[data-sheet]');
    if (a) { e.preventDefault(); openSheet(a.getAttribute('data-sheet')); return; }
    const c = e.target.closest('[data-close]');
    if (c) {
      e.preventDefault();
      c.closest('.sheet').classList.remove('open');
      if (location.hash) history.replaceState(null, '', location.pathname + location.search);
    }
  });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') document.querySelectorAll('.sheet.open').forEach(s => s.classList.remove('open'));
  });

  goToday(false); updateToday(); updateMonth();
})();
