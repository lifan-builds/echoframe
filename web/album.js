// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
/* Strictly ES5 syntax and XMLHttpRequest for Gen-1 Echo Show & Echo Show 5 Silk browsers. */
(function () {
  'use strict';

  function el(id) { return document.getElementById(id); }

  var slides = [];
  var channels = [];
  var activeChannel = 'smart_frame';
  var activeQuery = '';
  var index = 0;
  var activeSlot = 'a';
  var started = false;
  var paused = false;
  var intervalSec = 10;
  var showCaptions = true;
  var showClock = true;
  var serverRevision = 0;
  var lastCommandSeq = 0;
  var session = '';
  var queue = [];
  var playback = null;
  var neighbors = Object.create(null);
  var slideTimer = null;
  var controlsTimer = null;
  var demoColors = ['#17343c', '#35293d', '#3a3222'];
  var demoTitles = ['Room for<br>your memories.', 'A quieter<br>home screen.', 'Made for<br>your table.'];
  var reducedMotion = !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
  var OFFLINE_STATE_KEY = 'ambient_frame_state_v1';
  var isCloudOrigin = window.location.protocol === 'https:';

  function store(key, value) {
    try {
      window.localStorage.setItem(key, JSON.stringify(value));
    } catch (err) {
      if (err.name !== 'SecurityError' && err.name !== 'QuotaExceededError') { throw err; }
      console.warn('[echoframe] Storage unavailable:', err);
    }
  }

  function read(key) {
    try {
      return JSON.parse(window.localStorage.getItem(key));
    } catch (err) {
      if (err.name !== 'SecurityError' && err.name !== 'SyntaxError') { throw err; }
      console.warn('[echoframe] Cannot restore playback:', err);
      return null;
    }
  }

  function registerOfflineWorker() {
    if (navigator.serviceWorker) {
      navigator.serviceWorker.register('/sw.js').then(function () {
        return navigator.serviceWorker.ready;
      }).then(function () {
        if (started) { warmNeighbors(); }
      }, function (err) { console.warn('[echoframe] Offline playback unavailable:', err); });
    }
  }

  function requestJson(method, path, bodyObj, callback) {
    var xhr = new XMLHttpRequest();
    xhr.open(method, path, true);
    xhr.timeout = path.indexOf('/api/changes?') === 0 ? 30000 : 7000;
    if (bodyObj) {
      xhr.setRequestHeader('Content-Type', 'application/json');
    }
    xhr.onload = function () {
      if (xhr.status < 200 || xhr.status >= 300) {
        callback(new Error('HTTP ' + xhr.status));
        return;
      }
      var data;
      try {
        data = JSON.parse(xhr.responseText);
      } catch (err) {
        callback(err);
        return;
      }
      callback(null, data);
    };
    xhr.onerror = xhr.ontimeout = function () {
      callback(new Error('Server unavailable'));
    };
    xhr.send(bodyObj ? JSON.stringify(bodyObj) : null);
  }

  function count() {
    return slides.length || demoTitles.length;
  }

  function formatClockNow() {
    var now = new Date();
    var h = now.getHours();
    var m = now.getMinutes();
    var ampm = h >= 12 ? 'PM' : 'AM';
    h = h % 12;
    if (h === 0) { h = 12; }
    return h + ':' + (m < 10 ? '0' + m : m) + ' ' + ampm;
  }

  function updateClock() {
    var pill = el('clock-pill');
    if (!started || !showClock || !slides.length) {
      pill.hidden = true;
      return;
    }
    pill.textContent = formatClockNow();
    pill.hidden = false;
  }

  function applyAmbientGlow(rgb) {
    el('ambient-glow').style.backgroundColor = rgb ? 'rgb(' + rgb.join(',') + ')' : '';
  }

  function updateCaptionOverlay(slide) {
    var plate = el('caption-plate');
    if (!started || !showCaptions || !slide) {
      plate.hidden = true;
      return;
    }
    var titleText = slide.display_caption || slide.label || '';
    var parts = [];
    if (slide.date_label || slide.year) { parts.push(slide.date_label || slide.year); }
    if (slide.age_badge) { parts.push(slide.age_badge); }
    if (activeChannel === 'search' && activeQuery) {
      parts.push('“' + activeQuery + '”');
    }
    el('caption-title').textContent = titleText;
    el('caption-meta').textContent = parts.join('  ·  ');
    plate.hidden = !titleText && !parts.length;
  }

  // Keep the curated order and consume each ID once. Manual jumps remove the
  // visited ID too, so the timer won't immediately repeat a cast or rewind.
  var QUEUE_KEY = 'ambient_frame_queue_v1';

  function resetQueue() {
    queue = slides.slice(index + 1).concat(slides.slice(0, index)).map(function (s) { return s.id; });
  }

  function consumeCurrent() {
    if (!slides.length) { return; }
    var id = slides[index].id;
    var pos = queue.indexOf(id);
    if (pos >= 0) { queue.splice(pos, 1); }
    if (!queue.length) { resetQueue(); }
  }

  function remember() {
    consumeCurrent();
    playback = { channel: activeChannel, query: activeQuery, current: slides[index].id, remaining: queue,
      ids: slides.map(function (s) { return s.id; }) };
    store(QUEUE_KEY, playback);
  }

  function restoreQueue() {
    var saved = playback || read(QUEUE_KEY);
    if (!saved || saved.channel !== activeChannel || saved.query !== activeQuery) {
      resetQueue();
      return;
    }
    var available = Object.create(null);
    slides.forEach(function (slide) { available[slide.id] = true; });
    queue = saved.remaining.filter(function (id) { return available[id]; });
    var known = Object.create(null);
    saved.ids.forEach(function (id) { known[id] = true; });
    slides.forEach(function (s) {
      if (!known[s.id]) { queue.push(s.id); }
    });
    var restored = findSlideIndexById(saved.current);
    index = restored >= 0 ? restored : Math.max(0, findSlideIndexById(queue[0]));
  }

  function advanceQueue() {
    if (!slides.length) { move(1); return; }
    index = findSlideIndexById(queue[0]);
    renderCurrent();
    scheduleAdvance();
  }

  function prepareNeighbor(src) {
    var img = new Image();
    var entry = { src: src, image: img };
    img.onload = function () {
      if (neighbors[src] !== entry) { return; }
      var ratio = window.devicePixelRatio || 1;
      var scale = Math.min(window.innerWidth * ratio / img.naturalWidth,
        window.innerHeight * ratio / img.naturalHeight);
      if (scale >= 1) { return; }
      var canvas = document.createElement('canvas');
      canvas.width = Math.max(1, Math.round(img.naturalWidth * scale));
      canvas.height = Math.max(1, Math.round(img.naturalHeight * scale));
      canvas.getContext('2d').drawImage(img, 0, 0, canvas.width, canvas.height);
      entry.src = canvas.toDataURL('image/jpeg', 0.94);
      entry.image = null;
    };
    img.src = src;
    return entry;
  }

  function warmNeighbors() {
    if (!slides.length) { neighbors = Object.create(null); return; }
    var next = Object.create(null);
    var urls = [slides[index].src];
    var positions = [(index + count() - 1) % count(), (index + 1) % count(), findSlideIndexById(queue[0])];
    positions.forEach(function (i) {
      if (i < 0 || i === index) { return; }
      var src = slides[i].src;
      if (urls.indexOf(src) >= 0) { return; }
      urls.push(src);
      next[src] = neighbors[src] || prepareNeighbor(src);
    });
    neighbors = next;
    var controller = navigator.serviceWorker && navigator.serviceWorker.controller;
    if (controller) { controller.postMessage({ type: 'PRECACHE_SLIDES', urls: urls }); }
  }

  function swapToSlide(slide) {
    var incoming = activeSlot === 'a' ? el('photo-b') : el('photo-a');
    var outgoing = activeSlot === 'a' ? el('photo-a') : el('photo-b');
    var nextSlot = activeSlot === 'a' ? 'b' : 'a';

    /* A settings change or a quick return can leave the same slide on screen. */
    if (outgoing.getAttribute('data-loaded-src') === slide.src) {
      incoming.onload = incoming.onerror = null;
      outgoing.hidden = false;
      updateCaptionOverlay(slide);
      return;
    }
    incoming.hidden = false;
    incoming.onload = function () {
      incoming.onload = null;
      incoming.setAttribute('data-loaded-src', slide.src);
      incoming.alt = slide.display_caption || slide.label || '';
      incoming.className = 'slide-layer is-visible';
      outgoing.className = 'slide-layer';
      activeSlot = nextSlot;
      applyAmbientGlow(slide.accent_rgb);
      updateCaptionOverlay(slide);
    };
    if (incoming.getAttribute('data-loaded-src') === slide.src) {
      incoming.onload();
      return;
    }
    incoming.removeAttribute('data-loaded-src');
    incoming.onerror = function () {
      incoming.onerror = null;
      el('connection').textContent = 'Photo unavailable offline — skipping';
      if (slides.length > 1 && started && !paused) {
        clearTimeout(slideTimer);
        slideTimer = setTimeout(advanceQueue, 1200);
      }
    };
    incoming.src = neighbors[slide.src] ? neighbors[slide.src].src : slide.src;
  }

  /* Keep only the visible strip in memory, even for a large library. */
  function updateFilmstrip() {
    if (el('controls').hidden) { return; }
    var strip = el('filmstrip');
    var size = slides.length > 1 ? Math.min(6, slides.length) : 0;
    var start = Math.max(0, Math.min(index - 2, slides.length - size));
    var i, button, slide;
    while (strip.children.length > size) { strip.removeChild(strip.lastChild); }
    for (i = 0; i < size; i++) {
      slide = slides[start + i];
      button = strip.children[i];
      if (!button) {
        button = document.createElement('button');
        button.type = 'button';
        button.appendChild(new Image());
        button.firstChild.alt = '';
        button.onclick = function () { move(Number(this.value) - index); };
        strip.appendChild(button);
      }
      button.value = start + i;
      button.setAttribute('aria-label', (start + i + 1) + '. ' + (slide.display_caption || slide.label || 'Photo'));
      button.setAttribute('aria-current', String(start + i === index));
      if (button.firstChild.getAttribute('src') !== slide.src) {
        button.firstChild.src = slide.src;
      }
    }
  }

  function renderCurrent() {
    var total = count();
    if (index >= total) { index = 0; }
    if (index < 0) { index = 0; }

    el('counter').textContent = (index + 1) + ' / ' + total + (slides.length ? '' : ' · demo');
    el('toggle-captions').setAttribute('aria-pressed', String(showCaptions));
    el('toggle-clock').setAttribute('aria-pressed', String(showClock));
    el('interval-label').textContent = intervalSec % 60 ? intervalSec + 's' : (intervalSec / 60) + ' min';
    el('interval').value = intervalSec;
    updateFilmstrip();

    if (slides.length) {
      el('demo').hidden = true;
      remember();
      swapToSlide(slides[index]);
      warmNeighbors();
    } else {
      el('photo-a').hidden = true;
      el('photo-b').hidden = true;
      el('caption-plate').hidden = true;
      el('demo').hidden = false;
      el('demo').style.backgroundColor = demoColors[index % demoColors.length];
      el('demo').getElementsByTagName('h1')[0].innerHTML = demoTitles[index % demoTitles.length];
    }
    updateClock();
  }

  function scheduleAdvance() {
    if (slideTimer) {
      clearTimeout(slideTimer);
      slideTimer = null;
    }
    if (started && !paused) {
      slideTimer = setTimeout(advanceQueue, intervalSec * 1000);
    }
    el('pause').title = paused ? 'Resume' : 'Pause';
    el('pause').setAttribute('aria-label', el('pause').title);
    el('pause').className = paused ? 'is-paused' : '';
  }

  function move(step) {
    index = (index + step + count()) % count();
    renderCurrent();
    scheduleAdvance();
  }

  function revealControlsButton() {
    if (!started || !el('controls').hidden) { return; }
    clearTimeout(controlsTimer);
    el('show-controls').className = '';
    controlsTimer = setTimeout(function () {
      el('show-controls').className = 'quiet';
    }, 4000);
  }

  function setSettingsVisible(visible) {
    el('settings').hidden = !visible;
    el('show-settings').setAttribute('aria-expanded', String(visible));
    if (visible) { el('close-settings').focus(); }
  }

  function setControlsVisible(visible) {
    setSettingsVisible(false);
    el('frame-root').className = visible ? 'controls-open' : 'playing';
    el('controls').hidden = !visible;
    el('show-controls').hidden = visible;
    el('show-controls').setAttribute('aria-expanded', String(visible));
    if (visible) {
      updateFilmstrip();
    } else {
      el('filmstrip').innerHTML = '';
      revealControlsButton();
    }
  }

  function requestFullScreen() {
    if (document.fullscreenElement || document.webkitFullscreenElement) {
      (document.exitFullscreen || document.webkitExitFullscreen).call(document);
      return;
    }
    var root = document.documentElement;
    var method = root.requestFullscreen || root.webkitRequestFullscreen;
    if (!method) {
      el('connection').textContent = 'Full screen unavailable. Try the browser menu.';
      setSettingsVisible(true);
      return;
    }
    var res = method.call(root);
    if (res && res.catch) {
      res.catch(function () {
        el('connection').textContent = 'Full screen declined by browser';
        setSettingsVisible(true);
      });
    }
  }

  function populateChannelSelect() {
    var sel = el('channel-select');
    el('album-picker').hidden = !channels.length;
    if (!channels.length) { return; }
    sel.innerHTML = '';
    var i, opt, ch;
    for (i = 0; i < channels.length; i++) {
      ch = channels[i];
      opt = document.createElement('option');
      opt.value = ch.id;
      opt.textContent = ch.name + ' (' + ch.count + ')';
      if (ch.id === activeChannel) {
        opt.selected = true;
        el('channel-name').textContent = ch.name;
        el('album-name').textContent = ch.name;
      }
      sel.appendChild(opt);
    }
  }

  function findSlideIndexById(slideId) {
    var i;
    if (!slideId) { return -1; }
    for (i = 0; i < slides.length; i++) {
      if (slides[i].id === slideId) { return i; }
    }
    return -1;
  }

  function applyServerState(state, isInitial) {
    var channelChanged = state.active_channel !== activeChannel || state.active_query !== activeQuery;
    var intervalChanged = state.interval_sec && state.interval_sec !== intervalSec;
    var pauseChanged = typeof state.paused === 'boolean' && state.paused !== paused;

    activeChannel = state.active_channel || 'smart_frame';
    activeQuery = state.active_query || '';
    channels = state.channels || [];
    if (state.interval_sec) { intervalSec = state.interval_sec; }
    if (typeof state.show_captions === 'boolean') { showCaptions = state.show_captions; }
    if (typeof state.show_clock === 'boolean') { showClock = state.show_clock; }
    if (pauseChanged) { paused = state.paused; }

    var seen = Object.create(null);
    slides = state.slides.filter(function (slide) {
      if (seen[slide.id]) { return false; }
      seen[slide.id] = true;
      return true;
    });
    populateChannelSelect();
    index = 0;
    restoreQueue();
    if (session !== (state.session || '') || state.command_seq < lastCommandSeq) { lastCommandSeq = 0; }
    session = state.session || '';
    var moved = false;
    if (!isInitial) {
      state.commands.forEach(function (cmd) {
        if (cmd.seq <= lastCommandSeq) { return; }
        lastCommandSeq = cmd.seq;
        if (cmd.action === 'goto') {
          var target = findSlideIndexById(cmd.slide_id);
          if (target < 0) { return; }
          index = target;
        } else {
          index = (index + (cmd.action === 'next' ? 1 : -1) + count()) % count();
        }
        moved = true;
        consumeCurrent();
      });
    }
    lastCommandSeq = state.command_seq;
    serverRevision = state.revision;
    store(OFFLINE_STATE_KEY, state);
    renderCurrent();
    if (intervalChanged || pauseChanged || channelChanged || moved) { scheduleAdvance(); }
    if (started && moved) { pingServer(); }
  }

  function buildHeartbeatQuery() {
    var cur = slides[index];
    var sid = cur && cur.id ? encodeURIComponent(cur.id) : '';
    var cap = cur && (cur.display_caption || cur.label) ? encodeURIComponent(cur.display_caption || cur.label) : '';
    return '?role=display&foreground=1&slide=' + sid + '&caption=' + cap;
  }

  // One outstanding conditional read. The server wakes it immediately on change.
  function followChanges() {
    var url = '/api/changes?revision=' + serverRevision + '&after=' + lastCommandSeq + '&session=' + session;
    requestJson('GET', url, null, function (err, state) {
      if (err) {
        el('connection').textContent = 'Disconnected — retrying…';
        setTimeout(followChanges, 1500);
        return;
      }
      if (state.slides) { applyServerState(state, false); }
      followChanges();
    });
  }

  function pingServer() {
    if (!started || document.visibilityState !== 'visible') { return; }
    requestJson('GET', '/api/ping' + buildHeartbeatQuery(), null, function (err) {
      if (err) {
        el('connection').textContent = slides.length
          ? ('Offline cache active · ' + slides.length + ' slides')
          : 'Server disconnected — check network';
        return;
      }
      el('connection').textContent = isCloudOrigin ? 'Connected · always-on frame' : 'Connected over local Wi-Fi';
    });
  }

  function startAlbum(useAudio) {
    if (useAudio) {
      var audio = el('keepalive');
      var playRes = audio.play();
      if (playRes && playRes.catch) {
        playRes.catch(function () {
          el('connection').textContent = 'Keep-open audio blocked; slideshow running';
        });
      }
    }
    started = true;
    paused = reducedMotion ? true : paused;
    el('setup').hidden = true;
    setControlsVisible(false);
    renderCurrent();
    scheduleAdvance();
    pingServer();
  }

  el('stage').onmousemove = revealControlsButton;
  el('start').onclick = function () { startAlbum(el('keep-open').checked); };
  el('previous').onclick = function () { move(-1); };
  el('next').onclick = function () { move(1); };
  el('pause').onclick = function () {
    paused = !paused;
    scheduleAdvance();
    requestJson('POST', '/api/control', { paused: paused }, function () {});
  };
  el('toggle-captions').onclick = function () {
    showCaptions = !showCaptions;
    renderCurrent();
    requestJson('POST', '/api/control', { show_captions: showCaptions }, function () {});
  };
  function changeSetting(payload) {
    requestJson('POST', '/api/control', payload, function (err) {
      if (err) {
        el('channel-select').value = activeChannel;
        el('interval').value = intervalSec;
        el('connection').textContent = 'Could not update the frame. Check your connection.';
        setSettingsVisible(true);
      }
    });
  }
  el('channel-select').onchange = function () { changeSetting({ channel: this.value }); };
  el('interval').onchange = function () { changeSetting({ interval_sec: Number(this.value) }); };
  el('toggle-clock').onclick = function () { changeSetting({ show_clock: !showClock }); };
  el('show-settings').onclick = function () { setSettingsVisible(el('settings').hidden); };
  el('close-settings').onclick = function () {
    setSettingsVisible(false);
    el('show-settings').focus();
  };
  el('fullscreen').onclick = requestFullScreen;
  document.onfullscreenchange = document.onwebkitfullscreenchange = function () {
    var full = document.fullscreenElement || document.webkitFullscreenElement;
    el('fullscreen').title = full ? 'Exit full screen' : 'Full screen';
    el('fullscreen').setAttribute('aria-label', el('fullscreen').title);
  };
  el('show-controls').onclick = function () { setControlsVisible(true); el('previous').focus(); };
  el('hide-controls').onclick = function () { setControlsVisible(false); el('show-controls').focus(); };

  el('stage').onclick = function () {
    if (!started) { return; }
    if (!el('settings').hidden) { el('close-settings').click(); return; }
    setControlsVisible(el('controls').hidden);
  };

  document.onkeydown = function (event) {
    var tag = event.target && event.target.tagName ? event.target.tagName : '';
    if (event.key === 'Escape' && !el('settings').hidden) {
      el('close-settings').click();
      return;
    }
    if (!started || tag === 'INPUT' || tag === 'SELECT') { return; }
    if (event.key === 'ArrowRight') { move(1); }
    if (event.key === 'ArrowLeft') { move(-1); }
    if (event.key === 'Escape') { setControlsVisible(true); }
    if (event.key === ' ' && tag !== 'BUTTON') {
      event.preventDefault();
      paused = !paused;
      scheduleAdvance();
    }
  };

  /* Initial load: try rich /api/state first, falling back to /api/photos for plain folders */
  requestJson('GET', '/api/state', null, function (err, state) {
    if (!err && state) {
      applyServerState(state, true);
      followChanges();
      el('intro').textContent = slides.length
        ? (slides.length + (slides.length === 1 ? ' slide' : ' slides') + ' · Every ' + intervalSec + ' seconds')
        : 'Three-slide demo. To show photos, start the server with --photos.';
      el('start').disabled = false;
      if (/(?:^|[?&])autostart=1(?:&|$)/.test(window.location.search)) {
        startAlbum(false);
      }
      return;
    }
    requestJson('GET', '/api/photos', null, function (err2, data) {
      if (err2 || !data) {
        var cachedState = read(OFFLINE_STATE_KEY);
        if (cachedState && cachedState.slides && cachedState.slides.length) {
          applyServerState(cachedState, true);
          followChanges();
          el('intro').textContent = slides.length + ' cached slides ready offline.';
          el('start').disabled = false;
          if (/(?:^|[?&])autostart=1(?:&|$)/.test(window.location.search)) {
            startAlbum(false);
          }
          return;
        }
        el('intro').textContent = 'Cannot reach album server. Check Wi-Fi and reload.';
        return;
      }
      slides = data.photos || [];
      slides.forEach(function (s) { if (!s.id) { s.id = s.src; } });
      restoreQueue();
      populateChannelSelect();
      el('intro').textContent = slides.length
        ? (slides.length + ' photos ready · changing every 10 seconds.')
        : 'Three-slide connection demo ready.';
      el('start').disabled = false;
      renderCurrent();
      if (/(?:^|[?&])autostart=1(?:&|$)/.test(window.location.search)) {
        startAlbum(false);
      }
    });
  });

  registerOfflineWorker();
  document.addEventListener('visibilitychange', pingServer);
  window.addEventListener('resize', function () {
    neighbors = Object.create(null);
    warmNeighbors();
  });
  setInterval(pingServer, 20000);
  setInterval(updateClock, 15000);
}());
