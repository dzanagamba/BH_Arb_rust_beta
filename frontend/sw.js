// P3-4: cache only the static app shell. Never cache /api or odds: stale odds
// are dangerous, and a service worker must not become a second stale-feed layer.
// The document asks for versioned assets (?v=<hash>); cache those exact URLs
// and match with ignoreSearch so a new release still resolves. UX1-12: the
// server fills the version token with a hash of the shell files, so a release
// installs a new worker and a new cache, and old shells are deleted.
const CACHE = 'bh-arb-shell-__ASSET_V__';
const SHELL = ['/', '/css/style.css?v=__ASSET_V__', '/css/skins.css?v=__ASSET_V__', '/js/i18n.js?v=__ASSET_V__', '/js/app.js?v=__ASSET_V__', '/manifest.webmanifest',
    '/icons/icon-192.png', '/icons/icon-512.png'];

self.addEventListener('install', event => {
    event.waitUntil(caches.open(CACHE).then(cache => cache.addAll(SHELL)));
    self.skipWaiting();
});

self.addEventListener('activate', event => {
    event.waitUntil(
        caches.keys().then(keys => Promise.all(keys.filter(key => key !== CACHE).map(key => caches.delete(key))))
    );
    self.clients.claim();
});

// D3: only a same-origin `/#sb=<id>` target is followed; anything else opens
// the dashboard itself. The id shape matches the app's `surebetIdFromHash`.
function notificationTarget(data) {
    const url = data && typeof data.url === 'string' ? data.url : '';
    return /^\/#sb=[A-Za-z0-9_-]{1,80}$/.test(url) ? url : '/';
}

// UX2-5 / D3: a click on a surebet notification focuses the open dashboard and
// asks it to open that surebet; with no dashboard open, it opens one at the
// surebet's hash.
self.addEventListener('notificationclick', event => {
    event.notification.close();
    const url = notificationTarget(event.notification.data);
    event.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(list => {
        const client = list[0];
        if (!client) return self.clients.openWindow(url);
        if (url !== '/') client.postMessage({ type: 'open-surebet', url });
        return client.focus();
    }));
});

self.addEventListener('fetch', event => {
    const url = new URL(event.request.url);
    // Another origin (Google Fonts) is the browser's to fetch: from here the
    // request would run under this worker's CSP (`connect-src 'self'`) and fail,
    // so the fonts would never load once the worker controls the page.
    if (url.origin !== self.location.origin) return;
    if (event.request.method !== 'GET' || url.pathname.startsWith('/api/')) {
        return; // network only: the scanner's truth is never served from cache
    }
    event.respondWith(
        fetch(event.request).catch(() => caches.match(event.request, { ignoreSearch: true }).then(hit => {
            if (hit) return hit;
            // Only a navigation may become the HTML shell. A missing script,
            // stylesheet or font must fail as itself, never as HTML.
            if (event.request.mode === 'navigate') return caches.match('/');
            return Response.error();
        }))
    );
});
