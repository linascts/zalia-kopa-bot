// Žalia Kopa service worker: loud push notifications, plus an app shell that keeps
// working on a weak connection (stairwells, basements).
const V = '__VERSION__';
const SHELL = 'zk-shell-' + V;
const PAGES = 'zk-pages';
const SHELL_FILES = [
  '/static/app.css?v=' + V, '/static/app.js?v=' + V, '/static/datepicker.js?v=' + V, '/static/calendar.css?v=' + V,
  '/static/icon-192.png', '/offline',
];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(SHELL).then(c => c.addAll(SHELL_FILES)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', e => {
  e.waitUntil((async () => {
    for (const k of await caches.keys()) if (k.startsWith('zk-shell-') && k !== SHELL) await caches.delete(k);
    await self.clients.claim();
  })());
});

self.addEventListener('message', e => {
  // Sent on logout: forget cached pages (they may hold door codes).
  if (e.data === 'logout') e.waitUntil(caches.delete(PAGES));
});

self.addEventListener('fetch', e => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== location.origin) return;
  if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/admin') || url.pathname.startsWith('/nuotrauka/')) return;

  if (url.pathname.startsWith('/static/')) {
    // Versioned files never change: cache first.
    e.respondWith(caches.match(req).then(hit => hit || fetch(req).then(res => {
      if (res.ok) { const copy = res.clone(); caches.open(SHELL).then(c => c.put(req, copy)); }
      return res;
    })));
    return;
  }

  if (req.mode === 'navigate') {
    // Pages: always try the network first so data is fresh; fall back to the last copy.
    e.respondWith((async () => {
      try {
        const res = await fetch(req);
        if (res.ok && !res.redirected) {
          const copy = res.clone();
          caches.open(PAGES).then(c => c.put(req, copy));
        }
        return res;
      } catch (err) {
        return (await caches.match(req, { cacheName: PAGES })) || (await caches.match('/offline')) || Response.error();
      }
    })());
  }
});

self.addEventListener('push', event => {
  let data = {};
  try { data = event.data ? event.data.json() : {}; } catch (e) { data = { body: event.data && event.data.text() }; }
  const title = data.title || 'Žalia Kopa';
  // Unread count on the app icon (iOS 16.4+ home-screen app, Android launchers that support it)
  try { if (typeof data.unread === 'number' && self.navigator.setAppBadge) self.navigator.setAppBadge(data.unread).catch(() => {}); } catch (e) {}
  event.waitUntil(self.registration.showNotification(title, {
    body: data.body || '',
    tag: data.tag || undefined,
    renotify: true,
    requireInteraction: true,   // stays on screen until tapped (where supported)
    vibrate: [300, 150, 300, 150, 300],
    icon: '/static/icon-192.png',
    badge: '/static/icon-192.png',
    lang: 'lt',
    data: { url: data.url || '/' },
  }));
});

self.addEventListener('notificationclick', event => {
  event.notification.close();
  const url = new URL(event.notification.data.url || '/', self.location.origin).href;
  event.waitUntil((async () => {
    const all = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    for (const c of all) {
      if ('focus' in c) { await c.navigate(url).catch(() => {}); return c.focus(); }
    }
    return self.clients.openWindow(url);
  })());
});
