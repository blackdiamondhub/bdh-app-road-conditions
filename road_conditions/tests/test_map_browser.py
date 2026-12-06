"""The route map in a real browser: two-way selection, the camera preview, the phone sheet, expiry.

Taps go to real screen points (a line's pixel, a marker's element), so Leaflet's own event
handling is under test, not a shortcut into the script.
"""
from __future__ import annotations

from unittest import mock

from django.test import tag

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
        """The open (fully shown) preview popup; a closing one fades out for a moment beside it."""
        js = ("var s = arguments[0];"
              "return Array.prototype.filter.call(document.querySelectorAll('.leaflet-popup.rc-pop'), function (p) {"
              "  return getComputedStyle(p).opacity === '1' && p.querySelector(s); }).pop() || null;")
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
            self.assertEqual(card.find_element("css selector", ".rc-hint").text, "Tap for the cameras nearby")
            self.assertFalse(card.find_element("css selector", ".rc-pv-zoom").is_displayed())
            self.shot("map-4-unavailable")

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

    def test_map_lines_follow_row_expiry(self):
        d = self.driver
        self.open_page()
        self.map_ready()
        rows = d.execute_script("return Array.prototype.map.call(document.querySelectorAll('.rc-seg:not(.rc-stop)'), function (r) { return r.dataset.rcRow; });")
        self.assertIn("open", [d.execute_script("return window.rcMap.status(arguments[0]);", r) for r in rows])
        now = int(self.css("#rc-meta").get_attribute("data-now"))
        first = rows[1]
        # One row's data lapses: only that line goes grey.
        d.execute_script("var e = document.querySelector('.rc-seg[data-rc-row=\"' + arguments[0] + '\"]');"
                         "e.dataset.expires = String(arguments[1]); window.rcExpire();", first, now - 1000)
        self.until(lambda drv: drv.execute_script("return window.rcMap.status(arguments[0]);", first) == "unknown", "the line to go grey")
        self.assertIn("rc-line-unknown", d.execute_script("return window.rcMap.lineClass(arguments[0]);", first))
        others = [d.execute_script("return window.rcMap.status(arguments[0]);", r) for r in rows if r != first]
        self.assertIn("open", others, "an unrelated row keeps its status")
