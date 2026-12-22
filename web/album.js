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
  var slideTimer = null;
  var controlsTimer = null;
  var demoColors = ['#17343c', '#35293d', '#3a3222'];
  var demoTitles = ['Room for<br>your memories.', 'A quieter<br>home screen.', 'Made for<br>your table.'];
  var reducedMotion = !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
  var OFFLINE_STATE_KEY = 'ambient_frame_state_v1';
  var isCloudOrigin = window.location.protocol === 'https:';

  function saveOfflineState(stateObj) {
    try {
      if (window.localStorage && stateObj && stateObj.slides && stateObj.slides.length) {
        window.localStorage.setItem(OFFLINE_STATE_KEY, JSON.stringify(stateObj));
      }
    } catch (e) {
      if (window.console && console.warn) { console.warn('[echoframe] Failed saving offline state:', e); }
    }
  }

  function loadOfflineState() {
    try {
      if (!window.localStorage) { return null; }
      var raw = window.localStorage.getItem(OFFLINE_STATE_KEY);
      return raw ? JSON.parse(raw) : null;
    } catch (e) {
      return null;
    }
  }

  function warmServiceWorkerCache() {
    try {
      if (!navigator.serviceWorker || !slides.length) { return; }
      var urls = [];
      var i;
      for (i = 0; i < slides.length; i++) {
        if (slides[i] && slides[i].src) {
          urls.push(slides[i].src);
        }
      }
      if (!urls.length) { return; }
      if (navigator.serviceWorker.controller) {
        navigator.serviceWorker.controller.postMessage({ type: 'PRECACHE_SLIDES', urls: urls });
      } else if (navigator.serviceWorker.ready && navigator.serviceWorker.ready.then) {
        navigator.serviceWorker.ready.then(function (reg) {
          if (reg && reg.active) {
            reg.active.postMessage({ type: 'PRECACHE_SLIDES', urls: urls });
          }
        });
      }
    } catch (e) {
      if (window.console && console.warn) { console.warn('[echoframe] Failed warming service worker cache:', e); }
    }
  }

  function registerOfflineWorker() {
    try {
      if (navigator.serviceWorker && navigator.serviceWorker.register) {
        navigator.serviceWorker.register('/sw.js').then(function () {
          if (started) { warmServiceWorkerCache(); }
        })['catch'](function () {});
      }
    } catch (e) {
      if (window.console && console.warn) { console.warn('[echoframe] Failed registering service worker:', e); }
    }
  }

  function requestJson(method, path, bodyObj, callback) {
    var xhr = new XMLHttpRequest();
    xhr.open(method, path, true);
    xhr.timeout = 7000;
    if (bodyObj) {
      xhr.setRequestHeader('Content-Type', 'application/json');
    }
    xhr.onload = function () {
      if (xhr.status < 200 || xhr.status >= 300) {
        callback(new Error('HTTP ' + xhr.status));
        return;
      }
      try {
        callback(null, JSON.parse(xhr.responseText));
      } catch (err) {
        callback(err);
      }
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

  function preloadNextSlide() {
    if (slides.length < 2) { return; }
    var nextIdx = (index + 1) % slides.length;
    var pre = new Image();
    pre.src = slides[nextIdx].src;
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
      preloadNextSlide();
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
        setTimeout(function () { move(1); }, 1200);
      }
    };
    incoming.src = slide.src;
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
      swapToSlide(slides[index]);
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
      slideTimer = setTimeout(function () { move(1); }, intervalSec * 1000);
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
    var currentSlideId = (slides[index] && slides[index].id) ? slides[index].id : null;
    var channelChanged = state.active_channel !== activeChannel || state.active_query !== activeQuery;
    var intervalChanged = state.interval_sec && state.interval_sec !== intervalSec;
    var pauseChanged = typeof state.paused === 'boolean' && state.paused !== paused;

    activeChannel = state.active_channel || 'smart_frame';
    activeQuery = state.active_query || '';
    channels = state.channels || [];
    if (state.interval_sec) { intervalSec = state.interval_sec; }
    if (typeof state.show_captions === 'boolean') { showCaptions = state.show_captions; }
    if (typeof state.show_clock === 'boolean') { showClock = state.show_clock; }
    if (!isInitial && pauseChanged) {
      paused = state.paused;
    }

    slides = state.slides || [];
    populateChannelSelect();

    if (channelChanged || isInitial) {
      index = 0;
    } else if (currentSlideId) {
      var preserved = findSlideIndexById(currentSlideId);
      if (preserved >= 0) {
        index = preserved;
      } else if (index >= slides.length) {
        index = 0;
      }
    }

    if (state.command && state.command.seq && state.command.seq !== lastCommandSeq) {
      lastCommandSeq = state.command.seq;
      if (!isInitial) {
        if (state.command.action === 'next') {
          index = (index + 1) % count();
        } else if (state.command.action === 'prev') {
          index = (index - 1 + count()) % count();
        } else if (state.command.action === 'goto' && state.command.slide_id) {
          var targetIdx = findSlideIndexById(state.command.slide_id);
          if (targetIdx >= 0) { index = targetIdx; }
        }
      }
    }

    serverRevision = state.revision || 1;
    saveOfflineState(state);
    renderCurrent();
    if (started && (channelChanged || isInitial)) {
      warmServiceWorkerCache();
    }
    if (intervalChanged || pauseChanged || channelChanged) {
      scheduleAdvance();
    }
  }

  function buildHeartbeatQuery() {
    var cur = slides[index];
    var sid = cur && cur.id ? encodeURIComponent(cur.id) : '';
    var cap = cur && (cur.display_caption || cur.label) ? encodeURIComponent(cur.display_caption || cur.label) : '';
    return '?role=display&slide=' + sid + '&caption=' + cap;
  }

  function pollState() {
    requestJson('GET', '/api/state' + buildHeartbeatQuery(), null, function (err, state) {
      if (err || !state) {
        el('connection').textContent = slides.length
          ? ('Offline cache active · ' + slides.length + ' slides')
          : 'Reconnecting…';
        return;
      }
      el('connection').textContent = isCloudOrigin ? 'Synced · always-on frame' : 'Synced over local Wi-Fi';
      if (state.revision !== serverRevision) {
        applyServerState(state, false);
      }
    });
  }

  function pingServer() {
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
    warmServiceWorkerCache();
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
    requestJson('POST', '/api/control', payload, function (err, resp) {
      if (!err && resp && resp.state) {
        applyServerState(resp.state, false);
      } else {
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
  requestJson('GET', '/api/state?role=display', null, function (err, state) {
    if (!err && state) {
      applyServerState(state, true);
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
        var cachedState = loadOfflineState();
        if (cachedState && cachedState.slides && cachedState.slides.length) {
          applyServerState(cachedState, true);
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
  pingServer();
  setInterval(pollState, 10000);
  setInterval(pingServer, 20000);
  setInterval(updateClock, 15000);
}());
