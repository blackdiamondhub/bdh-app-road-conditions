/* Road Conditions page: row expand, camera viewer, 60 s refresh, night check.
   No native dialogs; nothing here decides a road state. */
(function () {
  'use strict';
  var app = document.getElementById('rc-app');
  if (!app) return;
  var bodyEl = document.getElementById('rc-body');
  var viewer = document.getElementById('rc-viewer');
  var REFRESH = 60000, COLD = 10000, IDLE_COLLAPSE = 120000;
  var timer = null, idleTimer = null, list = [], pos = 0, lastFocus = null;

  function meta() { return document.getElementById('rc-meta') || { dataset: {} }; }

  function applyNight() {
    document.body.classList.toggle('theme-night', meta().dataset.night === '1');
  }

  // ---- rows ----
  function setExpanded(row, on) {
    row.classList.toggle('rc-expanded', on);
    var b = row.querySelector('.rc-what');
    if (b) b.setAttribute('aria-expanded', on ? 'true' : 'false');
  }
  function collapseAll() {
    document.querySelectorAll('.rc-seg.rc-expanded').forEach(function (r) { setExpanded(r, false); });
  }
  function poke() {
    clearTimeout(idleTimer);
    idleTimer = setTimeout(collapseAll, IDLE_COLLAPSE);
  }

  // ---- camera images: a failed load says so instead of leaving an empty tile ----
  // Every camera image frame: thumbnails, the pass card and the viewer.
  var CAM_FRAMES = '.rc-thumb, .rc-pass-img, .rc-vw-imgwrap';
  function noImg(t) {
    if (t && t.tagName === 'IMG' && t.getAttribute('src') && t.parentNode && t.parentNode.matches(CAM_FRAMES)) {
      t.parentNode.classList.add('rc-noimg');
    }
  }
  document.addEventListener('error', function (e) { noImg(e.target); }, true);
  // An eager image can fail before this script runs, so its error event is gone: look for those too.
  function sweepImgs() {
    document.querySelectorAll('.rc-thumb > img, .rc-pass-img > img').forEach(function (img) {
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
  function open(id) {
    list = cams();
    var i = list.findIndex(function (c) { return c.dataset.cam === id; });
    if (i < 0) return;
    lastFocus = document.activeElement;
    viewer.hidden = false;
    show(i);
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

  document.addEventListener('click', function (e) {
    var t = e.target.closest('[data-cam], [data-open-cam], [data-more-of], .rc-what');
    if (!t) return;
    poke();
    if (t.dataset.cam) open(t.dataset.cam);
    else if (t.dataset.openCam) open(t.dataset.openCam);
    else if (t.dataset.moreOf) {
      var extra = document.querySelector('.rc-seg[data-rc-row="' + t.dataset.moreOf + '"] .rc-thumb.rc-extra');
      if (extra) open(extra.dataset.cam);
    } else {
      var row = t.closest('.rc-seg');
      setExpanded(row, !row.classList.contains('rc-expanded'));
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
    if (e.key === 'Escape') close();
    else if (e.key === 'ArrowLeft') step(-1);
    else if (e.key === 'ArrowRight') step(1);
  });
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
  function expire() {
    var now = Date.now() + skew;
    document.querySelectorAll('[data-expires]').forEach(function (el) {
      var t = +el.dataset.expires;
      if (!t || t > now) return;
      el.removeAttribute('data-expires');
      var tpl = document.getElementById(el.dataset.expiredTpl);
      if (el.matches('.rc-seg')) {
        el.classList.remove('open', 'caution', 'closed');
        el.classList.add('unknown');
        el.dataset.rcExpired = '1';
        var chip = el.querySelector('.rc-chip');
        if (chip && tpl) chip.replaceWith(tpl.content.firstElementChild.cloneNode(true));
      } else if (tpl) {
        el.replaceWith(tpl.content.firstElementChild.cloneNode(true));
      }
    });
  }
  window.rcExpire = expire;   // for tests
  setInterval(expire, 15000);
  ['visibilitychange', 'pageshow', 'online', 'focus'].forEach(function (ev) {
    (ev === 'visibilitychange' ? document : window).addEventListener(ev, expire);
  });

  // ---- refresh ----
  function busy() {
    if (!viewer.hidden) return true;
    var a = document.activeElement;
    return !!(a && a !== document.body && bodyEl.contains(a) && a.closest('.rc-seg, .rc-trip-menu'));
  }
  function stop() { clearTimeout(timer); timer = null; }
  function schedule() {
    stop();
    timer = setTimeout(refresh, meta().dataset.cold === '1' ? COLD : REFRESH);
  }
  function refresh() {
    if (busy()) { schedule(); return; }
    var url = app.dataset.bodyUrl + location.search;
    fetch(url, { credentials: 'same-origin', cache: 'no-store' }).then(function (r) {
      if (!r.ok) throw new Error(r.status);
      return r.text();
    }).then(function (html) {
      if (busy()) return;
      var open = Array.prototype.map.call(document.querySelectorAll('.rc-seg.rc-expanded'), function (r) { return r.dataset.rcRow; });
      bodyEl.innerHTML = html;
      open.forEach(function (idx) {
        var r = document.querySelector('.rc-seg[data-rc-row="' + idx + '"]');
        if (r) setExpanded(r, true);
      });
      applyNight();
      syncClock();
      expire();
      sweepImgs();
    }).catch(function () { /* keep what's on screen (it expires by itself); the next tick tries again */ })
      .then(schedule);
  }

  applyNight();
  syncClock();
  expire();
  sweepImgs();
  schedule();
})();
