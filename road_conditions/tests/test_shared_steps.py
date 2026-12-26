"""The page's later steps are built once and shared, and the shared copy is always a fresh build.

The class of bug: a page's steps rebuilt for every request. A dense closure day (40 short
windows, ~80 steps, 1.7 MB of markup) measured 13 MiB of Python objects for one render. The steps
are now built once per trip, direction and data, and shared until the first change time passes.
"""
from __future__ import annotations

import copy
import re
from datetime import timedelta
from unittest import mock

from road_conditions import present, store

from . import variants as V
from .test_steps import CLOSURE, NOW, STEP, _event, _ms, _Steps, parse_steps, pieces


def dense():
    """The 40-window closure day of ``test_closure_sources.DenseClosureTests``."""
    data, meta, _ = V.build("open")
    base = _event(V.build("closed")[0])
    data["drivebc.events"]["records"] = [e for e in data["drivebc.events"]["records"] if e["id"] != CLOSURE]
    for i in range(40):
        ev = copy.deepcopy(base)
        s = NOW + timedelta(seconds=2 + i * 6)
        ev.update(id=f"drivebc:SHORT-{i}", intervals=[[s.isoformat(), (s + timedelta(seconds=3)).isoformat()]],
                  alt_intervals=[])
        data["drivebc.events"]["records"].append(ev)
    return data, meta


class SharedStepsTests(_Steps):
    def setUp(self):
        super().setUp()
        present._steps_cache.clear()
        store._match_cache.clear()
        self.data, self.meta = dense()

    def get(self, t, built=None):
        with mock.patch.multiple("road_conditions.store",
                                 load_feeds=mock.Mock(return_value=(self.data, self.meta, [])),
                                 provider_key=mock.Mock(return_value="x"), now_utc=mock.Mock(return_value=t)), \
                mock.patch("road_conditions.views._now", return_value=t), \
                mock.patch("road_conditions.present.steps", wraps=present.steps) as build:
            html = self.client.get("/").content.decode()
        if built is not None:
            self.assertEqual(build.call_count, built)
        return html

    def fresh(self, t):
        present._steps_cache.clear()
        store._match_cache.clear()
        return self.get(t, built=1)

    def test_a_dense_page_sends_each_piece_once_and_stays_small(self):
        """The class of bug: every step carrying its own copy of the same markup (1.6 MB for this
        day, per page, on a wall WebView or a phone on cellular)."""
        html = self.get(NOW, built=1)
        table = pieces(html)
        self.assertEqual(len(table), len(set(table)), "each distinct piece once")
        for _, body in STEP.findall(html):
            self.assertNotIn("<section", body, "a step only names its pieces")
            self.assertNotIn("<article", body)
            self.assertNotIn("<script", body)
        self.assertGreater(len(parse_steps(html)), present.MAX_STEPS, "every closure change is still a step")
        size = len(html.encode())
        print(f"\ndense page: {size} bytes, {len(parse_steps(html))} steps, {len(table)} pieces")
        self.assertLessEqual(size, 200_000)

    def test_every_reference_is_to_a_piece_on_the_page(self):
        html = self.get(NOW, built=1)
        refs = [int(i) for r in re.findall(r'data-ref="([^"]*)"', html) for i in r.split()]
        self.assertTrue(refs)
        self.assertEqual(set(refs), set(range(len(pieces(html)))), "every piece is used, and only those")

    def test_the_steps_are_built_once_and_shared(self):
        first = self.get(NOW, built=1)
        self.assertGreater(len(parse_steps(first)), present.MAX_STEPS)
        again = self.get(NOW + timedelta(seconds=1), built=0)
        self.assertEqual(STEP.findall(first), STEP.findall(again))

    def test_a_shared_render_is_a_fraction_of_a_build(self):
        import tracemalloc

        def peak(t):
            tracemalloc.start()
            try:
                self.get(t)
                return tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()

        built = peak(NOW)
        shared = peak(NOW + timedelta(seconds=1))
        self.assertLess(shared, built / 2, (built, shared))

    def test_the_shared_steps_are_what_a_fresh_build_gives(self):
        for dt in (0, 1, 3, 9, 100, 400):  # before, between and past change times
            t = NOW + timedelta(seconds=dt)
            with self.subTest(t=t.isoformat()):
                cached = self.get(t)
                self.assertEqual(cached, self.fresh(t))

    def test_a_passed_change_time_rebuilds(self):
        self.get(NOW, built=1)
        later = self.get(NOW + timedelta(seconds=3), built=1)  # the first window started at +2 s
        self.assertNotIn(_ms(NOW + timedelta(seconds=2)), [a for a, _ in parse_steps(later)])

    def test_new_data_rebuilds(self):
        self.get(NOW, built=1)
        store._match_cache.clear()
        self.data, self.meta, _ = V.build("open")  # the same feed times, other records
        html = self.get(NOW + timedelta(seconds=1), built=1)
        self.assertNotIn(_ms(NOW + timedelta(seconds=8)), [a for a, _ in parse_steps(html)])
