"""The page's own steps in a real browser: with the refresh failing and held (viewer open), the
banner, estimate, rows, delays and map lines at each step time are what the server renders then.

The class of bug: the browser's idea of "now" or of what lapses differing from the server's (a
client-side rule that downgrades a current closure, a delay that never drops, a map line that
disagrees with its row), or a step that loses the user's selection.
"""
from __future__ import annotations

import copy
import json
import re
from datetime import datetime, timedelta, timezone
from unittest import mock

from django.test import tag
from django.urls import reverse

from road_conditions import store

from . import helpers as H
from . import variants as V
from .test_browser import BrowserBase
from .test_steps import CLOSURE, NOW, _event

BROWSER_VIEW = """
var b = document.querySelector('#rc-body .rc-banner'), ev = b.querySelector('.rc-ev2');
var rows = {}, map = {};
document.querySelectorAll('#rc-body article.rc-seg[data-rc-row]').forEach(function (r) {
  var cls = Array.prototype.filter.call(r.classList, function (c) { return c.indexOf('rc-') !== 0; })[0] || null;
  var dl = r.querySelector('.rc-dl');
  rows[r.dataset.rcRow] = [cls, dl ? dl.textContent : null];
  if (r.dataset.rcRow !== 'border') map[r.dataset.rcRow] = window.rcMap.status(r.dataset.rcRow);
});
var S = JSON.parse(document.getElementById('rc-state').textContent), marks = {};
S.secs.forEach(function (s) { marks[String(s.row)] = (s.markers && s.markers.length) ? s.markers : null; });
return {banner: [b.dataset.rcState, b.dataset.rcWord, ev ? ev.textContent : null], rows: rows, map: map,
        marks: JSON.stringify(marks)};"""


def server_view(html):
    html = re.sub(r'<template class="rc-step"[\s\S]*?</template>', "", html)
    b = re.search(r'<section class="rc-banner[\s\S]*?</section>', html).group(0)
    est = re.search(r'class="rc-ev2">([^<]*)<', b)
    banner = [re.search(r'data-rc-state="(\w*)"', b).group(1), re.search(r'data-rc-word="([^"]*)"', b).group(1),
              est.group(1) if est else None]
    rows, line = {}, {}
    heads = list(re.finditer(r'<article class="([^"]*)" id="rc-row-\w+" data-rc-row="(\w+)"', html))
    for i, m in enumerate(heads):
        chunk = html[m.end():heads[i + 1].start() if i + 1 < len(heads) else len(html)]
        cls = next((c for c in m.group(1).split() if not c.startswith("rc-")), None)
        dl = re.search(r'class="rc-dl">([^<]*)<', chunk)
        rows[m.group(2)] = [cls, dl.group(1) if dl else None]
        if m.group(2) != "border":
            line[m.group(2)] = cls if cls in ("open", "caution", "closed") else "unknown"
    st = json.loads(re.search(r'<script id="rc-state" type="application/json">([\s\S]*?)</script>', html).group(1))
    marks = {str(s["row"]): s.get("markers") or None for s in st["secs"]}
    return {"banner": banner, "rows": rows, "map": line, "marks": json.dumps(marks)}


def _unescape(s):
    import html as h
    return h.unescape(s) if s is not None else None


