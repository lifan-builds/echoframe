// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
(function () {
  'use strict';

  const el = (id) => document.getElementById(id);

  let state = null;
  let activeDisplaySlideId = null;
  let toastTimer = null;

  function showToast(msg) {
    const node = el('toast');
    node.textContent = msg;
    node.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { node.hidden = true; }, 2800);
  }

  async function apiGet(path) {
    const res = await fetch(path, { headers: { 'Accept': 'application/json' } });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return res.json();
  }

  function renderConnectionError(detail) {
    const card = el('now-playing');
    if (card) card.classList.add('is-offline');
    el('now-title').textContent = 'Frame status unavailable';
    el('channel-link').textContent = '';
    el('now-meta').textContent = detail || 'Connection lost — retrying…';

    const list = el('heartbeat-list');
    list.innerHTML = '';
    const row = document.createElement('div');
    row.className = 'row-item';
    row.textContent = 'Unable to reach frame server — retrying…';
    list.appendChild(row);
  }

  let controls = Promise.resolve();

  function sendControl(payload, toastMessage) {
    controls = controls.then(() => postControl(payload, toastMessage));
    return controls;
  }

  async function postControl(payload, toastMessage) {
    if (typeof payload === 'function') payload = payload(state);
    let data;
    try {
      let resp;
      for (let attempt = 0; attempt < 5; attempt++) {
        resp = await fetch('/api/control', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        });
        if (resp.status !== 409) break;
      }
      if (!resp.ok) {
        showToast(`Command failed (HTTP ${resp.status}).`);
        return;
      }
      data = await resp.json();
    } catch (err) {
      if (!(err instanceof TypeError || err instanceof SyntaxError)) throw err;
      renderConnectionError(err.message);
      showToast('Command unconfirmed. Check the display.');
      return;
    }
    state = data.state;
    renderState();
    if (toastMessage) showToast(toastMessage);
  }

  function formatAgo(iso) {
    if (!iso) return 'just now';
    const sec = Math.max(0, Math.round((Date.now() - Date.parse(iso)) / 1000));
    if (sec < 5) return 'live';
    if (sec < 60) return `${sec}s ago`;
    const min = Math.floor(sec / 60);
    return `${min}m ago`;
  }

  function renderState() {
    if (!state) return;
    const card = el('now-playing');
    if (card) card.classList.remove('is-offline');
    const slides = state.slides || [];
    const matched = slides.find((s) => s.id === activeDisplaySlideId) || slides[0];
    if (matched) {
      el('now-thumb').hidden = false;
      el('now-thumb').src = matched.src;
      el('now-title').textContent = matched.display_caption || matched.label || 'Active Slide';
    } else {
      el('now-thumb').hidden = true;
      el('now-title').textContent = 'Demo Mode';
    }

    const chObj = (state.channels || []).find((c) => c.id === state.active_channel);
    const chTitle = state.active_channel === 'search' && state.active_query
      ? `“${state.active_query}”`
      : (chObj ? chObj.name : state.active_channel);
    el('channel-link').textContent = chTitle + ' (' + slides.length + ')';
    el('now-meta').textContent = [matched && matched.date_label, state.paused ? 'Paused' : `Every ${state.interval_sec}s`]
      .filter(Boolean).join(' · ');

    el('btn-pause').textContent = state.paused ? 'Resume' : 'Pause';
    el('btn-captions').textContent = state.show_captions ? 'Shown' : 'Hidden';
    el('btn-clock').textContent = state.show_clock ? 'Shown' : 'Hidden';

    for (const b of document.querySelectorAll('.seg-btn')) {
      const sec = Number(b.getAttribute('data-sec'));
      b.classList.toggle('is-active', sec === state.interval_sec);
      b.ariaPressed = String(sec === state.interval_sec);
    }

    const chWrap = el('remote-channels');
    const channels = state.channels || [];
    for (const [index, ch] of channels.entries()) {
      let btn = chWrap.children[index];
      if (!btn) {
        btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'channel-row';
        const left = document.createElement('div');
        left.append(document.createElement('strong'), document.createElement('span'));
        const count = document.createElement('span');
        count.className = 'badge-count';
        btn.append(left, count);
        chWrap.appendChild(btn);
      }
      btn.classList.toggle('is-active', ch.id === state.active_channel);
      btn.ariaPressed = String(ch.id === state.active_channel);
      btn.querySelector('strong').textContent = ch.name;
      btn.querySelector('div span').textContent = ch.description || '';
      btn.querySelector('.badge-count').textContent = String(ch.count);
      btn.onclick = () => sendControl({ channel: ch.id }, `Switched to ${ch.name}`);
    }
    while (chWrap.childElementCount > channels.length) chWrap.lastChild.remove();
  }

  async function refreshStatus() {
    try {
      const [nextState, statusData] = await Promise.all([
        apiGet('/api/state'),
        apiGet('/api/status'),
      ]);
      if (!state || state.session !== nextState.session || !(nextState.revision < state.revision)) state = nextState;

      const clients = statusData.clients || [];
      const displayClient = clients.find((c) => c.role === 'display' && c.current_slide) || clients[0];
      if (displayClient && displayClient.current_slide) {
        activeDisplaySlideId = displayClient.current_slide;
      }
      renderState();

      const list = el('heartbeat-list');
      list.innerHTML = '';
      if (!clients.length) {
        const empty = document.createElement('div');
        empty.className = 'row-item';
        empty.textContent = 'No displays connected yet — open /?autostart=1 on Echo Show.';
        list.appendChild(empty);
        return;
      }

      for (const c of clients) {
        const row = document.createElement('div');
        row.className = 'row-item';
        const left = document.createElement('div');
        const nameLine = document.createElement('div');
        const dot = document.createElement('span');
        dot.className = 'heartbeat-dot';
        const title = document.createElement('strong');
        title.textContent = `${c.device_name || 'Display'} (${c.ip})`;
        nameLine.append(dot, title);

        const sub = document.createElement('div');
        sub.className = 'display-caption';
        sub.textContent = c.current_caption ? `Showing: ${c.current_caption}` : 'Connected on local Wi-Fi';
        left.append(nameLine, sub);

        const right = document.createElement('span');
        right.className = 'tabular';
        right.textContent = formatAgo(c.last_seen);
        row.append(left, right);
        list.appendChild(row);
      }
    } catch (err) {
      renderConnectionError('Check Wi-Fi or server — retrying…');
    }
  }

  el('btn-prev').onclick = () => sendControl({ action: 'prev' }, 'Stepped back');
  el('btn-next').onclick = () => sendControl({ action: 'next' }, 'Skipped to next slide');
  el('btn-pause').onclick = () => {
    if (!state) return;
    sendControl(s => ({ paused: !s.paused }));
  };

  el('remote-search-form').onsubmit = (e) => {
    e.preventDefault();
    const q = el('remote-query').value.trim();
    if (!q) return;
    sendControl({ search_query: q }, `Cast “${q}” to displays`);
  };

  for (const b of document.querySelectorAll('.seg-btn')) {
    b.onclick = () => {
      const sec = Number(b.getAttribute('data-sec'));
      sendControl({ interval_sec: sec }, `Slide interval set to ${b.textContent}`);
    };
  }

  el('btn-captions').onclick = () => {
    if (!state) return;
    sendControl(s => ({ show_captions: !s.show_captions }));
  };

  el('btn-clock').onclick = () => {
    if (!state) return;
    sendControl(s => ({ show_clock: !s.show_clock }));
  };

  el('btn-hide-current').onclick = async () => {
    if (!state || !state.slides || !state.slides.length) return;
    const target = state.slides.find((s) => s.id === activeDisplaySlideId) || state.slides[0];
    if (!target) return;
    try {
      const response = await fetch('/api/hide', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: target.id, hidden: true }),
      });
      if (!response.ok) {
        showToast(`Failed to hide slide (HTTP ${response.status}).`);
        return;
      }
      activeDisplaySlideId = null;
      await refreshStatus();
      showToast('Hidden slide from ambient frame.');
    } catch (err) {
      showToast('Failed to hide slide.');
    }
  };

  refreshStatus();
  setInterval(refreshStatus, 5000);
}());
