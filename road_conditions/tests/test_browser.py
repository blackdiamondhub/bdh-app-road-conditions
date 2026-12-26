"""The guest page in a real browser on the recorded fixtures (app CI's Selenium job).

Page loads, the direction flips, a row expands, the camera viewer opens and
Esc closes it with focus back on the thumbnail, nothing overflows from 601 to
1920 px, and no native dialog is ever called.
"""
from __future__ import annotations

import base64
import os
import pathlib
from unittest import mock

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import tag
from django.urls import reverse

from road_conditions import store

from . import helpers as H
from .test_views import SUN_PEAKS, _load

SHOTS = os.environ.get("RC_SHOTS")
# A 1x1 grey PNG stands in for every camera still.
PIXEL = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAAAAAA6fptVAAAACklEQVR4nGNoAAAAggCBd81ytgAAAABJRU5ErkJggg==")

# Records native dialog calls instead of showing them.
NO_DIALOGS = """
window.__dialogs = [];
['alert', 'confirm', 'prompt'].forEach(function (n) {
  window[n] = function () { window.__dialogs.push(n); return null; };
});"""

OVERFLOW = """
const out = [], vw = document.documentElement.clientWidth;
if (document.documentElement.scrollWidth > vw + 1) out.push('page scrolls sideways: ' + document.documentElement.scrollWidth);
for (const el of document.querySelectorAll('.rc-banner, .rc-est, .rc-seg, .rc-what, .rc-exp, .rc-pass, .rc-thumbs, .rc-list, .rc-mapc, .rc-bar, .rc-trips, .rc-foot')) {
  if (el.closest('#rc-map')) continue;   // map markers overhang their 48 px box on purpose; the map clips them (.rc-mapc is checked)
  const r = el.getBoundingClientRect();
  if (r.right > vw + 1) out.push((el.className || el.tagName) + ' ends at ' + Math.round(r.right));
  if (el.scrollWidth > el.clientWidth + 1) out.push((el.className || el.tagName) + ' overflows by ' + (el.scrollWidth - el.clientWidth));
}
return out;"""


@tag("selenium")
class BrowserBase(StaticLiveServerTestCase):
    """Driver, fixtures and helpers; no tests of its own (the map tests share it)."""

    maxDiff = None

    def viewport(self, width, height):
        """Size the page itself (not the window, whose frame headless Chrome also counts) to width x height."""
        d = self.driver
        d.set_window_size(width, height + 200)
        d.execute_cdp_cmd("Emulation.setDeviceMetricsOverride",
                          {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False})
        self.until(lambda drv: drv.execute_script("return [window.innerWidth, window.innerHeight];") == [width, height],
                   f"a {width}x{height} page")

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from selenium import webdriver

        options = webdriver.ChromeOptions()
        for arg in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage", "--window-size=1920,1080"):
            options.add_argument(arg)
        options.set_capability("goog:loggingPrefs", {"browser": "ALL"})
        cls.driver = webdriver.Chrome(options=options)

    @classmethod
    def tearDownClass(cls):
        cls.driver.quit()
        super().tearDownClass()

    def setUp(self):
        from selenium.webdriver.support.ui import WebDriverWait

        store._match_cache.clear()
        for p in (mock.patch("bdh_sdk.location.location", return_value=SUN_PEAKS),
                  mock.patch("road_conditions.views._now", return_value=H.CAPTURED),
                  mock.patch("road_conditions.store.now_utc", return_value=H.CAPTURED),
                  mock.patch("road_conditions.worker.starting", return_value=False),
                  mock.patch("road_conditions.worker.refresh_now"),
                  mock.patch("road_conditions.camproxy.image", return_value=(PIXEL, "image/png", None)),
                  _load("open")):
            p.start()
            self.addCleanup(p.stop)
        # A live-server test flushes the tables, the seeded trip with them.
        if not store.trips():
            store.commit_trip(None, None, store.seed_fields())
        self.driver.execute_cdp_cmd("Emulation.clearDeviceMetricsOverride", {})   # viewport() of an earlier test
        self.driver.set_window_size(1920, 1080)
        self.driver.execute_cdp_cmd("Network.clearBrowserCache", {})   # one browser serves every test; camera pictures are cacheable
        self.driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source": NO_DIALOGS})
        self.wait = WebDriverWait(self.driver, 15)

    def tearDown(self):
        self.assertEqual(self.driver.execute_script("return window.__dialogs || []"), [], "native dialog used")

    def shot(self, name):
        if SHOTS:
            pathlib.Path(SHOTS).mkdir(parents=True, exist_ok=True)
            self.driver.save_screenshot(str(pathlib.Path(SHOTS) / f"{name}.png"))

    def css(self, selector):
        return self.driver.find_element("css selector", selector)

    def until(self, cond, what):
        from selenium.common.exceptions import TimeoutException

        try:
            return self.wait.until(cond)
        except TimeoutException:
            self.shot("failure")
            body = self.driver.find_element("tag name", "body").text
            try:
                logs = "\n".join(e["message"] for e in self.driver.get_log("browser"))
            except Exception:  # noqa: BLE001 - diagnostics only
                logs = ""
            raise AssertionError(f"timed out waiting for {what}; console:\n{logs[:2000]}\npage says:\n{body[:1500]}") from None

    def open_page(self, query=""):
        self.driver.get(self.live_server_url + reverse("road_conditions_index") + query)
        self.until(lambda d: d.find_elements("css selector", ".rc-banner"), "the banner")

    def use(self, name):
        """Serve fixture variant ``name`` instead of "open" for the rest of the test."""
        p = _load(name)
        p.start()
        self.addCleanup(p.stop)

    def add_pullman(self, long_name=False):
        """The second trip (no border, WSDOT only); returns its ``?trip=`` id."""
        from road_conditions import segments

        route = segments.route_from_osrm(H.load("osrm_pullman.json"))
        f = store.seed_fields()
        f.update(name="Mercer Island ↔ Washington State University, Pullman" if long_name else "Mercer Island ↔ Pullman",
                 origin_label="Mercer Island",
                 origin_lat=47.57, origin_lon=-122.22, dest_label="Pullman", dest_lat=46.73, dest_lon=-117.18,
                 crossing="", shown_first=False, position=1, route=route, route_source="osrm",
                 sections=segments.build_sections(route, "Mercer Island", "Pullman"))
        store.commit_trip(None, None, f)
        return next(t.pk for t in store.trips() if t.dest_label == "Pullman")


