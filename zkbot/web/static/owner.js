/* Owners' app: numbers that count up, swipe between years, choosing dates for the owner's own stay. */
(() => {
  const calm = matchMedia('(prefers-reduced-motion: reduce)').matches;

  // ---- numbers count up from zero (Lithuanian format) ----
  const fmt = (v, dec) => {
    const s = Math.abs(v).toFixed(dec).replace('.', ',');
    const [i, f] = s.split(',');
    return (v < -0.004 ? '−' : '') + i.replace(/\B(?=(\d{3})+(?!\d))/g, '\u00a0') + (f ? ',' + f : '');
  };
  document.querySelectorAll('[data-count]').forEach(el => {
    const to = parseFloat(el.dataset.count);
    if (calm || !isFinite(to)) return;
    const dec = el.dataset.count.includes('.') ? 2 : 0;
    const suffix = el.dataset.suffix !== undefined ? el.dataset.suffix : (dec ? '\u00a0€' : '');
    const final = el.textContent;
    const t0 = performance.now(), dur = 900;
    const step = t => {
      const k = Math.min((t - t0) / dur, 1), e = 1 - Math.pow(1 - k, 3);
      el.textContent = k < 1 ? fmt(to * e, dec) + suffix : final;
      if (k < 1) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  });

  // ---- swipe a chart left/right for the next/previous year; the month header the same for months ----
  const swipe = (el, prev, next) => {
    let x0 = null, y0 = null;
    el.addEventListener('touchstart', e => { x0 = e.touches[0].clientX; y0 = e.touches[0].clientY; }, { passive: true });
    el.addEventListener('touchend', e => {
      if (x0 === null) return;
      const dx = e.changedTouches[0].clientX - x0, dy = e.changedTouches[0].clientY - y0;
      x0 = null;
      if (Math.abs(dx) < 60 || Math.abs(dy) > Math.abs(dx) * 0.7) return;
      const to = dx < 0 ? next : prev;
      if (!to) return;
      el.style.transition = 'transform .18s, opacity .18s';
      el.style.transform = `translateX(${dx < 0 ? -24 : 24}px)`; el.style.opacity = '.4';
      location.href = to;
    });
  };
  document.querySelectorAll('[data-swipe-year]').forEach(el => swipe(el, el.dataset.prev, el.dataset.next));
  const mh = document.querySelector('.own-month');
  if (mh) {
    const p = mh.querySelector('[data-swipe-prev]'), n = mh.querySelector('[data-swipe-next]');
    const hero = document.querySelector('.own-hero');
    if (hero && p && n) swipe(hero, p.href, n.href);
  }
  // keep the chosen year chip in view
  const yon = document.querySelector('.own-years a.on');
  if (yon) yon.scrollIntoView({ inline: 'center', block: 'nearest' });

  // ---- calendar: tap the arrival day, then the departure day ----
  const cal = document.getElementById('owncal');
  if (!cal) return;
  const busy = JSON.parse(cal.dataset.busy || '{}');
  const today = cal.dataset.today, max = +cal.dataset.max || 60;
  const bar = document.getElementById('ownsel');
  const txt = bar.querySelector('[data-sel-text]'), sub = bar.querySelector('[data-sel-sub]'), go = bar.querySelector('[data-sel-go]');
  const MONTHS = ['sausio', 'vasario', 'kovo', 'balandžio', 'gegužės', 'birželio', 'liepos', 'rugpjūčio', 'rugsėjo', 'spalio', 'lapkričio', 'gruodžio'];
  const nice = s => { const [y, m, d] = s.split('-').map(Number); return `${MONTHS[m - 1]} ${d} d.`; };
  const add = (s, n) => { const d = new Date(s + 'T12:00:00Z'); d.setUTCDate(d.getUTCDate() + n); return d.toISOString().slice(0, 10); };
  const nights = (a, b) => Math.round((new Date(b + 'T12:00:00Z') - new Date(a + 'T12:00:00Z')) / 864e5);
  const word = n => (n % 10 === 1 && n % 100 !== 11) ? 'naktis' : (n % 10 >= 2 && (n % 100 < 10 || n % 100 >= 20)) ? 'naktys' : 'naktų';
  let a = null, b = null;
  const paint = () => {
    cal.querySelectorAll('.cd[data-d]').forEach(c => {
      const d = c.dataset.d;
      c.classList.toggle('sel-a', d === a && !!b);
      c.classList.toggle('sel-b', d === b);
      c.classList.toggle('in-range', !!(a && b && d > a && d < b));
      if (d === a && !b) c.classList.add('sel-b'); // a lone first tap shows as a dot
    });
    bar.hidden = !a;
    go.disabled = !(a && b);
    if (a && !b) { txt.textContent = 'Atvykimas ' + nice(a); sub.textContent = 'Dabar paspauskite išvykimo dieną'; }
    if (a && b) { const n = nights(a, b); txt.textContent = `${nice(a)} – ${nice(b)}`; sub.textContent = `${n} ${word(n)}`; }
  };
  const nope = c => { c.classList.remove('nope'); void c.offsetWidth; c.classList.add('nope'); };
  const freeBetween = (x, y) => { for (let d = x; d < y; d = add(d, 1)) if (busy[d]) return false; return true; };
  cal.addEventListener('click', e => {
    const c = e.target.closest('.cd[data-d]');
    if (!c || c.disabled) return;
    const d = c.dataset.d;
    if (d < today) return;
    if (!a || b || d <= a) {
      if (busy[d]) { nope(c); return; }       // that night is taken: can't arrive then
      a = d; b = null;
    } else {
      if (!freeBetween(a, d) || nights(a, d) > max) { nope(c); return; }
      b = d;
    }
    paint();
  });
  bar.querySelector('[data-sel-clear]').addEventListener('click', () => { a = b = null; paint(); });
  go.addEventListener('click', () => {
    const sh = document.getElementById('sh-book');
    const f = sh.querySelector('form');
    f.nuo.value = a; f.iki.value = b;
    const n = nights(a, b);
    sh.querySelector('[data-book-dates]').textContent = `${nice(a)} – ${nice(b)}`;
    sh.querySelector('[data-book-nights]').textContent = `${n} ${word(n)}`;
    sh.classList.add('open');
    history.pushState({ sheet: 'sh-book' }, '');
  });
})();

// Mėnesių apskaita: by check-in or by nights (remembered on this device)
(function () {
  const seg = document.querySelector('[data-seg]');
  if (!seg) return;
  const panes = document.querySelectorAll('[data-seg-pane]');
  const show = (to, keep) => {
    seg.querySelectorAll('[data-seg-to]').forEach(b => b.setAttribute('aria-selected', b.dataset.segTo === to ? 'true' : 'false'));
    seg.dataset.on = to;
    panes.forEach(p => { p.hidden = p.dataset.segPane !== to; });
    if (keep) try { localStorage.setItem('zk_own_months', to); } catch (e) {}
  };
  let saved = null;
  try { saved = localStorage.getItem('zk_own_months'); } catch (e) {}
  show(saved === 'naktys' ? 'naktys' : 'atvykimas', false);
  seg.addEventListener('click', e => { const b = e.target.closest('[data-seg-to]'); if (b) show(b.dataset.segTo, true); });
})();
