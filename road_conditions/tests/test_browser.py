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

    def test_verdict_expires_on_the_page_without_a_refresh(self):
        # The refresh is blocked (viewer open) and the fetch would fail anyway: the page must still
        # stop saying Open once its data passes the stale limit.
        d = self.driver
        self.open_page()
        banner = self.css(".rc-banner")
        self.assertEqual(banner.get_attribute("data-rc-state"), "open")
        expires = int(banner.get_attribute("data-expires"))
        now = int(self.css("#rc-meta").get_attribute("data-now"))
        self.assertTrue(0 < expires - now <= 30 * 60 * 1000, "an open verdict lasts at most until the road reports go stale")
        self.assertTrue(d.find_elements("css selector", ".rc-seg.open[data-expires]"))
        self.css(".rc-seg:has(.rc-thumb) .rc-what").click()
        self.css(".rc-seg.rc-sel .rc-thumb[data-cam]").click()
        self.until(lambda drv: self.css("#rc-viewer").is_displayed(), "the camera viewer")
        # Age every verdict past its limit, as if the hub had stopped answering for 31 minutes. The page
        # compares against the hub's clock (data-now plus elapsed time), which in tests is the frozen
        # fixture time, so the stamps are set relative to that, not to the browser's clock.
        d.execute_script("var past = String(arguments[0]);"
                         "document.querySelectorAll('[data-expires]').forEach(function (e) {"
                         "  e.dataset.expires = past; });"
                         "document.dispatchEvent(new Event('visibilitychange'));", now - 1000)
        self.until(lambda drv: self.css(".rc-banner").get_attribute("data-rc-state") == "unknown", "the banner to expire")
        self.assertIn("Not updating", self.css(".rc-banner").text)
        self.assertEqual(d.find_elements("css selector", ".rc-seg.open, .rc-seg.caution, .rc-seg.closed"), [])
        # The estimate moved into the "Not updating" banner and took its next step, which says so.
        est = self.css(".rc-banner .rc-est")
        self.assertIn("Road reports not updating", est.text)
        self.assertTrue(self.css("#rc-viewer").is_displayed(), "expiry must not depend on closing the viewer")
        self.shot("3-expired")

    def test_no_overflow_from_601_to_1920(self):
        # Two trips with long names, so the trip picker is in the toolbar and has to wrap.
        from road_conditions import segments

        route = segments.route_from_osrm(H.load("osrm_pullman.json"))
        f = store.seed_fields()
        f.update(name="Mercer Island ↔ Washington State University, Pullman", origin_label="Mercer Island",
                 origin_lat=47.57, origin_lon=-122.22, dest_label="Pullman", dest_lat=46.73, dest_lon=-117.18,
                 crossing="", shown_first=False, position=1, route=route, route_source="osrm",
                 sections=segments.build_sections(route, "Mercer Island", "Pullman"))
        store.commit_trip(None, None, f)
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
