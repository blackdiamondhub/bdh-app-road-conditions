"""The route map in a real browser: two-way selection, the camera preview, the phone sheet, expiry.

Taps go to real screen points (a line's pixel, a marker's element), so Leaflet's own event
handling is under test, not a shortcut into the script.
"""
from __future__ import annotations

from unittest import mock

from django.test import tag

from road_conditions import store

from . import variants as V

from .test_browser import BrowserBase as _B


@tag("selenium")
class MapTests(_B):
    def map_ready(self):
        self.until(lambda d: d.execute_script("return !!(window.rcMap && document.querySelector('#rc-map .rc-hit'))"), "the map")

    def tap_line(self, row):
        from selenium.webdriver.common.action_chains import ActionChains

        d = self.driver
        p = d.execute_script("return window.rcMap.pointOf(arguments[0]);", row)
        self.assertIsNotNone(p, row)
        m = self.css("#rc-map")
        w, h = m.size["width"], m.size["height"]
        self.assertTrue(0 < p["x"] < w and 0 < p["y"] < h, f"row {row} line off the map: {p}")
        ActionChains(d).move_to_element_with_offset(m, p["x"] - w // 2, p["y"] - h // 2).click().perform()

    def sel(self):
        return self.driver.execute_script("return [window.rcPage.selected(), window.rcMap.selected()];")

    def scrolls(self):
        """Scroll offsets of the window and every scrolled ancestor of the map."""
        return self.driver.execute_script(
            "var out = [window.scrollY], e = document.getElementById('rc-map');"
            "for (; e; e = e.parentElement) out.push(e.scrollTop);"
            "return out;")

    def pop(self, what="the preview card", sel=".rc-pv"):
        """The open (fully shown) preview popup; a closing one fades out for a moment beside it.

        Leaflet marks a closing popup at once with an inline opacity of 0 and removes it 200 ms later.
        Its computed opacity still reads 1 until the next frame, so the computed value alone can pick
        the dying card, and a click on it then goes stale. Skip anything Leaflet has set to 0.
        """
        js = ("var s = arguments[0];"
              "return Array.prototype.filter.call(document.querySelectorAll('.leaflet-popup.rc-pop'), function (p) {"
              "  return p.style.opacity !== '0' && getComputedStyle(p).opacity === '1' && p.querySelector(s); }).pop() || null;")
        return self.until(lambda d: d.execute_script(js, sel), what)

    def centre_on_camera(self, row, zoom=15):
        """Put the section's first camera in the middle of the map, close enough to stand alone."""
        self.driver.execute_script(
            "var r = String(arguments[0]);"
            "var s = JSON.parse(document.getElementById('rc-state').textContent).secs.filter(function (x) { return String(x.row) === r; });"
            "window.rcMap.map.setView(s[0].cams[0].at, arguments[1], { animate: false });", row, zoom)
        self.until(lambda d: d.execute_script("return document.querySelectorAll('.rc-camw').length > 0;"), "camera markers")

    def marker_at_centre(self):
        return self.driver.execute_script(
            "var m = document.getElementById('rc-map').getBoundingClientRect(), x = m.left + m.width / 2, y = m.top + m.height / 2;"
            "return Array.prototype.filter.call(document.querySelectorAll('.rc-camw'), function (e) {"
            "  var r = e.getBoundingClientRect(); return e.style.visibility !== 'hidden' && Math.abs(r.left + r.width / 2 - x) < 2 && Math.abs(r.top + r.height / 2 - y) < 2; })[0] || null;")

    def visible_cam_marker(self, many=False):
        return self.driver.execute_script(
            "var many = arguments[0];"
            "return Array.prototype.filter.call(document.querySelectorAll('.rc-camw'), function (e) {"
            "  return e.style.visibility !== 'hidden' && (!many || e.querySelector('.rc-cnt')); })[0] || null;", many)

    def row_with_cams(self, n=2):
        row = self.driver.execute_script(
            "var n = arguments[0];"
            "var r = Array.prototype.filter.call(document.querySelectorAll('.rc-seg[data-rc-row]'), function (r) {"
            "  return r.querySelectorAll('.rc-thumb[data-cam]').length >= n; })[0];"
            "return r ? r.dataset.rcRow : null;", n)
        self.assertIsNotNone(row, f"no section with {n}+ cameras")
        return row

    def test_list_and_map_select_each_other(self):
        d = self.driver
        self.open_page()
        self.map_ready()
        rows = d.execute_script("return Array.prototype.map.call(document.querySelectorAll('.rc-seg:not(.rc-stop)'), function (r) { return r.dataset.rcRow; });")
        a, b = rows[1], rows[len(rows) // 2]

        # Tap a row: its line is highlighted and "Whole route" appears.
        self.css(f'.rc-seg[data-rc-row="{a}"] .rc-what').click()
        self.assertEqual(self.sel(), [a, a])
        self.assertIn("rc-line-sel", d.execute_script("return window.rcMap.lineClass(arguments[0]);", a))
        self.assertTrue(self.css(".rc-mbtn").is_displayed())
        self.shot("map-1-row-selected")

        # A refresh keeps the selection on both sides.
        d.execute_script("document.getElementById('rc-list').dataset.old = '1'; window.rcPage.refresh();")
        self.until(lambda drv: not drv.execute_script("return document.getElementById('rc-list').dataset.old"), "the refresh")
        self.assertEqual(self.sel(), [a, a])
        self.assertIn("rc-line-sel", d.execute_script("return window.rcMap.lineClass(arguments[0]);", a))

        # "Whole route" clears it.
        self.css(".rc-mbtn").click()
        self.assertEqual(self.sel(), [None, None])
        self.assertEqual(d.find_elements("css selector", ".rc-seg.rc-sel"), [])

        # Tap a line: its row is selected (and expanded); tap the line again: cleared.
        self.tap_line(b)
        self.until(lambda drv: self.sel() == [b, b], f"row {b} selected from the map")
        self.assertEqual(self.css(f'.rc-seg[data-rc-row="{b}"] .rc-what').get_attribute("aria-expanded"), "true")
        self.assertEqual(len(d.find_elements("css selector", ".rc-seg.rc-sel")), 1)
        self.tap_line(b)
        self.until(lambda drv: self.sel() == [None, None], "the selection cleared from the map")

    def test_camera_preview_two_taps_and_dismiss_first(self):
        d = self.driver
        self.open_page()
        self.map_ready()
        row = self.row_with_cams(2)
        self.css(f'.rc-seg[data-rc-row="{row}"] .rc-what').click()
        self.until(lambda drv: self.visible_cam_marker(), "camera markers for the selected section")
        # Only the selected section's cameras are on the map.
        ids = set(d.execute_script("return [].concat.apply([], window.rcMap.groups());"))
        mine = {e.get_attribute("data-cam") for e in d.find_elements("css selector", f'.rc-seg[data-rc-row="{row}"] .rc-thumb[data-cam]')}
        self.assertTrue(ids)
        self.assertLessEqual(ids, mine)

        # Tap 1: the preview opens, the marker is marked, the refresh is held. The tap itself
        # scrolls nothing (a scroll between press and release loses the tap).
        before = self.scrolls()
        self.visible_cam_marker().click()
        self.pop()
        self.assertEqual(self.scrolls(), before)
        self.assertIn("rc-preview-open", self.css("body").get_attribute("class"))
        self.assertTrue(d.find_elements("css selector", ".rc-camw .rc-mk.rc-on"))
        self.shot("map-2-preview")

        # With the card open, a tap on the selected line only closes the card; the selection stays.
        self.tap_line(row)
        self.until(lambda drv: not drv.execute_script("return window.rcMap.previewOpen();"), "the preview to close")
        self.assertEqual(self.sel(), [row, row])
        self.assertNotIn("rc-preview-open", self.css("body").get_attribute("class"))

        # Tap 2: the picture (or a thumbnail) opens the full-screen viewer at that camera.
        self.visible_cam_marker().click()
        target = self.pop(sel="[data-pv='open']").find_element("css selector", "[data-pv='open']")
        cam = target.get_attribute("data-cam")
        target.click()
        self.until(lambda drv: self.css("#rc-viewer").is_displayed(), "the viewer")
        name = d.execute_script("return document.querySelector('.rc-thumb[data-cam=\"' + arguments[0] + '\"]').dataset.name;", cam)
        self.assertEqual(self.css("#rc-vw-title").text, name)
        self.assertFalse(d.execute_script("return window.rcMap.previewOpen();"))

    def test_pop_skips_a_card_that_is_closing(self):
        # Close and reopen in one task, so the closing card is still in the page (and, before the next
        # frame, still reads opacity 1) beside the new one. pop() must return the new card, and its
        # button must still be there after the old one is removed.
        d = self.driver
        self.open_page()
        self.map_ready()
        row = self.row_with_cams(2)
        self.css(f'.rc-seg[data-rc-row="{row}"] .rc-what').click()
        self.until(lambda drv: self.visible_cam_marker(), "camera markers")
        self.visible_cam_marker().click()
        self.pop()
        n = d.execute_script(
            "window.rcMap.map.fire('click');"
            "var m = Array.prototype.filter.call(document.querySelectorAll('.rc-camw'), function (e) { return e.style.visibility !== 'hidden'; })[0];"
            "m.click();"
            "return document.querySelectorAll('.leaflet-popup.rc-pop').length;")
        self.assertEqual(n, 2, "the closing card and the new one, side by side")
        card = self.pop(sel="[data-pv='open']")
        self.assertEqual(d.execute_script("return arguments[0].style.opacity;", card), "1")
        target = card.find_element("css selector", "[data-pv='open']")
        self.until(lambda drv: len(drv.find_elements("css selector", ".leaflet-popup.rc-pop")) == 1, "the closing card to go")
        target.click()
        self.until(lambda drv: self.css("#rc-viewer").is_displayed(), "the viewer")

    # What the map draws, as page boxes: camera groups (shown and hidden), labels, and anything under a map button.
    MAP_CHECK = r"""
var map = window.rcMap.map, st = JSON.parse(document.getElementById('rc-state').textContent), sel = window.rcMap.selected();
var host = document.getElementById('rc-map'), hb = host.getBoundingClientRect();
var secs = {}, camAt = {}, total = 0;
st.secs.forEach(function (s) { secs[String(s.row)] = s; total += s.cams.length; s.cams.forEach(function (c) { camAt[c.id] = c.at; }); });
function vis(e) { return e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden'; }
function hit(a, k) { return a.left < k.right && a.right > k.left && a.top < k.bottom && a.bottom > k.top; }
function pt(r) { return L.point(r.left + r.width / 2 - hb.left, r.top + r.height / 2 - hb.top); }
function toLine(p, line) {
  var pts = line.map(function (ll) { return map.latLngToContainerPoint(ll); }), best = Infinity;
  for (var i = 0; i < pts.length - 1; i++) {
    var a = pts[i], b = pts[i + 1], dx = b.x - a.x, dy = b.y - a.y, l2 = dx * dx + dy * dy;
    var t = l2 ? Math.max(0, Math.min(1, ((p.x - a.x) * dx + (p.y - a.y) * dy) / l2)) : 0;
    best = Math.min(best, Math.hypot(a.x + t * dx - p.x, a.y + t * dy - p.y));
  }
  return best;
}
var ctl = ['.leaflet-control-zoom', '.rc-mbtn', '.leaflet-control-attribution'].map(function (q) { return host.querySelector(q); })
  .filter(function (e) { return e && vis(e); }).map(function (e) { return e.getBoundingClientRect(); });
function underCtl(r) { return ctl.some(function (k) { return hit(r, k); }); }
var icons = Array.prototype.filter.call(host.querySelectorAll('.rc-mk i'), vis);
var cams = [], hidden = [];
host.querySelectorAll('.rc-camw').forEach(function (e) {
  var ic = e.querySelector('i'), r = ic.getBoundingClientRect(), p = pt(r), ids = e.dataset.cams.split(' ');
  var rows = e.dataset.rows ? e.dataset.rows.split(' ') : [String(sel)];
  var cnt = e.querySelector('.rc-cnt');
  if (!vis(ic)) {
    // A hidden camera sits at its own place: something shown must really cover it.
    var covered = underCtl(r) || icons.some(function (o) { return o !== ic && hit(r, o.getBoundingClientRect()); });
    hidden.push({ids: e.dataset.cams, covered: covered, under: underCtl(r), inMap: p.x >= 0 && p.y >= 0 && p.x <= hb.width && p.y <= hb.height});
    return;
  }
  cams.push({ids: e.dataset.cams, rows: rows, count: cnt ? +cnt.textContent : 1,
    line: Math.round(Math.min.apply(null, rows.map(function (rw) { return toLine(p, secs[rw].line); }))),
    own: Math.round(map.latLngToContainerPoint(camAt[ids[0]]).distanceTo(p)),
    inside: r.left >= hb.left && r.right <= hb.right && r.top >= hb.top && r.bottom <= hb.bottom,
    under: underCtl(r)});
});
var labels = Array.prototype.filter.call(host.querySelectorAll('.rc-mlab'), function (l) { return vis(l) && l.getBoundingClientRect().width > 0; })
  .map(function (l) { var r = l.getBoundingClientRect();
    return {text: l.textContent, out: r.left < hb.left - 1 || r.right > hb.right + 1 || r.top < hb.top - 1 || r.bottom > hb.bottom + 1, under: underCtl(r)}; });
var underAll = Array.prototype.filter.call(host.querySelectorAll('.rc-mk i, .rc-mdot'), vis)
  .filter(function (e) { return underCtl(e.getBoundingClientRect()); }).map(function (e) { return e.closest('.rc-mk, .rc-town').className; });
var ends = Array.prototype.map.call(host.querySelectorAll('.rc-mdot.rc-end'), function (e) {
  var l = e.closest('.rc-town').querySelector('.rc-mlab'); return {name: l.textContent, dot: vis(e), label: vis(l)}; });
var bd = host.querySelector('.rc-border');
if (st.border) ends.push({name: 'Border', dot: !!bd && vis(bd.querySelector('i') || bd),
  label: !!bd && !!bd.querySelector('.rc-mlab') && vis(bd.querySelector('.rc-mlab'))});
return {total: total, cams: cams, hidden: hidden, labels: labels, under: underAll, ends: ends, zoom: map.getZoom()};
"""

    def map_check(self):
        return self.driver.execute_script(self.MAP_CHECK)

    def view(self):
        return self.driver.execute_script("var m = window.rcMap.map, c = m.getCenter(); return [m.getZoom(), c.lat, c.lng];")

    def view_off(self, v):
        """Pixels the map is from view ``v`` (zoom, centre); 999 at another zoom."""
        return self.driver.execute_script(
            "var m = window.rcMap.map, v = arguments[0];"
            "return m.getZoom() === v[0] ? m.latLngToContainerPoint([v[1], v[2]]).distanceTo(m.getSize().divideBy(2)) : 999;", v)

    def assert_view(self, v, where):
        """The map shows view ``v`` again, to within a pixel."""
        self.assertLess(self.view_off(v), 1, f"{where}: not back on the whole-route fit {v} vs {self.view()}")

    def whole_btn(self):
        return self.driver.execute_script("var b = document.querySelector('#rc-map .rc-mbtn'); return !!b && b.getClientRects().length > 0;")

    def lit_rows(self):
        """Rows whose line is drawn as selected."""
        return sorted(self.driver.execute_script(
            "return JSON.parse(document.getElementById('rc-state').textContent).secs.map(function (s) { return String(s.row); })"
            ".filter(function (r) { return / rc-line-sel( |$)/.test(' ' + window.rcMap.lineClass(r)); });"))

    def marked_rows(self):
        """List rows given the selected-row look for an open group: [rows], [expanded], first row's place in the list."""
        return self.driver.execute_script(
            "var rs = document.querySelectorAll('.rc-seg.rc-lit'), l = document.getElementById('rc-list').getBoundingClientRect();"
            "var f = rs.length && rs[0].getBoundingClientRect();"
            "return {rows: Array.prototype.map.call(rs, function (r) { return r.dataset.rcRow; }).sort(),"
            " expanded: Array.prototype.filter.call(rs, function (r) { var b = r.querySelector('.rc-what');"
            "   return r.classList.contains('rc-sel') || (b && b.getAttribute('aria-expanded') === 'true'); }).length,"
            " inView: !!f && f.top >= l.top - 1 && f.bottom <= l.bottom + 1};")

    def assert_none_under_buttons(self, where):
        m = self.map_check()
        self.assertEqual([c for c in m["cams"] if c["under"]], [], f"{where}: camera marker under a map button")
        self.assertEqual([lab for lab in m["labels"] if lab["under"]], [], f"{where}: label under a map button")

    def whole_route_back(self, v, where):
        """Tap "Whole route": it closes any card, hides again and puts the whole-route fit back."""
        self.assertTrue(self.whole_btn(), f"{where}: no Whole route button")
        self.css(".rc-mbtn").click()
        self.until(lambda drv: not self.whole_btn(), f"{where}: Whole route to hide after the tap")
        self.assertFalse(self.driver.execute_script("return window.rcMap.previewOpen();"), f"{where}: a card still open")
        self.assertEqual(self.sel(), [None, None], where)
        self.assert_view(v, where)

    def assert_map_clean(self, m, where, all_markers):
        for c in m["cams"]:
            self.assertTrue(c["own"] <= 2 or c["line"] <= 3, f"{where}: camera marker off its road: {c}")
            # A camera at its own spot may be cut by the edge after a zoom (pan to it); a slid one must not be.
            self.assertTrue(c["own"] <= 2 or c["inside"], f"{where}: camera slid past the map edge, can't be tapped: {c}")
            self.assertFalse(c["under"], f"{where}: camera marker under a map button: {c}")
        for h in m["hidden"]:
            if h["inMap"]:
                self.assertTrue(h["covered"], f"{where}: camera hidden though nothing covers it: {h}")
        for lab in m["labels"]:
            self.assertFalse(lab["out"], f"{where}: label runs past the map edge: {lab}")
            self.assertFalse(lab["under"], f"{where}: label under a map button: {lab}")
        if all_markers:
            self.assertEqual(m["under"], [], f"{where}: marker under a map button")
            self.assertEqual([c for c in m["cams"] if not c["inside"]], [], f"{where}: camera cut at the map edge")
            self.assertEqual([c for c in m["hidden"] if c["under"]], [], f"{where}: camera hidden under a map button")

    CARD_CLEAR = r"""
var map = window.rcMap.map, ids = arguments[0], rows = arguments[1], mb = map.getContainer().getBoundingClientRect();
var occ = [], cards = Array.prototype.filter.call(map.getContainer().querySelectorAll('.leaflet-popup.rc-pop'),
  function (p) { return p.style.opacity !== '0'; });
if (cards.length) occ.push({q: 'card', r: cards[cards.length - 1].querySelector('.leaflet-popup-content-wrapper').getBoundingClientRect()});
['.rc-legend', '.leaflet-control-zoom', '.rc-mbtn', '.leaflet-control-attribution'].forEach(function (q) {
  var e = map.getContainer().querySelector(q), r = e && e.getBoundingClientRect();
  if (r && r.width && r.height) occ.push({q: q, r: r});
});
function free(x, y) {
  if (x < mb.left || x > mb.right || y < mb.top || y > mb.bottom) return false;
  return !occ.some(function (o) { return x >= o.r.left && x <= o.r.right && y >= o.r.top && y <= o.r.bottom; });
}
var k = document.querySelector('.rc-camw[data-cams="' + ids + '"] i').getBoundingClientRect();
var mark = free(k.left + 1, k.top + 1) && free(k.right - 1, k.top + 1) && free(k.left + 1, k.bottom - 1) && free(k.right - 1, k.bottom - 1);
var secs = JSON.parse(document.getElementById('rc-state').textContent).secs, lines = {};
rows.forEach(function (rw) {
  var s = secs.filter(function (s) { return String(s.row) === rw; })[0], n = 0, ok = 0;
  for (var i = 1; i < s.line.length; i++) {
    var a = map.latLngToContainerPoint(s.line[i - 1]), b = map.latLngToContainerPoint(s.line[i]);
    var steps = Math.max(1, Math.ceil(a.distanceTo(b) / 4));
    for (var j = 0; j < steps; j++) {
      var x = a.x + (b.x - a.x) * j / steps, y = a.y + (b.y - a.y) * j / steps;
      n++; if (free(mb.left + x, mb.top + y)) ok++;
    }
  }
  lines[rw] = n ? ok / n : 0;
});
return {mark: mark, lines: lines, occ: occ.map(function (o) { return o.q; })};
"""

    def assert_card_clear(self, ids, rows, where):
        """With a group's card open, its marker and most of each of its lit lines are in view, clear of the card,
        the legend and the map buttons."""
        r = self.driver.execute_script(self.CARD_CLEAR, ids, rows)
        self.assertIn("card", r["occ"], f"{where}: no card open")
        self.assertTrue(r["mark"], f"{where}: tapped marker under the card, legend or a button {r}")
        for rw, f in r["lines"].items():
            self.assertGreaterEqual(f, 0.6, f"{where}: lit section {rw} mostly hidden ({f:.0%} in view) {r}")

    def test_cameras_on_the_whole_route_and_a_section_at_every_size(self):
        # Whole route: one group per section on its own road, counts adding up to every camera, nothing
        # cut at the map edge or under a button; a tap opens that section's card and selects nothing.
        # A selected section, zoomed: a camera steps aside only along its road and only to a spot inside
        # the map, and hides only when something really covers it.
        d = self.driver
        for w, h in ((1920, 1080), (1440, 900), (768, 1024), (390, 844)):
            self.viewport(w, h)
            self.open_page()
            self.map_ready()
            d.execute_script("document.getElementById('rc-mapc').scrollIntoView({block: 'center'});"
                             "return new Promise(function (r) { setTimeout(r, 120); });")
            m = self.map_check()
            where = f"{w}x{h} whole route"
            self.assertTrue(m["cams"], f"{where}: no camera markers")
            self.assertEqual(sum(c["count"] for c in m["cams"]), m["total"], f"{where}: counts {m['cams']}")
            ids = " ".join(c["ids"] for c in m["cams"]).split()
            self.assertEqual(len(ids), len(set(ids)), f"{where}: a camera in two groups")
            self.assertEqual(len(ids), m["total"], f"{where}: a camera missing from the map {m['cams']}")
            for c in m["cams"]:
                self.assertEqual(len(c["ids"].split()), c["count"], f"{where}: count doesn't match its cameras {c}")
                # Anywhere on the road of a section it holds; two sections at most unless a phone has no room.
                self.assertLessEqual(c["line"], 3, f"{where}: marker off the road of its sections {c}")
                if w >= 768:
                    self.assertLessEqual(len(c["rows"]), 2, f"{where}: one marker holds {len(c['rows'])} sections {c}")
            # The route's two ends outrank camera markers.
            self.assertEqual(len(m["ends"]), 2, f"{where}: ends {m['ends']}")
            for e in m["ends"]:
                self.assertTrue(e["dot"] and e["label"], f"{where}: route end not shown {e}")
            self.assert_map_clean(m, where, all_markers=True)
            # On the whole-route fit there's nothing to go back to.
            self.assertFalse(self.whole_btn(), f"{where}: Whole route shown on the whole route")
            v0 = self.view()

            # Wall and desktop: every group's card opens clear of its marker and lit lines, and the map shifts
            # so those stay clear of the card, the legend and the buttons. Wall, desktop and phone: while a group
            # is open its list rows get the selected-row look (not expanded); beside the map the list scrolls to
            # the first of them; closing clears them.
            if w >= 1440 or w == 390:
                for c in m["cams"]:
                    # Start from the far end of the list, so a group near its top has to be brought into view.
                    d.execute_script("var l = document.getElementById('rc-list'); l.scrollTop = l.scrollHeight;")
                    d.find_element("css selector", f'.rc-camw[data-cams="{c["ids"]}"]').click()
                    if w == 390:
                        self.until(lambda drv: drv.execute_script("return window.rcMap.previewForm();") == "sheet",
                                   f"{where}: the sheet for {c['rows']}")
                    else:
                        self.pop(f"{where}: the card for {c['rows']}")
                    k = self.marked_rows()
                    self.assertEqual(k["rows"], sorted(c["rows"]), f"{where}: list rows marked for group {c['rows']}")
                    self.assertEqual(k["expanded"], 0, f"{where}: a group's row expanded or selected {c['rows']}")
                    if w >= 1440:
                        self.assertTrue(k["inView"], f"{where}: first marked row out of view in the list {c['rows']}")
                        self.assert_card_clear(c["ids"], c["rows"], f"{where} group {c['rows']}")
                    if len(c["rows"]) == 1 and c["count"] > 1:
                        self.shot(f"groupone-{w}-{c['rows'][0]}")
                    if w == 1920 and len(c["rows"]) > 1 or w == 390 and c["count"] == max(x["count"] for x in m["cams"]):
                        self.shot(f"group-rows-{w}")
                    self.whole_route_back(v0, f"{where} group {c['rows']}")
                    self.assertEqual(self.marked_rows()["rows"], [], f"{where}: rows still marked after Whole route")

            # Tap the biggest group: the card names its section(s) and shows every camera; the selection stays.
            big = max(m["cams"], key=lambda c: c["count"])
            d.find_element("css selector", f'.rc-camw[data-cams="{big["ids"]}"]').click()
            if d.execute_script("return window.rcMap.previewForm();") == "sheet":
                self.until(lambda drv: self.css("#rc-sheet").is_displayed(), f"{where}: the sheet")
                card = self.css("#rc-sheet .rc-pv")
                # The whole map, with the tapped marker, stays above the sheet; the list scrolls inside the sheet.
                b = d.execute_script("""var m = document.getElementById('rc-mapc').getBoundingClientRect(),
                    s = document.getElementById('rc-sheet').getBoundingClientRect(),
                    k = document.querySelector('.rc-camw[data-cams="' + arguments[0] + '"] i').getBoundingClientRect();
                    return {mapTop: m.top, mapBottom: m.bottom, sheetTop: s.top, markBottom: k.bottom, markTop: k.top};""",
                                     big["ids"])
                self.assertGreaterEqual(b["mapTop"], 0, f"{where}: map scrolled off the top {b}")
                self.assertLessEqual(b["mapBottom"], b["sheetTop"] + 1, f"{where}: the sheet covers the map {b}")
                self.assertGreaterEqual(b["markTop"], 0, f"{where}: tapped marker off screen {b}")
            else:
                card = self.pop(f"{where}: the card")
            head = card.find_element("css selector", ".rc-pv-h .rc-tt").text
            for rw in big["rows"]:
                s = d.execute_script("var r = arguments[0]; return JSON.parse(document.getElementById('rc-state').textContent).secs"
                                     ".filter(function (s) { return String(s.row) === r; })[0];", rw)
                self.assertIn(f"{s['from']} → {s['to']}", card.text, f"{where}: card doesn't name its section")
            if len(big["rows"]) == 1:
                self.assertIn(f"· {big['count']} cameras", head)
            self.assertEqual(len(card.find_elements("css selector", ".rc-pv-th:not(.rc-more)")), big["count"], where)
            self.assertEqual(card.find_elements("css selector", ".rc-more"), [], where)
            self.assertEqual(self.sel(), [None, None], f"{where}: the card changed the selection")
            # While it's open its section(s) are drawn as selected (a merged group: all of them), and Whole route shows.
            self.assertEqual(self.lit_rows(), sorted(big["rows"]), f"{where}: highlighted lines for group {big}")
            self.assertTrue(self.whole_btn(), f"{where}: no Whole route with a group open")
            self.shot(f"group-{w}")
            card.find_element("css selector", ".rc-pv-x").click()
            self.until(lambda drv: not drv.execute_script("return window.rcMap.previewOpen();"), f"{where}: the card to close")
            self.assertEqual(self.lit_rows(), [], f"{where}: highlight left after the card closed")
            self.assertEqual(self.marked_rows()["rows"], [], f"{where}: list rows still marked after the card closed")
            # The card may have panned the map to fit; then the way back is there, and takes the map home.
            if self.view_off(v0) >= 1:
                self.whole_route_back(v0, f"{where} after the card")
            self.assertFalse(self.whole_btn(), f"{where}: Whole route on the whole-route fit after the card")

            # Opened again, Whole route closes the card (and its highlight) and stays on the whole route.
            d.find_element("css selector", f'.rc-camw[data-cams="{big["ids"]}"]').click()
            self.until(lambda drv: drv.execute_script("return window.rcMap.previewOpen();"), f"{where}: the card again")
            self.whole_route_back(v0, f"{where} group open")
            self.assertEqual(self.lit_rows(), [], f"{where}: highlight left after Whole route")

            # A zoom away from the fit brings Whole route back.
            d.execute_script("window.rcMap.map.setZoom(window.rcMap.map.getZoom() + 1, {animate: false});"
                             "return new Promise(function (r) { setTimeout(r, 80); });")
            self.whole_route_back(v0, f"{where} zoomed")

            # A short pan: no camera goes into a marker off screen, and there's still a camera marker to tap.
            d.execute_script("document.getElementById('rc-mapc').scrollIntoView({block: 'center'});"
                             "window.rcMap.map.panBy([0, 115], {animate: false});"
                             "return new Promise(function (r) { setTimeout(r, 120); });")
            m = self.map_check()
            ids = " ".join(c["ids"] for c in m["cams"]).split()
            self.assertEqual(len(ids), m["total"], f"{where} panned: a camera missing {m['cams']}")
            self.assertTrue([c for c in m["cams"] if c["inside"]], f"{where} panned: no camera marker on screen")
            for c in m["cams"]:
                self.assertLessEqual(c["line"], 3, f"{where} panned: marker off its road {c}")
                if len(c["rows"]) > 1:
                    self.assertTrue(c["inside"], f"{where} panned: cameras merged into a marker off screen {c}")
            self.assertTrue(self.whole_btn(), f"{where}: no Whole route after a pan")
            d.execute_script("return new Promise(function (r) { setTimeout(r, 80); });")
            self.assert_none_under_buttons(f"{where} panned")
            self.shot(f"panned-{w}")
            self.whole_route_back(v0, f"{where} panned")
            self.open_page()
            self.map_ready()

            # The pass section, at its fit and zoomed in from there.
            row = d.execute_script("return String(JSON.parse(document.getElementById('rc-state').textContent).passes[0].row);")
            self.css(f'.rc-seg[data-rc-row="{row}"] .rc-what').click()
            self.until(lambda drv: self.sel() == [row, row], f"row {row} selected")
            self.assertTrue(self.whole_btn(), f"{where}: no Whole route with a section selected")
            self.assertEqual(self.lit_rows(), [row], f"{where}: highlighted lines for the selected section")
            d.execute_script("document.getElementById('rc-mapc').scrollIntoView({block: 'center'});")
            z0 = d.execute_script("return window.rcMap.map.getZoom();")
            first = True
            for z in (z0, z0 + 1, 8, 9, 9.25, 10, 11):
                d.execute_script("window.rcMap.map.setZoom(arguments[0], { animate: false });"
                                 "return new Promise(function (r) { setTimeout(r, 80); });", z)
                m = self.map_check()
                self.assert_map_clean(m, f"{w}x{h} row {row} zoom {m['zoom']}", all_markers=first)
                first = False
            self.css(".rc-mbtn").click()
            self.until(lambda drv: self.sel() == [None, None], "whole route")
            self.until(lambda drv: not self.whole_btn(), f"{w}x{h}: Whole route to hide after clearing the section")

    def test_cluster_card_lists_its_cameras(self):
        d = self.driver
        self.open_page()
        self.map_ready()
        row = self.row_with_cams(3)
        self.css(f'.rc-seg[data-rc-row="{row}"] .rc-what').click()
        # Zoom out until some cameras share a marker.
        for z in (10, 9, 8, 7, 6):
            d.execute_script("window.rcMap.map.setZoom(arguments[0], { animate: false });", z)
            if self.visible_cam_marker(many=True):
                break
        marker = self.visible_cam_marker(many=True)
        self.assertIsNotNone(marker, "no grouped camera marker at any zoom")
        n = int(marker.find_element("css selector", ".rc-cnt").text)
        marker.click()
        card = self.pop("the group card", ".rc-pv.rc-many")
        self.assertIn(f"{n} cameras here", card.find_element("css selector", ".rc-tt").text)
        cells = card.find_elements("css selector", ".rc-pv-th")
        self.assertEqual(len(cells), min(n, 6))
        if n > 6:
            self.assertIn(f"+{n - 5}", cells[-1].text)
        self.shot("map-3-cluster")

    def test_failed_preview_picture_switches_its_words(self):
        with mock.patch("road_conditions.camproxy.image", return_value=None):
            self.open_page()
            self.map_ready()
            row = self.row_with_cams(1)
            self.css(f'.rc-seg[data-rc-row="{row}"] .rc-what').click()
            self.centre_on_camera(row)
            single = self.until(lambda d: self.marker_at_centre(), "the camera marker at the centre")
            self.assertFalse(single.find_elements("css selector", ".rc-cnt"), "the camera should stand alone at zoom 15")
            single.click()
            card = self.pop("the unavailable frame", ".rc-pv-img.rc-noimg")
            self.assertEqual(card.find_element("css selector", ".rc-age").text, "No picture right now")
            self.assertEqual(card.find_element("css selector", ".rc-hint").text, "Tap to try again")
            self.assertFalse(card.find_element("css selector", ".rc-pv-zoom").is_displayed())
            self.shot("map-4-unavailable")
        # The hint says what a tap does: it asks for the picture again, in place (no empty viewer).
        card.find_element("css selector", ".rc-pv-img").click()
        self.until(lambda d: card.find_element("css selector", ".rc-hint").text == "Tap for full screen", "the retried picture")
        self.assertFalse(self.driver.find_elements("css selector", ".rc-pv-img.rc-noimg"))
        self.assertFalse(self.css("#rc-viewer").is_displayed())

    def test_phone_uses_a_bottom_sheet(self):
        d = self.driver
        d.set_window_size(390, 844)
        self.open_page()
        self.map_ready()
        row = self.row_with_cams(1)
        self.css(f'.rc-seg[data-rc-row="{row}"] .rc-what').click()
        d.execute_script("document.getElementById('rc-mapc').scrollIntoView();")
        self.until(lambda drv: self.visible_cam_marker(), "camera markers")
        self.visible_cam_marker().click()
        self.until(lambda drv: self.css("#rc-sheet").is_displayed(), "the bottom sheet")
        self.assertEqual(d.find_elements("css selector", ".rc-pop"), [])
        sheet = self.css("#rc-sheet").rect
        self.assertEqual(sheet["width"], d.execute_script("return document.documentElement.clientWidth;"))
        self.assertLessEqual(sheet["height"], 844 * 0.62 + 1)
        # The map stays fully visible above the sheet.
        m = self.css("#rc-mapc").rect
        self.assertGreaterEqual(m["y"] - d.execute_script("return window.scrollY;"), 0)
        self.assertLessEqual(m["y"] + m["height"] - d.execute_script("return window.scrollY;"), sheet["y"] + 1)
        self.shot("map-5-phone-sheet")
        self.css("#rc-sheet .rc-pv-x").click()
        self.until(lambda drv: not self.css("#rc-sheet").is_displayed(), "the sheet to close")
        self.assertNotIn("rc-sheet-open", self.css("body").get_attribute("class"))

    # ---- UX 0.2.0b2 ----

    def test_markers_draw_no_box_behind_their_circle(self):
        # .rc-pass (the list's pass block) once styled the pass marker too: a dark square, off its anchor.
        d = self.driver
        self.open_page()
        self.map_ready()
        bad = d.execute_script(
            "var out = [];"
            "document.querySelectorAll('#rc-map .leaflet-marker-icon, #rc-map .rc-mk').forEach(function (e) {"
            "  var s = getComputedStyle(e);"
            "  if (s.backgroundColor !== 'rgba(0, 0, 0, 0)' || s.backgroundImage !== 'none' || parseFloat(s.paddingTop)"
            "      || parseFloat(s.borderTopWidth)) out.push(e.className + ': ' + s.backgroundColor + ' pad ' + s.padding);"
            "});"
            "document.querySelectorAll('#rc-map .rc-mk').forEach(function (m) {"
            "  var w = m.parentNode.getBoundingClientRect(), i = m.querySelector('i').getBoundingClientRect();"
            "  if (Math.abs(w.left + w.width / 2 - (i.left + i.width / 2)) > 1 || Math.abs(w.top + w.height / 2 - (i.top + i.height / 2)) > 1)"
            "    out.push(m.className + ': circle off its anchor');"
            "});"
            "return out;")
        self.assertTrue(d.find_elements("css selector", "#rc-map .rc-mk-pass"), "no pass marker drawn")
        self.assertEqual(bad, [])

    def test_selection_dims_the_pass_marker_but_never_hides_it(self):
        d = self.driver
        self.open_page()
        self.map_ready()
        pass_row = d.execute_script("return String(JSON.parse(document.getElementById('rc-state').textContent).passes[0].row);")
        other = next(r for r in d.execute_script(
            "return Array.prototype.map.call(document.querySelectorAll('.rc-seg:not(.rc-stop)'), function (r) { return r.dataset.rcRow; });")
            if r != pass_row)
        self.css(f'.rc-seg[data-rc-row="{other}"] .rc-what').click()
        # Bring the pass into view (the selected section's fit may leave it out of frame), then let the declutter run.
        d.execute_script("var p = JSON.parse(document.getElementById('rc-state').textContent).passes[0];"
                         "window.rcMap.map.setView(p.at, 9, { animate: false });")
        self.until(lambda drv: drv.execute_script(
            "var m = document.querySelector('#rc-map .rc-mk-pass'); return m && m.classList.contains('rc-dim');"), "the dimmed pass marker")
        got = d.execute_script(
            "var m = document.querySelector('#rc-map .rc-mk-pass');"
            "return [getComputedStyle(m).opacity, m.parentNode.style.visibility];")
        self.assertEqual(got, ["0.35", ""])

    def test_end_town_labels_are_never_cut_by_the_map_edge(self):
        pullman = self.add_pullman()
        d = self.driver
        for width, height in ((1920, 1080), (1440, 900), (1280, 800)):
            self.viewport(width, height)
            for query in (f"?trip={pullman}", f"?trip={pullman}&dir=rev", "", "?dir=rev"):
                self.open_page(query)
                self.map_ready()
                ends = d.execute_script(
                    "return Array.prototype.filter.call(document.querySelectorAll('#rc-map .rc-mlab.rc-end'), function (l) {"
                    "  return l.getBoundingClientRect().width > 0 && getComputedStyle(l).visibility !== 'hidden'; }).length;")
                # Not vacuous: at least one end-town name is drawn. (An end label may give way to a camera marker,
                # and the Sun Peaks trip's far end is the border marker, so the exact count varies.)
                self.assertGreaterEqual(ends, 1, f"{width} {query}: an end-town name is drawn")
                cut = d.execute_script(
                    "var m = document.getElementById('rc-map').getBoundingClientRect();"
                    "return Array.prototype.filter.call(document.querySelectorAll('#rc-map .rc-mlab.rc-end'), function (l) {"
                    "  var r = l.getBoundingClientRect(); return r.width && (r.left < m.left || r.right > m.right || r.top < m.top || r.bottom > m.bottom); })"
                    ".map(function (l) { var r = l.getBoundingClientRect();"
                    "  return l.textContent + ' ' + [r.left, r.right, r.top, r.bottom].map(Math.round) + ' in ' + [m.left, m.right, m.top, m.bottom].map(Math.round); });")
                self.assertEqual(cut, [], f"{width} {query}")

    def test_phone_more_cameras_opens_the_sheet(self):
        pullman = self.add_pullman()
        d = self.driver
        d.set_window_size(390, 844)
        self.open_page(f"?trip={pullman}")
        self.map_ready()
        row = self.row_with_cams(5)
        self.css(f'.rc-seg[data-rc-row="{row}"] .rc-what').click()
        n = len(d.find_elements("css selector", f'.rc-seg[data-rc-row="{row}"] .rc-thumb[data-cam]'))
        more = self.css(f'.rc-seg[data-rc-row="{row}"] .rc-more2')
        self.assertEqual(more.text.split()[0], f"+{n - 2}")
        d.execute_script("arguments[0].scrollIntoView({block: 'center', inline: 'nearest'});", more)
        more.click()
        self.until(lambda drv: self.css("#rc-sheet").is_displayed(), "the bottom sheet")
        self.assertFalse(self.css("#rc-viewer").is_displayed())
        self.assertIn(f"{n} cameras on this section", self.css("#rc-sheet .rc-tt").text)
        self.assertEqual(len(d.find_elements("css selector", "#rc-sheet .rc-pv-th[data-cam]")), n)
        self.shot("map-6-phone-more")
        for el in [self.css("#rc-sheet .rc-pv-x")] + d.find_elements("css selector", "#rc-sheet .rc-pv-th[data-cam]"):
            self.assertGreaterEqual(min(el.size["width"], el.size["height"]), 48, el.get_attribute("outerHTML")[:120])
        self.css("#rc-sheet .rc-pv-x").click()
        self.until(lambda drv: not self.css("#rc-sheet").is_displayed(), "the sheet to close")
    # ---- the reviewer's 61541d2 classes ----

    def tap_point(self, p):
        from selenium.webdriver.common.action_chains import ActionChains

        m = self.css("#rc-map")
        w, h = m.size["width"], m.size["height"]
        self.assertTrue(0 < p["x"] < w and 0 < p["y"] < h, f"point off the map: {p}")
        ActionChains(self.driver).move_to_element_with_offset(m, p["x"] - w // 2, p["y"] - h // 2).click().perform()

    def test_a_tap_near_a_junction_picks_the_nearer_line(self):
        # Neighbouring sections' 48 px hit lines overlap at their junction; the later one is drawn on
        # top, so a tap on the earlier line just short of the junction used to select the later one.
        d = self.driver
        self.open_page()
        self.map_ready()
        rows = d.execute_script("return Array.prototype.map.call(document.querySelectorAll('.rc-seg:not(.rc-stop)'), function (r) { return r.dataset.rcRow; });")
        tried = 0
        for a in rows[:-1]:
            p = d.execute_script("return window.rcMap.nearJunction(arguments[0], 12);", a)
            m = self.css("#rc-map").size
            if not p or not (0 < p["x"] < m["width"] and 0 < p["y"] < m["height"]):
                continue
            # A marker (the border flag, a pass) on top of the junction takes the tap, as it should.
            if d.execute_script("var r = document.getElementById('rc-map').getBoundingClientRect();"
                                "var e = document.elementFromPoint(r.left + arguments[0].x, r.top + arguments[0].y);"
                                "return !!(e && e.closest('.leaflet-marker-icon'));", p):
                continue
            self.tap_point(p)
            self.until(lambda drv: self.sel()[0] is not None, "a selection")
            with self.subTest(row=a):
                self.assertEqual(self.sel(), [a, a])
            self.css(".rc-mbtn").click()
            tried += 1
        self.assertGreaterEqual(tried, 2, "at least two junctions are on the map")

    def test_preview_follows_the_phone_break_both_ways(self):
        d = self.driver
        d.set_window_size(1100, 900)
        self.open_page()
        self.map_ready()
        row = self.row_with_cams(1)
        self.css(f'.rc-seg[data-rc-row="{row}"] .rc-what').click()
        d.execute_script("document.getElementById('rc-mapc').scrollIntoView();")
        self.until(lambda drv: self.visible_cam_marker(), "camera markers")
        self.visible_cam_marker().click()
        self.until(lambda drv: drv.execute_script("return window.rcMap.previewForm();") == "card", "the card")
        d.set_window_size(700, 900)
        self.until(lambda drv: drv.execute_script("return window.rcMap.previewForm();") == "sheet", "the card to become a sheet")
        self.assertTrue(self.css("#rc-sheet").is_displayed())
        self.until(lambda drv: drv.find_elements("css selector", ".leaflet-popup.rc-pop") == [], "the card to go")
        d.set_window_size(1100, 900)
        self.until(lambda drv: drv.execute_script("return window.rcMap.previewForm();") == "card", "the sheet to become a card")
        self.assertFalse(self.css("#rc-sheet").is_displayed())
        self.assertNotIn("rc-sheet-open", self.css("body").get_attribute("class"))

    def test_preview_age_is_measured_on_the_hub_clock_across_refreshes(self):
        # The browser's clock is 20 minutes fast (a wall screen that lost NTP); every age on the page
        # is still the hub's, before and after a refresh.
        d = self.driver
        self.open_page()
        self.map_ready()
        row = self.row_with_cams(1)
        self.css(f'.rc-seg[data-rc-row="{row}"] .rc-what').click()
        self.centre_on_camera(row)
        self.until(lambda drv: self.marker_at_centre(), "the camera").click()
        first = self.pop().find_element("css selector", ".rc-age").text
        d.execute_script("window.rcMap.map.fire('click');")
        self.until(lambda drv: not drv.execute_script("return window.rcMap.previewOpen();"), "the preview to close")
        d.execute_script("var real = Date.now; Date.now = function () { return real() + 20 * 60000; };")
        for _ in range(3):
            d.execute_script("document.getElementById('rc-list').dataset.old = '1'; window.rcPage.refresh();")
            self.until(lambda drv: not drv.execute_script("return document.getElementById('rc-list').dataset.old"), "the refresh")
        self.centre_on_camera(row)
        self.until(lambda drv: self.marker_at_centre(), "the camera").click()
        self.assertEqual(self.pop().find_element("css selector", ".rc-age").text, first)

    def test_an_edited_route_clears_the_selection_on_refresh(self):
        d = self.driver
        self.open_page()
        self.map_ready()
        rows = d.execute_script("return Array.prototype.map.call(document.querySelectorAll('.rc-seg:not(.rc-stop)'), function (r) { return r.dataset.rcRow; });")
        a = rows[1]
        self.css(f'.rc-seg[data-rc-row="{a}"] .rc-what').click()
        self.assertEqual(self.sel(), [a, a])
        # The admin edits the route: row ``a`` is now another place (same index, other ends).
        t = store.trips()[0]
        secs = t.sections
        secs[int(a)]["to"] = "Somewhere else"
        secs[int(a) + 1]["from"] = "Somewhere else"
        t.sections = secs
        t.save()
        store._match_cache.clear()
        d.execute_script("document.getElementById('rc-list').dataset.old = '1'; window.rcPage.refresh();")
        self.until(lambda drv: not drv.execute_script("return document.getElementById('rc-list').dataset.old"), "the refresh")
        self.assertEqual(self.sel(), [None, None])
        self.assertEqual(d.find_elements("css selector", ".rc-seg.rc-sel"), [])
        self.assertNotIn("rc-line-sel", d.execute_script("return window.rcMap.lineClass(arguments[0]);", a))

    def test_a_changed_route_refits_the_map_to_the_new_route(self):
        # The class: the selection reset fits the old route's bounds, then the redraw keeps them
        # ("already fitted"), so the map shows where the route used to go.
        d = self.driver
        self.open_page()
        self.map_ready()
        zoom_js = ("var b = L.latLngBounds([]); JSON.parse(document.getElementById('rc-state').textContent).secs"
                   ".forEach(function (s) { s.line.forEach(function (p) { b.extend(p); }); });"
                   "var m = window.rcMap.map; return {fit: m.getBoundsZoom(b, false, L.point(112, 112)), now: m.getZoom(),"
                   " inside: m.getBounds().pad(0.01).contains(b)};")
        before = d.execute_script(zoom_js)
        self.assertTrue(before["inside"])
        rows = d.execute_script("return Array.prototype.map.call(document.querySelectorAll('.rc-seg:not(.rc-stop)'), function (r) { return r.dataset.rcRow; });")
        self.css(f'.rc-seg[data-rc-row="{rows[1]}"] .rc-what').click()
        # The admin rebuilds the route: it now ends after its first two sections (a much smaller area).
        t = store.trips()[0]
        t.sections = t.sections[:2]
        t.save()
        store._match_cache.clear()
        d.execute_script("document.getElementById('rc-list').dataset.old = '1'; window.rcPage.refresh();")
        self.until(lambda drv: not drv.execute_script("return document.getElementById('rc-list').dataset.old"), "the refresh")
        after = d.execute_script(zoom_js)
        self.assertGreaterEqual(after["fit"], before["fit"] + 2, "the new route covers a much smaller area")
        self.assertTrue(after["inside"], after)
        self.assertGreaterEqual(after["now"], after["fit"] - 1, f"the map still shows the old route: {before} → {after}")

    def test_hostile_camera_labels_and_ids_stay_inert(self):
        from unittest import mock as _m

        HOSTILE = '<img src=x onerror="window.__pwned=1">"&<b>'
        data, meta, _ = V.build("open")
        for c in data["drivebc.webcams"]["records"]:
            c["name"] = HOSTILE
        p = _m.patch.multiple("road_conditions.store", load_feeds=_m.Mock(return_value=(data, meta, [])),
                              provider_key=_m.Mock(return_value="x"))
        p.start()
        self.addCleanup(p.stop)
        store._match_cache.clear()
        d = self.driver
        self.open_page()
        self.map_ready()
        row = self.row_with_cams(2)
        self.css(f'.rc-seg[data-rc-row="{row}"] .rc-what').click()
        self.until(lambda drv: self.visible_cam_marker(), "camera markers")
        self.visible_cam_marker().click()
        target = self.pop(sel="[data-pv='open']")
        self.assertIn(HOSTILE, target.text)
        target.find_element("css selector", "[data-pv='open']").click()
        self.until(lambda drv: self.css("#rc-viewer").is_displayed(), "the viewer")
        self.assertEqual(self.css("#rc-vw-title").text, HOSTILE)
        d.execute_script("window.rcPage.openCam && document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'}));")
        # The only camera URLs the page can build are /cam/<provider>:<token>.
        self.assertEqual(d.execute_script(
            "return ['drivebc:../../settings', 'drivebc:1/2', 'x:1', 'drivebc:a?b', '', null, 'drivebc:' + 'a'.repeat(41)]"
            ".map(function (i) { return window.rcPage.camSrc(i, 1); });"), [""] * 7)
        # A bad id smuggled into the page's data (a stale cache, a tampered body) gets no request.
        d.execute_script(
            "var el = document.getElementById('rc-state'), S = JSON.parse(el.textContent), r = String(arguments[0]);"
            "S.secs.forEach(function (s) { if (String(s.row) === r) s.cams.forEach(function (c) { c.id = 'drivebc:../../settings'; }); });"
            "el.textContent = JSON.stringify(S); document.dispatchEvent(new CustomEvent('rc:refreshed'));", row)
        self.until(lambda drv: self.visible_cam_marker(), "the tampered markers")
        self.visible_cam_marker().click()
        self.pop("the tampered card", ".rc-pv")
        bad = d.execute_script(
            "var base = new URL(document.getElementById('rc-app').dataset.bodyUrl, location.href).pathname.replace(/body\\/?$/, '');"
            "return performance.getEntriesByType('resource').map(function (e) { return e.name; }).filter(function (n) {"
            "  var u = new URL(n); if (u.origin !== location.origin) return false;"
            "  if (u.pathname.indexOf(base + 'cam/') !== 0) return u.pathname.indexOf('settings') >= 0 || u.pathname.indexOf('..') >= 0;"
            "  return !/^(drivebc|wsdot):[A-Za-z0-9_-]{1,40}$/.test(decodeURIComponent(u.pathname.slice((base + 'cam/').length))); });")
        self.assertEqual(bad, [])
        self.assertIsNone(d.execute_script("return window.__pwned === undefined ? null : window.__pwned;"))
        self.assertEqual(d.find_elements("css selector", "img[onerror], img[src='x']"), [])

    def test_client_camera_urls_are_the_server_urls(self):
        """Every camera URL the script builds (viewer, map card) is byte for byte the server's.

        A differently escaped twin (``drivebc%3A608``) fetched the same picture twice and failed
        any signer that signs the path as sent; the URL must have one form.
        """
        d = self.driver
        self.open_page()
        self.map_ready()
        out = d.execute_script(
            "var thumbs = Array.prototype.map.call(document.querySelectorAll('.rc-thumb[data-cam]'), function (t) {"
            "  return [t.querySelector('img').getAttribute('src'), window.rcPage.camSrc(t.dataset.cam, t.dataset.v)]; });"
            "var server = {}; thumbs.forEach(function (p) { server[p[0].split('?')[0]] = p[0]; });"
            "var map = []; JSON.parse(document.getElementById('rc-state').textContent).secs.forEach(function (s) {"
            "  (s.cams || []).forEach(function (c) { map.push([server['cam/' + c.id] || null, window.rcPage.camSrc(c.id, c.v)]); }); });"
            "return {thumbs: thumbs, map: map};")
        self.assertTrue(out["thumbs"] and out["map"])
        for server, client in out["thumbs"] + out["map"]:
            self.assertEqual(client, server)
        self.assertEqual(d.execute_script("return window.rcPage.camSrc('wsdot:9592', 'x:1');"), "cam/wsdot:9592?v=0")
