/* Road Conditions page: row selection, camera strip and viewer, 60 s refresh, expiry, night check.
   No native dialogs; nothing here decides a road state. The map (map.js) follows the selection
   through the "rc:select" event and selects rows through window.rcPage.select. */
(function () {
  'use strict';
  var app = document.getElementById('rc-app');
  if (!app) return;
  var bodyEl = document.getElementById('rc-body');
  var viewer = document.getElementById('rc-viewer');
  var REFRESH = 60000, COLD = 10000, IDLE_CLEAR = 120000;
  var timer = null, idleTimer = null, list = [], pos = 0, lastFocus = null, selected = null;

  function meta() { return document.getElementById('rc-meta') || { dataset: {} }; }

  // The only way a camera URL is made in the browser: a checked id, so a feed value can't make
  // the page request anything but this app's own camera endpoint.
  // The id and version go in as they are (both checked URL-safe), so the URL is byte for byte
  // the one the server renders: no second fetch of the same picture, and the path the hub signs
  // is the path the app verifies (an escaped ':' would not be).
  var CAM_ID = /^(?:drivebc|wsdot|ab511):[A-Za-z0-9_-]{1,40}$/;
  function camSrc(id, v) {
    if (!CAM_ID.test(String(id || ''))) return '';
    var ver = String(v == null || v === '' ? 0 : v);
    return 'cam/' + id + '?v=' + (/^\d{1,12}$/.test(ver) ? ver : '0');
  }

  function applyNight() {
    document.body.classList.toggle('theme-night', meta().dataset.night === '1');
  }

  // ---- selection: one row at a time; tap again to clear. The map shows the same one. ----
  function rowEl(id) { return id == null ? null : document.querySelector('.rc-seg[data-rc-row="' + id + '"]'); }
  function paint() {
    var listEl = document.getElementById('rc-list');
    document.querySelectorAll('.rc-seg').forEach(function (r) {
      var on = r.dataset.rcRow === selected;
      r.classList.toggle('rc-sel', on);
      var b = r.querySelector('.rc-what');
      if (b) b.setAttribute('aria-expanded', on ? 'true' : 'false');
    });
    if (listEl) listEl.classList.toggle('has-sel', selected != null && !!rowEl(selected));
    // The open row's strip loads now: a lazy image in a sideways strip may wait for a scroll that never comes.
    var openRow = rowEl(selected);
    if (openRow) openRow.querySelectorAll('.rc-thumb > img[loading="lazy"]').forEach(function (i) { i.loading = 'eager'; });
    fitList();
  }
  // Rule 23: the list makes room for the shared scroll hint only when it scrolls, so a list that
  // fits isn't pushed into scrolling by the room itself.
  var OVF_PAD = 88;
  function fitList() {
    var l = document.getElementById('rc-list');
    if (!l) return;
    if (getComputedStyle(l).overflowY !== 'auto' && getComputedStyle(l).overflowY !== 'scroll') { l.classList.remove('rc-ovf'); return; }
    var pad = l.classList.contains('rc-ovf') ? OVF_PAD : 0;
    var ovf = l.scrollHeight - pad > l.clientHeight + 1;
    if (ovf !== l.classList.contains('rc-ovf')) {
      l.classList.toggle('rc-ovf', ovf);
      if (window.hubScrollHint) window.hubScrollHint.refresh();
    }
  }
  window.addEventListener('resize', fitList);
  document.addEventListener('load', function (e) { if (e.target && e.target.tagName === 'IMG') fitList(); }, true);
  document.addEventListener('toggle', fitList, true);   // a details disclosure opened or closed
  function select(id, opts) {
    opts = opts || {};
    id = id == null ? null : String(id);
    if (id !== null && !rowEl(id)) id = null;
    selected = id;
    paint();
    var r = rowEl(id);
    if (r && opts.scroll) r.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    if (!opts.quiet) document.dispatchEvent(new CustomEvent('rc:select', { detail: { row: id, from: opts.from || 'list' } }));
  }
  function clearSel() { if (selected !== null) select(null, { from: 'idle' }); }
  function poke() {
    clearTimeout(idleTimer);
    idleTimer = setTimeout(clearSel, IDLE_CLEAR);
  }

  // ---- camera images: a failed load says so instead of leaving an empty tile ----
  // Every camera image frame: the strip, the map preview and the viewer.
  var CAM_FRAMES = '.rc-thumb, .rc-pv-img, .rc-pv-th, .rc-vw-imgwrap';
  function noImg(t) {
    if (t && t.tagName === 'IMG' && t.getAttribute('src') && t.parentNode && t.parentNode.matches(CAM_FRAMES)) {
      t.parentNode.classList.add('rc-noimg');
    }
  }
  document.addEventListener('error', function (e) { noImg(e.target); }, true);
  // An eager image can fail before this script runs, so its error event is gone: look for those too.
  function sweepImgs() {
    document.querySelectorAll('.rc-thumb > img, .rc-pv-img > img, .rc-pv-th > img').forEach(function (img) {
      if (img.complete && img.naturalWidth === 0) noImg(img);   // complete + no pixels = broken (a deferred lazy image isn't complete)
    });
  }
  document.addEventListener('load', function (e) {
    var t = e.target;
    if (t && t.tagName === 'IMG' && t.parentNode && t.parentNode.matches(CAM_FRAMES)) t.parentNode.classList.remove('rc-noimg');
    if (t && t.classList && t.classList.contains('rc-native') && t.naturalWidth) {
      t.style.maxWidth = 'min(100%, ' + 2 * t.naturalWidth + 'px)';
      t.style.maxHeight = 'min(100%, ' + 2 * t.naturalHeight + 'px)';
    }
  }, true);

  // ---- camera viewer ----
  function cams() { return Array.prototype.slice.call(document.querySelectorAll('.rc-thumb[data-cam]')); }
  function label(el) { return el ? el.dataset.name : ''; }
  function show(i) {
    pos = i;
    var c = list[i], prev = list[i - 1], next = list[i + 1];
    document.getElementById('rc-vw-title').textContent = c.dataset.name;
    document.getElementById('rc-vw-sub').textContent = c.dataset.sub;
    var img = viewer.querySelector('.rc-vw-img');
    var src = camSrc(c.dataset.cam, c.dataset.v);
    if (src) img.src = src; else img.removeAttribute('src');
    img.alt = c.dataset.name + ' camera';
    // Small native stills (the provider's native_stills flag) never scale past 2x their own size.
    img.classList.toggle('rc-native', c.dataset.native === '1');
    img.style.maxWidth = img.style.maxHeight = '';
    img.parentNode.classList.remove('rc-noimg');
    viewer.querySelectorAll('[data-step]').forEach(function (b) {
      var n = b.dataset.step === '-1' ? prev : next;
      b.hidden = !n;
      b.setAttribute('aria-label', n ? (b.dataset.step === '-1' ? 'Previous camera: ' : 'Next camera: ') + label(n) : '');
      var l = b.querySelector('.rc-vw-lbl');
      if (l) l.textContent = label(n);
    });
    var t = viewer.querySelector('.rc-vw-time');
    t.classList.toggle('stale', c.dataset.stale === '1');
    t.textContent = c.dataset.time ? (c.dataset.stale === '1' ? 'Not updating · image from ' : 'Image ') + c.dataset.time
      : (c.dataset.stale === '1' ? 'Not updating · image time unknown' : 'Image time unknown');
    viewer.querySelector('.rc-vw-prov').textContent = c.dataset.provider;
    var row = list.filter(function (x) { return x.dataset.row === c.dataset.row; });
    viewer.querySelector('.rc-pos').textContent = 'Camera ' + (row.indexOf(c) + 1) + ' of ' + row.length + ' on this section';
  }
  // Opens on one section's cameras (the strip's order), whichever way it was reached.
  function open(id, focusBack) {
    var all = cams();
    var hit = all.filter(function (c) { return c.dataset.cam === id; })[0];
    if (!hit) return;
    list = all.filter(function (c) { return c.dataset.row === hit.dataset.row; });
    lastFocus = focusBack || document.activeElement;
    viewer.hidden = false;
    show(list.indexOf(hit));
    viewer.querySelector('.rc-vw-close').focus();
    stop();
  }
  function close() {
    viewer.hidden = true;
    viewer.querySelector('.rc-vw-img').removeAttribute('src');
    if (lastFocus && document.contains(lastFocus)) lastFocus.focus();
    schedule();
  }
  function step(d) { var i = pos + d; if (i >= 0 && i < list.length) show(i); }
  function viewerOpen() { return !viewer.hidden; }

  document.addEventListener('click', function (e) {
    if (!bodyEl.contains(e.target)) return;
    var t = e.target.closest('[data-cam], [data-more-of], [data-showmap], .rc-what');
    if (!t) return;
    poke();
    if (t.dataset.cam) open(t.dataset.cam);
    else if (t.dataset.moreOf) {
      // On a phone the rest go in the bottom sheet (map.js); wider, the viewer opens at the first one not shown.
      var ev = new CustomEvent('rc:morecams', { detail: { row: t.dataset.moreOf }, cancelable: true });
      if (!document.dispatchEvent(ev)) return;
      var strip = document.querySelectorAll('.rc-seg[data-rc-row="' + t.dataset.moreOf + '"] .rc-thumb[data-cam]');
      var first = strip[+t.dataset.from] || strip[0];
      if (first) open(first.dataset.cam);
    } else if (t.dataset.showmap) {
      var m = document.getElementById('rc-mapc');
      if (m) m.scrollIntoView({ block: 'start', behavior: 'smooth' });
      document.dispatchEvent(new CustomEvent('rc:showmap', { detail: { row: t.dataset.showmap } }));
    } else {
      var row = t.closest('.rc-seg');
      select(row.dataset.rcRow === selected ? null : row.dataset.rcRow, { from: 'list' });
    }
  });
  viewer.addEventListener('click', function (e) {
    var s = e.target.closest('[data-step]');
    if (s) { step(+s.dataset.step); return; }
    if (e.target.closest('.rc-vw-close')) { close(); return; }
    // The backdrop: anywhere that isn't the image, a button or the header text.
    if (!e.target.closest('.rc-vw-img, button, .rc-tt')) close();
  });
  document.addEventListener('keydown', function (e) {
    if (viewer.hidden) return;
    if (e.key === 'Escape') { e.stopPropagation(); close(); }
    else if (e.key === 'ArrowLeft') step(-1);
    else if (e.key === 'ArrowRight') step(1);
  }, true);
  var x0 = null;
  viewer.addEventListener('touchstart', function (e) { x0 = e.touches.length === 1 ? e.touches[0].clientX : null; }, { passive: true });
  viewer.addEventListener('touchend', function (e) {
    if (x0 === null) return;
    var dx = e.changedTouches[0].clientX - x0;
    x0 = null;
    if (Math.abs(dx) > 60) step(dx < 0 ? 1 : -1);
  });
  document.addEventListener('change', function (e) {
    if (e.target.matches('[data-rc-autosubmit]')) e.target.form.submit();
  });

  // ---- lapses: a verdict never outlives its data, even if refreshes stop or fail ----
  // The server renders the page at each later time its evidence lapses (<template class="rc-step">,
  // only the parts that change) and stamps its own clock (rc-meta data-now). Each step is applied
  // when its time comes, whatever the viewer or the refresh is doing, so the banner, rows,
  // estimate and map stay one render of one time.
  var skew = 0;
  function syncClock() {
    var n = +meta().dataset.now;
    if (n) skew = n - Date.now();
  }
  function clock() { return Date.now() + skew; }
  function partOf(tpl, sel) { var e = tpl.content.querySelector(sel); return e ? e.cloneNode(true) : null; }

  // ---- one rule for every re-render of the same route (a lapse step or a refresh) ----
  // What the user opened (a disclosure, the expanded row) and where focus was are read before the
  // page is rewritten and put back on whatever now stands in the same place. The new text shows
  // at once; something the new render no longer has stays gone, and focus then falls back to its
  // row's button. (The expanded row is `selected`; an open map preview holds the refresh and
  // lives outside the rewritten parts.)
  function anyRow(id) {
    return bodyEl.querySelector('[data-rc-row="' + (window.CSS && CSS.escape ? CSS.escape(id) : id) + '"]');
  }
  function detKey(row, d) {   // "<first class>#<n>": the n-th disclosure of that kind in the row
    var c = d.classList[0] || '';
    var same = Array.prototype.filter.call(row.querySelectorAll('details'), function (x) { return (x.classList[0] || '') === c; });
    return c + '#' + same.indexOf(d);
  }
  function findDet(row, key) {
    var c = key.slice(0, key.lastIndexOf('#')), n = +key.slice(key.lastIndexOf('#') + 1);
    return Array.prototype.filter.call(row.querySelectorAll('details'), function (x) { return (x.classList[0] || '') === c; })[n] || null;
  }
  function keep() {
    var s = { open: [], focus: null };
    bodyEl.querySelectorAll('details[open]').forEach(function (d) {
      var row = d.closest('[data-rc-row]');
      if (row) s.open.push({ row: row.dataset.rcRow, det: detKey(row, d) });
    });
    var a = document.activeElement, row = a && a !== bodyEl && bodyEl.contains(a) ? a.closest('[data-rc-row]') : null;
    if (row) {
      var f = { row: row.dataset.rcRow, det: null, sel: '.rc-what' }, d = a.closest('details');
      if (d && row.contains(d)) f.det = detKey(row, d);
      if (a.matches('summary')) f.sel = 'summary';
      else if (a.dataset.cam && CAM_ID.test(a.dataset.cam)) f.sel = '[data-cam="' + a.dataset.cam + '"]';
      else if (a.dataset.moreOf != null) f.sel = '[data-more-of]';
      else if (a.dataset.showmap != null) f.sel = '[data-showmap]';
      s.focus = f;
    }
    return s;
  }
  function restore(s) {
    s.open.forEach(function (o) {
      var row = anyRow(o.row), d = row && findDet(row, o.det);
      if (d && !d.open) d.open = true;
    });
    var f = s.focus, row = f && anyRow(f.row);
    if (!row) return;
    var scope = f.det ? findDet(row, f.det) : row, t = null;
    if (scope) t = f.sel === 'summary' ? scope.querySelector('summary') : scope.querySelector(f.sel);
    if (!t || !t.getClientRects().length) t = row.querySelector('.rc-what');
    if (t && document.activeElement !== t) t.focus({ preventScroll: true });
  }

  // A step's part is either inline (its own children) or names its pieces in order
  // (data-ref="3 17 18") from the page's one list of distinct pieces (present.Pieces).
  var pieces = null;
  function bodyOf(p) {
    var ref = p.dataset.ref;
    if (ref == null) return p;
    var t = document.createElement('template');
    t.innerHTML = ref.split(' ').map(function (i) { return pieces[+i]; }).join('');
    return t.content;
  }
  // Checked once, before any step is applied: the pieces are a list of strings and every
  // reference names one. Anything else and no step is applied (see broken()).
  function stepsValid() {
    var steps = bodyEl.querySelectorAll('template.rc-step');
    if (!steps.length) return true;
    var t = bodyEl.querySelector('template.rc-part'), s = t && t.content.querySelector('script');
    try { pieces = s ? JSON.parse(s.textContent) : null; } catch (e) { pieces = null; }
    var list = Array.isArray(pieces) && pieces.every(function (x) { return typeof x === 'string'; });
    return Array.prototype.every.call(steps, function (tpl) {
      return Array.prototype.every.call(tpl.content.querySelectorAll('[data-part]'), function (p) {
        var ref = p.dataset.ref;
        if (ref == null) return true;
        return list && /^\d+( \d+)*$/.test(ref) && ref.split(' ').every(function (i) { return +i < pieces.length; });
      });
    });
  }
  // Steps that can't be trusted can't say what the page becomes, so none is applied: the whole
  // page is held as the server holds it (store._hold) - the banner and every row Unknown unless
  // Closed, no estimate and no times - the map follows its rows, and the page asks the server
  // for its current state as soon as a refresh can run. The next good refresh replaces all of it.
  function broken() {
    bodyEl.querySelectorAll('template.rc-step, template.rc-part').forEach(function (t) { t.remove(); });
    checked = null;
    var b = bodyEl.querySelector('.rc-banner');
    if (b) {
      var e = b.querySelector('.rc-est');
      if (e) e.remove();
      b.classList.add('rc-noest');
      if (b.dataset.rcState !== 'closed') {
        b.className = Array.prototype.filter.call(b.classList, function (c) { return c.indexOf('rc-') === 0; }).concat(['unknown']).join(' ');
        b.dataset.rcState = 'unknown';
        b.dataset.rcWord = 'Unknown';
        var w = b.querySelector('.rc-w'), r = b.querySelector('.rc-r');
        if (w) w.textContent = 'Unknown';
        if (r) r.textContent = meta().dataset.held || '';
      }
    }
    bodyEl.querySelectorAll('article.rc-seg[data-rc-row]').forEach(function (r) {
      if (r.classList.contains('closed')) return;
      r.className = Array.prototype.filter.call(r.classList, function (c) { return c.indexOf('rc-') === 0; }).concat(['unknown']).join(' ');
      var chip = r.querySelector('.rc-chip');
      if (chip) { chip.className = 'rc-chip unknown'; chip.lastChild.textContent = 'Unknown'; }
      r.querySelectorAll('.rc-tm b, .rc-tm .rc-dl').forEach(function (x) { x.remove(); });
      var tm = r.querySelector('.rc-tm');
      if (tm) Array.prototype.forEach.call(tm.childNodes, function (n) {
        if (n.nodeType === 3) n.textContent = n.textContent.replace(/\s*·\s*$/, '');
      });
      var k = r.querySelector('.rc-k > span');
      if (k) k.textContent = meta().dataset.heldNote || '';
    });
    document.dispatchEvent(new CustomEvent('rc:expired'));
    // Once per break: a server that keeps sending a bad payload is asked on the usual schedule.
    if (!retried) { retried = true; refresh(); }
  }
  var retried = false;
  function applyStep(tpl) {
    var kept = keep();
    tpl.content.querySelectorAll('[data-part]').forEach(function (p) {
      var q = bodyOf(p), kind = p.dataset.part;
      if (kind === 'banner') {
        var b = bodyEl.querySelector('.rc-banner'), nb = q.querySelector('.rc-banner');
        if (b && nb) b.replaceWith(nb.cloneNode(true));
      } else if (kind === 'row') {
        var r = rowEl(p.dataset.row);
        if (!r) return;
        // Only the verdict class changes; the page's own classes (rc-sel, ...) and the row's
        // expanded state stay as the user left them.
        var own = Array.prototype.filter.call(r.classList, function (c) { return c.indexOf('rc-') === 0; });
        r.className = own.concat([p.dataset.cls]).join(' ');
        var h = r.querySelector('.rc-what'), nh = q.querySelector('.rc-what');
        if (h && nh) {
          nh = nh.cloneNode(true);
          if (h.hasAttribute('aria-expanded')) nh.setAttribute('aria-expanded', h.getAttribute('aria-expanded'));
          h.replaceWith(nh);
        }
        var i = r.querySelector('.rc-info'), ni = q.querySelector('.rc-info');
        if (i && ni) i.replaceWith(ni.cloneNode(true));
      } else if (kind === 'stop') {
        var s = document.getElementById('rc-row-border'), ns = q.querySelector('.rc-seg');
        if (s && ns) {
          ns = ns.cloneNode(true);
          Array.prototype.forEach.call(s.classList, function (c) { if (c.indexOf('rc-') === 0) ns.classList.add(c); });
          var oh = s.querySelector('.rc-what'), nn = ns.querySelector('.rc-what');
          if (oh && nn && oh.hasAttribute('aria-expanded')) nn.setAttribute('aria-expanded', oh.getAttribute('aria-expanded'));
          s.replaceWith(ns);
        }
      } else if (kind === 'marks') {
        applyMarks(q.querySelector('script'));
      }
    });
    // An inline step (no references) carries its marks as its own script.
    var own = Array.prototype.filter.call(tpl.content.children, function (c) { return c.tagName === 'SCRIPT'; })[0];
    if (own) applyMarks(own);
    tpl.remove();
    paint();
    restore(kept);
  }
  function applyMarks(marks) {
    var st = document.getElementById('rc-state');
    if (marks && st) {
      try {
        var m = JSON.parse(marks.textContent), S = JSON.parse(st.textContent);
        S.secs.forEach(function (s) { if (m[s.row]) s.markers = m[s.row].markers; });
        (S.passes || []).forEach(function (q) { if (m[q.row]) q.kind = m[q.row].pass; });
        st.textContent = JSON.stringify(S);
      } catch (e) { /* keep the last marks */ }
    }
  }
  // ``at``: apply as if the clock read this (ms); tests use it to jump ahead.
  function expire(at) {
    var t = typeof at === 'number' ? at : clock(), changed = false;
    if (checked === undefined || checked !== bodyEl.querySelector('template.rc-step')) {   // a new body: check it once
      checked = bodyEl.querySelector('template.rc-step');
      if (!stepsValid()) { broken(); return; }
      retried = false;
    }
    document.querySelectorAll('#rc-body template.rc-step').forEach(function (tpl) {
      if (+tpl.dataset.at <= t) { applyStep(tpl); changed = true; }
    });
    if (changed) document.dispatchEvent(new CustomEvent('rc:expired'));
  }
  var checked;
  window.rcExpire = expire;   // for tests
  setInterval(expire, 15000);
  ['visibilitychange', 'pageshow', 'online', 'focus'].forEach(function (ev) {
    (ev === 'visibilitychange' ? document : window).addEventListener(ev, function () { expire(); });
  });

  // ---- refresh ----
  // Held while the viewer or a preview is open, or the trip menu has focus; the selection and the
  // live map element survive the swap.
  function busy() {
    if (viewerOpen() || document.body.classList.contains('rc-preview-open')) return true;
    var a = document.activeElement;
    return !!(a && bodyEl.contains(a) && a.closest('.rc-trip-menu'));
  }
  function stop() { clearTimeout(timer); timer = null; }
  function schedule() {
    stop();
    timer = setTimeout(refresh, meta().dataset.cold === '1' ? COLD : REFRESH);
  }
  function swap(html) {
    var map = document.getElementById('rc-map');
    var keyBefore = meta().dataset.selKey;
    var kept = keep();
    var listEl = document.getElementById('rc-list'), top = listEl ? listEl.scrollTop : 0;
    bodyEl.innerHTML = html;
    checked = undefined;   // the server's render: its steps are checked before any is applied
    var slot = document.getElementById('rc-map');
    if (map && slot && slot !== map && map.dataset.rcLive) slot.replaceWith(map);
    listEl = document.getElementById('rc-list');
    if (listEl) listEl.scrollTop = top;
    // Same trip, direction and sections: keep the selection. Anything else (an edited route can
    // give a row number to another place): clear it, and tell the map.
    var same = keyBefore && keyBefore === meta().dataset.selKey;
    if (same) select(selected, { quiet: true });
    else select(null, { from: 'refresh' });
    // Another route: nothing to put back (a row number may now be another place).
    if (same) restore(kept);
    applyNight();
    syncClock();
    expire();
    sweepImgs();
    document.dispatchEvent(new CustomEvent('rc:refreshed', { detail: { row: selected, changed: !same } }));
  }
  function refresh() {
    if (busy()) { schedule(); return; }
    var url = app.dataset.bodyUrl + location.search;
    fetch(url, { credentials: 'same-origin', cache: 'no-store' }).then(function (r) {
      if (!r.ok) throw new Error(r.status);
      return r.text();
    }).then(function (html) {
      if (busy()) return;
      swap(html);
    }).catch(function () { /* keep what's on screen (it expires by itself); the next tick tries again */ })
      .then(schedule);
  }

  window.rcPage = {
    select: function (id, opts) { poke(); select(id, opts); },
    selected: function () { return selected; },
    openCam: function (id, focusBack) { poke(); open(id, focusBack); },
    viewerOpen: viewerOpen,
    poke: poke,
    now: clock,          // the hub's clock: every age on the page is measured against it
    camSrc: camSrc,      // the only way the page builds a camera URL
    refresh: refresh,   // for tests
  };

  applyNight();
  syncClock();
  expire();
  sweepImgs();
  fitList();
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(fitList);
  window.addEventListener('load', fitList);
  schedule();
})();
