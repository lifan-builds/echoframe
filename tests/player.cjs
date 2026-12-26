// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');

const storage = new Map();
const slides = ['A', 'B', 'C', 'D', 'B'].map(id => ({ id, src: '/photos/' + id }));
let state = { slides, revision: 1, session: 'session', command_seq: 0, commands: [] };

function load() {
  const nodes = {};
  const requests = [];
  const warm = [];
  const timers = new Map();
  const images = [];
  const sizes = [];
  class Image {
    constructor() { images.push(this); }
    naturalWidth = 1600;
    naturalHeight = 1000;
    style = {};
    getAttribute(key) { return this[key]; }
    setAttribute(key, val) { this[key] = val; }
    removeAttribute(key) { delete this[key]; }
  }
  class XHR {
    open(method, url) { this.url = url; }
    send() {
      if (this.url === '/api/state') this.complete(state);
      else if (this.url.startsWith('/api/changes')) requests.push(this);
    }
    complete(val) {
      this.responseText = JSON.stringify(val);
      this.status = 200;
      this.onload();
    }
  }
  const window = {
    localStorage: { getItem: key => storage.get(key) ?? null, setItem: (k,v) => storage.set(k,v) },
    location: new URL('http://frame/?autostart=1'), innerWidth: 960, innerHeight: 480,
    addEventListener() {},
  };
  const document = {
    visibilityState: 'visible', addEventListener() {},
    getElementById: id => nodes[id] ??= Object.assign(new Image(), { hidden: true }),
    createElement(tag) {
      assert.equal(tag, 'canvas');
      return {
        getContext() { return { drawImage(img, x, y, w, h) { sizes.push([w,h]); } }; },
        toDataURL() { return 'data:image/jpeg;base64,ready'; }
      };
    }
  };
  const serviceWorker = {
    register: async () => {}, controller: { postMessage: msg => warm.push(Array.from(msg.urls)) },
  };
  vm.runInNewContext(fs.readFileSync('web/album.js', 'utf8'), {
    Image, document, window, navigator: { serviceWorker }, XMLHttpRequest: XHR, console,
    setTimeout(fn, delay) { timers.set(delay, fn); return delay; },
    clearTimeout(id) { timers.delete(id); }, setInterval() {},
  });
  return {
    nodes, requests, warm, sizes, images,
    tick: () => timers.get(10000)(),
    current: () => JSON.parse(storage.get('ambient_frame_queue_v1')).current,
  };
}

let frame = load();
assert.equal(frame.current(), 'A');
assert.deepEqual(frame.warm.at(-1), ['/photos/A','/photos/D','/photos/B']);
for (const image of frame.images) if (image.onload) image.onload();
assert.deepEqual(frame.sizes, [[768,480],[768,480]]);
frame.tick();
assert.equal(frame.current(), 'B');
assert.equal(frame.nodes['photo-a'].src, 'data:image/jpeg;base64,ready');
const commands = [{ seq: 1, action: 'next' }, { seq: 2, action: 'prev' }];
state = { ...state, revision: 3, command_seq: 2, commands };
frame.requests.shift().complete(state);
assert.equal(frame.current(), 'B');
assert.match(frame.requests[0].url, /after=2/);
frame = load();
assert.equal(frame.current(), 'B');
frame.tick();
assert.equal(frame.current(), 'D'); // C was consumed by the first replayed command
frame.tick();
assert.equal(frame.current(), 'A');
frame.requests.shift().complete({ ...state, revision: 4, slides: slides.slice(1) });
assert.equal(frame.current(), 'B');
frame.requests.shift().complete({ ...state, revision: 5, command_seq: 4,
  commands: commands.concat([{ seq: 3, action: 'goto', slide_id: 'D' }, { seq: 4, action: 'prev' }]) });
assert.equal(frame.current(), 'C');
