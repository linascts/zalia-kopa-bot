// Service worker + push subscription + small helpers. Works without it too.
(function () {
  const pub = document.body.dataset.vapid;
  const banner = document.getElementById('push-banner');

  function b64ToBytes(s) {
    const pad = '='.repeat((4 - (s.length % 4)) % 4);
    const raw = atob((s + pad).replace(/-/g, '+').replace(/_/g, '/'));
    return Uint8Array.from([...raw].map(c => c.charCodeAt(0)));
  }

  async function subscribe() {
    const reg = await navigator.serviceWorker.ready;
    let sub = await reg.pushManager.getSubscription();
    if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64ToBytes(pub) });
    await fetch('/api/push', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(sub) });
    return sub;
  }

  async function init() {
    if (!('serviceWorker' in navigator)) return;
    await navigator.serviceWorker.register('/sw.js', { scope: '/' });
    if (!banner || !('PushManager' in window) || !pub) {
      if (banner && !('PushManager' in window)) {
        banner.hidden = false;
        banner.querySelector('p').textContent = 'Šiame telefone pranešimai neveikia. iPhone: pridėkite programėlę prie pradžios ekrano (Bendrinti → „Pridėti prie pradžios ekrano“).';
        banner.querySelector('button').hidden = true;
      }
      return;
    }
    if (Notification.permission === 'granted') {
      try { await subscribe(); } catch (e) { banner.hidden = false; }
    } else {
      banner.hidden = false;
    }
    banner.querySelector('button').addEventListener('click', async () => {
      const p = await Notification.requestPermission();
      if (p !== 'granted') {
        banner.querySelector('p').textContent = 'Pranešimai užblokuoti. Atidarykite telefono nustatymus ir leiskite pranešimus šiai programėlei.';
        return;
      }
      try {
        await subscribe();
        await fetch('/api/push/test', { method: 'POST' });
        banner.hidden = true;
      } catch (e) {
        banner.querySelector('p').textContent = 'Nepavyko įjungti pranešimų. Paskambinkite Linui.';
      }
    });
  }
  init();

  // Checklist: save each tick immediately, no page reload.
  document.querySelectorAll('form.chk input[type=checkbox]').forEach(cb => {
    cb.addEventListener('change', () => {
      const f = cb.form, data = new FormData(f);
      data.set('on', cb.checked ? '1' : '0');
      fetch(f.action, { method: 'POST', body: data, headers: { 'x-fetch': '1' } })
        .then(r => { if (!r.ok) f.submit(); })
        .catch(() => f.submit());
      const n = document.querySelectorAll('form.chk input:checked').length;
      const c = document.getElementById('chk-count'); if (c) c.textContent = n;
    });
  });

  // Photo inputs submit as soon as a photo is chosen.
  document.querySelectorAll('input[data-autosubmit]').forEach(i =>
    i.addEventListener('change', () => { if (i.files.length) { i.closest('label').firstChild.textContent = '⏳ Įkeliama… '; i.form.submit(); } }));

  // ---- Darbai: change days in place. Only the content under the header is swapped and
  // slides; the header and the strip never re-render. Plain links still work without JS.
  const pane0 = document.getElementById('daypane');
  const strip = document.getElementById('wstrip');
  const month = document.getElementById('month-label');
  const calm = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const cache = new Map();   // day -> Promise<Document>

  function centre(chip, smooth) {
    if (!strip || !chip) return;
    const x = chip.offsetLeft - (strip.clientWidth - chip.clientWidth) / 2 - strip.offsetLeft;
    strip.scrollTo({ left: x, behavior: smooth && !calm ? 'smooth' : 'auto' });
  }

  function load(day) {
    if (!cache.has(day)) {
      cache.set(day, fetch('/?d=' + day, { credentials: 'same-origin' })
        .then(r => { if (!r.ok || r.redirected) throw new Error('nav'); return r.text(); })
        .then(t => new DOMParser().parseFromString(t, 'text/html'))
        .catch(e => { cache.delete(day); throw e; }));
    }
    return cache.get(day);
  }

  function prefetchAround(pane) {
    pane.querySelectorAll('.dayhead a[data-day]').forEach(a => load(a.dataset.day).catch(() => {}));
  }

  async function goDay(day) {
    const pane = document.getElementById('daypane');
    if (!pane || !day || day === pane.dataset.day) return;
    const dir = day > pane.dataset.day ? 'next' : 'prev';
    pane.classList.add('loading');
    let doc;
    try { doc = await load(day); } catch (e) { location.href = '/?d=' + day; return; }
    const fresh = doc.getElementById('daypane');
    if (!fresh) { location.href = '/?d=' + day; return; }
    fresh.classList.add('slide-' + dir);
    pane.replaceWith(fresh);
    history.replaceState({ day }, '', '/?d=' + day);
    // header state: selected chip, month, Šiandien pill
    if (strip) {
      strip.querySelectorAll('.wday.on').forEach(c => { c.classList.remove('on'); c.removeAttribute('aria-current'); });
      const chip = strip.querySelector('.wday[data-day="' + day + '"]');
      if (chip) { chip.classList.add('on'); chip.setAttribute('aria-current', 'date'); centre(chip, true); }
    }
    if (month) month.textContent = fresh.dataset.month;
    const pill = document.getElementById('pill-today');
    if (pill) pill.classList.toggle('is-today', pill.dataset.day === day);
    const pick = document.querySelector('.pick input[type=date]');
    if (pick) { pick.value = day; pick.dataset.orig = day; }
    window.scrollTo({ top: 0 });
    prefetchAround(fresh);
  }

  if (pane0 && strip) {
    document.addEventListener('click', e => {
      const a = e.target.closest('a.wday[data-day], .dayhead a[data-day], #pill-today');
      if (!a || e.metaKey || e.ctrlKey) return;
      e.preventDefault();
      goDay(a.dataset.day);
    });
    // swipe left/right on the day's content
    let x0 = null, y0 = 0;
    document.addEventListener('touchstart', e => {
      if (!e.target.closest('#daypane')) { x0 = null; return; }
      x0 = e.touches[0].clientX; y0 = e.touches[0].clientY;
    }, { passive: true });
    document.addEventListener('touchend', e => {
      if (x0 === null) return;
      const dx = e.changedTouches[0].clientX - x0, dy = e.changedTouches[0].clientY - y0; x0 = null;
      if (Math.abs(dx) < 70 || Math.abs(dy) > Math.abs(dx) * 0.6) return;
      const a = document.querySelector(dx < 0 ? '.dayhead a[data-dir="next"]' : '.dayhead a[data-dir="prev"]');
      if (a) goDay(a.dataset.day);
    });
    // month label follows the strip while it is scrolled by hand
    let raf = 0;
    strip.addEventListener('scroll', () => {
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(() => {
        const mid = strip.scrollLeft + strip.clientWidth / 2;
        let best = null, dist = 1e9;
        for (const d of strip.children) {
          const c = d.offsetLeft - strip.offsetLeft + d.clientWidth / 2, x = Math.abs(c - mid);
          if (x < dist) { dist = x; best = d; }
        }
        if (best && month && month.textContent !== best.dataset.month) month.textContent = best.dataset.month;
      });
    }, { passive: true });
    prefetchAround(pane0);
  }

  // Date picker: open the native picker; go to the day once the choice is complete.
  document.querySelectorAll('.pick input[type=date]').forEach(inp => {
    inp.addEventListener('click', () => { try { inp.showPicker(); } catch (e) {} });
    let t;
    const go = () => {
      clearTimeout(t);
      if (!inp.value || inp.value === inp.dataset.orig) return;
      if (pane0 && strip) goDay(inp.value); else inp.form.submit();
    };
    inp.addEventListener('change', () => { clearTimeout(t); t = setTimeout(go, 700); });
    inp.addEventListener('blur', go);
  });

  // Logout: forget cached pages on this device (they can include door codes).
  document.querySelectorAll('[data-logout]').forEach(a => a.addEventListener('click', () => {
    try { navigator.serviceWorker && navigator.serviceWorker.controller && navigator.serviceWorker.controller.postMessage('logout'); } catch (e) {}
    try { window.caches && caches.delete('zk-pages'); } catch (e) {}
  }));

  // Profile: notification status with enable and test buttons.
  const state = document.getElementById('push-state');
  if (state) {
    const en = document.getElementById('push-enable'), test = document.getElementById('push-test');
    const show = () => {
      if (!('Notification' in window) || !('PushManager' in window)) {
        state.textContent = 'Šiame telefone pranešimai neveikia. iPhone: pirmiausia pridėkite programėlę prie pradžios ekrano.';
        return;
      }
      const p = Notification.permission;
      state.textContent = p === 'granted' ? '✓ Pranešimai įjungti' : p === 'denied'
        ? 'Pranešimai užblokuoti. Leiskite juos telefono nustatymuose.' : 'Pranešimai dar neįjungti';
      en.hidden = p !== 'default'; test.hidden = p !== 'granted';
    };
    show();
    en.addEventListener('click', async () => {
      if ((await Notification.requestPermission()) === 'granted') { try { await subscribe(); } catch (e) {} }
      show();
    });
    test.addEventListener('click', async () => {
      try { await subscribe(); } catch (e) {}
      test.textContent = 'Siunčiama…';
      const r = await fetch('/api/push/test', { method: 'POST' }).then(r => r.json()).catch(() => ({ sent: 0 }));
      test.textContent = r.sent ? '✓ Išsiųsta – patikrinkite telefoną' : 'Nepavyko. Bandykite įjungti iš naujo.';
    });
  }

  // PIN keypad
  const pin = document.getElementById('pin');
  if (pin) {
    const dots = document.querySelectorAll('.dots i');
    const show = () => dots.forEach((d, i) => d.classList.toggle('on', i < pin.value.length));
    document.querySelectorAll('.keys button').forEach(b => b.addEventListener('click', () => {
      const k = b.dataset.k;
      if (k === 'del') pin.value = pin.value.slice(0, -1);
      else if (pin.value.length < 4) pin.value += k;
      show();
      if (pin.value.length === 4) pin.form.submit();
    }));
  }
})();