@tag("selenium")
class BrowserTests(BrowserBase):
    def test_page_direction_row_and_camera_viewer(self):
        d = self.driver
        self.open_page()
        self.assertEqual(self.css(".rc-banner").get_attribute("data-rc-state"), "open")
        self.assertIn("Coquihalla", self.css(".rc-list").text)
        self.shot("1-page")

        # Flip direction: the other pill becomes pressed and the border stop moves to the other end.
        pressed = self.css('.rc-dir [aria-pressed="true"]').text
        self.css('.rc-dir [aria-pressed="false"]').click()
        self.until(lambda drv: self.css('.rc-dir [aria-pressed="true"]').text != pressed, "the flipped direction")
        self.assertIn("dir=", d.current_url)

        # A row with cameras expands and says so.
        what = self.css(".rc-seg:has(.rc-thumb) .rc-what")
        what.click()
        self.assertEqual(what.get_attribute("aria-expanded"), "true")

        # The camera viewer opens, Esc closes it and focus returns to the thumbnail.
        thumb = self.css(".rc-seg.rc-sel .rc-thumb[data-cam]")
        cam = thumb.get_attribute("data-cam")
        thumb.click()
        self.until(lambda drv: self.css("#rc-viewer").is_displayed(), "the camera viewer")
        self.assertTrue(self.css("#rc-vw-title").text)
        self.assertEqual(d.switch_to.active_element.get_attribute("class").split()[0], "rc-vw-close")
        # The first camera has no "previous" button; the image must still take the middle column, not the nav column.
        box = d.execute_script("var r = document.querySelector('.rc-vw-imgwrap').getBoundingClientRect();"
                               "return [r.left, r.width, window.innerWidth];")
        self.assertGreater(box[1], box[2] / 2, f"viewer image area too narrow: {box}")
        self.assertAlmostEqual(box[0] + box[1] / 2, box[2] / 2, delta=4, msg=f"viewer image not centred: {box}")
        self.shot("2-viewer")
        d.switch_to.active_element.send_keys("\ue00c")  # Escape
        self.until(lambda drv: not self.css("#rc-viewer").is_displayed(), "the viewer to close")
        self.assertEqual(d.switch_to.active_element.get_attribute("data-cam"), cam)

        # A camera image that fails to load says so instead of leaving an empty tile.
        d.execute_script("document.querySelector('.rc-seg.rc-sel .rc-thumb[data-cam] img').src = arguments[0];",
                         self.live_server_url + reverse("road_conditions_index") + "cam/no-such-camera")
        self.until(lambda drv: drv.find_elements("css selector", ".rc-thumb.rc-noimg"), "the image-unavailable state")

    def test_one_selected_row_tap_again_clears_survives_refresh(self):
        d = self.driver
        self.open_page()
        rows = d.find_elements("css selector", ".rc-seg:not(.rc-stop) .rc-what")
        self.assertGreaterEqual(len(rows), 3)
        rows[0].click()
        rows[2].click()
        self.assertEqual([r.get_attribute("aria-expanded") for r in rows[:3]], ["false", "false", "true"])
        self.assertEqual(len(d.find_elements("css selector", ".rc-seg.rc-sel")), 1)
        self.assertIn("has-sel", self.css("#rc-list").get_attribute("class"))
        picked = d.execute_script("return window.rcPage.selected();")
        # A refresh swaps the body; the same row stays selected and expanded.
        d.execute_script("document.getElementById('rc-list').dataset.old = '1'; window.rcPage.refresh();")
        self.until(lambda drv: drv.execute_script(
            "var r = document.querySelector('.rc-seg.rc-sel');"
            "return !document.getElementById('rc-list').dataset.old && r && r.dataset.rcRow === arguments[0]"
            " && r.querySelector('.rc-what').getAttribute('aria-expanded') === 'true'"
            " && document.querySelectorAll('.rc-seg.rc-sel').length === 1;", picked), "the selection after refresh")
        self.css(".rc-seg.rc-sel .rc-what").click()
        self.assertEqual(d.find_elements("css selector", ".rc-seg.rc-sel"), [])
        self.assertNotIn("has-sel", self.css("#rc-list").get_attribute("class"))
        self.assertIsNone(d.execute_script("return window.rcPage.selected();"))

    def test_failed_camera_images_say_unavailable_everywhere(self):
        # Every camera fetch fails (e.g. the proxy is down): no frame may show a broken-image icon.
        with mock.patch("road_conditions.camproxy.image", return_value=None):
            self.open_page()
            self.css(".rc-seg:has(.rc-thumb) .rc-what").click()
            self.driver.execute_script("document.querySelectorAll('.rc-thumb img').forEach(function (i) { i.loading = 'eager'; });")
            self.until(lambda drv: drv.find_elements("css selector", ".rc-seg.rc-sel .rc-thumb.rc-noimg"), "the strip fallback")
            self.until(lambda drv: drv.execute_script(
                "return Array.prototype.every.call(document.querySelectorAll('.rc-thumb > img'),"
                " function (i) { return !i.complete || i.naturalWidth > 0 || i.parentNode.classList.contains('rc-noimg'); });"),
                "every failed camera image to show the fallback")
            after = self.driver.execute_script(
                "var e = document.querySelector('.rc-seg.rc-sel .rc-thumb.rc-noimg'); return getComputedStyle(e, '::after').content;")
            self.assertEqual(after, '"Image unavailable"')
            self.shot("3-strip-unavailable")

    def test_no_overflow_from_601_to_1920(self):
        # Two trips with long names, so the trip picker is in the toolbar and has to wrap.
        self.add_pullman(long_name=True)
        d = self.driver
        problems = []
        for width in range(601, 1921, 80):
            d.set_window_size(width, 1000)
            self.open_page()
            # Expanded rows too: every detail block, pass block and strip has to fit.
            d.execute_script("document.querySelectorAll('.rc-seg').forEach(function (r) { r.classList.add('rc-sel'); });")
            problems += [f"{width}px: {p}" for p in d.execute_script(OVERFLOW)]
        d.set_window_size(1920, 1000)
        self.open_page()
        d.execute_script("document.querySelectorAll('.rc-seg').forEach(function (r) { r.classList.add('rc-sel'); });")
        problems += [f"1920px: {p}" for p in d.execute_script(OVERFLOW)]
        self.assertEqual(problems, [])


