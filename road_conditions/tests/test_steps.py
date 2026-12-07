"""The page's later steps: what it becomes, with no refresh, as each piece of evidence lapses.

The class of bug: one lapse (a station, a feed, a border wait, a scheduled event) changing more than
it should (a still-current closure turning "Not updating"), or the banner, rows, estimate and map
disagreeing after one. Every step is checked against a full server render at that time.
"""
from __future__ import annotations

import copy
import json
import re
from datetime import timedelta
from unittest import mock

from road_conditions import present, store

from . import helpers as H
from . import variants as V
from .test_views import _Base

NOW = H.CAPTURED
CLOSURE = "drivebc:RIDE-109453"
STEP = re.compile(r'<template class="rc-step" data-at="(\d+)">([\s\S]*?)</template>')
PART = re.compile(r'<template class="rc-part"><script type="application/json">([\s\S]*?)</script></template>')
LATER = re.compile(r'<template class="rc-(?:step|part)"[\s\S]*?</template>')   # what the page carries for later


def pieces(html):
    m = PART.search(html)
    return json.loads(m.group(1)) if m else []


def inline_steps(html):
    """The page with each step's part references replaced by the markup they name, so tests read
    what a step shows, not how it is sent. A reference to a piece that isn't there fails."""
    table = pieces(html)

    def put(m):
        kind, attrs, ref = m.groups()
        return f'<div data-part="{kind}"{attrs}>' + "".join(table[int(i)] for i in ref.split()) + "</div>"

    return re.sub(r'<div data-part="(\w+)"([^>]*?) data-ref="([\d ]+)"></div>', put, PART.sub("", html))


def _ms(dt):
    return int(dt.timestamp() * 1000)


def _event(data, rid=CLOSURE):
    return next(e for e in data["drivebc.events"]["records"] if e["id"] == rid)


def parse_steps(html):
    """``[(at_ms, {"banner": state|None, "word": str|None, "est": str|None,
    "rows": {idx: (cls, html)}, "stop": html|None, "marks": bool})]``."""
    out = []
    for at, body in STEP.findall(inline_steps(html)):
        step = {"banner": None, "word": None, "est": None, "rows": {}, "stop": None, "marks": "<script" in body}
        for chunk in re.split(r'(?=<div data-part=)', body):
            m = re.match(r'<div data-part="(\w+)"(?: data-row="(\w+)")?(?: data-cls="(\w+)")?>', chunk)
            if not m:
                continue
            kind, row, cls = m.groups()
            if kind == "banner":
                step["banner"] = re.search(r'data-rc-state="(\w+)"', chunk).group(1)
                step["word"] = re.search(r'data-rc-word="([^"]*)"', chunk).group(1)
                est = re.search(r'class="rc-ev2">([^<]*)<', chunk)
                step["est"] = est.group(1) if est else None
            elif kind == "row":
                step["rows"][row] = (cls, chunk)
            elif kind == "stop":
                step["stop"] = chunk
        out.append((int(at), step))
    return out


def delay_badge(html):
    m = re.search(r'class="rc-dl">\+(\d+) min delay<', html)
    return int(m.group(1)) if m else None


class _Steps(_Base):
    def render(self, data, meta, url="/"):
        store._match_cache.clear()
        with mock.patch.multiple("road_conditions.store", load_feeds=mock.Mock(return_value=(data, meta, [])),
                                 wsdot_code=mock.Mock(return_value="x")):
            return self.client.get(url).content.decode()

    def at(self, data, meta, t, url="/"):
        """A full render of the same data at time ``t`` (what a working refresh would show)."""
        with mock.patch("road_conditions.views._now", return_value=t), \
                mock.patch("road_conditions.store.now_utc", return_value=t):
            return self.render(data, meta, url)

    def first(self, html):
        b = _banner_of(html)
        return {"banner": b[0], "word": b[1], "rows": _row_classes(html)}


def _row_classes(html):
    html = re.sub(r'<template class="rc-(?:step|part)"[\s\S]*?</template>', "", html)
    return {idx: cls for cls, idx in re.findall(r'<article class="rc-seg (\w+)" id="rc-row-\d+" data-rc-row="(\d+)"', html)}


def _banner_of(html):
    html = re.sub(r'<template class="rc-(?:step|part)"[\s\S]*?</template>', "", html)
    b = re.search(r'<section class="rc-banner[\s\S]*?</section>', html).group(0)
    est = re.search(r'class="rc-ev2">([^<]*)<', b)
    return (re.search(r'data-rc-state="(\w+)"', b).group(1), re.search(r'data-rc-word="([^"]*)"', b).group(1),
            est.group(1) if est else None)


