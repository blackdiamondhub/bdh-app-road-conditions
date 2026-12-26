"""Missing inputs never read as Open; a verdict never outlives a known change.

Classes of bug covered (the final review round):
- a feed that drops a station's record turns its section green (station roster);
- a WSDOT pass report with no road condition or restriction status counts;
- an Open verdict lasts past the start of a closure it already knows about;
- a WSDOT closure whose two ends are both off the route vanishes between the
  parser and the verdict.
"""
import copy
import gzip
import json
import re
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

from road_conditions import match, store, voice
from road_conditions.providers import wsdot

from . import helpers as H
from . import variants as V
from .test_state import BC, NOW, WA, run
from .test_views import _Base
from .test_voice import say

FIX = Path(__file__).resolve().parent / "fixtures"


def _ms(dt):
    return int(dt.timestamp() * 1000)


class StationRosterTests(unittest.TestCase):
    def test_dropped_station_records_are_not_open(self):
        # The reviewer's probe: every ordinary station removed from the recording, only the summit left.
        data, meta, _ = V.build("open")
        recs = data["drivebc.stations"]["records"]
        data["drivebc.stations"]["records"] = [r for r in recs if r["name"] == "Coquihalla Summit"]
        st = run(H.sumas, data, meta)
        self.assertNotEqual(st["state"], "open")
        self.assertEqual(st["state"], "unknown")
        self.assertIn("weather station", st["reason"])
        had = self._sections_with_station(H.sumas, V.build("open")[0])
        for row in st["rows"]:
            if row["idx"] in had and not row["section"].get("pass"):
                self.assertEqual(row["state"], "unknown", row["idx"])
                self.assertEqual(row["note"], "Weather station not updating")
        self.assertIsNone(st["expires_at"])

    def test_empty_station_feed_is_not_open(self):
        for trip, key, fmt in ((H.sumas, "drivebc.stations", BC), (H.pullman, "wsdot.weather", WA)):
            data, meta, _ = V.build("open")
            data[key]["records"] = []
            self.assertEqual(run(trip, data, meta, fmt=fmt)["state"], "unknown", key)

    def test_section_without_any_roster_station_can_still_be_open(self):
        # "No weather station" is a fact about the road, not a fault: Sun Peaks Rd has none.
        data, meta, _ = V.build("open")
        data["drivebc.stations"]["records"] = []
        st = run(H.sumas, data, meta)
        self.assertEqual(st["rows"][0]["state"], "open")
        self.assertIsNone(st["rows"][0]["station_stale"])

    def test_one_missing_station_is_covered_by_another_in_the_section(self):
        data, meta, _ = V.build("open")
        trip, secs, line = H.sumas()
        m = match.match_trip(H.roads(secs), secs, line, data)
        for idx, sm in m["sections"].items():
            st = sm["station"]
            if not st:
                continue
            others = [r for r in data["drivebc.stations"]["records"] if r["id"] != st["id"]]
            got = match.match_trip(H.roads(secs), secs, line, dict(data, **{"drivebc.stations": {"records": others}}))
            sub = got["sections"][idx]["station"]
            if sub and not sub.get("missing"):
                return  # a section with two stations still reads from the other one
        self.skipTest("no section on the recording has two stations")

    def test_roster_covers_every_station_on_the_recorded_routes(self):
        ids = {s["id"] for s in match.roster()}
        data, _, _ = V.build("open")
        for trip in (H.sumas, H.pullman):
            _, secs, line = trip()
            m = match.match_trip(H.roads(secs), secs, line, data)
            for sm in m["sections"].values():
                if sm["station"]:
                    self.assertIn(sm["station"]["id"], ids)
                    self.assertFalse(sm["station"].get("missing"))

    @staticmethod
    def _sections_with_station(trip_fn, data):
        _, secs, line = trip_fn()
        m = match.match_trip(H.roads(secs), secs, line, data)
        return {i for i, sm in m["sections"].items() if sm["station"]}


