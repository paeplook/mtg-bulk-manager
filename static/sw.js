// Service worker: guarda la interfaz para que el escáner abra rápido y sin conexión.
// Las llamadas a la API nunca se cachean (la cola de escaneos se guarda en el propio móvil).
const CACHE = 'mtg-shell-v4';
const SHELL = ['/scan', '/static/scan.js', '/static/scan.css', '/static/tailwind.css', '/static/style.css',
               '/static/themes/catalogo.css', '/static/themes/taller.css', '/static/themes/_fonts.css',
               '/static/vendor/alpine.min.js', '/static/icons/icon-192.png'];

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (e) => {
  e.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener('fetch', (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET' || url.origin !== location.origin || url.pathname.startsWith('/api/')) return;
  // Red primero; si no hay conexión, lo guardado.
  e.respondWith(
    fetch(e.request).then((res) => {
      if (res.ok && SHELL.includes(url.pathname)) {
        const copy = res.clone();
        caches.open(CACHE).then((c) => c.put(e.request, copy));
      }
      return res;
    }).catch(() => caches.match(e.request, { ignoreSearch: true }))
  );
});
