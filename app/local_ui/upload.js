/* Local Upload Lab v3 — runs only when the dossier is served by app/server.py (local facility).
 * Features: drag-drop / browse / paste, multi-file queue, tunable detector settings,
 * zoomable result overlay + strip, copy/download JSON, searchable & sortable upload vault. */
(function () {
  'use strict';
  var drop = document.getElementById('upDrop');
  if (!drop) return;
  function $(id) { return document.getElementById(id); }
  var fileIn = $('upFile'), fileInfo = $('upFileInfo'), queueEl = $('upQueue');
  var preview = $('upPreview'), previewImg = $('upPreviewImg');
  var statusBox = $('upStatus'), statusK = $('upStatusK'), statusT = $('upStatusT');
  var statusText = $('upStatusText'), errBox = $('upErr');
  var result = $('upResult');
  var histWrap = $('upHistoryWrap'), histEl = $('upHistory'), histCount = $('upHistCount');
  var histQ = $('upHistQ'), histSort = $('upHistSort');
  var lb = $('upLb'), lbImg = $('upLbImg'), lbCap = $('upLbCap'), lbClose = $('upLbClose');
  var methodSel = $('upMethod'), zRange = $('upZ'), zVal = $('upZVal');
  var minRange = $('upMinSize'), minVal = $('upMinSizeVal');
  var scalesBox = $('upScales'), resetSet = $('upResetSettings');

  var MAX_BYTES = 30 * 1024 * 1024;
  var SETTINGS_KEY = 'nasa_upload_settings_v3';
  var DEFAULTS = { method: 'box', z: 3.0, minSize: 12, scales: [1, 2, 4] };
  var state = { busy: false, queue: [], current: null, lastId: null, previewUrl: null, last: null, histTimer: null, copyTimer: null };

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function kb(n) {
    n = Number(n) || 0;
    return n >= 1048576 ? (n / 1048576).toFixed(2) + ' MB' : (n / 1024).toFixed(1) + ' KB';
  }
  function num(v, d) {
    var x = Number(v);
    return isFinite(x) ? Math.round(x * 100) / 100 : (d == null ? '—' : d);
  }
  function when(iso) {
    if (!iso) return '';
    var d = new Date(iso);
    return isNaN(d.getTime()) ? String(iso) : d.toLocaleString();
  }

  /* ---------- detector settings (persisted in localStorage) ---------- */
  function loadSettings() {
    var s = { method: DEFAULTS.method, z: DEFAULTS.z, minSize: DEFAULTS.minSize, scales: DEFAULTS.scales.slice() };
    try {
      var raw = localStorage.getItem(SETTINGS_KEY);
      if (raw) {
        var p = JSON.parse(raw) || {};
        if (p.method === 'box' || p.method === 'annulus') s.method = p.method;
        if (isFinite(Number(p.z))) s.z = Math.min(6, Math.max(1.5, Math.round(Number(p.z) * 10) / 10));
        if (isFinite(Number(p.minSize))) s.minSize = Math.min(200, Math.max(4, Math.round(Number(p.minSize) / 2) * 2));
        if (Object.prototype.toString.call(p.scales) === '[object Array]') {
          var sc = p.scales.map(Number).filter(function (x) { return [1, 2, 4, 8].indexOf(x) >= 0; });
          if (sc.length) s.scales = sc;
        }
      }
    } catch (e) {}
    return s;
  }
  function applySettings(s) {
    if (!methodSel) return;
    methodSel.value = s.method;
    zRange.value = String(s.z);
    zVal.textContent = Number(s.z).toFixed(1);
    minRange.value = String(s.minSize);
    minVal.textContent = s.minSize + ' px';
    Array.prototype.forEach.call(scalesBox.querySelectorAll('input[type=checkbox]'), function (cb) {
      cb.checked = s.scales.indexOf(Number(cb.value)) >= 0;
    });
  }
  function readSettings() {
    if (!methodSel) return { method: 'box', z: 3.0, minSize: 12, scales: [1, 2, 4] };
    var sc = [];
    Array.prototype.forEach.call(scalesBox.querySelectorAll('input[type=checkbox]'), function (cb) {
      if (cb.checked) sc.push(Number(cb.value));
    });
    if (!sc.length) sc = [1];
    return {
      method: methodSel.value === 'annulus' ? 'annulus' : 'box',
      z: Math.round(Number(zRange.value) * 10) / 10 || 3.0,
      minSize: parseInt(minRange.value, 10) || 12,
      scales: sc.sort(function (a, b) { return a - b; })
    };
  }
  function saveSettings(s) {
    try { localStorage.setItem(SETTINGS_KEY, JSON.stringify(s)); } catch (e) {}
  }
  function settingsLabel(s) {
    return s.method + ' · z ' + Number(s.z).toFixed(1) + ' · scales ' + s.scales.join(',') + ' · min ' + s.minSize + ' px';
  }
  function onSettingsChanged() {
    var s = readSettings();
    zVal.textContent = s.z.toFixed(1);
    minVal.textContent = s.minSize + ' px';
    saveSettings(s);
  }
  if (methodSel) {
    applySettings(loadSettings());
    methodSel.addEventListener('change', onSettingsChanged);
    zRange.addEventListener('input', onSettingsChanged);
    minRange.addEventListener('input', onSettingsChanged);
    scalesBox.addEventListener('change', onSettingsChanged);
    resetSet.addEventListener('click', function () {
      applySettings(DEFAULTS);
      saveSettings(DEFAULTS);
    });
  }

  /* ---------- status / errors ---------- */
  function setStatus(kind, key, text, right) {
    statusBox.setAttribute('data-state', kind);
    statusK.textContent = key;
    statusText.textContent = text;
    if (statusT) statusT.textContent = right || '';
  }
  function showError(msg) { errBox.hidden = false; errBox.textContent = msg; }
  function clearError() { errBox.hidden = true; errBox.textContent = ''; }

  function clearPreview() {
    if (state.previewUrl) { try { URL.revokeObjectURL(state.previewUrl); } catch (e) {} state.previewUrl = null; }
    preview.hidden = true;
    previewImg.removeAttribute('src');
  }
  function showPreview(file) {
    clearPreview();
    if (!file || !window.URL || !URL.createObjectURL) return;
    try {
      state.previewUrl = URL.createObjectURL(file);
      previewImg.src = state.previewUrl;
      preview.hidden = false;
    } catch (e) { clearPreview(); }
  }

  function apiError(res, data) {
    var d = data && (data.detail || data.error);
    if (Array.isArray(d)) d = d.map(function (x) { return (x && x.msg) || JSON.stringify(x); }).join('; ');
    if (d && typeof d === 'object') d = JSON.stringify(d);
    return d || ('HTTP ' + res.status);
  }

  /* ---------- lightbox ---------- */
  function openLb(src, cap) {
    if (!src) return;
    lbImg.src = src;
    lbImg.alt = cap || 'Enlarged result image';
    lbCap.textContent = cap || '';
    lb.hidden = false;
    try { lbClose.focus(); } catch (e) {}
  }
  function closeLb() {
    if (lb.hidden) return;
    lb.hidden = true;
    lbImg.removeAttribute('src');
  }
  if (lb) {
    lbClose.addEventListener('click', closeLb);
    lb.addEventListener('click', function (e) { if (e.target === lb) closeLb(); });
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && !lb.hidden) closeLb();
    });
  }

  /* ---------- result rendering ---------- */
  function flagsHtml(flags) {
    if (!flags || !flags.length) return '';
    return flags.map(function (f) { return "<span class='up-tag up-tag-warn'>" + esc(f) + '</span>'; }).join('');
  }

  function candHtml(t, i) {
    var f = t.feats || {};
    var flags = t.flags || [];
    var box = t.box ? (' &middot; box ' + esc(t.box.w) + '&times;' + esc(t.box.h) + ' @ (' + esc(t.box.x) + ', ' + esc(t.box.y) + ')') : '';
    return "<div class='up-cand'>"
      + "<div class='up-cand-rank'>#" + (i + 1) + '</div>'
      + "<div class='up-cand-main'>"
      + "<div class='up-cand-top'><span class='up-cand-score'>score " + num(t.score) + '</span>'
      + "<span class='up-tag'>evidence class " + esc(t.cls) + '</span>' + flagsHtml(flags) + '</div>'
      + "<div class='up-cand-verdict'>" + esc(t.verdict || '') + '</div>'
      + "<div class='up-cand-metrics'>contrast " + num(f.contrast) + ' &middot; area ' + num(f.area_px, '?') + ' px &middot; aspect ' + num(f.aspect, '?')
      + ' &middot; polarity ' + esc(f.polarity || '?') + ' &middot; fill ' + num(f.fill) + box + '</div>'
      + '</div></div>';
  }

  function paramsSummary(r, saved) {
    var p = (r && r.params) || (saved && saved.params) || null;
    var s = readSettings();
    if (p && p.method) {
      return p.method + ' · z ' + Number(p.z).toFixed(1) + ' · scales ' + (p.scales || []).join(',') + ' · min ' + p.min_size + ' px';
    }
    return settingsLabel(s);
  }

  function renderResult(r, fallbackName) {
    r = r || {};
    state.last = r;
    var saved = r.saved || null;
    var top = r.top || [];
    var marked = (saved && saved.marked_url) ? saved.marked_url : (r.marked_b64 ? 'data:image/png;base64,' + r.marked_b64 : null);
    var strip = (saved && saved.strip_url) ? saved.strip_url : (r.strip_b64 ? 'data:image/jpeg;base64,' + r.strip_b64 : null);
    var name = (saved && saved.filename) ? saved.filename : (fallbackName || 'upload');
    var width = r.width || (saved && saved.width) || null;
    var height = r.height || (saved && saved.height) || null;
    var sizeBytes = saved ? saved.size_bytes : r.size_bytes;
    var sha = saved ? saved.sha256 : r.sha256;
    var cands = (r.candidates != null) ? r.candidates : top.length;
    var elapsed = (r.elapsed_ms != null) ? r.elapsed_ms : (saved && saved.elapsed_ms);
    var paramsText = paramsSummary(r, saved);
    var html = '';

    html += "<div class='up-res-head'><div><div class='up-res-title'>" + esc(name) + '</div>'
      + "<div class='up-res-meta'>"
      + (width && height ? esc(width) + '&times;' + esc(height) + ' px &middot; ' : '')
      + (sizeBytes ? kb(sizeBytes) + ' &middot; ' : '')
      + (sha ? 'sha256 ' + esc(String(sha).slice(0, 16)) + '&hellip; &middot; ' : '')
      + esc(paramsText)
      + (saved && saved.uploaded_at ? ' &middot; saved ' + esc(when(saved.uploaded_at)) : '')
      + '</div></div>'
      + "<div class='up-res-actions'>";
    if (marked) html += "<a class='btn' href='" + esc(marked) + "' target='_blank' rel='noopener'>Open marked PNG</a>";
    if (saved && saved.original_url) html += "<a class='btn' href='" + esc(saved.original_url) + "' target='_blank' rel='noopener'>Original</a>";
    if (strip) html += "<a class='btn' href='" + esc(strip) + "' target='_blank' rel='noopener'>Strip</a>";
    if (saved && saved.id) html += "<a class='btn' href='/uploads/" + encodeURIComponent(saved.id) + "/analysis.json' target='_blank' rel='noopener'>Download JSON</a>";
    html += "<button type='button' class='btn' data-up-copy='1'>Copy JSON</button>";
    if (saved && saved.id) html += "<button type='button' class='btn up-btn-del' data-up-del='" + esc(saved.id) + "'>Delete</button>";
    html += '</div></div>';

    html += "<div class='up-chips'>"
      + "<span class='up-chipstat'>candidates <b>" + esc(cands) + '</b></span>'
      + "<span class='up-chipstat'>top score <b>" + (top.length ? num(top[0].score) : '&mdash;') + '</b></span>'
      + "<span class='up-chipstat'>detector <b>" + esc(paramsText) + '</b></span>'
      + (elapsed != null ? "<span class='up-chipstat'>took <b>" + esc(elapsed) + ' ms</b></span>' : '')
      + (saved && saved.id ? "<span class='up-chipstat'>vault id <b>" + esc(saved.id) + '</b></span>' : '')
      + '</div>';
    if (r.message) html += "<div class='up-empty' style='text-align:left;padding:.1rem 0 .6rem'>" + esc(r.message) + '</div>';

    html += "<div class='up-res-grid'>"
      + "<div class='up-pane'><div class='up-pane-h'><span>DETECTION OVERLAY &mdash; top candidates boxed</span><i>click to zoom</i></div>"
      + (marked
        ? "<div class='up-imgwrap'><img src='" + esc(marked) + "' data-up-zoom='" + esc(marked) + "' data-up-cap='" + esc(name + ' — detection overlay (' + cands + ' candidates)') + "' alt='Uploaded image with detected candidate boxes'></div>"
        : "<div class='up-empty'>no preview image</div>")
      + '</div>'
      + "<div class='up-pane'><div class='up-pane-h'><span>ENHANCEMENT STRIP &mdash; top candidate variants</span><i>stretch | residual | upscale</i></div>"
      + (strip
        ? "<div class='up-imgwrap'><img src='" + esc(strip) + "' data-up-zoom='" + esc(strip) + "' data-up-cap='" + esc(name + ' — enhancement strip (top candidate)') + "' alt='Enhancement strip of the top candidate'></div>"
        : "<div class='up-empty'>no enhancement strip &mdash; " + (top.length ? 'not generated' : 'no candidates above threshold') + '</div>')
      + '</div></div>';

    html += "<div class='up-cands'><div class='up-cands-h'>TOP CANDIDATES</div>";
    html += top.length ? top.map(candHtml).join('') : "<div class='up-empty'>No candidates above threshold with these settings — try lowering z or switching method to annulus.</div>";
    html += '</div>';

    result.innerHTML = html;
    result.hidden = false;
  }

  function copyPayload() {
    var r = state.last || {};
    var slim = {};
    ['candidates', 'width', 'height', 'params', 'elapsed_ms', 'message', 'top', 'all_boxes', 'saved'].forEach(function (k) {
      if (r[k] !== undefined) slim[k] = r[k];
    });
    return JSON.stringify(slim, null, 2);
  }
  function copyJson(btn) {
    var text = copyPayload();
    function done() {
      if (!btn) return;
      btn.textContent = 'Copied ✓';
      clearTimeout(state.copyTimer);
      state.copyTimer = setTimeout(function () { btn.textContent = 'Copy JSON'; }, 1400);
    }
    function fallback() {
      try {
        var ta = document.createElement('textarea');
        ta.value = text;
        ta.style.position = 'fixed';
        ta.style.left = '-9999px';
        document.body.appendChild(ta);
        ta.select();
        var ok = document.execCommand('copy');
        document.body.removeChild(ta);
        if (ok) done(); else showError('Copy failed — select the JSON manually from the Download JSON link.');
      } catch (e) { showError('Copy failed: ' + (e.message || e)); }
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done, fallback);
    } else fallback();
  }

  /* ---------- upload vault (history) ---------- */
  function histCard(u) {
    var cls = u.top_cls;
    var hasTop = u.top_score != null;
    var badgeCls = !hasTop ? 'up-pill' : (Number(cls) >= 2 ? 'up-pill up-pill-ok' : 'up-pill up-pill-bad');
    var thumb = u.marked_url || u.original_url || '';
    var n = Number(u.candidates) || 0;
    var p = u.params || {};
    var pTxt = p.method ? (p.method + ' · z ' + Number(p.z).toFixed(1)) : '';
    return "<div class='up-hcard' data-id='" + esc(u.id) + "' role='button' tabindex='0' aria-label='Open saved analysis of " + esc(u.filename) + "'>"
      + "<div class='up-hthumb'>" + (thumb ? "<img loading='lazy' src='" + esc(thumb) + "' alt=''>" : '') + '</div>'
      + "<div class='up-hbody'><div class='up-hname' title='" + esc(u.filename) + "'>" + esc(u.filename) + '</div>'
      + "<div class='up-hmeta'>" + esc(when(u.uploaded_at)) + ' &middot; ' + n + ' candidate' + (n === 1 ? '' : 's') + (hasTop ? ' &middot; top ' + num(u.top_score) : '') + '</div>'
      + "<div class='up-hrow'>"
      + (hasTop ? "<span class='" + badgeCls + "'>evidence class " + esc(cls) + '</span>' : "<span class='up-pill'>no candidates</span>")
      + (pTxt ? "<span class='up-hmeta' style='margin:0'>" + esc(pTxt) + '</span>' : '')
      + '</div></div>'
      + "<div class='up-htools'><button type='button' class='up-mini up-open' data-up-open='" + esc(u.id) + "'>Open</button>"
      + "<button type='button' class='up-mini up-delh' data-up-del='" + esc(u.id) + "' title='Delete upload' aria-label='Delete upload " + esc(u.filename) + "'>&#10005;</button></div>"
      + '</div>';
  }

  function refreshHistory() {
    var q = histQ ? histQ.value.trim() : '';
    var sort = histSort ? histSort.value : 'newest';
    var url = '/api/uploads?limit=24' + (q ? '&q=' + encodeURIComponent(q) : '') + '&sort=' + encodeURIComponent(sort);
    return fetch(url, { cache: 'no-store' }).then(function (res) {
      if (!res.ok) throw new Error('HTTP ' + res.status);
      return res.json();
    }).then(function (data) {
      var ups = data.uploads || [];
      histWrap.hidden = false;
      var total = Number(data.total) || ups.length;
      histCount.textContent = ups.length
        ? (total + ' saved' + (total > ups.length ? ' (showing ' + ups.length + ')' : ''))
        : '';
      if (ups.length) {
        histEl.innerHTML = ups.map(histCard).join('');
      } else {
        histEl.innerHTML = "<div class='ph'>" + (q
          ? 'No saved uploads match &ldquo;' + esc(q) + '&rdquo;.'
          : 'Nothing saved yet &mdash; uploads you analyze are kept here in data/uploads/.') + '</div>';
      }
    }).catch(function () {
      histWrap.hidden = true;
    });
  }

  function openSaved(id) {
    if (!id) return;
    clearError();
    setStatus('analyzing', 'PIPELINE // LOADING', 'Loading saved analysis ' + id + '…');
    fetch('/api/uploads/' + encodeURIComponent(id), { cache: 'no-store' }).then(function (res) {
      return res.text().then(function (text) {
        var data = null;
        try { data = text ? JSON.parse(text) : null; } catch (e) {}
        if (!res.ok) throw new Error(apiError(res, data));
        return data;
      });
    }).then(function (data) {
      var payload = {};
      var rs = (data && data.result) || {};
      for (var k in rs) { if (Object.prototype.hasOwnProperty.call(rs, k)) payload[k] = rs[k]; }
      payload.saved = (data && data.upload) || null;
      state.lastId = id;
      renderResult(payload, payload.saved && payload.saved.filename);
      setStatus('done', 'PIPELINE // LOADED', 'Loaded saved analysis for ' + ((data.upload && data.upload.filename) || id) + '.',
        payload.saved ? paramsSummary(null, payload.saved) : '');
      if (result.scrollIntoView) { try { result.scrollIntoView({ behavior: 'smooth', block: 'nearest' }); } catch (e) {} }
    }).catch(function (e) {
      setStatus('error', 'PIPELINE // ERROR', 'Could not load saved upload.');
      showError(e && e.message ? e.message : String(e));
    });
  }

  function deleteSaved(id, cardEl) {
    if (!id) return;
    if (window.confirm && !window.confirm('Delete this saved upload and its analysis files? This cannot be undone.')) return;
    fetch('/api/uploads/' + encodeURIComponent(id), { method: 'DELETE' }).then(function (res) {
      return res.text().then(function (text) {
        var data = null;
        try { data = text ? JSON.parse(text) : null; } catch (e) {}
        if (!res.ok) throw new Error(apiError(res, data));
        if (state.lastId === id) {
          state.lastId = null;
          state.last = null;
          result.hidden = true;
          result.innerHTML = '';
          setStatus('idle', 'PIPELINE // IDLE', 'Upload deleted. Awaiting next intake.');
        }
        if (cardEl && cardEl.parentNode) cardEl.parentNode.removeChild(cardEl);
        refreshHistory();
      });
    }).catch(function (e) {
      showError('Delete failed: ' + (e && e.message ? e.message : String(e)));
    });
  }

  /* ---------- analysis queue ---------- */
  function isImageFile(file) {
    return /^image\//i.test(file.type || '') || /\.(png|jpe?g|webp|tiff?|bmp|gif)$/i.test(file.name || '');
  }

  function updateQueueLabel() {
    if (!queueEl) return;
    if (state.busy && state.current) {
      queueEl.hidden = false;
      queueEl.textContent = 'analyzing ' + state.current + (state.queue.length ? ' · ' + state.queue.length + ' more queued' : '');
    } else if (state.queue.length) {
      queueEl.hidden = false;
      queueEl.textContent = state.queue.length + ' queued';
    } else {
      queueEl.hidden = true;
      queueEl.textContent = '';
    }
  }

  function enqueueFiles(fileList) {
    var files = Array.prototype.slice.call(fileList || []);
    if (!files.length) return;
    clearError();
    var rejected = [];
    files.forEach(function (f) {
      if (!isImageFile(f)) { rejected.push((f.name || 'file') + ' (not an image)'); return; }
      if (f.size > MAX_BYTES) { rejected.push((f.name || 'file') + ' — ' + kb(f.size) + ' (over 30 MB)'); return; }
      if (f.size === 0) { rejected.push((f.name || 'file') + ' (empty)'); return; }
      state.queue.push(f);
    });
    if (rejected.length) {
      setStatus('error', 'PIPELINE // REJECTED', rejected.length + ' file(s) skipped.');
      showError(rejected.join('; '));
    }
    if (state.queue.length) pumpQueue();
  }

  function pumpQueue() {
    if (state.busy) return;
    var next = state.queue.shift();
    if (!next) { updateQueueLabel(); return; }
    analyzeFile(next).then(function () { pumpQueue(); });
  }

  function analyzeFile(file) {
    clearError();
    var name = file.name || 'pasted-image.png';
    var settings = readSettings();
    state.busy = true;
    state.current = name;
    drop.classList.remove('up-drag');
    fileInfo.hidden = false;
    fileInfo.textContent = name + ' · ' + kb(file.size);
    showPreview(file);
    updateQueueLabel();
    setStatus('analyzing', 'PIPELINE // ANALYZING',
      'Running detect → analyze on ' + name + ' (' + kb(file.size) + ')…', settingsLabel(settings));

    var fd = new FormData();
    fd.append('file', file, name);
    fd.append('z', String(settings.z));
    fd.append('method', settings.method);
    fd.append('scales', settings.scales.join(','));
    fd.append('min_size', String(settings.minSize));

    return fetch('/api/analyze', { method: 'POST', body: fd }).then(function (res) {
      return res.text().then(function (text) {
        var data = null;
        try { data = text ? JSON.parse(text) : null; } catch (e) {}
        if (!res.ok) throw new Error(apiError(res, data));
        return data;
      });
    }).then(function (data) {
      state.lastId = (data.saved && data.saved.id) ? data.saved.id : null;
      renderResult(data, name);
      var n = Number(data.candidates) || 0;
      var elapsed = (data.elapsed_ms != null) ? ' · ' + data.elapsed_ms + ' ms' : '';
      setStatus('done', 'PIPELINE // COMPLETE', n
        ? ('Analysis complete — ' + n + ' candidate' + (n === 1 ? '' : 's') + ' flagged in ' + name + '. Saved to My Uploads.')
        : ('Analysis complete — no candidates above threshold in ' + name + '. Saved to My Uploads.'),
        paramsSummary(data, data.saved) + elapsed);
      refreshHistory();
    }).catch(function (e) {
      var msg = (e && e.message) ? e.message : String(e);
      if (e && e.name === 'TypeError') msg = 'Could not reach the analysis API. Start the local facility server (python app/launcher.py or Start_NASA_Investigation.bat) and open http://127.0.0.1:8000/ .';
      setStatus('error', 'PIPELINE // ERROR', 'Analysis failed for ' + name + '.');
      showError(msg);
    }).then(function () {
      state.busy = false;
      state.current = null;
      fileIn.value = '';
      updateQueueLabel();
    });
  }

  /* ---------- event wiring ---------- */
  drop.addEventListener('click', function (e) {
    if (e.target && e.target.closest && e.target.closest('input')) return;
    if (!state.busy) fileIn.click();
  });
  drop.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); if (!state.busy) fileIn.click(); }
  });
  fileIn.addEventListener('change', function () {
    var files = fileIn.files;
    if (files && files.length) enqueueFiles(files);
  });
  ['dragenter', 'dragover'].forEach(function (ev) {
    drop.addEventListener(ev, function (e) {
      e.preventDefault();
      if (e.dataTransfer) { try { e.dataTransfer.dropEffect = 'copy'; } catch (err) {} }
      drop.classList.add('up-drag');
    });
  });
  ['dragleave', 'dragend'].forEach(function (ev) {
    drop.addEventListener(ev, function (e) { e.preventDefault(); drop.classList.remove('up-drag'); });
  });
  drop.addEventListener('drop', function (e) {
    e.preventDefault();
    drop.classList.remove('up-drag');
    var files = e.dataTransfer && e.dataTransfer.files;
    if (files && files.length) enqueueFiles(files);
  });
  // don't let the browser navigate away when a file is dropped outside the dropzone
  window.addEventListener('dragover', function (e) { e.preventDefault(); });
  window.addEventListener('drop', function (e) { e.preventDefault(); });

  // paste an image straight from the clipboard (anywhere outside a text field)
  document.addEventListener('paste', function (e) {
    var t = e.target;
    if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return;
    var items = (e.clipboardData && e.clipboardData.items) || [];
    var pasted = [];
    for (var i = 0; i < items.length; i++) {
      if (items[i].type && items[i].type.indexOf('image/') === 0) {
        var f = items[i].getAsFile();
        if (f) pasted.push(f);
      }
    }
    if (pasted.length) enqueueFiles(pasted);
  });

  result.addEventListener('click', function (e) {
    var t = e.target;
    if (!t || !t.closest) return;
    var del = t.closest('[data-up-del]');
    if (del) { deleteSaved(del.getAttribute('data-up-del'), null); return; }
    var copy = t.closest('[data-up-copy]');
    if (copy) { copyJson(copy); return; }
    var zoom = t.closest('[data-up-zoom]');
    if (zoom) { openLb(zoom.getAttribute('data-up-zoom'), zoom.getAttribute('data-up-cap') || ''); }
  });

  histEl.addEventListener('click', function (e) {
    var t = e.target;
    if (!t || !t.closest) return;
    var del = t.closest('[data-up-del]');
    if (del) {
      e.stopPropagation();
      deleteSaved(del.getAttribute('data-up-del'), del.closest('.up-hcard'));
      return;
    }
    var card = t.closest('.up-hcard');
    if (card) openSaved(card.getAttribute('data-id'));
  });
  histEl.addEventListener('keydown', function (e) {
    if (e.key !== 'Enter' && e.key !== ' ') return;
    if (e.target && e.target.closest && e.target.closest('[data-up-del]')) return;
    var card = e.target && e.target.closest ? e.target.closest('.up-hcard') : null;
    if (card) { e.preventDefault(); openSaved(card.getAttribute('data-id')); }
  });
  if (histQ) {
    histQ.addEventListener('input', function () {
      clearTimeout(state.histTimer);
      state.histTimer = setTimeout(refreshHistory, 250);
    });
  }
  if (histSort) histSort.addEventListener('change', refreshHistory);

  refreshHistory();
})();