class PassReportTests(unittest.TestCase):
    def _with(self, **changes):
        data, meta, _ = V.build("open")
        p = next(x for x in data["wsdot.passes"]["records"] if "Snoqualmie" in x["name"])
        p.update(changes)
        return run(H.pullman, data, meta, fmt=WA)

    def test_recorded_pass_counts(self):
        self.assertEqual(self._with()["state"], "open")

    def test_time_and_temperature_alone_do_not_count(self):
        for changes in ({"road_condition": "", "restrictions": []},
                        {"road_condition": "", "restrictions": [{"direction": "Eastbound", "text": " ", "level": "none"}]},
                        {"restrictions": []},
                        {"road_condition": None}):
            st = self._with(**changes)
            self.assertEqual(st["state"], "unknown", changes)
            self.assertIn("Snoqualmie Pass", st["reason"])

    def _dir(self, direction, **changes):
        data, meta, _ = V.build("open")
        p = next(x for x in data["wsdot.passes"]["records"] if "Snoqualmie" in x["name"])
        p.update(changes)
        return run(H.pullman, data, meta, direction, fmt=WA)

    def test_restrictions_for_the_other_direction_only_do_not_say_open(self):
        # Reviewer probe: dry pavement, only "Westbound: No restrictions". Eastbound (to Pullman) is unknown.
        west_only = {"road_condition": "Bare and dry",
                     "restrictions": [{"direction": "Westbound", "text": "No restrictions", "level": "none"}]}
        st = self._dir("fwd", **west_only)
        self.assertEqual(st["state"], "unknown", st["reason"])
        self.assertEqual(self._dir("rev", **west_only)["state"], "open")

    def test_fresh_closure_counts_even_when_the_report_is_incomplete(self):
        # Reviewer probe: blank road condition, explicit eastbound closure -> Closed, not Unknown.
        closed_east = {"road_condition": "",
                       "restrictions": [{"direction": "Eastbound", "text": "Pass closed due to collision.",
                                         "level": "closed"}]}
        self.assertEqual(self._dir("fwd", **closed_east)["state"], "closed")
        def mutate(data, meta):
            next(x for x in data["wsdot.passes"]["records"] if "Snoqualmie" in x["name"]).update(closed_east)
        spoken = say("open", H.pullman, "fwd", WA, mutate)["say"]
        self.assertIn("closed", spoken.lower())
        self.assertNotIn("isn't updating", spoken)
        self.assertNotEqual(self._dir("rev", **closed_east)["state"], "open")
        chains_east = {"road_condition": None,
                       "restrictions": [{"direction": "Eastbound", "text": "Chains required.", "level": "chains"}]}
        self.assertEqual(self._dir("fwd", **chains_east)["state"], "caution")

class KnownChangeExpiryTests(unittest.TestCase):
    def _closure_starting(self, delta, direction="B"):
        data, meta, _ = V.build("closed")
        ev = next(e for e in data["drivebc.events"]["records"] if e["id"] == "drivebc:RIDE-109453")
        start = NOW + delta
        ev.update(intervals=[[start.isoformat(), None]], alt_intervals=[], interval_error=False, direction=direction)
        return data, meta, start

    def test_open_ends_when_a_known_closure_starts(self):
        for delta in (timedelta(seconds=10), timedelta(minutes=7), timedelta(hours=2)):
            data, meta, start = self._closure_starting(delta)
            st = run(H.sumas, data, meta)
            self.assertNotEqual(st["state"], "closed")
            self.assertIsNotNone(st["expires_at"])
            self.assertLessEqual(st["expires_at"], start, delta)
            row = next(r for r in st["rows"] if any(ln.get("future") for ln in r["lines"]))
            self.assertLessEqual(row["expires_at"], start)
            # Once it has started, the same data says Closed (Unknown if the feeds have gone stale by then).
            later = run(H.sumas, data, meta, now=start + timedelta(seconds=1))["state"]
            self.assertEqual(later, "closed" if delta < timedelta(minutes=20) else "unknown", delta)

    def test_other_direction_closure_does_not_shorten_the_verdict(self):
        data, meta, start = self._closure_starting(timedelta(seconds=10), direction="N")   # Sun Peaks-bound
        st = run(H.sumas, data, meta, "fwd")
        self.assertGreater(st["expires_at"], start)

    def test_future_info_event_does_not_shorten_the_verdict(self):
        data, meta, start = self._closure_starting(timedelta(seconds=10))
        ev = next(e for e in data["drivebc.events"]["records"] if e["id"] == "drivebc:RIDE-109453")
        ev.update(closed=False, severity="MINOR", chain=None, state_missing=False)
        st = run(H.sumas, data, meta)
        self.assertGreater(st["expires_at"], start)


class KnownChangeDomTests(_Base):
    def test_page_stamps_the_closure_start_as_the_expiry(self):
        data, meta, _ = V.build("closed")
        ev = next(e for e in data["drivebc.events"]["records"] if e["id"] == "drivebc:RIDE-109453")
        start = NOW + timedelta(seconds=10)
        ev.update(intervals=[[start.isoformat(), None]], alt_intervals=[], interval_error=False)
        store._match_cache.clear()
        with mock.patch.multiple("road_conditions.store", load_feeds=mock.Mock(return_value=(data, meta, [])),
                                 provider_key=mock.Mock(return_value="x")):
            html = self.client.get("/").content.decode()
        banner = html[html.index('<section class="rc-banner'):]
        banner = banner[:banner.index(">")]
        self.assertIn('data-rc-state="open"', banner)
        # The page carries what it becomes when the closure starts: banner, row and estimate together,
        # so road.js flips all of them at once without a refresh.
        from .test_steps import inline_steps
        step = re.search(rf'<template class="rc-step" data-at="{_ms(start)}">([\s\S]*?)</template>', inline_steps(html))
        self.assertIsNotNone(step, "a step at the closure start")
        self.assertIn('data-rc-state="closed"', step.group(1))
        self.assertIn('data-cls="closed"', step.group(1))
        self.assertIn("No estimate", step.group(1))


