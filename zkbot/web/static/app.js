// Service worker + push subscription + small helpers. Works without it too.
(function () {
  const pub = document.body.dataset.vapid;
  const banner = document.getElementById('push-banner');

  function b64ToBytes(s) {
    const pad = '='.repeat((4 - (s.length % 4)) % 4);
    const raw = atob((s + pad).replace(/-/g, '+').replace(/_/g, '/'));
    return Uint8Array.from([...raw].map(c => c.charCodeAt(0)));
  }

  // Inside the iPhone/Android app (Capacitor) notifications come through Firebase, not Web Push.
  const cap = window.Capacitor;
  const FM = cap && cap.isNativePlatform && cap.isNativePlatform() && cap.Plugins && cap.Plugins.FirebaseMessaging;
  const nativePerm = async () => {
    const r = await FM.checkPermissions();
    return r.receive === 'granted' ? 'granted' : r.receive === 'denied' ? 'denied' : 'default';
  };
  const requestPerm = async () => FM
    ? ((await FM.requestPermissions()).receive === 'granted' ? 'granted' : 'denied')
    : Notification.requestPermission();
  async function subscribeNative() {
    if (cap.getPlatform() === 'android') {
      try { await FM.createChannel({ id: 'darbai', name: 'Darbai', importance: 5, visibility: 1, vibration: true }); } catch (e) {}
    }
    const { token } = await FM.getToken();
    await fetch('/api/push/native', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token }) });
    return token;
  }
  if (FM) {
    // Tapping a notification opens the page it is about.
    FM.addListener('notificationActionPerformed', e => {
      const url = e && e.notification && e.notification.data && e.notification.data.url;
      if (url && url.startsWith('/')) location.href = url;
    });
    FM.addListener('tokenReceived', () => { subscribeNative().catch(() => {}); });
  }

  async function subscribe() {
    if (FM) return subscribeNative();
    const reg = await navigator.serviceWorker.ready;
    let sub = await reg.pushManager.getSubscription();
    if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64ToBytes(pub) });
    await fetch('/api/push', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(sub) });
    return sub;
  }

  async function initNative() {
    if (!banner) return;
    const p = await nativePerm();
    if (p === 'granted') { try { await subscribeNative(); } catch (e) { banner.hidden = false; } }
    else banner.hidden = false;
    banner.querySelector('button').addEventListener('click', async () => {
      if ((await requestPerm()) !== 'granted') {
        banner.querySelector('p').textContent = 'Pranešimai užblokuoti. Atidarykite telefono nustatymus ir leiskite pranešimus šiai programėlei.';
        return;
      }
      try {
        await subscribeNative();
        await fetch('/api/push/test', { method: 'POST' });
        banner.hidden = true;
      } catch (e) {
        banner.querySelector('p').textContent = 'Nepavyko įjungti pranešimų. Paskambinkite Linui.';
      }
    });
  }

  async function init() {
    if (FM) return initNative();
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


  // ---- app icon badge = unread notifications (fails silently where unsupported) ----
  const un = document.body.dataset.unread;
  if (un !== undefined && 'setAppBadge' in navigator) {
    try { (+un ? navigator.setAppBadge(+un) : navigator.clearAppBadge()).catch(() => {}); } catch (e) {}
  }

  // ---- iOS 26: after the keyboard (or a redirect) the visual viewport can stay shifted, and the
  // bottom bar floats up mid-screen. Keep bottom-fixed things on the visible bottom edge. ----
  const vv = window.visualViewport;
  if (vv) {
    const typing = () => { const a = document.activeElement; return a && a.matches('input:not([type=radio]):not([type=checkbox]), textarea, select'); };
    let raf = 0;
    const fixBottom = () => {
      raf = 0;
      const d = typing() ? 0 : Math.round(vv.offsetTop + vv.height - window.innerHeight);
      document.documentElement.style.setProperty('--vv-shift', Math.abs(d) > 1 && Math.abs(d) < 400 ? d + 'px' : '0px');
    };
    const queue = () => { if (!raf) raf = requestAnimationFrame(fixBottom); };
    vv.addEventListener('resize', queue); vv.addEventListener('scroll', queue);
    window.addEventListener('scroll', queue, { passive: true });
    window.addEventListener('pageshow', queue); document.addEventListener('focusout', () => setTimeout(queue, 350));
    queue();
  }

  // ---- motion helpers: entry animation plays once; quick dim when leaving a page ----
  const root = document.documentElement;
  setTimeout(() => root.classList.add('settled'), 700);
  window.addEventListener('pageshow', e => { root.classList.remove('leaving'); if (e.persisted) root.classList.add('settled'); });
  document.addEventListener('click', e => {
    const a = e.target.closest('a[href]');
    if (!a || e.defaultPrevented || e.metaKey || e.ctrlKey || e.shiftKey || a.target || a.hasAttribute('download')) return;
    if (a.dataset.day || a.dataset.dir) return;                 // Darbai swaps days in place
    const u = new URL(a.href, location.href);
    if (u.origin !== location.origin || (u.pathname === location.pathname && u.search === location.search)) return;
    root.classList.add('leaving');
    setTimeout(() => root.classList.remove('leaving'), 2500);    // never stay dimmed
  });

  // ---- chat about a cleaning: polls every 3 s while visible, sends with fetch ----
  const chatEl = document.querySelector('.chat[data-url]');
  if (chatEl) {
    const url = chatEl.dataset.url, meAdmin = chatEl.dataset.admin === '1';
    const log = chatEl.querySelector('.chat-log'), form = chatEl.querySelector('.chat-form');
    const ta = form.querySelector('textarea'), file = form.querySelector('input[type=file]');
    let last = 0, busy = false, timer;
    const n0 = new Date(), today = n0.getFullYear() + '-' + String(n0.getMonth() + 1).padStart(2, '0') + '-' + String(n0.getDate()).padStart(2, '0');
    const esc = s => s.replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
    const ymd = d => d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
    const yesterday = ymd(new Date(n0.getTime() - 864e5));
    const MON = ['saus.', 'vas.', 'kov.', 'bal.', 'geg.', 'birž.', 'liep.', 'rugpj.', 'rugs.', 'spal.', 'lapkr.', 'gruod.'];
    const dayName = d => d === today ? 'Šiandien' : d === yesterday ? 'Vakar' : MON[+d.slice(5, 7) - 1] + ' ' + (+d.slice(8, 10)) + ' d.';
    let lastDay = '', lastWho = null, seen = 0;
    const receipt = () => {   // "Išsiųsta" / "Matė" under my newest message, like messaging apps
      log.querySelectorAll('.seen-tag').forEach(x => x.remove());
      const mineAll = log.querySelectorAll('.msg.me');
      const lastMine = mineAll[mineAll.length - 1];
      if (!lastMine) return;
      const t = document.createElement('div');
      t.className = 'seen-tag' + (+lastMine.dataset.id <= seen ? ' ok' : '');
      t.textContent = +lastMine.dataset.id <= seen ? 'Matė' : 'Išsiųsta';
      lastMine.after(t);
    };
    const add = (msgs, s) => {
      if (s !== undefined) seen = Math.max(seen, s);
      if (!msgs.length) { receipt(); return; }
      const empty = log.querySelector('.chat-empty'); if (empty) empty.remove();
      const near = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
      msgs.forEach(m => {
        if (m.id <= last) return;
        last = m.id;
        const mine = meAdmin ? m.admin : (!m.admin && String(m.cid) === chatEl.dataset.me);
        if (m.day !== lastDay) {
          const sep = document.createElement('div');
          sep.className = 'day-sep'; sep.innerHTML = '<span>' + dayName(m.day) + '</span>';
          log.appendChild(sep); lastDay = m.day; lastWho = null;
        }
        const who = (m.admin ? 'a' : 'c' + m.cid);
        const d = document.createElement('div');
        d.className = 'msg ' + (mine ? 'me' : 'them') + (who === lastWho ? ' cont' : '');
        d.dataset.id = m.id;
        d.innerHTML = (mine || who === lastWho ? '' : '<b class="msg-who">' + esc(m.who) + '</b>') +
          (m.photo ? '<a href="' + m.photo + '" target="_blank"><img src="' + m.photo + '" alt="Nuotrauka" loading="lazy"></a>' : '') +
          (m.text ? '<span class="msg-text">' + esc(m.text) + '</span>' : '') +
          '<small>' + m.at + '</small>';
        log.appendChild(d);
        lastWho = who;
      });
      receipt();
      if (near || busy) log.scrollTop = log.scrollHeight;
    };
    const poll = () => fetch(url + '?after=' + last, { cache: 'no-store' }).then(r => r.ok ? r.json() : null)
      .then(j => j && add(j.messages, j.seen)).catch(() => {});
    const loop = () => { clearTimeout(timer); if (!document.hidden) poll(); timer = setTimeout(loop, 3000); };
    document.addEventListener('visibilitychange', () => { if (!document.hidden) loop(); });
    poll().then(() => { log.scrollTop = log.scrollHeight; timer = setTimeout(loop, 3000); });
    const send = text => {
      const body = new FormData(form);
      if (text !== undefined) body.set('text', text);
      body.set('after', last);
      if (!String(body.get('text') || '').trim() && !(file.files && file.files.length)) return;
      busy = true;
      form.classList.add('sending');
      return fetch(url, { method: 'POST', body, headers: { 'x-fetch': '1' } })
        .then(r => r.ok ? r.json() : Promise.reject(r))
        .then(j => { add(j.messages, j.seen); ta.value = ''; file.value = ''; ta.style.height = ''; chatEl.classList.remove('has-photo'); })
        .catch(() => alert('Nepavyko išsiųsti. Patikrinkite internetą.'))
        .finally(() => { busy = false; form.classList.remove('sending'); });
    };
    form.addEventListener('submit', e => { e.preventDefault(); send(); });
    ta.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey && meAdmin) { e.preventDefault(); send(); } });
    ta.addEventListener('input', () => { ta.style.height = ''; ta.style.height = Math.min(ta.scrollHeight, 140) + 'px'; });
    file.addEventListener('change', () => chatEl.classList.toggle('has-photo', file.files.length > 0));
    chatEl.querySelectorAll('.chat-quick button').forEach(b => b.addEventListener('click', () => send(b.dataset.q)));
  }

  // Inventory: each change saves itself (slider on release, counts after a short pause).
  const inv = document.querySelector('.inv[data-url]');
  if (inv) {
    const toast = document.getElementById('inv-toast');
    let toastT;
    const say = (text, err) => {
      toast.textContent = text; toast.classList.toggle('err', !!err); toast.classList.add('on');
      clearTimeout(toastT); toastT = setTimeout(() => toast.classList.remove('on'), 1600);
    };
    const STEPS = { 0: 'Baigėsi', 25: '¼', 50: '½', 75: '¾', 100: 'Pilna' };
    const BAD = '.st-out, .st-low, .st-short';
    const tally = () => {  // category chips and the header follow every change at once
      let all = 0;
      inv.querySelectorAll('.inv-cat').forEach(cat => {
        const n = cat.querySelectorAll('.inv-item:is(' + BAD + ')').length, chip = cat.querySelector('summary .inv-chip');
        all += n;
        if (chip) { chip.textContent = n ? n + ' trūksta' : 'viskas gerai'; chip.classList.toggle('ok', !n); }
      });
      const hd = document.getElementById('inv-head');
      if (hd) hd.textContent = 'Inventorius' + (all ? ' · ' + all + ' trūksta' : '');
    };
    const paint = (el, state, value) => {
      el.className = el.className.replace(/\bst-\S+/g, '').trim() + ' st-' + state +
        (el.classList.contains('lvl') && state === 'ok' && value < 100 ? ' st-mid' : '');
      tally();
    };
    // Back to a page restored from the browser cache: reload so counts are fresh.
    window.addEventListener('pageshow', e => { if (e.persisted) location.reload(); });
    const save = (el, value) => {
      const body = new FormData(); body.set('item', el.dataset.item); body.set('value', value);
      return fetch(inv.dataset.url, { method: 'POST', body, headers: { 'x-fetch': '1' } })
        .then(r => r.ok ? r.json() : Promise.reject(r))
        .then(j => {
          paint(el, j.state, j.value);
          el.querySelector('.inv-val').textContent = j.label.replace(' / ', '/');
          const h = el.querySelector('.inv-hint'); if (h) h.textContent = j.hint === 'be rezervo' ? '' : j.hint;
          el.classList.remove('saved'); void el.offsetWidth; el.classList.add('saved');
          say('Išsaugota ✓');
        })
        .catch(() => say('Neišsaugota – patikrinkite internetą', true));
    };
    inv.querySelectorAll('.inv-item.lvl').forEach(el => {
      const low = +el.dataset.low, val = el.querySelector('.inv-val');
      el.querySelectorAll('.seg button').forEach(b => b.addEventListener('click', () => {
        const v = +b.dataset.v;
        el.querySelectorAll('.seg button').forEach(x => {
          x.classList.toggle('fill', +x.dataset.v <= v);
          x.classList.toggle('cur', x === b);
          x.setAttribute('aria-checked', x === b ? 'true' : 'false');
        });
        val.textContent = STEPS[v];
        paint(el, v <= 0 ? 'out' : v <= low ? 'low' : 'ok', v);
        save(el, v);
      }));
    });
    inv.querySelectorAll('.inv-item.cnt').forEach(el => {
      let t;
      const target = +el.dataset.target;
      el.querySelectorAll('.inv-btn').forEach(b => b.addEventListener('click', () => {
        const cur = el.dataset.value === '' ? target : +el.dataset.value;
        const v = Math.max(0, cur + +b.dataset.d);
        el.dataset.value = v;
        const vEl = el.querySelector('.inv-val');
        vEl.textContent = v + '/' + target;
        vEl.classList.remove('flip-up', 'flip-down'); void vEl.offsetWidth;
        vEl.classList.add(+b.dataset.d > 0 ? 'flip-up' : 'flip-down');
        const d = v - target, h = el.querySelector('.inv-hint');
        h.textContent = d < 0 ? 'trūksta ' + (-d) : d > 0 ? '+' + d + ' rezerve' : '';
        paint(el, v <= 0 && target > 0 ? 'out' : v < target ? 'short' : 'ok', v);
        clearTimeout(t); t = setTimeout(() => save(el, v), 600);
      }));
    });
  }

  // Photo inputs submit as soon as a photo is chosen.
  document.querySelectorAll('input[data-autosubmit]').forEach(i =>
    i.addEventListener('change', () => { if (i.files.length) { (i.closest('label').querySelector('span') || i.closest('label')).textContent = 'Įkeliama…'; i.form.submit(); } }));

  // ---- Darbai: change days in place. Only the content under the header is swapped and
  // slides; the header and the strip never re-render. Plain links still work without JS.
  const pane0 = document.getElementById('daypane');
  // Back from a job (browser cache): reload so the day counts are current
  if (document.getElementById('wstrip')) window.addEventListener('pageshow', e => { if (e.persisted) location.reload(); });
  const strip = document.getElementById('wstrip');
  const month = document.getElementById('month-label');
  const calm = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const cache = new Map();   // day -> Promise<Document>
  const base = (strip && strip.dataset.base) || '/?d=';  // the admin Lenta uses /admin?d=

  function centre(chip, smooth) {
    if (!strip || !chip) return;
    const x = chip.offsetLeft - (strip.clientWidth - chip.clientWidth) / 2 - strip.offsetLeft;
    strip.scrollTo({ left: x, behavior: smooth && !calm ? 'smooth' : 'auto' });
  }

  function load(day) {
    if (!cache.has(day)) {
      cache.set(day, fetch(base + day, { credentials: 'same-origin' })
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
    try { doc = await load(day); } catch (e) { location.href = base + day; return; }
    const fresh = doc.getElementById('daypane');
    if (!fresh) { location.href = base + day; return; }
    fresh.classList.add('slide-' + dir);
    root.classList.add('settled');  // the swapped-in day uses its slide, not the entry stagger
    pane.replaceWith(fresh);
    history.replaceState({ day }, '', base + day);
    // header state: selected chip, month, Šiandien pill
    if (strip) {
      strip.querySelectorAll('.wday.on').forEach(c => { c.classList.remove('on'); c.removeAttribute('aria-current'); });
      const chip = strip.querySelector('.wday[data-day="' + day + '"]');
      if (chip) { chip.classList.add('on'); chip.setAttribute('aria-current', 'date'); centre(chip, true); }
    }
    if (month) month.textContent = window.zkMonth ? zkMonth(fresh.dataset.month) : fresh.dataset.month;
    const pill = document.getElementById('pill-today');
    if (pill) {
      pill.classList.toggle('is-today', pill.dataset.day === day);
      pill.querySelector('.arr-l').hidden = day < pill.dataset.day;   // the arrow points back to today
      pill.querySelector('.arr-r').hidden = day >= pill.dataset.day;
    }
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
        const ml = best && (window.zkMonth ? zkMonth(best.dataset.month) : best.dataset.month);
        if (best && month && month.textContent !== ml) month.textContent = ml;
      });
    }, { passive: true });
    prefetchAround(pane0);
  }

  // Date picker (Lithuanian sheet from datepicker.js): go to the chosen day.
  document.querySelectorAll('.pick input[data-ltdp-trigger]').forEach(inp => {
    const lab = inp.closest('label');
    lab.addEventListener('click', e => {
      if (!window.ltDatePicker) return;
      e.preventDefault();
      window.ltDatePicker.open({
        value: inp.value, min: inp.getAttribute('min'), max: inp.getAttribute('max'),
        onPick: v => {
          if (v === inp.dataset.orig) return;
          inp.value = v;
          if (pane0 && strip) goDay(v); else inp.form.submit();
        },
      });
    });
  });

  // ---- Admin on a phone: bottom sheets, one-tap choices, quick day chips ----
  const openSheet = id => {
    const sh = document.getElementById(id);
    if (!sh) return;
    sh.classList.add('open');
    history.pushState({ sheet: id }, '');   // the phone's Back button closes the sheet
  };
  // One "who does it" sheet for a whole list: the tapped button says which task and who has it now.
  const prepAssign = btn => {
    const sh = document.getElementById(btn.dataset.msheet);
    const f = sh && sh.querySelector('form[data-assign-form]') || (sh && sh.querySelector('form'));
    if (!f) return;
    f.action = btn.dataset.assign;
    f.classList.remove('busy');
    const cur = (btn.dataset.cur || '').split(',');
    f.querySelectorAll('input[type=radio]').forEach(r => { r.checked = r.value === btn.dataset.cur; });
    f.querySelectorAll('input[type=checkbox][data-multi]').forEach(r => { r.checked = cur.includes(r.value); });
    sh.querySelectorAll('[data-fill]').forEach(el => { el.value = btn.dataset[el.dataset.fill] || ''; });
    const t = sh.querySelector('[data-assign-title]');
    if (t) t.textContent = btn.dataset.title || '';
  };
  const closeSheets = () => document.querySelectorAll('.sheet.open').forEach(s => s.classList.remove('open'));
  document.addEventListener('click', e => {
    const o = e.target.closest('[data-msheet]');
    if (o) { e.preventDefault(); if (o.dataset.assign) prepAssign(o); openSheet(o.dataset.msheet); return; }
    const c = e.target.closest('.sheet [data-close]');
    if (c && !document.getElementById('c2')) { e.preventDefault(); if (history.state && history.state.sheet) history.back(); else closeSheets(); }
  });
  window.addEventListener('popstate', () => { if (!document.getElementById('c2')) closeSheets(); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape') closeSheets(); });
  document.querySelectorAll('form[data-autosubmit-radio]').forEach(f => f.addEventListener('change', e => {
    if (e.target.type !== 'radio') return;
    f.classList.add('busy');
    setTimeout(() => f.submit(), 180);   // let the tick show first
  }));
  document.querySelectorAll('.sheet[data-open-now]').forEach(sh => openSheet(sh.id));
  // New task: "in an apartment" needs the apartment; an administration to-do doesn't.
  document.querySelectorAll('form[data-newtask]').forEach(f => {
    const t = f.elements.title;
    const sync = () => {
      const office = f.elements.vieta.value === 'admin';
      f.classList.toggle('office', office);
      f.elements.objektas.required = !office;
      t.placeholder = office ? t.dataset.phOffice : t.dataset.phFlat;
    };
    f.addEventListener('change', sync); sync();
  });
  document.querySelectorAll('[data-set-date]').forEach(b => {
    const inp = b.closest('form').querySelector('input[name=diena]');
    const mark = () => b.closest('.daychips').querySelectorAll('.dch').forEach(x => x.classList.toggle('on', x.dataset.setDate === inp.value));
    b.addEventListener('click', () => { inp.value = b.dataset.setDate; inp.dispatchEvent(new Event('ltdp:update')); mark(); });
    inp.addEventListener('change', mark); mark();
  });

  // Nedirbsiu: an "until" day before the new "from" day is cleared.
  document.querySelectorAll('.off-form').forEach(f => f.elements.nuo && f.elements.nuo.addEventListener('change', () => {
    if (f.elements.iki.value && f.elements.iki.value < f.elements.nuo.value) {
      f.elements.iki.value = '';
      f.elements.iki.dispatchEvent(new Event('ltdp:update'));
    }
  }));

  // Logout: forget cached pages on this device (they can include door codes).
  document.querySelectorAll('[data-logout]').forEach(a => a.addEventListener('click', () => {
    try { navigator.serviceWorker && navigator.serviceWorker.controller && navigator.serviceWorker.controller.postMessage('logout'); } catch (e) {}
    try { window.caches && caches.delete('zk-pages'); } catch (e) {}
    try { FM && FM.deleteToken(); } catch (e) {}   // the next person on this phone gets their own token
  }));

  // Profile: notification status with enable and test buttons.
  const state = document.getElementById('push-state');
  if (state) {
    const en = document.getElementById('push-enable'), test = document.getElementById('push-test');
    const show = async () => {
      if (FM) {
        const p = await nativePerm();
        state.textContent = p === 'granted' ? '✓ Pranešimai įjungti' : p === 'denied'
          ? 'Pranešimai užblokuoti. Leiskite juos telefono nustatymuose.' : 'Pranešimai dar neįjungti';
        en.hidden = p !== 'default'; test.hidden = p !== 'granted';
        return;
      }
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
      if ((await requestPerm()) === 'granted') { try { await subscribe(); } catch (e) {} }
      show();
    });
    test.addEventListener('click', async () => {
      try { await subscribe(); } catch (e) {}
      test.textContent = 'Siunčiama…';
      const r = await fetch('/api/push/test', { method: 'POST' }).then(r => r.json()).catch(() => ({ sent: 0 }));
      test.textContent = r.sent ? '✓ Išsiųsta – patikrinkite telefoną' : 'Nepavyko. Bandykite įjungti iš naujo.';
    });
  }

  // List filter + search (admin tasks, conversations): chips [data-f], a person picker [data-f-who] and a
  // search box [data-q-input] filter the items carrying data-q, right in the browser; state kept in the URL.
  const tf = document.querySelector('[data-tfilter]');
  if (tf) {
    const items = [...document.querySelectorAll('[data-q]')];
    const chips = [...tf.querySelectorAll('[data-f]')];
    const who = tf.querySelector('[data-f-who]');
    const q = tf.querySelector('[data-q-input]');
    const qx = tf.querySelector('[data-q-clear]');
    const empty = document.querySelector('[data-empty]');
    const url = new URL(location.href);
    let f = url.searchParams.get('kas') || tf.dataset.start || (chips[0] && chips[0].dataset.f) || '';
    if (who && [...who.options].some(o => o.value && o.value === f)) who.value = f;
    q.value = url.searchParams.get('q') || '';
    const fold = t => t.toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '');
    const keep = el => {
      if (f === 'mano') return el.hasAttribute('data-mine');
      if (f === 'naujos') return el.hasAttribute('data-new');
      if (f === 'laisvos') return el.dataset.who === '';
      if (f === 'visos' || f === '' || chips.some(c => c.dataset.f === f)) return true;
      return el.dataset.who === f;
    };
    const apply = () => {
      const words = fold(q.value.trim()).split(/\s+/).filter(Boolean);
      let shown = 0;
      items.forEach(el => {
        const hay = fold(el.dataset.q || '');
        const ok = keep(el) && words.every(w => hay.includes(w));
        el.hidden = !ok; if (ok) shown++;
      });
      document.querySelectorAll('[data-sec]').forEach(sec => {
        const n = sec.querySelectorAll('[data-q]:not([hidden])').length;
        sec.hidden = !n; const c = sec.querySelector('[data-n]'); if (c) c.textContent = n;
      });
      if (empty) empty.hidden = !!shown || !items.length;
      chips.forEach(c => c.classList.toggle('on', c.dataset.f === f));
      if (who) who.classList.toggle('on', !!who.value);
      if (qx) qx.hidden = !q.value;
      const u = new URL(location.href);
      f && f !== 'visos' ? u.searchParams.set('kas', f) : u.searchParams.delete('kas');
      q.value ? u.searchParams.set('q', q.value) : u.searchParams.delete('q');
      history.replaceState(history.state, '', u);
      document.querySelectorAll('input[name="back"][data-back-here]').forEach(b => { b.value = u.pathname + u.search; });
    };
    chips.forEach(c => c.addEventListener('click', () => { f = c.dataset.f; if (who) who.value = ''; apply(); }));
    if (who) who.addEventListener('change', () => { f = who.value || tf.dataset.start || ''; apply(); });
    q.addEventListener('input', apply);
    if (qx) qx.addEventListener('click', () => { q.value = ''; apply(); q.focus(); });
    apply();
  }

  // PIN keypad
  const pin = document.getElementById('pin');
  if (pin) {
    const dots = document.querySelectorAll('.dots i');
    const show = () => dots.forEach((d, i) => d.classList.toggle('on', i < pin.value.length));
    if (document.querySelector('.err')) document.querySelector('.dots').classList.add('shake');
    document.querySelectorAll('.keys button').forEach(b => b.addEventListener('click', () => {
      const k = b.dataset.k;
      if (k === 'del') pin.value = pin.value.slice(0, -1);
      else if (pin.value.length < 4) pin.value += k;
      show();
      if (pin.value.length === 4) pin.form.submit();
    }));
  }
})();
