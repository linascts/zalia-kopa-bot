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
      placeNow();
    } catch (e) { /* offline: try again on the next scroll */ }
    finally { loading = false; box.classList.remove('loading-' + side); }
  }

  // ---- now line: at the real time of day, moved every minute ----
  function placeNow() {
    const now = new Date();
    const today = now.getFullYear() + '-' + String(now.getMonth() + 1).padStart(2, '0') + '-' + String(now.getDate()).padStart(2, '0');
    const frac = (now.getHours() * 60 + now.getMinutes()) / 1440;
    box.querySelectorAll('.c2-chunk[data-start]').forEach(ch => {
      const d = Math.round((Date.parse(today + 'T12:00:00Z') - Date.parse(ch.dataset.start + 'T12:00:00Z')) / DAY);
      let line = ch.querySelector(':scope > .c2-now');
      if (d < 0 || d >= chunkDays) { if (line) line.remove(); return; }
      if (!line) { line = document.createElement('div'); line.className = 'c2-now'; line.setAttribute('aria-hidden', 'true'); ch.prepend(line); }
      line.style.setProperty('--now', (d + frac).toFixed(4));
    });
  }
  placeNow();
  setInterval(placeNow, 60000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) placeNow(); });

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

  // ---- a day cell with several things in it: tap anywhere in it and a large chooser pops out ----
  const esc = t => String(t || '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const WDL = ['Sk', 'Pr', 'An', 'Tr', 'Kt', 'Pn', 'Št'];
  function dayAt(x) {
    for (const d of box.querySelectorAll('.c2-head .c2-day')) {
      const r = d.getBoundingClientRect();
      if (x >= r.left && x < r.right) return d.dataset.date;
    }
    return null;
  }
  function itemsIn(row, day) {
    const out = [];
    row.querySelectorAll('[data-pk]').forEach(el => {
      const k = el.dataset.pk;
      if (!el.dataset.sheet && !el.href && !el.dataset.info) return;   // nothing to open (someone else's cleaning)
      if (k === 'bar' ? (el.dataset.from <= day && day <= el.dataset.to) : el.dataset.d === day) out.push(el);
    });
    const order = { bar: 0, clean: 1, task: 2 };
    // a handyman's day: "free" and "taken" can share a day (guests leave at 11, new ones at 15)
    out.sort((a, b) => order[a.dataset.pk] - order[b.dataset.pk] || (a.dataset.from || a.dataset.t || '').localeCompare(b.dataset.from || b.dataset.t || ''));
    return out;
  }
  let lastTap = null;
  function activate(el) {
    if (el.dataset.info && lastTap) { showPicker([el], lastTap.row, lastTap.day, lastTap.x, lastTap.y, true); return; }
    if (el.dataset.sheet) openSheet(el.dataset.sheet);
    else if (el.href) location.href = el.href;
  }
  let picker = null;
  function closePicker() {
    if (!picker) return;
    const p = picker; picker = null;
    p.classList.remove('on');
    setTimeout(() => p.remove(), calm ? 0 : 160);
  }
  const NOTE_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 4h10l4 4v12H5z"/><path d="M15 4v4h4M8 12h8M8 16h6"/></svg>';
  function showPicker(items, row, day, x, y, info) {
    closePicker();
    const name = row.querySelector('.c2-nt b');
    const d = new Date(day + 'T12:00:00');
    const head = (name ? name.textContent : '') + ' · ' + WDL[d.getDay()] + ' ' + day.slice(5);
    // A note shows once: on the cleaning (with who it is from) rather than again on the stay
    const bare = t => t.replace(/^(Išvykstantys|Atvykstantys): /, '');
    const shown = new Set();
    items.filter(el => el.dataset.pk === 'clean').forEach(el => (el.dataset.note || '').split('\n').forEach(t => t && shown.add(bare(t))));
    const noteOf = el => (el.dataset.note || '').split('\n').filter(t => t && (el.dataset.pk === 'clean' || !shown.has(bare(t))));
    const rows = items.map((el, i) => {
      const k = el.dataset.pk;
      const notes = noteOf(el).map(t => '<em class="pk-note">' + NOTE_SVG + '<span>' + esc(t) + '</span></em>').join('');
      let ic;
      if (k === 'bar') ic = '<span class="pk-ic pk-bar' + (el.dataset.ch ? ' ch-' + esc(el.dataset.ch) : '') + (el.dataset.info ? ' pk-' + esc(el.dataset.info) : '') + '"></span>';
      else if (k === 'clean') ic = '<span class="pk-ic pk-clean st-' + esc(el.dataset.st) + '">' + esc(el.dataset.who || '') + '</span>';
      else ic = '<span class="pk-ic pk-task st-' + esc(el.dataset.st) + (el.dataset.free ? ' free' : '') + '">' + (el.querySelector('svg') ? el.querySelector('svg').outerHTML : '') + '</span>';
      const what = el.dataset.info ? 'Butas' : k === 'bar' ? 'Rezervacija' : k === 'clean' ? 'Valymas' : 'Užduotis';
      const chev = el.dataset.info ? '' : '<svg class="pk-chev" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 5l7 7-7 7"/></svg>';
      return '<button type="button" class="pk-row' + (el.dataset.info ? ' info' : '') + '" data-i="' + i + '">' + ic + '<span class="pk-t"><small>' + what + '</small><b>' +
        esc(k === 'clean' ? el.dataset.pt.replace(/^Valymas · /, '') : el.dataset.pt) + '</b><span>' + esc(el.dataset.ps) + '</span>' + notes + '</span>' +
        chev + '</button>';
    }).join('');
    const p = document.createElement('div');
    p.className = 'pk';
    p.innerHTML = '<div class="pk-bg"></div><div class="pk-card" role="dialog" aria-label="' + esc(head) + '"><div class="pk-h">' + esc(head) + '</div>' + rows + '</div>';
    document.body.append(p);
    const card = p.querySelector('.pk-card');
    const vw = window.innerWidth, vh = window.innerHeight, w = Math.min(340, vw - 24);
    card.style.width = w + 'px';
    const h = card.offsetHeight;
    const left = Math.max(12, Math.min(vw - w - 12, x - w / 2));
    const top = Math.max(12, Math.min(vh - h - 90, y - h / 2));
    card.style.left = left + 'px'; card.style.top = top + 'px';
    card.style.transformOrigin = (x - left) + 'px ' + (y - top) + 'px';   // grows out of the tapped cell
    p.querySelector('.pk-bg').addEventListener('click', closePicker);
    p.querySelectorAll('.pk-row').forEach(b => b.addEventListener('click', () => {
      const el = items[+b.dataset.i]; closePicker();
      if (!el.dataset.info) activate(el);   // free / taken: nothing more to open
    }));
    picker = p;
    requestAnimationFrame(() => p.classList.add('on'));
  }
  box.addEventListener('click', e => {
    const row = e.target.closest('.c2-row[data-row]');
    if (!row || row.classList.contains('c2-head') || e.target.closest('.c2-name')) return;
    const day = dayAt(e.clientX);
    if (!day) return;
    const items = itemsIn(row, day);
    lastTap = { row, day, x: e.clientX, y: e.clientY };
    if (items.length === 1 && items[0].dataset.info) { e.preventDefault(); e.stopPropagation(); showPicker(items, row, day, e.clientX, e.clientY, true); return; }
    if (items.length < 2) {
      // one thing in the cell: tapping anywhere in the cell opens it
      if (items.length === 1 && !e.target.closest('[data-pk]')) { e.preventDefault(); e.stopPropagation(); activate(items[0]); }
      return;
    }
    e.preventDefault(); e.stopPropagation();
    showPicker(items, row, day, e.clientX, e.clientY);
  }, true);
  document.addEventListener('keydown', e => { if (e.key === 'Escape') closePicker(); });
  window.addEventListener('popstate', closePicker);

  goToday(false); updateToday(); updateMonth();
})();
