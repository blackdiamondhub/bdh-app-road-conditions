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
  }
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
    img.src = c.dataset.src;
    img.alt = c.dataset.name + ' camera';
    img.classList.toggle('rc-wsdot', c.dataset.provider === 'WSDOT');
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

  // ---- expiry: a verdict never outlives its data, even if refreshes stop or fail ----
  // The server stamps each verdict with when its oldest input goes stale (data-expires, epoch ms)
  // and its own clock (rc-meta data-now). This runs whatever the viewer or focus is doing.
  var skew = 0;
  function syncClock() {
    var n = +meta().dataset.now;
    if (n) skew = n - Date.now();
  }
  function clone(id) {
    var tpl = id && document.getElementById(id);
    return tpl ? tpl.content.firstElementChild.cloneNode(true) : null;
  }
  function expire() {
    var now = Date.now() + skew, changed = false;
    // Document order: the banner goes before the estimate inside it, so the estimate moves to the
    // "Not updating" banner first and then lapses (or not) on its own clock.
    document.querySelectorAll('[data-expires]').forEach(function (el) {
      var t = +el.dataset.expires;
      if (!t || t > now) return;
      el.removeAttribute('data-expires');
      changed = true;
      var next = clone(el.dataset.expiredTpl);
      if (el.matches('.rc-seg')) {
        el.classList.remove('open', 'caution', 'closed');
        el.classList.add('unknown');
        el.dataset.rcExpired = '1';
        var chip = el.querySelector('.rc-chip');
        if (chip && next) chip.replaceWith(next);
      } else if (el.matches('.rc-banner')) {
        if (!next) return;
        var est = el.querySelector('.rc-est');
        if (est) next.appendChild(est);
        else next.classList.add('rc-noest');
        el.replaceWith(next);
      } else if (next) {
        el.replaceWith(next);
        if (next.hasAttribute('data-expires')) expire();   // a chain whose next step has already lapsed too
      }
    });
    if (changed) document.dispatchEvent(new CustomEvent('rc:expired'));
  }
  window.rcExpire = expire;   // for tests
  setInterval(expire, 15000);
  ['visibilitychange', 'pageshow', 'online', 'focus'].forEach(function (ev) {
    (ev === 'visibilitychange' ? document : window).addEventListener(ev, expire);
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
    var a = document.activeElement, focusRow = a && bodyEl.contains(a) && a.closest('.rc-seg') ? a.closest('.rc-seg').dataset.rcRow : null;
    var listEl = document.getElementById('rc-list'), top = listEl ? listEl.scrollTop : 0;
    bodyEl.innerHTML = html;
    var slot = document.getElementById('rc-map');
    if (map && slot && slot !== map && map.dataset.rcLive) slot.replaceWith(map);
    listEl = document.getElementById('rc-list');
    if (listEl) listEl.scrollTop = top;
    select(selected, { quiet: true });
    if (focusRow != null) { var b = rowEl(focusRow); b = b && b.querySelector('.rc-what'); if (b) b.focus({ preventScroll: true }); }
    applyNight();
    syncClock();
    expire();
    sweepImgs();
    document.dispatchEvent(new CustomEvent('rc:refreshed', { detail: { row: selected } }));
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
    refresh: refresh,   // for tests
  };

  applyNight();
  syncClock();
  expire();
  sweepImgs();
  schedule();
})();
