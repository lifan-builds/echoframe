// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
(function () {
  'use strict';

  const el = (id) => document.getElementById(id);

  let album = null;
  let selectedChannel = 'smart_frame';
  let searchResults = null;
  let activeSearchQuery = '';
  let searchError = null;
  let searchSeq = 0;
  let inspectedSlide = null;
  let inspectedTile = null;
  let toastTimer = null;

  function clearSearchState() {
    searchSeq += 1;
    searchResults = null;
    activeSearchQuery = '';
    searchError = null;
    el('search-input').value = '';
    el('clear-search').hidden = true;
    el('ideas').hidden = false;
  }

  function showToast(msg) {
    const node = el('toast');
    node.textContent = msg;
    node.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { node.hidden = true; }, 3200);
  }

  async function apiGet(path) {
    const res = await fetch(path, { headers: { 'Accept': 'application/json' } });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return res.json();
  }

  async function apiPost(path, body) {
    const res = await fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return res.json();
  }

  function slidesForView() {
    if (!album) return [];
    if (searchResults !== null) return searchResults;
    const all = album.slides || [];
    if (selectedChannel === 'hidden') {
      return all.filter((s) => s.hidden);
    }
    const visible = all.filter((s) => !s.hidden);
    if (selectedChannel === 'smart_frame') {
      return visible.filter((s) => s.in_default_frame !== false);
    }
    if (selectedChannel === 'on_this_day') {
      const now = new Date();
      const seasonal = visible.filter((s) => (s.date_label || '').includes(now.toLocaleString('en-US', { month: 'short' })));
      return seasonal.length ? seasonal : visible.slice(0, 24);
    }
    return visible.filter((s) => (s.channels || []).includes(selectedChannel));
  }

  function renderHeaderSummary() {
    if (!album || !album.stats) return;
    const st = album.stats;
    const state = album.state || {};
    const years = st.years ? Object.keys(st.years) : [];
    const spanTxt = years.length >= 2 ? `${years[0]}–${years[years.length - 1]}` : '';
    el('album-summary').textContent =
      [`${st.curated_photos || 0} photos`, st.diptych_slides && `${st.diptych_slides} diptychs`, spanTxt]
        .filter(Boolean).join(' · ');

    const chObj = (album.channels || []).find((c) => c.id === state.active_channel);
    const chLabel = state.active_channel === 'search' && state.active_query
      ? `“${state.active_query}”`
      : (chObj ? chObj.name : state.active_channel || 'Ambient Mix');
    el('live-status').innerHTML =
      `On frame: <strong></strong> · ${state.paused ? 'Paused' : (state.interval_sec || 10) + 's'}`;
    el('live-status').querySelector('strong').textContent = chLabel;
  }

  function renderChannelTabs() {
    const strip = el('channel-strip');
    const menu = el('channel-menu');
    strip.innerHTML = '';
    menu.innerHTML = '';
    if (!album) return;

    const channels = [...(album.channels || [])];
    if (searchResults !== null || searchError) {
      const opt = document.createElement('option');
      opt.textContent = 'Search results';
      opt.selected = opt.disabled = true;
      menu.appendChild(opt);
    }
    const hiddenCount = (album.slides || []).filter((s) => s.hidden).length;
    if (hiddenCount > 0) {
      channels.push({ id: 'hidden', name: 'Hidden', count: hiddenCount });
    } else if (selectedChannel === 'hidden') {
      selectedChannel = 'smart_frame';
    }

    for (const ch of channels) {
      if (ch.id === 'search') continue;
      const isSelected = searchResults === null && searchError === null && selectedChannel === ch.id;
      const option = document.createElement('option');
      option.value = ch.id;
      option.textContent = ch.name;
      option.selected = isSelected;
      menu.appendChild(option);
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'channel-tab' + (isSelected ? ' is-active' : '');
      btn.setAttribute('role', 'tab');
      btn.setAttribute('aria-selected', String(isSelected));
      const labelSpan = document.createElement('span');
      labelSpan.textContent = ch.name;
      const countSpan = document.createElement('span');
      countSpan.className = 'count';
      countSpan.textContent = String(ch.count);
      btn.append(labelSpan, countSpan);
      btn.onclick = () => selectChannel(ch.id);
      strip.appendChild(btn);
    }
  }

  function selectChannel(id) {
    clearSearchState();
    selectedChannel = id;
    renderAll();
    const selected = el('channel-strip').querySelector('[aria-selected="true"]');
    if (selected) selected.focus();
  }

  el('channel-menu').onchange = (e) => selectChannel(e.target.value);

  function renderWall() {
    const wall = el('photo-wall');
    wall.innerHTML = '';
    const viewCount = el('view-count');
    const emptyState = el('empty-state');
    const searchErrorBox = el('search-error');
    const chObj = (album && album.channels || []).find((c) => c.id === selectedChannel);
    const cname = selectedChannel === 'hidden' ? 'Hidden' : (chObj ? chObj.name : 'Gallery');

    if (searchError !== null) {
      viewCount.textContent = `Search failed for “${searchError.query}”`;
      viewCount.classList.add('is-error');
      el('cast-btn').disabled = true;
      el('search-error-title').textContent = 'Search unavailable';
      el('search-error-detail').textContent =
        `Could not search for “${searchError.query}” (${searchError.message}). Check that the EchoFrame server is running and try again.`;
      emptyState.hidden = true;
      searchErrorBox.hidden = false;
      return;
    }

    viewCount.classList.remove('is-error');
    searchErrorBox.hidden = true;
    const items = slidesForView();

    viewCount.textContent = searchResults !== null
      ? `${items.length} ${items.length === 1 ? 'match' : 'matches'} for “${activeSearchQuery}”`
      : `${items.length} ${items.length === 1 ? 'slide' : 'slides'} in ${cname}`;
    el('cast-btn').disabled = !items.length;
    el('cast-label').textContent = searchResults !== null ? 'Cast results'
      : selectedChannel === 'hidden' ? 'Cast Ambient Mix' : 'Cast to frame';

    emptyState.hidden = items.length > 0;

    for (const slide of items) {
      const fig = document.createElement('figure');
      fig.className = 'photo-tile';
      fig.tabIndex = 0;
      fig.role = 'button';

      const frame = document.createElement('div');
      frame.className = 'tile-frame';
      const img = document.createElement('img');
      img.loading = 'lazy';
      img.decoding = 'async';
      img.src = slide.src;
      img.alt = slide.display_caption || slide.label || '';
      frame.appendChild(img);

      const capRow = document.createElement('figcaption');
      capRow.className = 'tile-caption-row';
      const title = document.createElement('p');
      title.className = 'tile-title';
      title.textContent = slide.display_caption || slide.label || '';
      const meta = document.createElement('span');
      meta.className = 'tile-meta';
      meta.textContent = [slide.date_label || slide.year, slide.age_badge].filter(Boolean).join(' · ');
      capRow.append(title, meta);

      fig.append(frame, capRow);
      fig.onclick = () => openLightbox(slide, fig);
      fig.onkeydown = (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          openLightbox(slide, fig);
        }
      };
      wall.appendChild(fig);
    }
  }

  function openLightbox(slide, tile) {
    inspectedSlide = slide;
    inspectedTile = tile;
    const img = el('lb-img');
    img.alt = slide.display_caption || slide.label || '';
    el('lb-title').textContent = slide.display_caption || slide.label || '';
    const details = [
      slide.date_label || slide.year,
      slide.age_badge,
      slide.kind === 'diptych' ? 'Portrait diptych' : slide.orientation,
      slide.frame_score && `Score ${slide.frame_score}`,
    ].filter(Boolean);
    el('lb-meta').textContent = details.join(' · ');
    img.onload = () => {
      el('lb-meta').textContent = [...details, `${img.naturalWidth} × ${img.naturalHeight} px`].join(' · ');
    };
    img.src = slide.src;
    el('lb-hide').textContent = slide.hidden ? 'Restore to frame' : 'Hide from frame';
    el('gallery').inert = el('view-header').inert = true;
    el('lightbox').hidden = false;
    el('lb-close').focus();
  }

  function closeLightbox() {
    el('lightbox').hidden = true;
    el('gallery').inert = el('view-header').inert = false;
    if (inspectedTile) inspectedTile.focus();
    inspectedTile = null;
    inspectedSlide = null;
  }

  async function runSemanticSearch(query) {
    const q = query.trim();
    if (!q) {
      clearSearchState();
      renderAll();
      return;
    }
    const seq = ++searchSeq;
    searchError = null;
    el('search-error').hidden = true;
    el('view-count').classList.remove('is-error');
    el('view-count').textContent = `Searching for “${q}”…`;
    el('cast-btn').disabled = true;
    el('clear-search').hidden = false;
    el('ideas').hidden = true;
    el('suggestions').hidden = true;
    el('ideas').ariaExpanded = 'false';
    try {
      const data = await apiGet(`/api/search?q=${encodeURIComponent(q)}&limit=42`);
      if (seq !== searchSeq) return;
      activeSearchQuery = q;
      searchResults = data.results || [];
      renderAll();
    } catch (err) {
      if (seq !== searchSeq) return;
      activeSearchQuery = q;
      searchResults = null;
      searchError = {
        query: q,
        message: err && err.message ? err.message : 'network error',
      };
      renderAll();
      showToast('Search unavailable — check server connection.');
    }
  }

  async function castCurrentView() {
    try {
      if (searchResults !== null && activeSearchQuery) {
        const resp = await apiPost('/api/control', { search_query: activeSearchQuery });
        album.state = resp.state;
        renderHeaderSummary();
        showToast(`Cast “${activeSearchQuery}” (${searchResults.length} slides) to Echo Show & displays.`);
      } else {
        const chToCast = selectedChannel === 'hidden' ? 'smart_frame' : selectedChannel;
        const resp = await apiPost('/api/control', { channel: chToCast });
        album.state = resp.state;
        renderHeaderSummary();
        showToast('Updated active channel across all displays.');
      }
    } catch (err) {
      showToast('Could not reach display server.');
    }
  }

  function renderAll() {
    renderHeaderSummary();
    renderChannelTabs();
    renderWall();
  }

  async function reloadAlbum() {
    try {
      album = await apiGet('/api/album');
      renderAll();
    } catch (err) {
      el('album-summary').textContent = 'Album unavailable';
      el('live-status').textContent = 'Check the frame connection and reload.';
      el('cast-btn').disabled = true;
    }
  }

  el('search-form').onsubmit = (e) => {
    e.preventDefault();
    runSemanticSearch(el('search-input').value);
  };

  el('clear-search').onclick = () => {
    clearSearchState();
    renderAll();
  };

  el('retry-search').onclick = () => {
    if (!searchError || !searchError.query) return;
    el('search-input').value = searchError.query;
    runSemanticSearch(searchError.query);
  };

  el('dismiss-search-error').onclick = () => {
    clearSearchState();
    renderAll();
  };

  el('ideas').onclick = () => {
    el('suggestions').hidden = !el('suggestions').hidden;
    el('ideas').ariaExpanded = String(!el('suggestions').hidden);
  };
  for (const chip of document.querySelectorAll('.prompt-chip')) {
    chip.onclick = () => {
      const q = chip.getAttribute('data-query') || '';
      el('search-input').value = q;
      runSemanticSearch(q);
    };
  }

  el('cast-btn').onclick = castCurrentView;
  el('lb-close').onclick = closeLightbox;
  el('lightbox').onclick = (e) => {
    if (e.target === el('lightbox')) closeLightbox();
  };
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && !el('lightbox').hidden) closeLightbox();
  });

  el('lb-cast-one').onclick = async () => {
    if (!inspectedSlide) return;
    try {
      await apiPost('/api/control', {
        action: 'goto',
        slide_id: inspectedSlide.id,
        custom_slide_ids: [inspectedSlide.id, ...slidesForView().filter((s) => s.id !== inspectedSlide.id).slice(0, 29).map((s) => s.id)],
        label: inspectedSlide.display_caption || 'Pinned Slide',
      });
      closeLightbox();
      await reloadAlbum();
      showToast('Showing selected photograph on active displays.');
    } catch (err) {
      showToast('Failed to send slide to display.');
    }
  };

  el('lb-hide').onclick = async () => {
    if (!inspectedSlide) return;
    const { id, hidden } = inspectedSlide;
    try {
      await apiPost('/api/hide', { id, hidden: !hidden });
      if (searchResults !== null) {
        searchResults = searchResults.filter((s) => s.id !== id);
      }
      closeLightbox();
      await reloadAlbum();
      showToast(hidden ? 'Restored to ambient frame.' : 'Hidden from ambient frame.');
    } catch (err) {
      showToast('Could not update hidden list.');
    }
  };

  reloadAlbum();
}());
