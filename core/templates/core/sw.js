/* Topside offline shell. Keeps the crew pages (My day, Field mode, job photo pages) and the files they need,
   so they open with no signal. Nothing else is saved, and everything is wiped at sign-out or when a different person signs in. */
var VERSION = 'v1';
var PAGES = 'topside-pages-' + VERSION;
var STATIC = 'topside-static-' + VERSION;
var KEEP = [/^\/admin\/myday\/$/, /^\/admin\/field\/$/, /^\/admin\/job\/\d+\/photos\/$/];
var WAIT_MS = 4000;       // on a weak signal, give up on the network after this long and use the saved copy

function keepable(url) { return url.origin === self.location.origin && KEEP.some(function (re) { return re.test(url.pathname); }); }

function offlinePage() {
  return new Response(
    '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">' +
    '<title>Offline</title><body style="font-family:system-ui,sans-serif;padding:28px;max-width:520px;margin:auto;line-height:1.5">' +
    '<h1 style="font-size:1.4rem">No signal, and this page was not saved yet</h1>' +
    '<p>Open this page once while you have signal and it will be there next time. Photos you take are kept on the phone and upload by themselves later.</p>' +
    '<p><a href="/admin/field/">Try Field mode</a> &middot; <a href="/admin/myday/">Try My day</a></p></body>',
    { status: 503, headers: { 'Content-Type': 'text/html; charset=utf-8' } });
}

function withTimeout(promise, ms) {
  return new Promise(function (resolve, reject) {
    var t = setTimeout(function () { reject(new Error('slow')); }, ms);
    promise.then(function (r) { clearTimeout(t); resolve(r); }, function (e) { clearTimeout(t); reject(e); });
  });
}

function save(request, response) {
  // Only real pages: a redirect (to the sign-in page) or an error is never saved.
  if (response && response.ok && !response.redirected && response.type === 'basic') {
    var copy = response.clone();
    return caches.open(PAGES).then(function (c) { return c.put(request.url, copy); }).catch(function () {});
  }
  return Promise.resolve();
}

function pageFetch(event) {
  var request = event.request;
  var network = fetch(request);
  // Keep the network request alive after a timeout so a slow answer still refreshes the saved copy.
  event.waitUntil(network.then(function (r) { return save(request, r.clone()); }, function () {}));
  return withTimeout(network.then(function (r) { return r.clone(); }), WAIT_MS).catch(function () {
    return caches.open(PAGES).then(function (c) { return c.match(request.url); }).then(function (hit) { return hit || offlinePage(); });
  });
}

function staticFetch(event) {
  var request = event.request;
  return caches.open(STATIC).then(function (cache) {
    return cache.match(request).then(function (hit) {
      var refresh = fetch(request).then(function (r) { if (r && r.ok) cache.put(request, r.clone()); return r; });
      if (hit) { event.waitUntil(refresh.catch(function () {})); return hit; }
      return refresh;
    });
  });
}

self.addEventListener('install', function () { self.skipWaiting(); });
self.addEventListener('activate', function (event) {
  event.waitUntil(caches.keys().then(function (names) {
    return Promise.all(names.filter(function (n) { return n !== PAGES && n !== STATIC && n.indexOf('topside-') === 0; }).map(function (n) { return caches.delete(n); }));
  }).then(function () { return self.clients.claim(); }));
});

self.addEventListener('fetch', function (event) {
  var request = event.request;
  var url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (request.method !== 'GET') {
    if (/\/logout\/$/.test(url.pathname)) event.waitUntil(caches.delete(PAGES));     // signing out wipes the saved pages
    return;
  }
  if (url.pathname.indexOf('/static/') === 0) { event.respondWith(staticFetch(event)); return; }
  if (request.mode === 'navigate' && keepable(url)) { event.respondWith(pageFetch(event)); }
});

self.addEventListener('message', function (event) {
  var d = event.data || {};
  if (d.type === 'hello') {
    // A different person on the same phone: forget the last person's pages.
    event.waitUntil(caches.open(PAGES).then(function (c) {
      return c.match('/__uid').then(function (hit) { return hit ? hit.text() : null; }).then(function (old) {
        if (old !== null && old !== String(d.uid)) return caches.delete(PAGES).then(function () { return caches.open(PAGES); });
        return c;
      });
    }).then(function (c) { return c.put('/__uid', new Response(String(d.uid))); }));
  } else if (d.type === 'warm') {
    // Pages this page links to (today's photo pages), fetched now while there is signal.
    event.waitUntil(Promise.all((d.urls || []).map(function (u) {
      var url = new URL(u, self.location.origin);
      if (!keepable(url)) return null;
      var req = new Request(url.href, { credentials: 'same-origin', headers: { 'Accept': 'text/html' } });
      return fetch(req).then(function (r) { return save(req, r); }).catch(function () {});
    })));
  } else if (d.type === 'clear') {
    event.waitUntil(caches.delete(PAGES));
  }
});
