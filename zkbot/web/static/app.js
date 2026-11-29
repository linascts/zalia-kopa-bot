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
