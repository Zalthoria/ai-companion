// Caches only the app shell so it opens fast and installs as an app.
// API responses (your chats, memories, images) are never cached here.
const CACHE = "aic-shell-v11";
const SHELL = ["/", "/static/style.css", "/static/app.js", "/static/icons/icon.svg", "/static/icons/icon-192.png", "/manifest.webmanifest"];

self.addEventListener("install", (e) => { e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting())); });
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== CACHE).map((k) => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin || url.pathname.startsWith("/api/")) return;
  // Network first so updates show up immediately; cache as offline fallback.
  e.respondWith(
    fetch(e.request).then((r) => {
      if (r.ok && (SHELL.includes(url.pathname) || url.pathname.startsWith("/static/"))) {
        const copy = r.clone(); caches.open(CACHE).then((c) => c.put(e.request, copy));
      }
      return r;
    }).catch(() => caches.match(e.request).then((m) => m || caches.match("/")))
  );
});
