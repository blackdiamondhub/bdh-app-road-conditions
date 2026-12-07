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
    html = re.sub(r'<template class="rc-(?:step|part)"[\s\S]*?</template>', "", html)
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

    def test_a_step_part_that_isnt_on_the_page_holds_it_without_an_estimate(self):
        """Steps point at shared parts (present.Pieces). A reference the page can't resolve (the
        part missing, or an id it never had) holds the page as the server would: no estimate, the
        banner Unknown unless Closed, through every later step, and it asks the server at once. A
        good refresh brings back the server's own render."""
        d = self.driver
        data, meta = self.scenario()
        p = mock.patch.multiple("road_conditions.store", load_feeds=mock.Mock(return_value=(data, meta, [])),
                                wsdot_code=mock.Mock(return_value="x"))
        p.start()
        self.addCleanup(p.stop)
        breakers = {
            # The piece the first step's row names first, gone from the page's list.
            "missing": "var s = document.querySelector('#rc-body template.rc-part').content.querySelector('script');"
                       " var a = JSON.parse(s.textContent); a[+p.dataset.ref.split(' ')[0]] = null;"
                       " s.textContent = JSON.stringify(a);",
            "unknown": "p.setAttribute('data-ref', '99999');",
        }
        for how, js in breakers.items():
            with self.subTest(how=how):
                store._match_cache.clear()
                self.open_page()
                self.until(lambda drv: drv.execute_script("return !!window.rcMap"), "the map")
                self.assertIsNotNone(self.css("#rc-body .rc-banner .rc-est"), "an estimate to start with")
                # Break the first step's row part; its banner part (if any) still resolves.
                d.execute_script(
                    "var t = document.querySelector('#rc-body template.rc-step');"
                    "var p = t.content.querySelector('[data-part=\"row\"][data-ref]');" + js)
                d.execute_script("window.rcFetch = window.fetch; window.rcAsked = 0;"
                                 " window.fetch = function () { window.rcAsked++;"
                                 " return Promise.reject(new Error('hub away')); };")
                ats = d.execute_script("return Array.prototype.map.call("
                                       "document.querySelectorAll('#rc-body template.rc-step'),"
                                       " function (t) { return +t.dataset.at; });")
                for i, at in enumerate(ats):
                    d.execute_script("window.rcExpire(arguments[0]);", at)
                    got = d.execute_script(BROWSER_VIEW)
                    want = self.server_at(datetime.fromtimestamp(at / 1000, timezone.utc))
                    with self.subTest(at=at):
                        self.assertIsNone(got["banner"][2], "no estimate once a step couldn't be applied")
                        self.assertEqual(got["banner"][:2],
                                         want["banner"][:2] if want["banner"][0] == "closed" else ["unknown", "Unknown"])
                    if i == 0:
                        self.assertEqual(d.execute_script("return window.rcAsked;"), 1, "it asks the server at once")
                        self.assertIn("hasn’t been able to update", self.css("#rc-body .rc-banner .rc-r").text)
                # The hub answers again: the page is the server's render (its estimate back if it has one).
                d.execute_script("window.fetch = window.rcFetch;")
                d.execute_script("document.getElementById('rc-list').dataset.old = '1'; window.rcPage.refresh();")
                self.until(lambda drv: drv.execute_script("return !document.getElementById('rc-list').dataset.old;"),
                           "the refresh")
                self.assertEqual(d.execute_script("return document.querySelector('#rc-body .rc-banner').dataset.rcState;"),
                                 server_view(self.client.get(reverse("road_conditions_index")).content.decode())["banner"][0])

    # ── the closure contract under expiry: safety at every step, parity where the page isn't held ──

    def run_frozen(self, data, meta):
        """Open the page on ``data``, stop the hub answering, then walk every time the server's answer
        can change (emitted as a step or not, and a second before each): a closure on the server is a
        closure on the page and the other way round, and the page shows a number only when the
        server shows that number; where the step budget didn't hold the page, it is the server's
        render. Every closure time is a step. Returns the browser banners seen, in order."""
        from road_conditions import present

        d = self.driver
        p = mock.patch.multiple("road_conditions.store", load_feeds=mock.Mock(return_value=(data, meta, [])),
                                wsdot_code=mock.Mock(return_value="x"))
        p.start()
        self.addCleanup(p.stop)
        store._match_cache.clear()
        with mock.patch("road_conditions.store.now_utc", return_value=NOW):
            st = store.trip_state(store.trips()[0], "fwd", NOW)
        kinds = store.change_times(st, NOW, kinds=True)
        ms = lambda t: int(t.timestamp() * 1000)  # noqa: E731
        held = {ms(t) for t, h in present.budget(kinds) if h}
        cut = min(held) if held else None
        self.open_page()
        self.until(lambda drv: drv.execute_script("return !!window.rcMap"), "the map")
        # Stop the page's own clock: its 15 s tick would otherwise apply steps by real elapsed time
        # while this walk (seconds apart, a server render each) is still behind it.
        d.execute_script("var t0 = Date.now(); Date.now = function () { return t0; };")
        d.execute_script("window.fetch = function () { return Promise.reject(new Error('hub away')); };"
                         "window.rcPage.refresh();")
        ats = d.execute_script("return Array.prototype.map.call(document.querySelectorAll('#rc-body template.rc-step'),"
                               " function (t) { return +t.dataset.at; });")
        crit = {ms(t) for t, c in kinds if c}
        self.assertLessEqual(crit, set(ats), "every closure time is a step")
        self.assertLessEqual(len(ats), max(present.MAX_STEPS, len(crit) + 1))
        every = set(ats) | {ms(t) for t, _ in kinds}
        seen = []
        for at in sorted({a - 1000 for a in every} | every):
            if at <= ms(NOW):
                continue
            d.execute_script("window.rcExpire(arguments[0]);", at)
            got = d.execute_script(BROWSER_VIEW)
            want = self.server_at(datetime.fromtimestamp(at / 1000, timezone.utc))
            with self.subTest(at=at, got=got["banner"], want=want["banner"]):
                self.assertEqual(got["banner"][0] == "closed", want["banner"][0] == "closed",
                                 "page and server agree on a closure")
                for k, (cls, _) in got["rows"].items():
                    self.assertEqual(cls == "closed", want["rows"].get(k, [None])[0] == "closed", k)
                if (got["banner"][2] or "").startswith("About"):
                    self.assertEqual(got["banner"][2], want["banner"][2])
                if cut is None or at < cut:
                    self.assertEqual(got["banner"], want["banner"])
                    self.assertEqual(got["rows"], want["rows"])
                    self.assertEqual(got["map"], want["map"])
                else:
                    self.assertEqual(got["banner"][2], "No estimate", "held: no number")
            if at in ats:
                seen.append((at, got["banner"]))
        return seen, cut

    def test_a_closure_lost_to_staleness_stays_without_a_number_in_the_browser(self):
        from road_conditions import state

        data, meta, _ = V.build("closed")
        _event(data).update(intervals=[[(NOW - timedelta(hours=1)).isoformat(), None]], alt_intervals=[])
        seen, cut = self.run_frozen(data, meta)
        self.assertIsNone(cut)
        feed_out = int(state.lapse(meta["drivebc.events"]["checked_at"], state.EVENTS_STALE).timestamp() * 1000)
        self.assertTrue(all(b[2] == "No estimate" for _, b in seen), seen)
        self.assertTrue(any(at >= feed_out and b[0] == "unknown" for at, b in seen), seen)

    def test_a_closure_beyond_the_step_budget_still_closes_the_frozen_page(self):
        data, meta, _ = V.build("open")
        base = _event(V.build("closed")[0])
        for i in range(65):
            ev = copy.deepcopy(base)
            ev.update(id=f"drivebc:CAP-{i}", closed=False, severity="MINOR",
                      intervals=[[(NOW + timedelta(seconds=2 + i * 3)).isoformat(), None]], alt_intervals=[])
            data["drivebc.events"]["records"].append(ev)
        clos = copy.deepcopy(base)
        start = NOW + timedelta(minutes=5)
        clos.update(intervals=[[start.isoformat(), None]], alt_intervals=[])
        data["drivebc.events"]["records"].append(clos)
        seen, cut = self.run_frozen(data, meta)
        self.assertIsNotNone(cut, "the scenario is over budget")
        ms = int(start.timestamp() * 1000)
        self.assertIn(ms, [at for at, _ in seen])
        self.assertEqual(dict(seen)[ms][::2], ["closed", "No estimate"])

    def test_more_closure_changes_than_any_cap_all_reach_the_frozen_page(self):
        # The reviewer's case, made denser: 40 short closures (80 starts and ends plus the feed
        # lapse) where the old cap sent 64 and held the page Unknown past a known closure.
        from road_conditions import present

        data, meta, _ = V.build("open")
        base = _event(V.build("closed")[0])
        data["drivebc.events"]["records"] = [e for e in data["drivebc.events"]["records"] if e["id"] != CLOSURE]
        for i in range(40):
            ev = copy.deepcopy(base)
            s = NOW + timedelta(seconds=2 + i * 6)
            ev.update(id=f"drivebc:SHORT-{i}", intervals=[[s.isoformat(), (s + timedelta(seconds=3)).isoformat()]],
                      alt_intervals=[])
            data["drivebc.events"]["records"].append(ev)
        seen, _ = self.run_frozen(data, meta)
        closed = [at for at, b in seen if b[0] == "closed"]
        self.assertEqual(len(closed), 40, "every closure reached the page")
        self.assertGreater(len(seen), present.MAX_STEPS)
