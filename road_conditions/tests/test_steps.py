"""The page's later steps: what it becomes, with no refresh, as each piece of evidence lapses.

The class of bug: one lapse (a station, a feed, a border wait, a scheduled event) changing more than
it should (a still-current closure turning "Not updating"), or the banner, rows, estimate and map
disagreeing after one. Every step is checked against a full server render at that time.
"""
from __future__ import annotations

import copy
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


def _ms(dt):
    return int(dt.timestamp() * 1000)


def _event(data, rid=CLOSURE):
    return next(e for e in data["drivebc.events"]["records"] if e["id"] == rid)


def parse_steps(html):
    """``[(at_ms, {"banner": state|None, "word": str|None, "est": str|None,
    "rows": {idx: (cls, html)}, "stop": html|None, "marks": bool})]``."""
    out = []
    for at, body in STEP.findall(html):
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
    html = re.sub(r'<template class="rc-step"[\s\S]*?</template>', "", html)
    return {idx: cls for cls, idx in re.findall(r'<article class="rc-seg (\w+)" id="rc-row-\d+" data-rc-row="(\d+)"', html)}


def _banner_of(html):
    html = re.sub(r'<template class="rc-step"[\s\S]*?</template>', "", html)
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
        live = re.sub(r'<template class="rc-step"[\s\S]*?</template>', "", html)
        self.assertEqual(delay_badge(live), 30)
        steps = dict(parse_steps(html))
        first = steps[_ms(ends[0])]
        row = next(h for _, h in first["rows"].values() if "rc-dl" in h)
        self.assertEqual(delay_badge(row), 20, "the badge drops the lapsed delay only")
        second = steps[_ms(ends[1])]
        self.assertTrue(second["rows"], "the second end changes the row too")
        self.assertTrue(all(delay_badge(h) is None for _, h in second["rows"].values()))


class StepBudgetTests(_Steps):
    def test_steps_are_capped_and_ordered(self):
        data, meta, _ = V.build("open")
        base = _event(V.build("closed")[0])
        for i in range(present.MAX_STEPS + 20):
            ev = copy.deepcopy(base)
            t = NOW + timedelta(minutes=1 + i % 25, seconds=i)
            ev.update(id=f"drivebc:CAP-{i}", closed=False, severity="MINOR",
                      intervals=[[t.isoformat(), None]], alt_intervals=[])
            data["drivebc.events"]["records"].append(ev)
        ats = [at for at, _ in parse_steps(self.render(data, meta))]
        self.assertLessEqual(len(ats), present.MAX_STEPS)
        self.assertEqual(ats, sorted(ats))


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