class StepAgreementTests(_Steps):
    """Applying the steps in order gives, at each step's time, the server's own full render."""

    def check(self, data, meta, url="/"):
        html = self.render(data, meta, url)
        steps = parse_steps(html)
        state = {"banner": _banner_of(html), "rows": _row_classes(html)}
        from datetime import datetime, timezone
        for at, step in steps:
            # Nothing changes between steps: a second before this one, the page is still the last state.
            before = self.at(copy.deepcopy(data), meta, datetime.fromtimestamp(at / 1000 - 1, timezone.utc), url)
            with self.subTest(before=at):
                self.assertEqual(state["banner"], _banner_of(before))
                self.assertEqual(state["rows"], _row_classes(before))
            if step["banner"]:
                state["banner"] = (step["banner"], step["word"], step["est"])
            for idx, (cls, _) in step["rows"].items():
                state["rows"][idx] = cls
            t = datetime.fromtimestamp(at / 1000, timezone.utc)
            full = self.at(copy.deepcopy(data), meta, t, url)
            with self.subTest(at=t.isoformat()):
                self.assertEqual(state["banner"], _banner_of(full))
                self.assertEqual(state["rows"], _row_classes(full))
        return steps

    def test_every_variant_agrees_with_a_full_render_at_each_step(self):
        for name in ("open", "caution", "closed", "stale_border"):
            with self.subTest(name):
                data, meta, _ = V.build(name)
                steps = self.check(data, meta)
                self.assertTrue(steps, "the feeds age out, so there is at least one step")

    def test_both_directions_agree(self):
        data, meta, _ = V.build("closed")
        self.check(data, meta, "/?dir=rev")


class ClosureSurvivesUnrelatedLapsesTests(_Steps):
    def test_station_expiry_doesnt_touch_a_current_closure(self):
        # Every weather station (including the one in the closed section) ages out at +10 min;
        # the road reports stay fresh to +30 min and the closure has no end.
        data, meta, _ = V.build("closed")
        _event(data).update(intervals=[[(NOW - timedelta(hours=1)).isoformat(), None]], alt_intervals=[])
        for s in data["drivebc.stations"]["records"]:
            s["reported_at"] = (NOW - timedelta(minutes=50)).isoformat()
        html = self.render(data, meta)
        first = self.first(html)
        self.assertEqual(first["banner"], "closed")
        closed_rows = {i for i, c in first["rows"].items() if c == "closed"}
        self.assertTrue(closed_rows)
        lapse = _ms(NOW + timedelta(minutes=10)) + 1
        feed_out = _ms(meta["drivebc.events"]["checked_at"] + timedelta(minutes=30))
        steps = parse_steps(html)
        self.assertIn(lapse, [at for at, _ in steps], "the stations' lapse is a step")
        downgraded = False
        for at, step in steps:
            if at >= feed_out:
                break
            self.assertIn(step["banner"], (None, "closed"), "the banner stays Closed while the closure is current")
            for idx in closed_rows:
                if idx in step["rows"]:
                    self.assertEqual(step["rows"][idx][0], "closed", "the closed row stays Closed")
            downgraded |= any(c == "unknown" for c, _ in step["rows"].values())
        self.assertTrue(downgraded, "other sections whose stations lapsed do go Unknown (mixed sections)")

    def test_scheduled_end_lifts_the_closure_on_time(self):
        data, meta, _ = V.build("closed")
        end = NOW + timedelta(minutes=7)
        _event(data).update(intervals=[[(NOW - timedelta(hours=1)).isoformat(), end.isoformat()]], alt_intervals=[])
        steps = dict(parse_steps(self.render(data, meta)))
        self.assertIn(_ms(end), steps)
        s = steps[_ms(end)]
        self.assertNotEqual(s["banner"], "closed")
        self.assertTrue(s["est"] and s["est"].startswith("About"), "the estimate comes back when it reopens")
        self.assertFalse(any(c == "closed" for c, _ in s["rows"].values()))

    def test_scheduled_start_closes_banner_rows_and_estimate_together(self):
        data, meta, _ = V.build("closed")
        start = NOW + timedelta(minutes=4)
        _event(data).update(intervals=[[start.isoformat(), None]], alt_intervals=[])
        html = self.render(data, meta)
        self.assertEqual(self.first(html)["banner"], "open")
        s = dict(parse_steps(html))[_ms(start)]
        self.assertEqual((s["banner"], s["est"]), ("closed", "No estimate"))
        self.assertIn("closed", [c for c, _ in s["rows"].values()])
        self.assertTrue(s["marks"], "the map's markers change in the same step")