# One collapsed row's height, the border row's, and whether the list scrolls.
LIST = """
const l = document.getElementById('rc-list'), b = document.getElementById('rc-row-border');
const rows = Array.prototype.map.call(document.querySelectorAll('.rc-seg:not(.rc-stop)'), function (r) {
  return [r.dataset.rcRow, Math.round(r.getBoundingClientRect().height)]; });
return {rows: rows, border: b ? Math.round(b.getBoundingClientRect().height) : null,
        scroll: l.scrollHeight - l.clientHeight, ovf: l.classList.contains('rc-ovf'),
        hint: !!document.querySelector('.hub-scroll-hint.on')};"""


@tag("selenium")
class LayoutTests(BrowserBase):
    """UX 0.2.0b2: the wall display shows every collapsed row without scrolling, compact rows stay short,
    and the details the page keeps out of the way stay closed."""

    def layout(self):
        return self.driver.execute_script(LIST)

    def test_wall_display_fits_every_collapsed_row_on_both_trips(self):
        # The hub's page at the Connect display's 1920x1080: navbar, trip picker, banner, then the list.
        pullman = self.add_pullman()
        self.viewport(1920, 1080)
        problems = []
        for variant in ("open", "unknown"):
            self.use(variant)
            for query in ("", "?dir=rev", f"?trip={pullman}", f"?trip={pullman}&dir=rev"):
                self.open_page(query)
                lay = self.layout()
                where = f"{variant} {query or 'sumas'}"
                if lay["border"] is not None and lay["border"] > 80:
                    problems.append(f"{where}: border row {lay['border']} px")
                if lay["scroll"] > 0:
                    problems.append(f"{where}: the list scrolls by {lay['scroll']} px (rows {lay['rows']})")
                if lay["ovf"]:
                    problems.append(f"{where}: room for the scroll hint in a list that fits")
                self.shot(f"layout-1920-{variant}-{query.strip('?').replace('&', '-') or 'sumas'}")
        self.assertEqual(problems, [])

    def test_compact_rows_stay_short(self):
        pullman = self.add_pullman()
        problems = []
        for variant in ("open", "caution", "closed", "unknown"):
            self.use(variant)
            for width in (1280, 1440):
                self.driver.set_window_size(width, 1000)
                for query in ("", f"?trip={pullman}"):
                    self.open_page(query)
                    lay = self.layout()
                    problems += [f"{variant} {width} {query or 'sumas'}: row {r} is {h} px" for r, h in lay["rows"] if h > 110]
                    if lay["border"] is not None and lay["border"] > 110:
                        problems.append(f"{variant} {width}: border row {lay['border']} px")
        self.assertEqual(problems, [])

    def test_scroll_hint_only_when_the_list_scrolls(self):
        d = self.driver
        self.viewport(1920, 1080)
        self.open_page()
        lay = self.layout()
        self.assertLessEqual(lay["scroll"], 0, lay)
        d.execute_script("window.hubScrollHint && window.hubScrollHint.refresh();")
        self.assertFalse(self.layout()["hint"], "scroll hint shown on a list that fits")
        self.assertFalse(lay["ovf"])

        # A short window: the list scrolls, makes room for the hint, and the last line scrolls clear of it.
        self.viewport(1920, 700)
        self.until(lambda drv: self.layout()["ovf"], "room for the scroll hint")
        d.execute_script("var l = document.getElementById('rc-list'); l.scrollTop = l.scrollHeight;")
        d.execute_script("window.hubScrollHint && window.hubScrollHint.refresh();")
        self.until(lambda drv: not self.layout()["hint"], "the hint to hide at the end")
        gap = d.execute_script(
            "var l = document.getElementById('rc-list'), f = l.lastElementChild;"
            "return l.getBoundingClientRect().bottom - f.getBoundingClientRect().bottom;")
        self.assertGreaterEqual(gap, 80, "the last line can't scroll clear of the hint")

        # Back to a tall window: the room goes again.
        self.viewport(1920, 1080)
        self.until(lambda drv: not self.layout()["ovf"], "the room to go")

    def test_strip_shows_four_cameras_then_more(self):
        # Wall: up to 4 pictures then "+N". Phone (<=600 px): no sideways scroll; 1-3 cameras all show,
        # 4+ show 2 pictures and "+N" as three equal cells.
        pullman = self.add_pullman()
        d = self.driver
        strip = (
            "var r = document.querySelector(arguments[0]), all = r.querySelectorAll('.rc-thumb[data-cam]'), s = r.querySelector('.rc-thumbs');"
            "var vis = function (t) { return getComputedStyle(t).display !== 'none'; };"
            "var shown = Array.prototype.filter.call(all, vis);"
            "var more = Array.prototype.filter.call(r.querySelectorAll('.rc-thumbs-more'), vis);"
            "var cells = shown.concat(more).map(function (t) { return Math.round(t.getBoundingClientRect().width); });"
            "return {all: all.length, shown: shown.length, more: more.map(function (m) { return m.textContent.trim(); }), cells: cells,"
            "        scroll: s.scrollWidth - s.clientWidth, right: Math.max.apply(null, shown.concat(more).map(function (t) { return t.getBoundingClientRect().right; })),"
            "        box: s.getBoundingClientRect().right,"
            "        pos: getComputedStyle(r.querySelector('.rc-thumb > img')).objectPosition,"
            "        eager: Array.prototype.every.call(r.querySelectorAll('.rc-thumb > img'), function (i) { return i.loading === 'eager'; })};")
        for width, height, cap in ((1920, 1080, 4), (390, 844, 2)):
            d.set_window_size(width, height)
            self.open_page(f"?trip={pullman}")
            row = d.execute_script(
                "return Array.prototype.filter.call(document.querySelectorAll('.rc-seg[data-rc-row]'), function (r) {"
                "  return r.querySelectorAll('.rc-thumb[data-cam]').length > 4; })[0].dataset.rcRow;")
            self.css(f'.rc-seg[data-rc-row="{row}"] .rc-what').click()
            got = d.execute_script(strip, ".rc-seg.rc-sel")
            self.assertEqual(got["shown"], cap, (width, got))
            self.assertEqual(len(got["more"]), 1, (width, got))
            self.assertTrue(got["more"][0].startswith(f"+{got['all'] - cap}"), (width, got))
            self.assertLessEqual(got["scroll"], 0, (width, got))
            self.assertLessEqual(got["right"], got["box"] + 0.5, (width, got))
            # The agency caption band at the top is cropped off cleanly.
            self.assertEqual(got["pos"], "50% 65%", (width, got))
            # The open row's pictures load now, not on a sideways scroll that may never come.
            self.assertTrue(got["eager"], (width, got))
            if width == 390:
                d.execute_script("document.querySelector('.rc-seg.rc-sel .rc-thumbs').scrollIntoView({block: 'center'});")
                self.shot("strip-phone-more")
                self.assertLessEqual(max(got["cells"]) - min(got["cells"]), 1, ("three equal cells", got))
                # A section with 1-3 cameras shows them all, with no "+N".
                few = d.execute_script(
                    "return Array.prototype.filter.call(document.querySelectorAll('.rc-seg[data-rc-row]'), function (r) {"
                    "  var n = r.querySelectorAll('.rc-thumb[data-cam]').length; return n >= 1 && n <= 3; }).map(function (r) { return r.dataset.rcRow; });")
                self.assertTrue(few, "a section with 1-3 cameras on the Pullman trip")
                self.css(f'.rc-seg[data-rc-row="{few[0]}"] .rc-what').click()
                got = d.execute_script(strip, ".rc-seg.rc-sel")
                self.assertEqual((got["shown"], got["more"]), (got["all"], []), got)
                self.assertLessEqual(got["scroll"], 0, got)
        # The full-screen viewer shows the whole picture, caption included.
        self.css(".rc-seg.rc-sel .rc-thumb[data-cam]").click()
        self.until(lambda drv: self.css("#rc-viewer").is_displayed(), "the viewer")
        self.assertEqual(d.execute_script("return getComputedStyle(document.querySelector('.rc-vw-img')).objectFit;"), "contain")

    def test_agency_details_are_closed_by_default(self):
        self.use("closed")
        d = self.driver
        for width in (1920, 390):
            d.set_window_size(width, 1000)
            self.open_page()
            row = d.execute_script("return document.querySelector('.rc-seg:has(details.rc-agency)').dataset.rcRow;")
            self.css(f'.rc-seg[data-rc-row="{row}"] .rc-what').click()
            det = self.css(".rc-seg.rc-sel details.rc-agency")
            self.assertIsNone(det.get_attribute("open"))
            self.assertRegex(det.find_element("css selector", "summary").text, r"^Details from (DriveBC|WSDOT)")
            self.assertGreaterEqual(det.find_element("css selector", "summary").size["height"], 48)
            self.assertGreaterEqual(det.find_element("css selector", "summary").size["width"], 48)
            self.assertFalse(det.find_element("css selector", ".rc-details").is_displayed())
            d.execute_script("arguments[0].scrollIntoView({block: 'center'});", det)
            det.find_element("css selector", "summary").click()
            self.assertTrue(det.find_element("css selector", ".rc-details").is_displayed())

    def test_what_the_user_opened_survives_expiry_and_a_same_route_refresh(self):
        """One rule for every re-render of the same route: an open disclosure, the expanded row and
        focus survive a lapse step and a refresh, while the text is the new render's at once; a
        disclosure the new render no longer has stays gone and focus falls back to the row."""
        from . import variants as V

        d = self.driver
        data, meta, _ = V.build("closed")
        p = mock.patch.multiple("road_conditions.store", load_feeds=mock.Mock(return_value=(data, meta, [])),
                                provider_key=mock.Mock(return_value="x"))
        p.start()
        self.addCleanup(p.stop)
        store._match_cache.clear()
        self.open_page()
        row = d.execute_script("return document.querySelector('.rc-seg:has(details.rc-agency)').dataset.rcRow;")
        sel = f'.rc-seg[data-rc-row="{row}"]'
        self.css(f"{sel} .rc-what").click()
        summary = self.css(f"{sel} details.rc-agency summary")
        d.execute_script("arguments[0].scrollIntoView({block: 'center'});", summary)
        summary.click()
        d.execute_script("arguments[0].focus();", summary)

        STATE = """
        var r = document.querySelector('.rc-seg[data-rc-row="' + arguments[0] + '"]');
        var det = r && r.querySelector('details.rc-agency'), a = document.activeElement;
        return {selected: window.rcPage.selected(), expanded: r && r.querySelector('.rc-what').getAttribute('aria-expanded'),
                has: !!det, open: !!(det && det.open), text: det ? det.querySelector('.rc-details').textContent : null,
                focus: a === (det && det.querySelector('summary')) ? 'summary'
                     : a === (r && r.querySelector('.rc-what')) ? 'row' : (a ? a.tagName + '.' + a.className : null)};"""

        def state():
            return d.execute_script(STATE, row)

        self.assertEqual(state()["open"], True)
        self.assertEqual(state()["focus"], "summary")

        # A lapse step rewrites the row as the server would render it then: the disclosure closed
        # and new words. Built from the row's own current markup, so it is the real template.
        STEP = """
        var r = document.querySelector('.rc-seg[data-rc-row="' + arguments[0] + '"]');
        var cls = Array.prototype.filter.call(r.classList, function (c) { return c.indexOf('rc-') !== 0; })[0] || 'open';
        var t = document.createElement('template'); t.className = 'rc-step'; t.dataset.at = '1';
        var part = document.createElement('div'); part.dataset.part = 'row'; part.dataset.row = arguments[0]; part.dataset.cls = cls;
        var h = r.querySelector('.rc-what').cloneNode(true); h.removeAttribute('aria-expanded'); part.appendChild(h);
        var info = r.querySelector('.rc-info').cloneNode(true), det = info.querySelector('details.rc-agency');
        if (arguments[1] === null) det.remove();
        else { det.removeAttribute('open'); det.querySelector('.rc-details').textContent = arguments[1]; }
        part.appendChild(info); t.content.appendChild(part);
        document.getElementById('rc-body').appendChild(t);
        window.rcExpire(2);"""
        d.execute_script(STEP, row, "From DriveBC: step text")
        got = state()
        self.assertEqual(got, {"selected": row, "expanded": "true", "has": True, "open": True,
                               "text": "From DriveBC: step text", "focus": "summary"}, "after a lapse step")

        # The same route refreshes with the agency's new words.
        for e in data["drivebc.events"]["records"]:
            e["text"] = "Refreshed: " + (e.get("text") or "")
        store._match_cache.clear()
        d.execute_script("document.getElementById('rc-list').dataset.old = '1'; window.rcPage.refresh();")
        self.until(lambda drv: drv.execute_script("return !document.getElementById('rc-list').dataset.old;"), "the refresh")
        got = state()
        self.assertIn("Refreshed: ", got.pop("text"))
        self.assertEqual(got, {"selected": row, "expanded": "true", "has": True, "open": True, "focus": "summary"},
                         "after a same-route refresh")

        # A step whose render has no disclosure: it is gone, not kept, and focus goes back to the row.
        d.execute_script(STEP, row, None)
        got = state()
        self.assertEqual((got["has"], got["focus"], got["selected"]), (False, "row", row), "after the details went away")
