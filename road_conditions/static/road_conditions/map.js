/* Road Conditions route map (Leaflet 1.9.4, vendored).
   - Each section's line takes its status from its row in the list (the row's class, which road.js
     turns Unknown when the row's data expires), so the map and the list can't disagree.
   - One selection, shared with the list through road.js: tap a line or marker to select its row,
     tap it again to clear. On the whole route each section's cameras are one group marker (its count);
     a selected section shows its own cameras, grouped when they overlap. While a group's card is open its
     section(s) are drawn as selected, without changing the selection.
   - "Whole route" shows whenever the map isn't on the whole-route fit; it closes any card and fits it again.
   - Camera preview in two taps: a camera marker opens a card (a bottom sheet on phones); the
     picture opens the full-screen viewer. While a preview is open, the first tap elsewhere on the
     map only closes it.
   - Every label is set with textContent; glyphs are cloned from <template id="rc-glyphs">. */
(function () {
  'use strict';
  var host = document.getElementById('rc-map');
  if (!host || !window.rcPage) return;
  if (!window.L) { host.classList.add('rc-map-off'); host.textContent = 'Map unavailable'; return; }

  var LINE = {
    open: { color: '#22a05a', weight: 7, dash: null, cap: 'round' },
    caution: { color: '#e08a1e', weight: 7, dash: '18 10', cap: 'butt' },
    closed: { color: '#e04545', weight: 8, dash: '2 11', cap: 'round' },
    unknown: { color: '#8a9bb0', weight: 5, dash: '1 9', cap: 'round' }
  };
  var WORD = { open: 'Open', caution: 'Caution', closed: 'Closed', unknown: 'Unknown' };
  // The route's two ends outrank cameras (their dot and name); other town dots and names yield to cameras.
  var PRI = { closed: 0, caution: 1, border: 2, pass: 3, end: 3.4, cam: 3.5, town: 5 };
  var OLD_MIN = 10;          // a picture older than this shows its age in amber
  var GROUP_PX = 44;         // cameras closer than this on screen share one marker
  var sheet = document.getElementById('rc-sheet');

  var S = null, layers = {}, decl = [], sel = null, PREV = null, groups = [], allBounds = null, fitted = false, touched = false, fitSize = null, home = null, fitting = false;

  // ---- small DOM helpers (text only) ----
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function glyph(name) {
    var t = document.getElementById('rc-glyphs');
    var g = t && t.content.querySelector('[data-g="' + name + '"]');
    return g && g.firstElementChild ? g.firstElementChild.cloneNode(true) : el('span');
  }
  // The approved phone layout (bottom sheet) runs to 900 px, the same break as the page's stacked layout.
  var PHONE_MAX = 900;
  function phone() { return window.innerWidth <= PHONE_MAX; }
  // Picture ages use the hub's clock, resynced at every refresh (road.js), never the time since load.
  function now() { return window.rcPage.now ? window.rcPage.now() : Date.now(); }

  // ---- the list is the source of each section's status ----
  // Rows and the map's markers come from the same server render (road.js applies both together
  // when data lapses), so a line's pattern and its row's chip always agree.
  function rowEl(id) { return document.querySelector('.rc-seg[data-rc-row="' + id + '"]'); }
  function status(id) {
    var r = rowEl(id);
    if (!r) return 'unknown';
    if (r.classList.contains('closed')) return 'closed';
    if (r.classList.contains('caution')) return 'caution';
    if (r.classList.contains('open')) return 'open';
    return 'unknown';
  }

  function readState() {
    var s = document.getElementById('rc-state');
    try { return s ? JSON.parse(s.textContent) : null; } catch (e) { return null; }
  }

  // ---- map ----
  // Leaflet focuses the map on mousedown and then puts back only the *window* scroll. This page
  // scrolls inside .rc-page, so the focus scrolled the map under the finger between press and
  // release and the tap landed on whatever moved there (the first tap on a marker was lost).
  L.Map.Keyboard.include({
    _onMouseDown: function () { if (!this._focused) this._map._container.focus({ preventScroll: true }); }
  });
  var map = L.map(host, { zoomControl: true, attributionControl: true, zoomSnap: 0.25 });
  host.dataset.rcLive = '1';   // road.js moves this element back in after each refresh
  map.attributionControl.setPrefix(false);
  L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
    maxZoom: 19,
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
  }).addTo(map);
  var lineLayer = L.layerGroup().addTo(map), markLayer = L.layerGroup().addTo(map), camLayer = L.layerGroup().addTo(map);

  var Whole = L.Control.extend({
    options: { position: 'topright' },
    onAdd: function () {
      var b = el('button', 'rc-mbtn');
      b.type = 'button';
      b.appendChild(glyph('expand'));
      b.appendChild(el('span', null, 'Whole route'));
      b.hidden = true;
      L.DomEvent.disableClickPropagation(b);
      L.DomEvent.on(b, 'click', function () {
        closePreview();
        if (sel != null) window.rcPage.select(null, { from: 'map' });
        else { fit(); later(); }
      });
      return b;
    }
  });
  var whole = new Whole().addTo(map);
  var Legend = L.Control.extend({
    options: { position: 'bottomleft' },
    onAdd: function () {
      var d = el('div', 'rc-legend');
      ['open', 'caution', 'closed', 'unknown'].forEach(function (k) {
        var s = el('span'), st = LINE[k], NS = 'http://www.w3.org/2000/svg';
        var svg = document.createElementNS(NS, 'svg'), ln = document.createElementNS(NS, 'line');
        svg.setAttribute('viewBox', '0 0 34 10'); svg.setAttribute('aria-hidden', 'true');
        ln.setAttribute('x1', '3'); ln.setAttribute('y1', '5'); ln.setAttribute('x2', '31'); ln.setAttribute('y2', '5');
        ln.setAttribute('stroke', st.color); ln.setAttribute('stroke-width', String(Math.min(st.weight, 6)));
        ln.setAttribute('stroke-linecap', st.cap);
        if (st.dash) ln.setAttribute('stroke-dasharray', k === 'caution' ? '9 5' : k === 'closed' ? '1 6' : '1 5');
        svg.appendChild(ln); s.appendChild(svg); s.appendChild(document.createTextNode(WORD[k]));
        d.appendChild(s);
      });
      L.DomEvent.disableClickPropagation(d);
      return d;
    }
  });
  new Legend().addTo(map);

  function markerIcon(cls, g, label, sub, opts) {
    opts = opts || {};
    var d = el('div', 'rc-mk ' + cls), i = el('i');
    i.appendChild(glyph(g));
    if (opts.badge) { var bd = el('b', 'rc-badge'); bd.appendChild(glyph(opts.badge)); i.appendChild(bd); }
    if (opts.count) i.appendChild(el('b', 'rc-cnt', String(opts.count)));
    d.appendChild(i);
    if (label) {
      var lab = el('span', 'rc-mlab' + (opts.left ? ' rc-left' : ''), label);
      if (sub) lab.appendChild(el('small', null, sub));
      d.appendChild(lab);
    }
    return L.divIcon({ className: 'rc-mkw' + (opts.wrap ? ' ' + opts.wrap : ''), iconSize: [48, 48], iconAnchor: [24, 24], html: d });
  }

  // A tap on the map's own things: closes an open preview first, and does nothing else.
  function guard() { if (!PREV) return false; closePreview(); return true; }
  function tap(row) {
    if (guard()) return;
    window.rcPage.select(sel === row ? null : row, { from: 'map' });
    var r = sel != null && rowEl(sel);
    if (r) r.scrollIntoView({ block: window.innerWidth <= 900 ? 'start' : 'nearest' });
  }

  function distTo(pt, line) {
    var best = Infinity, prev = null;
    line.forEach(function (ll) {
      var q = map.latLngToContainerPoint(ll);
      if (prev) best = Math.min(best, L.LineUtil.pointToSegmentDistance(pt, prev, q));
      prev = q;
    });
    return best;
  }
  function nearest(pt, fallback) {
    var best = fallback, d = Infinity;
    if (!pt) return fallback;
    Object.keys(layers).forEach(function (id) {
      var x = distTo(pt, layers[id].sec.line);
      if (x < d) { d = x; best = id; }
    });
    return best;
  }

  function draw() {
    S = readState();
    lineLayer.clearLayers(); markLayer.clearLayers();
    layers = {}; decl = [];
    if (!S || !S.secs.length) return;
    allBounds = L.latLngBounds([]);
    var all = S.secs.every(function (s) { return status(s.row) === 'unknown'; });
    S.secs.forEach(function (s) {
      if (s.line.length < 2) return;
      var k = status(s.row), st = LINE[k];
      var halo = L.polyline(s.line, { color: '#fff', weight: 22, opacity: 0, interactive: false, className: 'rc-halo' }).addTo(lineLayer);
      var casing = L.polyline(s.line, { color: '#0b0f16', weight: st.weight + 5, opacity: 0.9, lineCap: 'round', interactive: false }).addTo(lineLayer);
      var line = L.polyline(s.line, { color: st.color, weight: st.weight, dashArray: st.dash, lineCap: st.cap, opacity: 1, interactive: false,
        className: 'rc-line rc-line-' + k }).addTo(lineLayer);
      // An invisible 48 px wide line on top: the finger target.
      var hit = L.polyline(s.line, { color: '#000', weight: 48, opacity: 0, className: 'rc-hit' }).addTo(lineLayer);
      // Hit lines overlap where sections meet (and where a road doubles back): the tap goes to the
      // line nearest the finger, not to whichever path happens to be on top.
      hit.on('click', function (e) { tap(nearest(e.containerPoint, s.row)); });
      layers[s.row] = { sec: s, halo: halo, casing: casing, line: line, hit: hit, markers: [], status: k };
      allBounds.extend(line.getBounds());
      var marks = s.markers || [];
      marks.forEach(function (mk) {
        if (mk.kind === 'unknown' && all) return;   // a map of grey "?"s says nothing the banner doesn't
        var m = L.marker(mk.at, { icon: markerIcon(mk.kind, mk.kind), zIndexOffset: mk.kind === 'closed' ? 900 : 800,
          title: WORD[mk.kind] + ': ' + s.from + ' → ' + s.to, keyboard: true }).addTo(markLayer);
        m.on('click', function () { tap(s.row); });
        layers[s.row].markers.push(m);
        decl.push({ m: m, pri: PRI[mk.kind] != null ? PRI[mk.kind] : 1 });
      });
    });
    S.towns.forEach(function (t) {
      var d = el('div', 'rc-town'), dot = el('div', 'rc-mdot' + (t.end ? ' rc-end' : ''));
      d.appendChild(dot); d.appendChild(el('span', 'rc-mlab ' + (t.end ? 'rc-end' : 'rc-mid'), t.name));
      var m = L.marker(t.at, { interactive: false, keyboard: false,
        icon: L.divIcon({ className: 'rc-mkw', iconSize: [18, 18], iconAnchor: [9, 9], html: d }) }).addTo(markLayer);
      decl.push({ m: m, pri: t.end ? PRI.end : PRI.town });
    });
    S.passes.forEach(function (p) {
      if (!layers[p.row]) return;
      var kind = p.kind;
      // rc-mk-pass, not rc-pass: .rc-pass is the pass block in the list (card background, padding).
      var m = L.marker(p.at, { icon: markerIcon('rc-mk-pass' + (kind ? ' rc-st-' + kind : ''), 'pass', p.name, p.elev, { left: true, badge: kind }),
        zIndexOffset: kind ? 850 : 500, title: p.name }).addTo(markLayer);
      m.on('click', function () { tap(p.row); });
      layers[p.row].markers.push(m);
      decl.push({ m: m, pri: kind ? PRI[kind] : PRI.pass });
    });
    if (S.border) {
      var w = document.querySelector('.rc-stop .rc-wt b');
      var m = L.marker(S.border.at, { icon: markerIcon('rc-border', 'flag', 'Border', w ? w.textContent.trim() : ''),
        zIndexOffset: 600, title: S.border.name }).addTo(markLayer);
      m.on('click', function () { tap('border'); });
      decl.push({ m: m, pri: PRI.border });
    }
    if (!fitted) { fitted = true; fit(); }
    style();
  }

  // Town labels sit to the right of their dot: the right edge needs room for the widest end label,
  // or the far end's name is cut ("Pullm"). Measured on a probe from the text: the first fit runs
  // before the map has a view, when Leaflet hasn't drawn any marker yet.
  function endLabelRoom() {
    var w = 0, probe = el('span', 'rc-mlab rc-end');
    probe.style.cssText = 'position:absolute;visibility:hidden;left:0;top:0';
    host.appendChild(probe);
    (S.towns || []).forEach(function (t) {
      if (!t.end) return;
      probe.textContent = t.name;
      w = Math.max(w, probe.getBoundingClientRect().width);
    });
    host.removeChild(probe);
    var cap = Math.round(map.getSize().x * 0.4), need = Math.ceil(w) + 24 + 12;
    return w ? (cap > 0 ? Math.min(need, cap) : need) : 0;
  }
  // Fit, then make sure no marker that never yields (status, border, pass) sits under a map button or the
  // attribution bar: if one does, fit again with that side padded past the control.
  function fitTo(b, tl, br, max) {
    var o = { paddingTopLeft: tl, paddingBottomRight: br, animate: false };
    if (max) o.maxZoom = max;
    map.fitBounds(b, o);
    var hb = host.getBoundingClientRect(), again = false;
    var z = host.querySelector('.leaflet-control-zoom'), w = host.querySelector('.rc-mbtn'), a = host.querySelector('.leaflet-control-attribution');
    z = z && z.getBoundingClientRect(); w = w && !w.hidden && w.getBoundingClientRect(); a = a && a.getBoundingClientRect();
    decl.forEach(function (d) {
      var e = d.pri < PRI.cam && d.m.getElement(), i = e && e.querySelector('i');
      if (!i) return;
      var r = i.getBoundingClientRect();
      if (z && z.width && hit(r, z, 4)) { tl = [Math.max(tl[0], Math.ceil(z.right - hb.left) + 30), tl[1]]; again = true; }
      if (w && w.width && hit(r, w, 4)) { tl = [tl[0], Math.max(tl[1], Math.ceil(w.bottom - hb.top) + 30)]; again = true; }
      if (a && a.width && hit(r, a, 4)) { br = [br[0], Math.max(br[1], Math.ceil(hb.bottom - a.top) + 30)]; again = true; }
    });
    if (again) { o.paddingTopLeft = tl; o.paddingBottomRight = br; map.fitBounds(b, o); }
  }
  function fit() {
    if (!S) return;
    if (sel == null || (!layers[sel] && sel !== 'border')) {
      var pad = phone() ? 24 : 56, room = Math.max(pad, endLabelRoom());
      touched = false; fitSize = map.getSize();
      whole.getContainer().hidden = true;   // the fit's own view needs no way back to it
      fitting = true;
      if (allBounds && allBounds.isValid()) fitTo(allBounds, [pad, pad], [room, pad]);
      fitting = false;
      home = { z: map.getZoom(), c: map.getCenter() };
      wholeBtn();
    } else if (sel === 'border' && S.border) {
      map.setView(S.border.at, 13, { animate: false });
    } else if (layers[sel]) {
      var p = phone() ? 30 : 70;
      fitTo(layers[sel].line.getBounds(), [p, p], [p, p], 12);
    }
  }

  // The lines drawn as selected: the selected section, or while a whole-route camera group's card is open, the
  // section(s) that group holds (the page selection itself doesn't change).
  function lit() {
    if (sel != null) return [String(sel)];
    return PREV && PREV.opts && PREV.opts.parts ? PREV.opts.parts.map(function (p) { return String(p.sec.row); }) : [];
  }
  // "Whole route" shows whenever the map isn't on the whole-route view: a section selected, a group open, or the
  // map panned or zoomed away from the whole-route fit.
  function atHome() {
    return !!home && map.getZoom() === home.z && map.latLngToContainerPoint(home.c).distanceTo(map.getSize().divideBy(2)) < 1;
  }
  // The button is occupied space: when it comes or goes, the markers are laid out again, except under an open card
  // (nothing regroups under the user while they look at a group; the layout settles when it closes).
  function wholeBtn() {
    if (fitting) return;
    var b = whole.getContainer(), h = !lit().length && atHome();
    if (b.hidden !== h) { b.hidden = h; if (!PREV) later(); }
  }

  function style() {
    var hl = lit();
    Object.keys(layers).forEach(function (id) {
      var Ly = layers[id], on = hl.indexOf(String(id)) >= 0, dim = hl.length > 0 && !on;
      Ly.halo.setStyle({ opacity: on ? 0.95 : 0 });
      Ly.line.setStyle({ opacity: dim ? 0.35 : 1 });
      Ly.casing.setStyle({ opacity: dim ? 0.35 : 0.9 });
      Ly.line.getElement && Ly.line.getElement() && Ly.line.getElement().classList.toggle('rc-line-sel', on);
      Ly.markers.forEach(function (m) { var e = m.getElement(); if (e) e.firstChild.classList.toggle('rc-dim', dim); });
      if (on) { Ly.halo.bringToFront(); Ly.casing.bringToFront(); Ly.line.bringToFront(); Ly.hit.bringToFront(); }
    });
    // An open group's sections get the selected-row look in the list too (not expanded; the selection stays).
    var rows = sel == null ? hl : [], lst = document.getElementById('rc-list');
    document.querySelectorAll('.rc-seg[data-rc-row]').forEach(function (r) { r.classList.toggle('rc-lit', rows.indexOf(r.dataset.rcRow) >= 0); });
    if (lst) lst.classList.toggle('has-lit', rows.length > 0);
    wholeBtn();
  }
  // List beside the map: bring the group's first row into view inside the list (a phone's list is under the map: no
  // scroll there, the sheet is what they look at).
  function showLitRow() {
    var lst = document.getElementById('rc-list'), r = document.querySelector('.rc-seg.rc-lit');
    if (!lst || !r || phone() || lst.getBoundingClientRect().right > host.getBoundingClientRect().left) return;
    var lb = lst.getBoundingClientRect(), rb = r.getBoundingClientRect();
    if (rb.top < lb.top || rb.bottom > lb.bottom) lst.scrollTop += rb.top - lb.top - 8;
  }

  // ---- cameras ----
  // Whole route: one group per section, on its own line near its middle camera, with the section's count.
  function drawRouteCams() {
    S.secs.forEach(function (s, idx) {
      var Ly = layers[s.row];
      if (!Ly || !s.cams.length) return;
      var mid = s.cams[Math.floor((s.cams.length - 1) / 2)];
      var q = alongLine(s.line, map.latLngToContainerPoint(mid.at), 0);
      var at = q ? map.containerPointToLatLng(q) : mid.at, n = s.cams.length;
      var g = { at: at, cams: s.cams, own: { sec: s, cams: s.cams } };
      g.parts = [g.own];
      var m = L.marker(at, { icon: markerIcon('rc-cam', 'cam', null, null, { count: n > 1 ? n : 0, wrap: 'rc-camw' }), zIndexOffset: 300,
        title: s.from + ' \u2192 ' + s.to + ' \u00b7 ' + n + ' camera' + (n === 1 ? '' : 's') }).addTo(camLayer);
      m.on('click', function () {
        if (PREV && PREV.m === m) { closePreview(); return; }
        var all = [].concat.apply([], g.parts.map(function (p) { return p.cams; }));
        openPreview(g.parts[0].sec, all, m, { parts: g.parts.slice() });
      });
      g.m = m;
      groups.push(g);
      decl.push({ m: m, pri: PRI.cam, at: at, line: s.line, g: g, idx: idx, len: L.polyline(s.line).getLatLngs().reduce(function (t, ll, i, a) { return i ? t + a[i - 1].distanceTo(ll) : 0; }, 0) });
    });
    camLabel();
  }
  // The marker's count and camera ids after a merge (a short section's cameras joined to a neighbour's).
  function camLabel() {
    groups.forEach(function (g) {
      var e = g.m.getElement(); if (!e || !g.parts) return;
      var n = 0, ids = [];
      g.parts.forEach(function (p) { n += p.cams.length; p.cams.forEach(function (c) { ids.push(c.id); }); });
      var i = e.querySelector('i'), b = i.querySelector('.rc-cnt');
      if (n > 1 && !b) { b = el('b', 'rc-cnt'); i.appendChild(b); }
      if (b) { if (n > 1) b.textContent = String(n); else b.remove(); }
      e.dataset.cams = ids.join(' ');
      e.dataset.rows = g.parts.map(function (p) { return p.sec.row; }).join(' ');
      e.title = g.parts.map(function (p) { return p.sec.from + ' \u2192 ' + p.sec.to + ' \u00b7 ' + p.cams.length; }).join(', ');
    });
  }
  // A selected section: its own cameras, grouped by screen distance (they split on zoom-in).
  function drawCams() {
    camLayer.clearLayers();
    decl = decl.filter(function (d) { return d.pri !== PRI.cam; });
    groups = [];
    if (!S) return;
    if (sel == null) { drawRouteCams(); return; }
    var Ly = layers[sel];
    if (!Ly) return;
    Ly.sec.cams.forEach(function (c) {
      var p = map.latLngToContainerPoint(c.at);
      var g = groups.filter(function (g) { return g.p.distanceTo(p) < GROUP_PX; })[0];
      if (g) g.cams.push(c); else groups.push({ p: p, at: c.at, cams: [c] });
    });
    groups.forEach(function (g) {
      var n = g.cams.length;
      var m = L.marker(g.at, { icon: markerIcon('rc-cam', 'cam', null, null, { count: n > 1 ? n : 0, wrap: 'rc-camw' }), zIndexOffset: 300,
        title: g.cams.map(function (c) { return c.name; }).join(', ') }).addTo(camLayer);
      m.on('click', function () {
        if (PREV && PREV.m === m) { closePreview(); return; }   // the open marker again closes it
        openPreview(Ly.sec, g.cams, m);
      });
      g.m = m;
      var e = m.getElement();
      if (e) e.dataset.cams = g.cams.map(function (c) { return c.id; }).join(' ');
      decl.push({ m: m, pri: PRI.cam, at: g.at, line: Ly.sec.line });
    });
  }

  // The point ``dist`` px along a line from where it passes nearest ``base`` (container points), or null past its ends.
  function alongLine(line, base, dist) {
    var pts = line.map(function (ll) { return map.latLngToContainerPoint(ll); }), lens = [], run = 0, at = 0, best = Infinity;
    for (var i = 0; i < pts.length - 1; i++) {
      var a = pts[i], ab = pts[i + 1].subtract(a), l2 = ab.x * ab.x + ab.y * ab.y, len = Math.sqrt(l2);
      var t = l2 ? Math.max(0, Math.min(1, ((base.x - a.x) * ab.x + (base.y - a.y) * ab.y) / l2)) : 0;
      var dd = a.add(ab.multiplyBy(t)).distanceTo(base);
      if (dd < best) { best = dd; at = run + t * len; }
      lens.push(len); run += len;
    }
    var s = at + dist;
    if (s < 0 || s > run) return null;
    for (i = 0; i < lens.length; i++) {
      if (s <= lens[i]) return pts[i].add(pts[i + 1].subtract(pts[i]).multiplyBy(lens[i] ? s / lens[i] : 0));
      s -= lens[i];
    }
    return null;
  }

  // ---- declutter: icons by priority, then labels; whatever would overlap waits for a zoom ----
  function hit(a, k, pad) { return a.left < k.right + pad && a.right > k.left - pad && a.top < k.bottom + pad && a.bottom > k.top - pad; }
  // The map's own buttons and attribution bar, as page boxes: occupied space.
  function controls() {
    var out = [];
    ['.leaflet-control-zoom', '.rc-mbtn', '.leaflet-control-attribution'].forEach(function (q) {
      var c = host.querySelector(q), r = c && !c.hidden && c.getBoundingClientRect();
      if (r && r.width && r.height) out.push(r);
    });
    return out;
  }
  function declutter() {
    if (PREV) return;   // nothing moves or regroups under an open card; closing it lays the map out again
    var kept = [], ctl = controls(), box = host.getBoundingClientRect();
    function over(r, pad) { pad = pad == null ? 4 : pad; return kept.some(function (k) { return hit(r, k, pad); }); }
    function underCtl(r) { return ctl.some(function (k) { return hit(r, k, 0); }); }
    function inside(r) { return r.left >= box.left && r.right <= box.right && r.top >= box.top && r.bottom <= box.bottom; }
    function show(d, r) { d.m.getElement().style.visibility = ''; d.hidden = false; kept.push(r); }
    groups.forEach(function (g) { if (g.own) g.parts = [g.own]; });
    // Overview groups go shortest road first: a short section has the fewest free spots.
    var live = decl.filter(function (d) { return d.m.getElement() && map.hasLayer(d.m); })
      .sort(function (a, b) { return a.pri - b.pri || (a.len || 0) - (b.len || 0); });
    var route = live.filter(function (d) { return d.g; });
    live.forEach(function (d) {
      var e = d.m.getElement();
      e.style.visibility = '';
      var lab = e.querySelector('.rc-mlab'); if (lab) lab.style.visibility = '';
      var ic = e.querySelector('i, .rc-mdot'), r, gone;
      if (d.pri === PRI.cam) {
        // A camera next to a busier marker or a map button steps aside along its own road, never off it, and only
        // to a spot inside the map. With no such spot it stays at its own place, and hides only if it really overlaps.
        d.m.setLatLng(d.at);
        // A section's overview group may sit anywhere on its own section's line; a camera in the section view
        // moves at most about two marker widths.
        var home = r = ic.getBoundingClientRect();
        if (over(r) || underCtl(r) || (d.g && !inside(r))) {
          var base = map.latLngToContainerPoint(d.at), steps = [46, -46, 92, -92], found = false;
          if (d.g) {
            var span = 0;
            for (var j = 1; j < d.line.length; j++) span += map.latLngToContainerPoint(d.line[j]).distanceTo(map.latLngToContainerPoint(d.line[j - 1]));
            steps = [];
            for (var st = 12; st <= span; st += 12) steps.push(st, -st);
          }
          // Overview groups: a clear spot anywhere on the line first, then one that only touches its neighbours.
          var pads = d.g ? [4, 0] : [4];
          for (var pi = 0; pi < pads.length && !found; pi++) {
            for (var i = 0; i < steps.length && !found; i++) {
              var q = alongLine(d.line, base, steps[i]);
              if (!q) continue;
              d.m.setLatLng(map.containerPointToLatLng(q));
              r = ic.getBoundingClientRect();
              found = inside(r) && !over(r, pads[pi]) && !underCtl(r);
            }
          }
          if (!found) { d.m.setLatLng(d.at); r = home; }
        }
        gone = over(r, 0) || underCtl(r);
      } else {
        r = ic.getBoundingClientRect();
        gone = over(r) || (d.pri > PRI.cam && underCtl(r));
      }
      if (gone) { e.style.visibility = 'hidden'; d.hidden = true; } else { kept.push(r); d.hidden = false; }
      d.on = !gone && inside(r);
      // A route end's name (an end town's, or the border marker's at that end) is placed with its marker, before
      // the cameras, so they give way to it too.
      d.labDone = false;
      if ((d.pri === PRI.end || d.pri === PRI.border) && !gone && lab) { placeLabel(d, lab); d.labDone = true; }
      // Whole route, once every group has had its turn: a group with no free spot on its own line joins the nearest
      // group that is on screen (a neighbouring section first); with none on screen, one whose own place is clear of
      // the map buttons shows there and takes the rest, else each keeps its own marker.
      // No camera is ever hidden there, and none goes into a marker the user can't see.
      if (d.g && d === route[route.length - 1]) {
        // None on screen: one group with its own place clear of the map buttons shows there, and takes the rest.
        if (!route.some(function (o) { return o.on; })) {
          var pick = route.filter(function (h) {
            var hr = h.hidden && h.m.getElement().querySelector('i').getBoundingClientRect();
            return hr && inside(hr) && !underCtl(hr);
          })[0];
          if (pick) { show(pick, pick.m.getElement().querySelector('i').getBoundingClientRect()); pick.on = true; }
        }
        route.forEach(function (h) {
          if (!h.hidden) return;
          var to = route.filter(function (o) { return o.on; }).sort(function (a, b) {
            return Math.abs(a.idx - h.idx) - Math.abs(b.idx - h.idx) || a.idx - b.idx; })[0];
          if (to) { to.g.parts.push(h.g.own); to.g.parts.sort(function (a, b) { return S.secs.indexOf(a.sec) - S.secs.indexOf(b.sec); }); }
          else show(h, h.m.getElement().querySelector('i').getBoundingClientRect());
        });
        camLabel();
      }
    });
    // Labels: a label that would run past the map edge moves to the marker's other side, or yields.
    function placeLabel(d, lab) {
      if (d.left == null) d.left = lab.classList.contains('rc-left');
      lab.classList.toggle('rc-left', d.left);
      var r = lab.getBoundingClientRect();
      if (!r.width) return;
      if (!inside(r)) { lab.classList.toggle('rc-left', !d.left); r = lab.getBoundingClientRect(); }
      if (!inside(r) || over(r) || underCtl(r)) lab.style.visibility = 'hidden'; else kept.push(r);
    }
    live.forEach(function (d) {
      var lab = d.m.getElement().querySelector('.rc-mlab');
      if (lab && !d.hidden && !d.labDone) placeLabel(d, lab);
    });
  }
  var dq = null;
  function later() { clearTimeout(dq); dq = setTimeout(declutter, 0); }

  // ---- camera preview ----
  function minutesOld(c) { return c.t ? Math.max(0, Math.floor((now() - c.t) / 60000)) : null; }
  function isOld(c) { var m = minutesOld(c); return !!c.stale || (m != null && m > OLD_MIN); }
  function ago(m) {
    if (m < 1) return 'Just now';
    if (m < 60) return m + ' min ago';
    var h = Math.floor(m / 60), r = m % 60;
    return h + ' h' + (r ? ' ' + r + ' min' : '') + ' ago';
  }
  function short(m) { return m < 60 ? m + ' min' : Math.floor(m / 60) + ' h'; }
  function camImg(frame, c) {
    var img = new Image();
    img.alt = '';
    img.decoding = 'async';
    frame.insertBefore(img, frame.firstChild);
    return img;
  }
  function previewNode(sec, cams, opts) {
    opts = opts || {};
    var pv = el('div', 'rc-pv ' + (cams.length === 1 ? 'rc-one' : 'rc-many'));
    var h = el('div', 'rc-pv-h'), x = el('button', 'rc-pv-x');
    x.type = 'button'; x.dataset.pv = 'x'; x.setAttribute('aria-label', 'Close preview'); x.appendChild(glyph('x'));
    pv.appendChild(h);
    if (cams.length === 1) {
      var c = cams[0];
      var tt = el('div', 'rc-tt', c.name);
      tt.appendChild(el('small', null, (c.look ? c.look + ' · ' : '') + sec.road));
      h.appendChild(tt); h.appendChild(x);
      var b = el('button', 'rc-pv-img');
      b.type = 'button'; b.dataset.pv = 'open'; b.dataset.cam = c.id; b.setAttribute('aria-label', c.name + ' camera, full screen');
      var zoom = el('span', 'rc-pv-zoom'); zoom.appendChild(glyph('expand')); b.appendChild(zoom);
      var img = camImg(b, c);
      var f = el('div', 'rc-pv-f'), m = minutesOld(c), old = isOld(c);
      var age = el('span', 'rc-age' + (old ? ' rc-old' : ''));
      if (old) age.appendChild(glyph('clock'));
      age.appendChild(document.createTextNode(m == null ? 'Image time unknown' : ago(m) + (old && c.time ? ' · ' + c.time : '')));
      var hint = el('span', 'rc-hint', 'Tap for full screen');
      f.appendChild(age); f.appendChild(hint);
      pv.appendChild(b); pv.appendChild(f);
      var words = age.cloneNode(true), failed = false;
      // We only learn the picture is missing when it fails: switch the words then, not when drawing.
      img.addEventListener('error', function () {
        failed = true;
        b.classList.add('rc-noimg');
        b.setAttribute('aria-label', c.name + ' camera, image unavailable, try again');
        age.className = 'rc-age'; age.textContent = 'No picture right now';
        hint.textContent = 'Tap to try again';
      });
      img.addEventListener('load', function () {
        if (!failed) return;
        failed = false;
        b.classList.remove('rc-noimg');
        b.setAttribute('aria-label', c.name + ' camera, full screen');
        age.replaceWith(words); age = words; words = age.cloneNode(true);
        hint.textContent = 'Tap for full screen';
      });
      // With no picture, a tap asks for it again here rather than opening an empty full screen.
      b.addEventListener('click', function (ev) {
        if (!failed) return;
        ev.stopPropagation();
        window.rcPage.poke();
        var again = window.rcPage.camSrc(c.id, c.v);
        if (!again) return;
        hint.textContent = 'Trying again…';
        img.removeAttribute('src');
        img.src = again;
      });
      var src = window.rcPage.camSrc(c.id, c.v);
      if (src) img.src = src; else img.dispatchEvent(new Event('error'));
    } else {
      var parts = opts.parts, sn = function (p) { return p.sec.from + ' \u2192 ' + p.sec.to; };
      var t2 = el('div', 'rc-tt', parts && parts.length === 1 ? sn(parts[0]) + ' \u00b7 ' + cams.length + ' cameras'
        : cams.length + (opts.section ? ' cameras on this section' : parts ? ' cameras' : ' cameras here'));
      t2.appendChild(el('small', null, (parts && parts.length > 1 ? parts.length + ' sections' : sec.road) + ' · tap one for full screen'));
      h.appendChild(t2); h.appendChild(x);
      // The strip's "+N more" and a whole-route group open every camera (the grid scrolls).
      var grid = el('div', 'rc-pv-grid'), cap = opts.section || parts ? cams.length : phone() ? 4 : 6;
      var show = cams.slice(0, cams.length > cap ? cap - 1 : cap), more = cams.length - show.length;
      if (parts && !phone()) grid.style.maxHeight = Math.max(160, map.getSize().y - 150) + 'px';   // the card is never taller than the map
      show.forEach(function (c) {
        var part = parts && parts.length > 1 && parts.filter(function (p) { return p.cams[0] === c; })[0];
        if (part) grid.appendChild(el('div', 'rc-pv-sec', sn(part) + ' \u00b7 ' + part.cams.length));
        var th = el('button', 'rc-pv-th');
        th.type = 'button'; th.dataset.pv = 'open'; th.dataset.cam = c.id; th.setAttribute('aria-label', c.name + ' camera, full screen');
        th.appendChild(el('span', 'rc-n', c.name));
        if (isOld(c) && minutesOld(c) != null) { var o = el('span', 'rc-oldb'); o.appendChild(glyph('clock')); o.appendChild(document.createTextNode(short(minutesOld(c)))); th.appendChild(o); }
        var im = camImg(th, c);
        im.addEventListener('error', function () { th.classList.add('rc-noimg'); });
        var s2 = window.rcPage.camSrc(c.id, c.v);
        if (s2) im.src = s2; else th.classList.add('rc-noimg');
        grid.appendChild(th);
      });
      if (more > 0) {
        var mb = el('button', 'rc-pv-th rc-more', '+' + more);
        mb.type = 'button'; mb.dataset.pv = 'open'; mb.dataset.cam = cams[show.length].id;
        mb.setAttribute('aria-label', more + ' more camera' + (more === 1 ? '' : 's'));
        mb.appendChild(el('small', null, 'more'));
        grid.appendChild(mb);
      }
      pv.appendChild(grid);
    }
    pv.addEventListener('click', onPreviewTap);
    return pv;
  }
  // ``m``: the camera marker it belongs to, or null for a whole section's cameras (the strip's "+N more").
  function openPreview(sec, cams, m, opts) {
    closePreview();
    window.rcPage.poke();
    var node = previewNode(sec, cams, opts), e = m && m.getElement();
    if (e) e.firstChild.classList.add('rc-on');
    document.body.classList.add('rc-preview-open');   // holds the 60 s refresh
    if (phone()) {
      sheet.textContent = '';
      sheet.appendChild(node);
      sheet.hidden = false;
      document.body.classList.add('rc-sheet-open');
      var mc = document.getElementById('rc-mapc');
      if (mc && m) {
        // The whole map stays above the sheet. scrollIntoView moves whichever element scrolls (the window in the hub,
        // the body on the app's own port); the sheet then takes the room under the map.
        mc.style.scrollMarginTop = '72px';
        mc.scrollIntoView({ block: 'start', behavior: 'instant' });
        mc.style.scrollMarginTop = '';
        sheet.style.maxHeight = Math.max(200, Math.floor(window.innerHeight - mc.getBoundingClientRect().bottom - 8)) + 'px';
      } else sheet.style.maxHeight = '';
      PREV = { m: m, sheet: true, sec: sec, cams: cams, opts: opts, back: m ? null : document.activeElement };
    } else {
      var rows = opts && opts.parts ? opts.parts.map(function (p) { return String(p.sec.row); }) : null;
      var pop = L.popup({ closeButton: false, closeOnClick: false, autoPan: !rows, autoPanPaddingTopLeft: [72, 72],
        autoPanPaddingBottomRight: [24, 60], maxWidth: 440, minWidth: 0, className: rows ? 'rc-pop rc-pop-side' : 'rc-pop',
        offset: [0, -20] })
        .setLatLng(m.getLatLng()).setContent(node).openOn(map);
      L.DomEvent.disableClickPropagation(pop.getElement());
      L.DomEvent.disableScrollPropagation(pop.getElement());
      PREV = { m: m, pop: pop, sec: sec, cams: cams, opts: opts };
      if (rows) { style(); sideCard(pop, m, rows); showLitRow(); }
    }
    style();
  }
  // A whole-route group's card opens beside its marker, level with it or reaching up or down, on whichever side
  // leaves the most of the lines it lights in view. The map then shifts (no zoom) so the marker and card, and as much
  // of those lines as fits, are clear of the map buttons, the legend and the attribution bar.
  function sideCard(pop, m, rows) {
    var wr = pop.getElement().querySelector('.leaflet-popup-content-wrapper'), grid = wr.querySelector('.rc-pv-grid');
    var hb = host.getBoundingClientRect(), H = hb.height, W = hb.width, top = 8, bot = H - 8, occ = [], pts = [], lb = null;
    function rel(r) { return { l: r.left - hb.left, t: r.top - hb.top, r: r.right - hb.left, b: r.bottom - hb.top }; }
    function join(a, b) { return { l: Math.min(a.l, b.l), t: Math.min(a.t, b.t), r: Math.max(a.r, b.r), b: Math.max(a.b, b.b) }; }
    function inR(p, r) { return p.x >= r.l && p.x <= r.r && p.y >= r.t && p.y <= r.b; }
    var lg = host.querySelector('.rc-legend'), oc = controls();
    if (lg && lg.offsetWidth) oc.push(lg.getBoundingClientRect());
    oc.forEach(function (r) { r = rel(r); occ.push(r); if (r.t < H / 2) top = Math.max(top, r.b + 8); else bot = Math.min(bot, r.t - 8); });
    // A card taller than the free height scrolls its pictures inside, like the phone sheet.
    if (grid && wr.offsetHeight > bot - top) grid.style.maxHeight = Math.max(160, grid.offsetHeight - (wr.offsetHeight - (bot - top))) + 'px';
    var w = wr.offsetWidth, h = wr.offsetHeight;
    S.secs.forEach(function (s) {   // the lit lines, every few pixels
      if (rows.indexOf(String(s.row)) < 0) return;
      for (var i = 1; i < s.line.length; i++) {
        var a = map.latLngToContainerPoint(s.line[i - 1]), b = map.latLngToContainerPoint(s.line[i]), n = Math.max(1, Math.ceil(a.distanceTo(b) / 8));
        for (var j = 0; j <= n; j++) pts.push(L.point(a.x + (b.x - a.x) * j / n, a.y + (b.y - a.y) * j / n));
      }
    });
    pts.forEach(function (p) { lb = lb ? join(lb, { l: p.x, t: p.y, r: p.x, b: p.y }) : { l: p.x, t: p.y, r: p.x, b: p.y }; });
    // The shift that keeps the marker and card inside [a0, a1], as close as it can get to fitting the lines too.
    function shift(a0, a1, k0, k1, w0, w1) {
      var lo = a0 - k0, hi = a1 - k1, need = w1 - w0 <= a1 - a0 ? (w0 < a0 ? a0 - w0 : w1 > a1 ? a1 - w1 : 0) : (a0 + a1 - w0 - w1) / 2;
      return lo > hi ? lo : Math.max(lo, Math.min(hi, need));
    }
    var mp = map.latLngToContainerPoint(m.getLatLng()), ic = rel(m.getElement().querySelector('i').getBoundingClientRect()), best = null;
    [1, -1].forEach(function (sd) {
      [h / 2, h - 24, 24].forEach(function (oy) {   // level with the marker, reaching down, reaching up
        var c = { l: mp.x + (sd > 0 ? 30 : -30 - w), t: mp.y + oy - h }; c.r = c.l + w; c.b = c.t + h;
        var K = join(c, ic), A = lb ? join(K, lb) : K;
        var dx = shift(8, W - 8, K.l, K.r, A.l, A.r), dy = shift(top, bot, K.t, K.b, A.t, A.b), hid = 0;
        pts.forEach(function (p) {
          var q = L.point(p.x + dx, p.y + dy);
          if (q.x < 0 || q.x > W || q.y < 0 || q.y > H || inR(p, c) || occ.some(function (r) { return inR(q, r); })) hid++;
        });
        if (!best || hid < best.hid) best = { hid: hid, x: sd * (30 + w / 2), y: oy, dx: dx, dy: dy };
      });
    });
    pop.options.offset = L.point(best.x, best.y);
    pop.update();
    if (Math.abs(best.dx) >= 1 || Math.abs(best.dy) >= 1) map.panBy([-Math.round(best.dx), -Math.round(best.dy)], { animate: false });
  }  function closePreview() {
    if (!PREV) return;
    var p = PREV;
    PREV = null;
    var e = p.m && p.m.getElement();
    if (e) e.firstChild.classList.remove('rc-on');
    if (p.pop) map.closePopup(p.pop);
    else { sheet.hidden = true; sheet.textContent = ''; document.body.classList.remove('rc-sheet-open'); }
    document.body.classList.remove('rc-preview-open');
    style();
    later();
  }
  function onPreviewTap(e) {
    var b = e.target.closest('[data-pv]');
    if (!b) return;
    if (b.dataset.pv === 'x') { closePreview(); return; }
    var cid = b.dataset.cam, back = PREV && (PREV.m ? PREV.m.getElement() : PREV.back);
    closePreview();
    window.rcPage.openCam(cid, back);
  }
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && PREV && !window.rcPage.viewerOpen()) closePreview(); });

  // ---- events ----
  map.on('click', function () { closePreview(); });
  map.on('zoomstart', function () { closePreview(); });   // a group may split on zoom
  map.on('zoomend', function () { host.classList.toggle('rc-lowz', map.getZoom() < 8); wholeBtn(); drawCams(); later(); });
  map.on('moveend', function () { wholeBtn(); later(); });

  document.addEventListener('rc:select', function (e) {
    closePreview();
    sel = e.detail.row;
    style(); fit(); drawCams(); later();
  });
  document.addEventListener('rc:refreshed', function (e) {
    // New data for the same trip: redraw in place; the view and the selection stay. Another trip,
    // direction or route (the sections changed): fit the new route once it is drawn, not the old
    // bounds the selection reset fitted a moment ago.
    sel = window.rcPage.selected();
    if (e.detail && e.detail.changed) { fitted = false; closePreview(); }
    map.invalidateSize();
    draw(); if (!PREV) drawCams(); later();
  });
  document.addEventListener('rc:expired', function () {
    draw(); if (!PREV) drawCams(); later();
  });
  document.addEventListener('rc:showmap', function () {
    var mc = document.getElementById('rc-mapc');
    if (mc) mc.scrollIntoView({ block: 'start' });
    map.invalidateSize();
  });
  if (window.ResizeObserver) new ResizeObserver(function () {
    map.invalidateSize();
    // The map's box settled after the first fit (fonts, the list, a window resize): fit the whole
    // route again unless someone has moved the map since, so the ends and their names stay inside.
    var now = map.getSize();
    if (!touched && sel == null && !PREV && fitSize && (now.x !== fitSize.x || now.y !== fitSize.y)) fit();
    later();
  }).observe(host);
  ['pointerdown', 'wheel', 'keydown'].forEach(function (t) { host.addEventListener(t, function () { touched = true; }, { passive: true }); });
  // Crossing the phone break with a preview open: the same preview, in the other form (card <-> sheet).
  window.addEventListener('resize', function () {
    if (!PREV || !!PREV.sheet === phone()) return;
    if (PREV.m && PREV.m.getElement()) openPreview(PREV.sec, PREV.cams, PREV.m, PREV.opts);
    else closePreview();   // a section's cameras from the strip: the wide strip shows them itself
  });

  // The strip's "+N more" on a phone: the section's cameras in the bottom sheet.
  document.addEventListener('rc:morecams', function (e) {
    var Ly = layers[e.detail.row];
    if (!Ly || !phone() || !Ly.sec.cams.length) return;
    e.preventDefault();
    openPreview(Ly.sec, Ly.sec.cams, null, { section: true });
  });

  // For tests: where to tap a section's line, and the current camera groups.
  window.rcMap = {
    map: map,
    pointOf: function (row) {
      var Ly = layers[row]; if (!Ly) return null;
      var pts = Ly.sec.line, p = map.latLngToContainerPoint(pts[Math.floor(pts.length / 2)]);
      return { x: Math.round(p.x), y: Math.round(p.y) };
    },
    status: function (row) { return layers[row] ? status(row) : null; },
    lineClass: function (row) { var e = layers[row] && layers[row].line.getElement(); return e ? e.getAttribute('class') : ''; },
    groups: function () { return groups.map(function (g) { return g.cams.map(function (c) { return c.id; }); }); },
    previewOpen: function () { return !!PREV; },
    previewForm: function () { return PREV ? (PREV.sheet ? 'sheet' : 'card') : null; },
    // A container point on ``row``'s line ``px`` pixels short of where it meets the next section.
    nearJunction: function (row, px) {
      var Ly = layers[row]; if (!Ly) return null;
      var pts = Ly.sec.line.map(function (ll) { return map.latLngToContainerPoint(ll); });
      var end = pts[pts.length - 1], i = pts.length - 2, left = px;
      while (i >= 0) {
        var seg = end.distanceTo(pts[i]);
        if (seg >= left) { var f = left / seg; return { x: Math.round(end.x + (pts[i].x - end.x) * f), y: Math.round(end.y + (pts[i].y - end.y) * f) }; }
        left -= seg; end = pts[i]; i -= 1;
      }
      return null;
    },
    selected: function () { return sel; }
  };

  sel = window.rcPage.selected();
  draw(); drawCams(); later();
})();