class StaggeredDelayTests(_Steps):
    def test_each_delay_lapses_on_its_own(self):
        data, meta, _ = V.build("open")
        base = _event(V.build("closed")[0])
        ends = (NOW + timedelta(minutes=6), NOW + timedelta(minutes=12))
        for i, (mins, end) in enumerate(zip((10, 20), ends)):
            ev = copy.deepcopy(base)
            ev.update(id=f"drivebc:TEST-{i}", closed=False, severity="MAJOR", direction="B",
                      text=f"Expect delays of up to {mins} minutes.",
                      intervals=[[(NOW - timedelta(hours=1)).isoformat(), end.isoformat()]], alt_intervals=[])
            data["drivebc.events"]["records"].append(ev)
        html = self.render(data, meta)
        live = re.sub(r'<template class="rc-(?:step|part)"[\s\S]*?</template>', "", html)
        self.assertEqual(delay_badge(live), 30)
        steps = dict(parse_steps(html))
        first = steps[_ms(ends[0])]
        row = next(h for _, h in first["rows"].values() if "rc-dl" in h)
        self.assertEqual(delay_badge(row), 20, "the badge drops the lapsed delay only")
        second = steps[_ms(ends[1])]
        self.assertTrue(second["rows"], "the second end changes the row too")
        self.assertTrue(all(delay_badge(h) is None for _, h in second["rows"].values()))


def walk(test, data, meta, url="/"):
    """Apply the page's steps in order and hold it to the safety invariant at each step and a
    second before the next: never less severe than a fresh render (a Closed server is a Closed
    page) and a number on the page only when a fresh render shows the same number. Returns
    ``[(at, page_state, server_state)]`` with states as ``(banner, word, est)``."""
    from datetime import datetime, timezone

    html = test.render(data, meta, url)
    steps = parse_steps(html)
    page = _banner_of(html)
    out = []
    checks = [(at - 1000, None) for at, _ in steps] + [(at, s) for at, s in steps]
    for at, step in sorted(checks, key=lambda x: (x[0], x[1] is not None)):
        if step is not None and step["banner"]:
            page = (step["banner"], step["word"], step["est"])
        t = datetime.fromtimestamp(at / 1000, timezone.utc)
        if t <= NOW:
            continue
        server = _banner_of(test.at(copy.deepcopy(data), meta, t, url))
        with test.subTest(at=t.isoformat(), page=page, server=server):
            if server[0] == "closed":
                test.assertEqual(page[0], "closed", "a closure on the server is a closure on the page")
            if page[2] and page[2].startswith("About"):
                test.assertEqual(page[2], server[2], "a number only when the server has that number")
                test.assertNotEqual(server[0], "closed")
        if step is not None:
            out.append((at, page, server))
    return out


class ClosureFeedLapseTests(_Steps):
    """The class: a closure that disappears only because its feed went stale turning back into a
    drive time. Stale closure evidence is "No estimate", never a number."""

    def test_a_closure_lost_to_staleness_never_brings_back_a_number(self):
        from road_conditions import state

        data, meta, _ = V.build("closed")
        _event(data).update(intervals=[[(NOW - timedelta(hours=1)).isoformat(), None]], alt_intervals=[])
        html = self.render(data, meta)
        self.assertEqual(_banner_of(html)[::2], ("closed", "No estimate"))
        feed_out = _ms(state.lapse(meta["drivebc.events"]["checked_at"], state.EVENTS_STALE))
        seen = walk(self, data, meta)
        self.assertIn(feed_out, [at for at, _, _ in seen], "the feed lapse is a step")
        for at, page, server in seen:
            with self.subTest(at=at):
                self.assertEqual(page[2], "No estimate")
                self.assertEqual(server[2], "No estimate")
                if at >= feed_out:
                    self.assertEqual(page[0], "unknown")
        self.assertIn(present.estimate.WHY_CHECKING, self.at(copy.deepcopy(data), meta,
                                                               NOW + timedelta(minutes=45)))

    def test_a_fresh_render_on_stale_road_reports_has_no_number(self):
        data, meta, _ = V.build("open")
        self.assertTrue(_banner_of(self.render(data, meta))[2].startswith("About"))
        html = self.at(copy.deepcopy(data), meta, meta["drivebc.events"]["checked_at"] + timedelta(minutes=45))
        self.assertEqual(_banner_of(html)[2], "No estimate")
        self.assertIn(present.estimate.WHY_CHECKING, html)


