"""The route map's data: geometry follows the stored route, markers sit where the list says, labels stay text."""
from __future__ import annotations

import json
import math
import re
from unittest import mock

from road_conditions import mapdata, present, store
from road_conditions.geo import haversine

from . import helpers as H
from .test_views import _Base, _load


def _cross_track(p, a, b):
    """Metres from p to segment a-b (local flat projection)."""
    kx = math.cos(math.radians(p[0])) * 111_320
    ax, ay = (a[1] - p[1]) * kx, (a[0] - p[0]) * 111_320
    bx, by = (b[1] - p[1]) * kx, (b[0] - p[0]) * 111_320
    dx, dy = bx - ax, by - ay
    s2 = dx * dx + dy * dy
    t = 0 if s2 == 0 else max(0, min(1, -(ax * dx + ay * dy) / s2))
    return math.hypot(ax + t * dx, ay + t * dy)


class SimplifyTests(_Base):
    def test_keeps_ends_and_stays_within_tolerance(self):
        with _load("open"):
            line = store.line_of(store.trips()[0])
        pts = line.pts
        out = mapdata.simplify(pts, 25)
        self.assertEqual(out[0], pts[0])
        self.assertEqual(out[-1], pts[-1])
        self.assertLess(len(out), len(pts) / 3, "the full route is too heavy to send")
        # Every dropped point is within the tolerance of the kept polyline (checked on a sample).
        kept = list(out)
        for p in pts[::50]:
            d = min(_cross_track(p, a, b) for a, b in zip(kept, kept[1:]))
            self.assertLess(d, 26, p)

    def test_short_lines_untouched(self):
        self.assertEqual(mapdata.simplify([(1, 2), (3, 4)]), [(1, 2), (3, 4)])


class BuildTests(_Base):
    def page(self, variant="open", direction="fwd"):
        with _load(variant):
            t = store.trips()[0]
            return t, present.page(t, store.trips(), direction, H.CAPTURED)

    def test_one_line_per_row_joined_end_to_end(self):
        t, p = self.page()
        m = p["map"]
        self.assertEqual([s["row"] for s in m["secs"]], [str(r["idx"]) for r in sorted(p["rows"], key=lambda r: r["idx"])])
        for a, b in zip(m["secs"], m["secs"][1:]):
            self.assertLess(haversine(*a["line"][-1], *b["line"][0]), 5, "sections meet")
        self.assertTrue(all(len(s["line"]) >= 2 for s in m["secs"]))

    def test_open_route_has_no_status_markers(self):
        _, p = self.page("open")
        self.assertEqual([mk for s in p["map"]["secs"] for mk in s["markers"]], [])

    def test_closure_marker_sits_on_its_section(self):
        _, p = self.page("closed")
        rows = {str(r["idx"]): r for r in p["rows"]}
        closed = [s for s in p["map"]["secs"] if any(mk["kind"] == "closed" for mk in s["markers"])]
        self.assertTrue(closed)
        for s in closed:
            self.assertEqual(rows[s["row"]]["state"], "closed")
            for mk in s["markers"]:
                d = min(haversine(*mk["at"], *q) for q in s["line"])
                self.assertLess(d, 2000, "marker on its own line")

    def test_pass_warning_rides_on_the_pass_marker(self):
        _, p = self.page("caution")
        (ps,) = p["map"]["passes"]
        self.assertEqual(ps["name"], "Coquihalla Summit")
        self.assertEqual(ps["kind"], "caution")
        sec = next(s for s in p["map"]["secs"] if s["row"] == ps["row"])
        self.assertEqual(sec["markers"], [], "no second glyph next to the pass")

    def test_stale_rows_get_one_grey_marker(self):
        _, p = self.page("unknown")
        for s in p["map"]["secs"]:
            row = next(r for r in p["rows"] if str(r["idx"]) == s["row"])
            if row["state"] == "unknown":
                self.assertEqual([mk["kind"] for mk in s["markers"]], ["unknown"])

    def test_border_marker_replaces_the_end_town(self):
        t, p = self.page()
        b = p["map"]["border"]
        crossing = store.crossing(t.crossing)
        self.assertEqual(b["at"], [crossing["lat"], crossing["lon"]])
        names = [x["name"] for x in p["map"]["towns"]]
        self.assertEqual(names[0], "Sun Peaks")
        self.assertNotIn(p["rows"][-1]["to"], names[-1:], "the border marker labels that end")

    def test_cameras_carry_position_and_time(self):
        _, p = self.page()
        cams = [c for s in p["map"]["secs"] for c in s["cams"]]
        self.assertTrue(cams)
        for c in cams:
            self.assertEqual(len(c["at"]), 2)
            self.assertRegex(c["id"], r"^(drivebc|wsdot):[A-Za-z0-9_-]+$")
            self.assertTrue(c["v"])
            self.assertIsInstance(c["t"], int)

    def test_geometry_follows_the_route_not_just_the_trip(self):
        # Same trip id and revision but a different stored polyline: the lines are redrawn.
        mapdata._geometry.cache_clear()
        with _load("open"):
            t = store.trips()[0]
            a = mapdata._geometry(t.pk, t.revision, t.route["polyline"], ((0.0, 5000.0),))
            from road_conditions.geo import decode_polyline, encode_polyline
            pts = decode_polyline(t.route["polyline"])
            moved = encode_polyline([(la + 0.01, lo) for la, lo in pts])
            b = mapdata._geometry(t.pk, t.revision, moved, ((0.0, 5000.0),))
        self.assertNotEqual(a, b)

    def test_labels_are_json_text_not_markup(self):
        # A hostile camera name reaches the page only inside json_script (escaped) and textContent.
        evil = '<img src=x onerror="alert(1)">'
        real = present._camera_view

        def named(cam, *a, **k):
            return dict(real(cam, *a, **k), name=evil)

        with mock.patch("road_conditions.present._camera_view", side_effect=named):
            html = self.get("/")
        self.assertNotIn('<img src=x', html)
        blob = re.search(r'<script id="rc-state" type="application/json">(.*?)</script>', html, re.S).group(1)
        self.assertEqual(json.loads(blob)["secs"][1]["cams"][0]["name"], evil)

    def test_body_fragment_carries_the_map_state(self):
        # The 60 s refresh swaps the body; the new state must come with it.
        html = self.get("/body/")
        self.assertIn('id="rc-state"', html)