@tag("selenium")
class StepsInTheBrowserTests(BrowserBase):
    def scenario(self):
        """Mixed sections and staggered lapses: two delays ending at +6 and +12 min, every station
        ageing out at +10, a closure from +15 to +25, the road reports going stale at +30."""
        data, meta, _ = V.build("open")
        closed = _event(V.build("closed")[0])
        for i, (mins, end) in enumerate(((10, 6), (20, 12))):
            ev = copy.deepcopy(closed)
            ev.update(id=f"drivebc:TEST-{i}", closed=False, severity="MAJOR", direction="B",
                      text=f"Expect delays of up to {mins} minutes.",
                      intervals=[[(NOW - timedelta(hours=1)).isoformat(), (NOW + timedelta(minutes=end)).isoformat()]],
                      alt_intervals=[])
            data["drivebc.events"]["records"].append(ev)
        ev = copy.deepcopy(closed)
        ev.update(intervals=[[(NOW + timedelta(minutes=15)).isoformat(), (NOW + timedelta(minutes=25)).isoformat()]],
                  alt_intervals=[])
        data["drivebc.events"]["records"] = [e for e in data["drivebc.events"]["records"] if e["id"] != CLOSURE] + [ev]
        for s in data["drivebc.stations"]["records"]:
            s["reported_at"] = (NOW - timedelta(minutes=50)).isoformat()
        return data, meta

    def server_at(self, t):
        store._match_cache.clear()
        with mock.patch("road_conditions.views._now", return_value=t), \
                mock.patch("road_conditions.store.now_utc", return_value=t):
            html = self.client.get(reverse("road_conditions_index")).content.decode()
        v = server_view(html)
        v["banner"] = [_unescape(x) for x in v["banner"]]
        return v

    def test_client_steps_match_the_server_with_the_refresh_failing_and_held(self):
        d = self.driver
        data, meta = self.scenario()
        p = mock.patch.multiple("road_conditions.store", load_feeds=mock.Mock(return_value=(data, meta, [])),
                                wsdot_code=mock.Mock(return_value="x"))
        p.start()
        self.addCleanup(p.stop)
        store._match_cache.clear()
        self.open_page()
        self.until(lambda drv: drv.execute_script("return !!window.rcMap"), "the map")
        ats = d.execute_script("return Array.prototype.map.call(document.querySelectorAll('#rc-body template.rc-step'),"
                               " function (t) { return +t.dataset.at; });")
        self.assertGreaterEqual(len(ats), 5, ats)

        # Select the section the closure will close, expanded, before anything lapses.
        closing = next(k for k, (c, _) in self.server_at(NOW + timedelta(minutes=16))["rows"].items() if c == "closed")
        self.css(f'.rc-seg[data-rc-row="{closing}"] .rc-what').click()
        self.assertEqual(d.execute_script("return window.rcPage.selected();"), closing)

        # The hub stops answering and the viewer is open (which holds the refresh anyway).
        d.execute_script("window.fetch = function () { return Promise.reject(new Error('hub away')); };"
                         "window.rcPage.refresh();")
        cam = self.css(".rc-thumb[data-cam]").get_attribute("data-cam")
        d.execute_script("window.rcPage.openCam(arguments[0]);", cam)
        self.until(lambda drv: self.css("#rc-viewer").is_displayed(), "the viewer")

        seen = set()
        for at in ats:
            d.execute_script("window.rcExpire(arguments[0]);", at)
            got = d.execute_script(BROWSER_VIEW)
            want = self.server_at(datetime.fromtimestamp(at / 1000, timezone.utc))
            with self.subTest(at=at):
                self.assertEqual(got["banner"], want["banner"])
                self.assertEqual(got["rows"], want["rows"])
                self.assertEqual(got["map"], want["map"], "each map line agrees with its row")
                self.assertEqual(json.loads(got["marks"]), json.loads(want["marks"]))
            seen.add(got["banner"][0])
            seen.update(c for c, _ in got["rows"].values())
            # A step never loses the user's selection or collapses the row.
            self.assertEqual(d.execute_script("return window.rcPage.selected();"), closing)
            self.assertEqual(self.css(f'.rc-seg[data-rc-row="{closing}"]').get_attribute("class").split().count("rc-sel"), 1)
            self.assertEqual(self.css(f'.rc-seg[data-rc-row="{closing}"] .rc-what').get_attribute("aria-expanded"), "true")
        self.assertTrue({"closed", "unknown", "open"} <= seen, f"the scenario passes through every state: {seen}")
        self.assertTrue(self.css("#rc-viewer").is_displayed(), "steps don't wait for the viewer to close")
