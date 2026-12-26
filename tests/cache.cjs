// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');

const entries = new Map();
const origin = 'https://frame.test';
const handlers = {};
const cache = {
  keys: async () => Array.from(entries.keys(), key => new Request(origin + key)),
  match: async key => entries.get(key.url ? new URL(key.url).pathname : key),
  put: async (path, response) => entries.set(path, response),
  delete: async key => entries.delete(key),
};
const context = {
  self: { location: { origin }, addEventListener: (name, fn) => { handlers[name] = fn; } },
  caches: { open: async () => cache },
  Request, Headers, Response, URL, console,
  fetch: async () => new Response('test'),
};
vm.runInNewContext(fs.readFileSync('web/sw.js', 'utf8'), context);
function get(path) {
  let result;
  handlers.fetch({ request: new Request(origin + path), respondWith: response => { result = response; } });
  return result;
}
async function test() {
  assert.equal(get('/api/changes?revision=1&after=2'), undefined);
  assert.equal(get('/api/search?q=private'), undefined);
  context.MAX_BYTES = 12;
  await Promise.all(Array.from({length: 8}, (_,i) => get('/photos/' + i)));
  assert.equal(entries.size, 3);
  // Simulate eviction of the service worker process between two visits.
  context.sizes = undefined;
  context.used = 0;
  context.MAX_MEDIA = 2;
  await get('/diptychs/last');
  assert.equal(entries.size, 2);
  assert.ok(entries.has('/diptychs/last'));
  context.MAX_BYTES = 3;
  await get('/slides/oversize');
  assert.ok(!entries.has('/slides/oversize'));
}
test().catch(err => { console.error(err); process.exitCode = 1; });
