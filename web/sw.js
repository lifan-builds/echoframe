// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
/* Offline-capable Service Worker for Ambient Photo Frame (tablets, TVs, browsers & modern Silk). */
'use strict';

var SHELL_CACHE = 'ambient-shell-v2';
var MEDIA_CACHE = 'ambient-media-v2';

var SHELL_ASSETS = [
  '/',
  '/gallery',
  '/remote',
  '/album.css',
  '/app.css',
  '/album.js',
  '/gallery.js',
  '/remote.js',
  '/silence.wav',
  '/fonts/InstrumentSerif-Regular.ttf',
  '/fonts/InstrumentSerif-Italic.ttf',
  '/fonts/Manrope-Variable.ttf'
];

var MAX_MEDIA = 96;
var MAX_BYTES = 64 * 1024 * 1024;
var writes = Promise.resolve();

self.addEventListener('install', function (event) {
  self.skipWaiting();
  event.waitUntil(caches.open(SHELL_CACHE).then(function (cache) {
    return cache.addAll(SHELL_ASSETS);
  }));
});

self.addEventListener('activate', function (event) {
  event.waitUntil(Promise.all([
    caches.delete('ambient-shell-v1'),
    caches.delete('ambient-media-v1'),
    self.clients.claim()
  ]));
});

function isMedia(url) {
  return url.origin === self.location.origin && /^\/(photos|diptychs|slides)\//.test(url.pathname);
}

// Reconstruct FIFO order once per worker start. Serialize updates across
// preloads and normal fetches, measuring even bodies without Content-Length.
var sizes;
var used = 0;

async function putMedia(cache, path, response) {
  if (!sizes) {
    sizes = new Map();
    var keys = await cache.keys();
    for (var key of keys) {
      var entry = await cache.match(key);
      var size = Number(entry.headers.get('X-Frame-Bytes'));
      sizes.set(new URL(key.url).pathname, size);
      used += size;
    }
  }
  if (sizes.has(path)) return;
  var bytes = await response.blob();
  if (bytes.size > MAX_BYTES) return;
  while (sizes.size >= MAX_MEDIA || used + bytes.size > MAX_BYTES) {
    var oldest = sizes.keys().next().value;
    await cache.delete(oldest);
    used -= sizes.get(oldest);
    sizes.delete(oldest);
  }
  var headers = new Headers(response.headers);
  headers.set('X-Frame-Bytes', String(bytes.size));
  headers.delete('Content-Encoding');
  headers.delete('Content-Length');
  await cache.put(path, new Response(bytes, { headers: headers }));
  sizes.set(path, bytes.size);
  used += bytes.size;
}

async function media(request) {
  var path = new URL(request.url).pathname;
  var cache = await caches.open(MEDIA_CACHE);
  var hit = await cache.match(path);
  if (hit) return hit;
  var response = await fetch(request);
  if (response.status === 200) {
    var copy = response.clone();
    writes = writes.then(function () { return putMedia(cache, path, copy); })
      .catch(function (err) {
        if (err.name !== 'QuotaExceededError') throw err;
        console.warn('[echoframe] Browser storage full:', err);
      });
    await writes;
  }
  return response;
}

async function networkFirst(request, key) {
  var cache = await caches.open(SHELL_CACHE);
  var response;
  try {
    response = await fetch(request);
  } catch (err) {
    if (!(err instanceof TypeError)) throw err;
    var cached = await cache.match(key);
    if (cached) return cached;
    throw err;
  }
  if (response.status === 200) await cache.put(key, response.clone());
  return response;
}

self.addEventListener('fetch', function (event) {
  var request = event.request;
  var url = new URL(request.url);
  if (request.method !== 'GET' || url.origin !== self.location.origin || url.searchParams.has('key')) return;
  if (isMedia(url)) {
    event.respondWith(media(request));
  } else if (SHELL_ASSETS.indexOf(url.pathname) !== -1 || url.pathname === '/api/album' || url.pathname === '/api/state') {
    event.respondWith(networkFirst(request, url.pathname));
  }
});

self.addEventListener('message', function (event) {
  var data = event.data;
  if (!data || data.type !== 'PRECACHE_SLIDES' || !Array.isArray(data.urls)) return;
  event.waitUntil(Promise.all(data.urls.slice(0, 4).map(function (src) {
    var url = new URL(src, self.location.origin);
    if (isMedia(url)) return media(new Request(url.href)).catch(function (err) {
      if (!(err instanceof TypeError)) throw err;
      console.warn('[echoframe] Neighbor unavailable:', err);
    });
  })));
});
