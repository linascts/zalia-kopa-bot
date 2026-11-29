// Cleaner calendar: list/calendar toggle, open on today, load two-week chunks as you scroll.
(function () {
  const root = document.documentElement;
  const appbar = document.getElementById('appbar');
  const setBarHeight = () => root.style.setProperty('--appbar-h', (appbar ? appbar.offsetHeight : 0) + 'px');
  setBarHeight();
  window.addEventListener('resize', setBarHeight);

  // ---- view toggle (remembered on this phone) ----
  const tabs = document.querySelectorAll('.seg [data-view]');
  const mark = () => tabs.forEach(b => b.setAttribute('aria-selected', String(b.dataset.view === root.dataset.calview)));
  tabs.forEach(b => b.addEventListener('click', () => {
    root.dataset.calview = b.dataset.view;
    try { localStorage.setItem('zk-calview', b.dataset.view); } catch (e) {}
    mark();
    goToday(false);
  }));
  mark();

  // ---- calendar grid ----
  const box = document.getElementById('c2');
  const sheets = document.getElementById('c2-sheets');
  const DAY = 864e5;
  const iso = d => d.toISOString().slice(0, 10);
  const addDays = (s, n) => iso(new Date(Date.parse(s + 'T12:00:00Z') + n * DAY));
  const smooth = !window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  function colWidth() { const d = box && box.querySelector('.c2-day'); return d ? d.offsetWidth : 56; }
  function nameWidth() { const n = box && box.querySelector('.c2-corner'); return n ? n.offsetWidth : 0; }

  function goToday(animate) {
    if (root.dataset.calview === 'list') {
      const t = document.querySelector('.ag-day.today') ||
        [...document.querySelectorAll('.ag-day')].find(s => s.dataset.date >= (box ? box.dataset.today : ''));
      if (t) window.scrollTo({ top: t.offsetTop - (appbar ? appbar.offsetHeight : 0) - 8, behavior: animate && smooth ? 'smooth' : 'auto' });
      else window.scrollTo({ top: 0 });
      return;
    }
    if (!box) return;
    const cell = box.querySelector('.c2-day.today');
    if (!cell) return;
    // Keep yesterday visible on the left, so today reads as "now".
    const x = cell.getBoundingClientRect().left - box.getBoundingClientRect().left + box.scrollLeft - nameWidth() - colWidth();
    box.scrollTo({ left: Math.max(0, x), behavior: animate && smooth ? 'smooth' : 'auto' });
  }
  const todayBtn = document.getElementById('go-today');
  if (todayBtn) todayBtn.addEventListener('click', () => goToday(true));

  // Lazy loading: when the scroll gets near either end, fetch the next two weeks.
  let loading = false;
  const chunkDays = box ? +box.dataset.chunk : 14;
  const firstStart = () => box.querySelector('.c2-hchunk').dataset.start;
  const lastStart = () => { const all = box.querySelectorAll('.c2-hchunk'); return all[all.length - 1].dataset.start; };

  async function load(side) {
    if (loading || !box) return;
    const start = side === 'prev' ? addDays(firstStart(), -chunkDays) : addDays(lastStart(), chunkDays);
    if (start < box.dataset.min || start > box.dataset.max) return;
    loading = true;
    box.classList.add('loading-' + side);
    try {
      const res = await fetch('/kalendorius/dalis?nuo=' + start, { credentials: 'same-origin' });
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
      // Prepending widens the grid on the left: shift the scroll so nothing jumps.
      if (side === 'prev') box.scrollLeft += box.scrollWidth - before;
    } catch (e) { /* offline: try again on the next scroll */ }
    finally { loading = false; box.classList.remove('loading-' + side); }
  }

  if (box) {
    let raf = 0;
    box.addEventListener('scroll', () => {
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(() => {
        const margin = colWidth() * 10;
        if (box.scrollLeft < margin) load('prev');
        else if (box.scrollLeft + box.clientWidth > box.scrollWidth - margin) load('next');
      });
    }, { passive: true });
  }

  // ---- reservation detail sheets ----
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

  requestAnimationFrame(() => goToday(false));
})();