class StepBudgetTests(_Steps):
    def minors(self, data, n, within):
        base = _event(V.build("closed")[0])
        for i in range(n):
            ev = copy.deepcopy(base)
            t = NOW + timedelta(seconds=1 + i * within.total_seconds() / n)
            ev.update(id=f"drivebc:CAP-{i}", closed=False, severity="MINOR",
                      intervals=[[t.isoformat(), None]], alt_intervals=[])
            data["drivebc.events"]["records"].append(ev)

    def test_a_closure_after_many_minor_changes_is_never_left_out(self):
        # The reviewer's case: 65 minor event starts before a closure at +5 min. The cap used to
        # keep the first 64 times, so the frozen page stayed Open with its drive time.
        data, meta, _ = V.build("open")
        self.minors(data, 65, timedelta(minutes=4))
        start = NOW + timedelta(minutes=5)
        clos = copy.deepcopy(_event(V.build("closed")[0]))
        clos.update(intervals=[[start.isoformat(), None]], alt_intervals=[])
        data["drivebc.events"]["records"].append(clos)
        seen = walk(self, data, meta)
        self.assertLessEqual(len(seen), present.MAX_STEPS)
        at_start = dict((at, page) for at, page, _ in seen).get(_ms(start))
        self.assertIsNotNone(at_start, "the closure start is a step")
        self.assertEqual((at_start[0], at_start[2]), ("closed", "No estimate"))
        held = [page for at, page, _ in seen if at < _ms(start) and page[0] == "unknown"]
        self.assertTrue(held, "the skipped minor changes hold the page at Unknown, no number")
        self.assertTrue(all(p[2] == "No estimate" for p in held))

    def test_steps_are_capped_and_ordered(self):
        data, meta, _ = V.build("open")
        self.minors(data, present.MAX_STEPS + 20, timedelta(minutes=25))
        ats = [at for at, _ in parse_steps(self.render(data, meta))]
        self.assertLessEqual(len(ats), present.MAX_STEPS)
        self.assertEqual(ats, sorted(ats))


class BudgetPlanTests(_Steps):
    """``present.budget`` on its own: closure times first, a hold from the first time left out."""

    def t(self, n):
        return NOW + timedelta(minutes=n)

    def test_within_budget_nothing_is_held(self):
        times = [(self.t(i), i % 3 == 0) for i in range(10)]
        self.assertEqual(present.budget(times, 10), [(t, False) for t, _ in times])

    def test_closure_times_are_kept_and_the_rest_held_after_the_cut(self):
        times = [(self.t(i), i in (8, 9)) for i in range(10)]
        plan = present.budget(times, 5)
        # Room for 4 plus the hold: the closures at 8 and 9, then the earliest others (0, 1); the
        # first left out (2) is where the page starts holding.
        self.assertEqual(plan, [(self.t(0), False), (self.t(1), False), (self.t(2), True),
                                (self.t(8), True), (self.t(9), True)])

    def test_closure_times_over_the_limit_are_all_sent(self):
        times = [(self.t(i), True) for i in range(10)]
        self.assertEqual(present.budget(times, 4), [(t, False) for t, _ in times])

    def test_closure_times_over_the_limit_are_kept_and_others_held(self):
        times = [(self.t(i), i < 6) for i in range(9)]
        plan = present.budget(times, 4)
        self.assertEqual([t for t, _ in plan], [self.t(i) for i in range(7)])
        self.assertEqual([h for _, h in plan], [False] * 6 + [True])


class BoundaryTests(_Steps):
    def test_a_reading_stops_counting_exactly_at_its_expiry(self):
        # The class: a step at the limit itself, where the reading still counts, so it changes nothing and the real lapse
        # (a moment later) is never applied on a page whose refresh is failing.
        from road_conditions import state

        for limit in (state.EVENTS_STALE, state.STATION_STALE, state.PASS_STALE, state.BORDER_STALE,
                      state.HEF_STALE):
            end = state.lapse(NOW, limit)
            self.assertTrue(state.fresh(NOW, end - state.TICK, limit))
            self.assertFalse(state.fresh(NOW, end, limit))