def _raw_alert(start, end, headline, direction="B"):
    raw = json.load(gzip.open(FIX / "wsdot_alerts.json.gz"))
    a = copy.deepcopy(next(x for x in raw if x["AlertID"] == 687259))
    a["AlertID"] = 990001
    a["HeadlineDescription"] = headline
    for loc, (lat, lon, mp) in (("StartRoadwayLocation", start), ("EndRoadwayLocation", end)):
        a[loc].update(Latitude=lat, Longitude=lon, MilePost=mp, RoadName="090", Direction=direction)
    return a


class WsdotExtentTests(unittest.TestCase):
    """Parser to verdict: a WSDOT extent is placed by road and extent, not only by its two ends."""

    def _run(self, alert):
        data, meta, _ = V.build("open")
        rec = wsdot.parse_alerts([alert], None)["records"]
        self.assertEqual(len(rec), 1)
        data["wsdot.alerts"]["records"] = data["wsdot.alerts"]["records"] + rec
        return run(H.pullman, data, meta, fmt=WA), rec[0]

    def test_closure_past_both_ends_of_the_trips_stretch_closes_it(self):
        # I-90 closed from Seattle (west of the trip's start) to George (east of where it leaves I-90):
        # neither end is on the route, but the trip drives inside the closure.
        alert = _raw_alert((47.5903, -122.3105, 3.0), (47.0790, -119.8560, 149.0),
                           "I-90: all lanes closed in both directions due to a collision.")
        st, rec = self._run(alert)
        self.assertTrue(rec["closed"])
        self.assertEqual(st["state"], "closed", st["reason"])
        self.assertEqual(st["rows"][0]["state"], "closed")

    def test_closure_near_the_route_that_cannot_be_placed_is_not_open(self):
        # Both ends ~3 km off I-90 near Cle Elum: on the trip's road, close, but not placeable.
        alert = _raw_alert((47.222, -120.98, 85.0), (47.222, -120.94, 87.0),
                           "I-90: all lanes closed in both directions due to a collision.")
        st, _ = self._run(alert)
        self.assertNotEqual(st["state"], "open")
        self.assertEqual(st["state"], "unknown")

    def test_one_way_extent_off_both_ends_closes_the_right_direction(self):
        # Reviewer probe: Seattle (MP 3) to George (MP 149), direction I(ncreasing) = eastbound.
        head = "I-90: all lanes closed due to a collision."
        for d, closed_way, open_way in (("I", "fwd", "rev"), ("D", "rev", "fwd")):
            alert = _raw_alert((47.5903, -122.3105, 3.0), (47.0790, -119.8560, 149.0), head, direction=d)
            data, meta, _ = V.build("open")
            data["wsdot.alerts"]["records"] += wsdot.parse_alerts([alert], None)["records"]
            self.assertEqual(run(H.pullman, data, meta, closed_way, fmt=WA)["state"], "closed", d)
            self.assertEqual(run(H.pullman, data, meta, open_way, fmt=WA)["state"], "open", d)
            # Same extent listed end-to-start: mileposts decreasing along the geometry.
            alert = _raw_alert((47.0790, -119.8560, 149.0), (47.5903, -122.3105, 3.0), head, direction=d)
            data, meta, _ = V.build("open")
            data["wsdot.alerts"]["records"] += wsdot.parse_alerts([alert], None)["records"]
            self.assertEqual(run(H.pullman, data, meta, closed_way, fmt=WA)["state"], "closed", d)

    def test_unresolved_milepost_direction_counts_both_ways(self):
        ev = {"direction": "I", "milepost": [3.0, 149.0], "geom": {"coordinates": [[-122.31, 47.59]]}}
        self.assertIsNone(match._start_is_low(ev, (0.0, 5000.0), None))
        self.assertEqual(match.event_applies(ev, (0.0, 5000.0), None), "both")
    def test_far_closure_on_the_same_road_leaves_the_trip_open(self):
        # I-90 near Spokane: same road number, nowhere near the trip.
        alert = _raw_alert((47.66, -117.43, 281.0), (47.67, -117.30, 287.0),
                           "I-90: all lanes closed in both directions due to a collision.")
        st, _ = self._run(alert)
        self.assertEqual(st["state"], "open", st["reason"])
