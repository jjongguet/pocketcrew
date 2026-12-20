const CACHE = "gw-shell-v36";
const SHELL_ASSETS = [
  "/dashboard", "/manifest.webmanifest", "/icon-192.png",
  "/brand/pocketcrew-symbol.svg", "/brand/pocketcrew-wordmark-dark.svg"
];
const SHELL_STATIC = new Set([
  "/manifest.webmanifest", "/icon-16.png", "/icon-32.png",
  "/icon-180.png", "/icon-192.png", "/icon-512.png", "/favicon.ico",
  "/brand/pocketcrew-symbol.svg", "/brand/pocketcrew-wordmark-dark.svg",
  "/brand/pocketcrew-wordmark-light.svg", "/vendor/mermaid.min.js"
]);
const API_PREFIXES = [
  "/agents", "/jobs", "/collab", "/whoami", "/files", "/updates",
  "/export", "/svc", "/session", "/links", "/graph", "/pair", "/admin",
  "/insights", "/templates", "/planning", "/health", "/usage", "/harness",
  "/logout", "/rooms", "/search"
];

self.addEventListener("install", e => {
  e.waitUntil(
    caches.open(CACHE).then(c =>
      Promise.allSettled(SHELL_ASSETS.map(u => c.add(u))))
  );
  self.skipWaiting();
});

self.addEventListener("activate", e => e.waitUntil(
  caches.keys()
    .then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k))))
    .then(() => clients.claim())
));

self.addEventListener("fetch", e => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== self.location.origin) return;
  if (API_PREFIXES.some(p => url.pathname === p || url.pathname.startsWith(p + "/"))) return;

  const isShellDoc = e.request.mode === "navigate" ||
    url.pathname === "/" || url.pathname === "/dashboard" || url.pathname.startsWith("/dashboard/");
  if (isShellDoc) {
    e.respondWith(
      fetch(new Request(e.request, {cache: "no-store"})).then(r => {
        if (r.ok) {
          const copy = r.clone();
          caches.open(CACHE).then(c => c.put("/dashboard", copy));
        }
        return r;
      }).catch(() => caches.match("/dashboard"))
    );
    return;
  }

  const isStatic = SHELL_STATIC.has(url.pathname) ||
    url.pathname.startsWith("/brand/") || url.pathname.startsWith("/vendor/");
  if (!isStatic) return;
  e.respondWith(
    fetch(e.request).then(r => {
      if (r.ok) {
        const copy = r.clone();
        caches.open(CACHE).then(c => c.put(e.request, copy));
      }
      return r;
    }).catch(() => caches.match(e.request))
  );
});
