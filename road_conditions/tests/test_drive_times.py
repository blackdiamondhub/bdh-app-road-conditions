"""Drive times: OSRM step durations, the calibration, the estimate, the delay parser and the
one-try backfill (route identity, restarts, races, Settings rebuild)."""
from __future__ import annotations

import copy
import json
from types import SimpleNamespace
from unittest import mock
from zoneinfo import ZoneInfo

from django.test import SimpleTestCase, TestCase

from road_conditions import durations as D
from road_conditions import estimate as E
from road_conditions import routing, segments, store, text, worker
from road_conditions.models import Trip

from . import helpers as H

SUMAS_MIN = 210          # Stefan: Sun Peaks → Sumas border is about 3 h 30 min on clean roads
PULLMAN_MIN = 280        # held out: Mercer Island → Pullman, typically about 4 h 40 min
SUN_PEAKS = SimpleNamespace(latitude=50.88, longitude=-119.88, has_coordinates=True, timezone="America/Vancouver")


def sumas_route():
    seed = segments.seed()
    return seed["route"], seed["sections"]


def pullman_route():
    route = segments.route_from_osrm(H.load("osrm_pullman.json"))
    return route, segments.build_sections(route, "Mercer Island", "Pullman")


def _step(resp, i):
    return [s for leg in resp["routes"][0]["legs"] for s in leg["steps"]][i]


class CalibrationTests(SimpleTestCase):
    def test_sumas_reproduces_stefans_reference(self):
        route, sections = sumas_route()
        total = D.calibrated_total(route, sections) / 60
        self.assertAlmostEqual(total, SUMAS_MIN, delta=5)

    def test_pullman_held_out(self):
        route, sections = pullman_route()
        self.assertAlmostEqual(D.calibrated_total(route, sections) / 60, PULLMAN_MIN, delta=10)

    def test_seed_durations_match_the_fixture(self):
        seed, _ = sumas_route()
        fresh = segments.route_from_osrm(H.load("osrm_sumas_via11.json"))
        self.assertEqual(seed["durations"], D.OK)
        self.assertEqual([s["duration"] for s in seed["steps"]], [s["duration"] for s in fresh["steps"]])
        self.assertTrue(D.same_route(seed, fresh))

    def test_sections_split_the_whole_time(self):
        for route, sections in (sumas_route(), pullman_route()):
            parts = D.section_seconds(route, sections)
            self.assertEqual(len(parts), len(sections))
            self.assertTrue(all(p > 0 for p in parts))
            self.assertAlmostEqual(sum(parts), sum(D.step_seconds(route)), delta=1)

    def test_the_slow_bands_are_not_fitted(self):
        bands = {b["name"]: b["factor"] for b in D.calibration()["bands"]}
        self.assertEqual((bands["mid"], bands["slow"]), (1.0, 1.0))
        self.assertLess(bands["fast"], 1.0)

    def test_override_scales_every_section(self):
        route, sections = sumas_route()
        parts = D.section_seconds(route, sections)
        scaled = D.scaled(parts, 3 * 3600)
        self.assertAlmostEqual(sum(scaled), 3 * 3600, delta=1)
        self.assertAlmostEqual(scaled[0] / parts[0], scaled[-1] / parts[-1], places=6)
        self.assertTrue(D.override_ok(3 * 3600, sum(parts)))
        self.assertFalse(D.override_ok(9 * 3600, sum(parts)))
        self.assertFalse(D.override_ok(3600, sum(parts)))


class StepDurationTests(SimpleTestCase):
    """A route is timed only if every step is; the zero arrival steps OSRM adds are ignored."""

    def test_both_recorded_routes_have_zero_arrivals_and_are_timed(self):
        for name in ("osrm_sumas_via11.json", "osrm_pullman.json"):
            resp = H.load(name)
            arrivals = [s for leg in resp["routes"][0]["legs"] for s in leg["steps"] if D.is_arrival(s)]
            self.assertTrue(arrivals, name)
            self.assertEqual(segments.route_from_osrm(resp)["durations"], D.OK, name)

    def test_bad_step_durations_give_no_estimate(self):
        for bad in (float("nan"), 0, -5, None, "12", True, float("inf")):
            for name, i in (("osrm_pullman.json", 3), ("osrm_sumas_via11.json", 10)):
                with self.subTest(bad=bad, name=name):
                    resp = H.load(name)
                    step = _step(resp, i)
                    self.assertGreater(step["distance"], 0)
                    step["duration"] = bad
                    route = segments.route_from_osrm(resp)
                    self.assertEqual(route["durations"], D.INVALID)
                    self.assertIsNone(D.section_seconds(route, pullman_route()[1]))

    def test_missing_duration_key(self):
        resp = H.load("osrm_pullman.json")
        del _step(resp, 5)["duration"]
        self.assertEqual(segments.route_from_osrm(resp)["durations"], D.INVALID)

    def test_a_timed_zero_length_step_keeps_its_time(self):
        resp = H.load("osrm_pullman.json")
        before = sum(s["duration"] for s in segments.route_from_osrm(resp)["steps"])
        step = _step(resp, 4)
        step.update(distance=0, duration=30.0, maneuver=dict(step["maneuver"], type="turn"))
        route = segments.route_from_osrm(resp)
        self.assertEqual(route["durations"], D.OK)
        self.assertAlmostEqual(sum(s["duration"] for s in route["steps"]),
                               before - _step(H.load("osrm_pullman.json"), 4)["duration"] + 30.0, delta=0.5)

    def test_an_arrival_with_time_is_not_ignored(self):
        resp = H.load("osrm_pullman.json")
        last = resp["routes"][0]["legs"][-1]["steps"][-1]
        self.assertTrue(D.is_arrival(last))
        last["duration"] = float("nan")
        self.assertEqual(segments.route_from_osrm(resp)["durations"], D.INVALID)

    def test_old_routes_are_pending(self):
        route, _ = pullman_route()
        old = {k: v for k, v in route.items() if k != "durations"}
        self.assertEqual(D.state(old), D.PENDING)
        self.assertIsNone(D.step_seconds(old))


class SameRouteTests(SimpleTestCase):
    def setUp(self):
        self.route, _ = pullman_route()

    def test_same(self):
        self.assertTrue(D.same_route(self.route, copy.deepcopy(self.route)))

    def test_different_route_of_the_same_length(self):
        other = segments.route_from_osrm(H.load("osrm_sumas_via11.json"))
        other = dict(other, distance=self.route["distance"])
        self.assertFalse(D.same_route(self.route, other))

    def test_moved_geometry_is_rejected(self):
        from road_conditions.geo import decode_polyline, encode_polyline

        pts = decode_polyline(self.route["polyline"])
        mid = len(pts) // 2
        moved = [(lat + (0.01 if mid - 50 < i < mid + 50 else 0), lon) for i, (lat, lon) in enumerate(pts)]
        self.assertFalse(D.same_route(self.route, dict(self.route, polyline=encode_polyline(moved))))

    def test_shifted_step_or_names_or_distance(self):
        r = copy.deepcopy(self.route)
        r["steps"][3]["start"] += 20
        self.assertFalse(D.same_route(self.route, r))
        r = copy.deepcopy(self.route)
        r["steps"][3]["ref"] = "US 2"
        self.assertFalse(D.same_route(self.route, r))
        r = copy.deepcopy(self.route)
        r["distance"] *= 1.01
        self.assertFalse(D.same_route(self.route, r))

    def test_waypoints_must_match(self):
        resp = H.load("osrm_pullman.json")
        wps = D.osrm_waypoints(resp)
        self.assertTrue(D.same_route(self.route, self.route, wps[0], wps[-1], wps))
        self.assertFalse(D.same_route(self.route, self.route, (wps[0][0] + 0.01, wps[0][1]), wps[-1], wps))


class DelayParserTests(SimpleTestCase):
    ACCEPT = {
        "Expect 20 minutes delay.": 20,
        "Expect 2 minutes delay.": 2,
        "Expect 5 minutes delay.": 5,
        "Expect 10 minutes delay": 10,
        "Expect delay of 20 minutes.": 20,
        "Expect delays of up to 10 minutes.": 10,
        "Expect 1-hour delay.": 60,
        "Plan ahead and expect delays of up to 20 minutes in each direction.": 20,
        "Expect delays of up to 15 minutes in both directions.": 15,
        "Paving. Expect 20 minutes delay. Next update at 3 PM.": 20,
    }
    REJECT = (
        "Expect full closures up to 20 minutes for blasting.",
        "Expect random 15 minute delays 6:00 AM - 11:00 PM.",
        "Next update in 30 minutes.",
        "Give 10 minutes notice.",
        "Two of four lanes closed for 20 minutes.",
        "Speed reduction in effect, no other delays or restrictions in place.",
        "Expect 20 minutes delay northbound.",
        "Expect delays.",
        "Expect minor delays.",
        "Expect delays of up to 20 minutes on Hwy 1 and 30 minutes on Hwy 5.",
        "Expect 999 minutes delay.",
    )

    def test_accepted(self):
        for t, minutes in self.ACCEPT.items():
            with self.subTest(t):
                self.assertEqual(E.parse_delay(t)[0], minutes)

    def test_rejected(self):
        for t in self.REJECT:
            with self.subTest(t):
                self.assertIsNone(E.parse_delay(t)[0])

    def test_mentions(self):
        self.assertTrue(E.parse_delay("Expect delays.")[1])
        self.assertTrue(E.parse_delay("Expect minor delays, please reduce speed.")[1])
        self.assertFalse(E.parse_delay("Speed reduction in effect, no other delays or restrictions in place.")[1])
        self.assertFalse(E.parse_delay("Lane closed.")[1])

    def test_every_fixture_delay_sentence_is_accounted_for(self):
        """Each sentence in the captured feeds that gives minutes parses only if listed in ACCEPT."""
        bodies = H.load("open511_events.json")["events"]
        alerts = H.load("wsdot_alerts.json")
        texts = [e.get("description") or "" for e in bodies]
        texts += [(a.get("HeadlineDescription") or "") + "\n" + (a.get("ExtendedDescription") or "")
                  for a in (alerts if isinstance(alerts, list) else [])]
        hits = set()
        for t in texts:
            for s in E._sentences(t):
                if E.parse_delay(s)[0]:
                    hits.add(s.rstrip(".!? "))
        self.assertGreaterEqual(len(hits), 5)
        self.assertLessEqual(hits, {k.rstrip(".") for k in self.ACCEPT})


class RoundingTests(SimpleTestCase):
    def test_parts(self):
        self.assertEqual([E.round_part(m) for m in (0, 0.4, 1, 2.4, 7, 12, 13, 212.6)],
                         [0, 5, 5, 5, 5, 10, 15, 215])

    def test_duration_text(self):
        self.assertEqual(text.duration(210), "3 h 30 min")
        self.assertEqual(text.duration(45), "45 min")
        self.assertEqual(text.duration(240), "4 h")
        self.assertEqual(text.duration_spoken(210), "three hours and thirty minutes")
        self.assertEqual(text.duration_spoken(60), "one hour")
        self.assertEqual(text.duration_spoken(5), "five minutes")


# ── the estimate on hand-built states ──

def _row(idx, state="open", lines=(), as_of=H.CAPTURED, **kw):
    return dict({"idx": idx, "state": state, "lines": list(lines), "as_of": as_of,
                 "closure_sources": {"events": True}, "closure_current": True}, **kw)


def _line(ev, kind="caution", **kw):
    return dict({"kind": kind, "other": False, "id": ev["id"], "event": ev, "text": "x"}, **kw)


def _event(eid, text_="", closed=False, intervals=None):
    return {"id": eid, "text": text_, "closed": closed, "intervals": intervals or [], "alt_intervals": []}


def _wait(minutes, fresh=True, mine=True, into="US"):
    return {"into": into, "minutes": minutes if fresh else None, "fresh": fresh, "mine": mine,
            "reported_at": H.CAPTURED, "expires_at": H.at(60) if fresh else None}


class EstimateTests(SimpleTestCase):
    def setUp(self):
        self.route, self.sections = sumas_route()
        self.trip = {"id": 1, "revision": 1, "route_key": "k", "typical_drive_s": None}

    def ev(self, state="open", rows=None, border=None, **kw):
        rows = rows if rows is not None else [_row(s["idx"]) for s in self.sections]
        return dict({"state": state, "rows": rows, "border": border, "stale_banner": False}, **kw)

    def est(self, ev, trip=None, route=None):
        return E.for_trip(trip or self.trip, route or self.route, self.sections, ev, H.CAPTURED)

    def test_clean_roads_no_border(self):
        e = self.est(self.ev(border={"waits": [_wait(None, fresh=False)]}))
        self.assertTrue(e["ok"])
        self.assertAlmostEqual(e["minutes"], SUMAS_MIN, delta=5)
        self.assertEqual([p["kind"] for p in e["parts"]], ["drive"])
        self.assertIn(E.NOTE_BORDER, e["notes"])
        self.assertEqual(E.headline(e), "About 3 h 30 min")

    def test_fresh_border_wait_for_my_direction_only(self):
        e = self.est(self.ev(border={"waits": [_wait(12), _wait(40, mine=False, into="CA")]}))
        self.assertEqual([(p["kind"], p["min"]) for p in e["parts"]][1:], [("border", 10)])
        self.assertEqual(e["minutes"], sum(p["min"] for p in e["parts"]))
        self.assertNotIn(E.NOTE_BORDER, e["notes"])

    def test_zero_border_wait_adds_nothing(self):
        e = self.est(self.ev(border={"waits": [_wait(0)]}))
        self.assertEqual([p["kind"] for p in e["parts"]], ["drive"])
        self.assertNotIn(E.NOTE_BORDER, e["notes"])

    def test_closed_route_has_no_estimate(self):
        rows = [_row(s["idx"], state="closed" if s["idx"] == 2 else "open") for s in self.sections]
        e = self.est(self.ev(state="closed", rows=rows))
        self.assertFalse(e["ok"])
        self.assertEqual(e["why"], E.WHY_CLOSED)
        self.assertIsNone(e["rows"][2])
        self.assertIsNotNone(e["rows"][0])
        self.assertEqual(E.headline(e), "No estimate")

    def test_untimed_route(self):
        untimed = dict(self.route, durations=D.PENDING)
        e = self.est(self.ev(), route=untimed)
        self.assertFalse(e["ok"])
        self.assertEqual(e["why"], E.WHY_UNTIMED)

    def test_posted_delay_is_added_once_and_lapses(self):
        ev1 = _event("e1", "Paving. Expect 20 minutes delay.",
                     intervals=[[H.at(-60).isoformat(), H.at(45).isoformat()]])
        rows = [_row(s["idx"], lines=[_line(ev1)] if s["idx"] in (1, 2) else []) for s in self.sections]
        e = self.est(self.ev(state="caution", rows=rows))
        delays = [p for p in e["parts"] if p["kind"] == "delay"]
        self.assertEqual([p["min"] for p in delays], [20])
        # Ends at the earlier of the event's interval end (45 min) and the feed going stale (30 min).
        self.assertEqual(delays[0]["expires_at"], H.at(30))
        later = E.live(e, H.at(31))
        self.assertEqual(later["minutes"], e["minutes"] - 20)
        self.assertNotIn("delay", [p["kind"] for p in later["parts"]])

    def test_delay_ends_with_its_event(self):
        ev1 = _event("e1", "Expect 20 minutes delay.", intervals=[[H.at(-60).isoformat(), H.at(10).isoformat()]])
        rows = [_row(0, lines=[_line(ev1)])] + [_row(s["idx"]) for s in self.sections[1:]]
        e = self.est(self.ev(state="caution", rows=rows))
        self.assertEqual([p["expires_at"] for p in e["parts"] if p["kind"] == "delay"], [H.at(10)])

    def test_ignored_lines(self):
        ev1 = _event("e1", "Expect 20 minutes delay.")
        lines = [_line(ev1, other=True), _line(_event("e2", "Expect 20 minutes delay."), stale=True),
                 _line(_event("e3", "Expect 20 minutes delay."), future=True, kind="info")]
        rows = [_row(0, lines=lines)] + [_row(s["idx"]) for s in self.sections[1:]]
        e = self.est(self.ev(rows=rows))
        self.assertEqual([p["kind"] for p in e["parts"]], ["drive"])
        self.assertNotIn(E.NOTE_DELAYS, e["notes"])

    def test_caution_without_minutes_says_delays_possible(self):
        rows = [_row(0, state="caution", lines=[_line(_event("e1", "Expect minor delays."))])] + \
               [_row(s["idx"]) for s in self.sections[1:]]
        e = self.est(self.ev(state="caution", rows=rows))
        self.assertIn(E.NOTE_DELAYS, e["notes"])
        self.assertEqual([p["kind"] for p in e["parts"]], ["drive"])
        # A caution line that isn't an event (a pass restriction, a freezing road) is the same.
        rows = [_row(0, state="caution", lines=[{"kind": "caution", "other": False, "id": "p", "text": "x"}])] + \
               [_row(s["idx"]) for s in self.sections[1:]]
        self.assertIn(E.NOTE_DELAYS, self.est(self.ev(state="caution", rows=rows))["notes"])

    def test_known_closure_starting_later_withholds_then(self):
        start = H.at(90)
        ev1 = _event("c1", "", closed=True, intervals=[[start.isoformat(), H.at(200).isoformat()]])
        rows = [_row(0, lines=[_line(ev1, kind="info", future=True)])] + [_row(s["idx"]) for s in self.sections[1:]]
        e = self.est(self.ev(rows=rows))
        self.assertTrue(e["ok"])
        self.assertEqual(e["withhold_at"], start)
        self.assertTrue(E.live(e, H.at(89))["ok"])
        gone = E.live(e, start)
        self.assertFalse(gone["ok"])
        self.assertEqual(gone["why"], E.WHY_CLOSED)

    def test_lapsed_border_wait_is_dropped_and_noted(self):
        e = self.est(self.ev(border={"waits": [_wait(25)]}))
        self.assertEqual(e["minutes"], e["parts"][0]["min"] + 25)
        later = E.live(e, H.at(61))
        self.assertEqual(later["minutes"], e["parts"][0]["min"])
        self.assertIn(E.NOTE_BORDER, later["notes"])

    def test_stale_reports_keep_the_estimate(self):
        rows = [_row(s["idx"], state="stale" if s["idx"] == 0 else "open") for s in self.sections]
        e = self.est(self.ev(state="unknown", rows=rows, stale_banner=True))
        self.assertTrue(e["ok"])
        self.assertIn(E.NOTE_STALE, e["notes"])

    def test_typical_override(self):
        e = self.est(self.ev(), trip=dict(self.trip, typical_drive_s=3 * 3600 + 5 * 60))
        self.assertEqual(e["minutes"], 185)

    def test_total_is_the_sum_of_the_shown_parts(self):
        ev1 = _event("e1", "Expect 7 minutes delay.")
        rows = [_row(0, lines=[_line(ev1)])] + [_row(s["idx"]) for s in self.sections[1:]]
        e = self.est(self.ev(state="caution", rows=rows, border={"waits": [_wait(13)]}))
        self.assertEqual([p["min"] for p in e["parts"]][1:], [15, 5])
        self.assertEqual(e["minutes"], sum(p["min"] for p in e["parts"]))
        self.assertTrue(all(p["min"] % 5 == 0 for p in e["parts"]))

    def test_spoken(self):
        e = self.est(self.ev(border={"waits": [_wait(None, fresh=False)]}))
        s = E.spoken(e)
        self.assertEqual(s, "About three hours and thirty minutes of driving, not counting the border wait, "
                            "which isn't known right now.")
        closed = self.est(self.ev(state="closed"))
        self.assertEqual(E.spoken(closed), E.SPOKEN_CLOSED)
        untimed = self.est(self.ev(), route={k: v for k, v in self.route.items() if k != "durations"})
        self.assertFalse(untimed["ok"])
        self.assertEqual(E.spoken(untimed), "")


# ── the one-try backfill ──

class _DbBase(TestCase):
    def setUp(self):
        store._match_cache.clear()
        store.forget_secret_cache()
        routing.reset()
        for p in (mock.patch("bdh_sdk.location.location", return_value=SUN_PEAKS),
                  mock.patch("bdh_sdk.location.tzinfo", return_value=ZoneInfo("America/Vancouver")),
                  mock.patch("bdh_sdk.units.system", return_value="metric"),
                  mock.patch("road_conditions.worker.refresh_now"),
                  mock.patch("bdh_sdk.secrets.get", return_value="")):
            p.start()
            self.addCleanup(p.stop)
        self.sumas = Trip.objects.get()
        body = H.load("osrm_pullman.json")
        (olon, olat), (dlon, dlat) = body["waypoints"][0]["location"], body["waypoints"][-1]["location"]
        route = segments.route_from_osrm(body)
        untimed = {k: v for k, v in route.items() if k != "durations"}
        untimed["steps"] = [{k: v for k, v in s.items() if k != "duration"} for s in route["steps"]]
        untimed["durations"] = D.PENDING
        self.trip = store.commit_trip(None, 0, {
            "name": "Pullman", "origin_label": "Mercer Island", "origin_lat": round(olat, 5),
            "origin_lon": round(olon, 5), "dest_label": "Pullman", "dest_lat": round(dlat, 5),
            "dest_lon": round(dlon, 5), "crossing": "", "shown_first": False, "position": 1, "route": untimed,
            "sections": segments.build_sections(route, "Mercer Island", "Pullman"), "route_source": "osrm",
            "built_at": H.CAPTURED})

    def osrm(self, answer=None, side_effect=None):
        return mock.patch("road_conditions.routing.route", return_value=answer or H.load("osrm_pullman.json"),
                          side_effect=side_effect)

    def fresh(self):
        return Trip.objects.get(pk=self.trip.pk)


class BackfillTests(_DbBase):
    def test_one_try_fills_the_durations(self):
        with self.osrm() as route:
            self.assertEqual(worker.backfill(None), 1)
        self.assertEqual(route.call_count, 1)
        t = self.fresh()
        self.assertEqual(D.state(t.route), D.OK)
        self.assertEqual(t.revision, self.trip.revision, "no revision bump")
        self.assertEqual(t.backfill_key, t.route_key)
        self.assertAlmostEqual(D.calibrated_total(t.route, t.sections) / 60, PULLMAN_MIN, delta=10)

    def test_no_second_try_across_restarts(self):
        with self.osrm(side_effect=routing.Busy("osrm")) as route:
            worker.backfill(None)
            for _ in range(3):                       # three "restarts": nothing in memory survives
                routing.reset()
                store._match_cache.clear()
                worker.backfill(None)
        self.assertEqual(route.call_count, 1)
        self.assertEqual(D.state(self.fresh().route), D.FAILED)

    def test_crash_between_claim_and_call_spends_the_try(self):
        self.assertTrue(store.claim_backfill(self.trip))
        with self.osrm() as route:
            worker.backfill(None)
        route.assert_not_called()

    def test_two_claimers_only_one_wins(self):
        a, b = Trip.objects.get(pk=self.trip.pk), Trip.objects.get(pk=self.trip.pk)
        self.assertEqual([store.claim_backfill(a), store.claim_backfill(b)], [True, False])

    def test_other_trip_actions_never_grant_a_try(self):
        self.assertTrue(store.claim_backfill(self.trip))
        t = self.fresh()
        with self.osrm() as route:
            store.reorder([(t.pk, t.revision), (self.sumas.pk, self.sumas.revision)])
            worker.backfill(None)
            t = self.fresh()
            store.commit_trip(t.pk, t.revision, {"name": "Renamed"})              # name-only save
            worker.backfill(None)
            t = self.fresh()
            store.commit_trip(t.pk, t.revision, {"shown_first": True})            # becomes the default
            worker.backfill(None)
            s = Trip.objects.get(pk=self.sumas.pk)
            store.commit_trip(s.pk, s.revision, {"shown_first": True})            # the other trip takes it back
            worker.backfill(None)
            other = store.commit_trip(None, 0, dict(self._copy_fields(self.sumas), name="Spare", position=3,
                                                    shown_first=True))
            store.delete_trip(other.pk, Trip.objects.get(pk=other.pk).revision)   # promote-on-delete
            worker.backfill(None)
        route.assert_not_called()
        t = self.fresh()
        self.assertEqual(t.backfill_key, t.route_key)
        self.assertGreater(t.revision, self.trip.revision)

    def _copy_fields(self, trip):
        names = ("origin_label", "origin_lat", "origin_lon", "dest_label", "dest_lat", "dest_lon", "crossing",
                 "route", "sections", "route_source", "built_at")
        return {n: getattr(Trip.objects.get(pk=trip.pk), n) for n in names}

    def test_an_edit_during_the_call_wins(self):
        def edit_then_answer(points, http=None):
            t = self.fresh()
            store.commit_trip(t.pk, t.revision, {"name": "Edited meanwhile"})
            return H.load("osrm_pullman.json")

        with self.osrm(side_effect=edit_then_answer):
            worker.backfill(None)
        t = self.fresh()
        self.assertEqual(t.name, "Edited meanwhile")
        self.assertEqual(D.state(t.route), D.PENDING)      # the stale result wasn't written

    def test_another_route_is_not_borrowed(self):
        with self.osrm(answer=H.load("osrm_sumas_via11.json")):
            worker.backfill(None)
        t = self.fresh()
        self.assertEqual(D.state(t.route), D.FAILED)
        self.assertTrue(all("duration" not in s for s in t.route["steps"]))

    def test_seeded_trip_needs_no_try(self):
        with self.osrm() as route:
            worker.backfill(None)
        self.assertEqual(route.call_count, 1)                # only the Pullman trip
        self.assertEqual(D.state(Trip.objects.get(pk=self.sumas.pk).route), D.OK)

    def test_route_write_sets_identity_and_rearms(self):
        t = self.fresh()
        store.claim_backfill(t)
        t = self.fresh()
        key = t.route_key
        store.commit_trip(t.pk, t.revision, self._copy_fields(t))
        t = self.fresh()
        self.assertEqual(t.route_key, key)                   # same route, same identity
        self.assertIsNone(t.backfill_key)                    # ...but the try is re-armed

    # The class: a try in flight when the admin re-arms (same-route rebuild with OSRM busy) must not
    # store its result over the re-armed state, whichever way the two interleave.
    def _rearm(self):
        t = self.fresh()
        self.assertTrue(store.rearm_backfill(t.pk, t.revision))

    def test_old_try_finishing_after_a_rearm_is_discarded(self):
        a = self.fresh()
        self.assertTrue(store.claim_backfill(a))
        self._rearm()
        self.assertFalse(store.finish_backfill(a, dict(a.route, durations=D.FAILED)))
        t = self.fresh()
        self.assertEqual(D.state(t.route), D.PENDING)
        self.assertIsNone(t.backfill_key)
        self.assertEqual([c.pk for c in store.backfill_candidates() if c.pk == t.pk], [t.pk], "the re-armed try is still there")
        with self.osrm() as route:
            worker.backfill(None)
        self.assertEqual(route.call_count, 1)
        self.assertEqual(D.state(self.fresh().route), D.OK)

    def test_old_try_finishing_after_the_new_claim_is_discarded(self):
        a = self.fresh()
        self.assertTrue(store.claim_backfill(a))
        self._rearm()
        b = self.fresh()
        self.assertTrue(store.claim_backfill(b))
        self.assertFalse(store.claim_backfill(a), "an old claim can't be re-used")
        self.assertFalse(store.finish_backfill(a, dict(a.route, durations=D.FAILED)))
        self.assertEqual(D.state(self.fresh().route), D.PENDING)
        self.assertTrue(store.finish_backfill(b, dict(b.route, durations=D.FAILED)))
        self.assertEqual(D.state(self.fresh().route), D.FAILED)

    def test_rearm_during_the_osrm_call_keeps_its_try(self):
        def rearm_then_fail(points, http=None):
            self._rearm()
            raise routing.Busy("osrm")

        with self.osrm(side_effect=rearm_then_fail) as route:
            worker.backfill(None)
        t = self.fresh()
        self.assertEqual((D.state(t.route), t.backfill_key), (D.PENDING, None))
        with self.osrm() as route:
            worker.backfill(None)
            worker.backfill(None)                            # still one try per re-arm
        self.assertEqual(route.call_count, 1)
        self.assertEqual(D.state(self.fresh().route), D.OK)


class RebuildTests(_DbBase):
    def setUp(self):
        super().setUp()
        p = mock.patch("road_conditions.settings_views.is_admin", return_value=True)
        p.start()
        self.addCleanup(p.stop)
        self.client = H.AppClient()

    def rebuild(self, trip):
        return self.client.post("/settings/rebuild", json.dumps({"trip_id": trip.pk, "revision": trip.revision}),
                                content_type="application/json")

    def spend_with_busy(self):
        with self.osrm(side_effect=routing.Busy("osrm")):
            worker.backfill(None)
        t = self.fresh()
        self.assertEqual((D.state(t.route), t.backfill_key), (D.FAILED, t.route_key))
        return t

    def test_rebuild_with_service_busy_rearms_exactly_one_try_for_the_same_route(self):
        t = self.spend_with_busy()
        key = t.route_key
        with mock.patch("road_conditions.routing._take", side_effect=routing.Busy("osrm")):
            resp = self.rebuild(t)
        self.assertEqual(resp.status_code, 429)
        t = self.fresh()
        self.assertEqual(t.route_key, key)
        self.assertIsNone(t.backfill_key)
        with self.osrm() as route:
            worker.backfill(None)
            worker.backfill(None)
        self.assertEqual(route.call_count, 1)
        self.assertEqual(D.state(self.fresh().route), D.OK)

    def test_rebuild_that_reaches_osrm_saves_a_timed_route(self):
        t = self.spend_with_busy()
        with self.osrm() as route:
            resp = self.rebuild(t)
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(route.call_count, 1)
        t2 = self.fresh()
        self.assertEqual(D.state(t2.route), D.OK)
        self.assertEqual(t2.route_key, t.route_key)          # identical route...
        self.assertIsNone(t2.backfill_key)                   # ...and the try re-armed regardless
        self.assertGreater(t2.revision, t.revision)

    def test_stale_rebuild_changes_nothing(self):
        t = self.spend_with_busy()
        resp = self.client.post("/settings/rebuild", json.dumps({"trip_id": t.pk, "revision": t.revision - 1}),
                                content_type="application/json")
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(self.fresh().backfill_key, t.route_key)

    def test_settings_page_offers_the_rebuild(self):
        self.spend_with_busy()
        page = self.client.get(f"/settings/?trip={self.trip.pk}").content.decode()
        self.assertIn("Rebuild the route to get a drive time", page)
        self.assertIn('id="rcs-rebuild"', page)
        page = self.client.get(f"/settings/?trip={self.sumas.pk}").content.decode()
        self.assertIn("About 3 h 30 min of driving", page)
        self.assertNotIn('id="rcs-rebuild"', page)


class TypicalTimeTests(_DbBase):
    def setUp(self):
        super().setUp()
        p = mock.patch("road_conditions.settings_views.is_admin", return_value=True)
        p.start()
        self.addCleanup(p.stop)
        self.client = H.AppClient()

    def save(self, typical, trip=None):
        t = Trip.objects.get(pk=(trip or self.sumas).pk)
        return self.client.post("/settings/save", json.dumps({
            "trip_id": t.pk, "revision": t.revision, "name": t.name, "shown_first": t.shown_first,
            "typical": typical}), content_type="application/json")

    def test_set_and_clear(self):
        self.assertEqual(self.save("3:15").status_code, 200)
        self.assertEqual(Trip.objects.get(pk=self.sumas.pk).typical_drive_s, (3 * 60 + 15) * 60)
        self.assertEqual(self.save("3 h 40").status_code, 200)
        self.assertEqual(Trip.objects.get(pk=self.sumas.pk).typical_drive_s, (3 * 60 + 40) * 60)
        self.assertEqual(self.save("").status_code, 200)
        self.assertIsNone(Trip.objects.get(pk=self.sumas.pk).typical_drive_s)

    def test_bad_values(self):
        for bad in ("abc", "3:75", "0:00", "330", "9:00", "1:00"):
            with self.subTest(bad):
                self.assertEqual(self.save(bad).status_code, 400)
        self.assertIsNone(Trip.objects.get(pk=self.sumas.pk).typical_drive_s)

    def test_untimed_trip_cannot_take_one(self):
        resp = self.save("4:40", trip=self.trip)
        self.assertEqual(resp.status_code, 400)
        self.assertIn("once the route has a drive time", resp.json()["error"])

    def test_page_estimate_uses_it(self):
        self.save("3:00")
        t = Trip.objects.get(pk=self.sumas.pk)
        e = E.for_trip(t, t.route, t.sections, {"state": "open", "rows": [], "border": None,
                                                 "stale_banner": False}, H.CAPTURED)
        self.assertEqual(e["minutes"], 180)

    def test_name_only_save_keeps_it(self):
        self.save("3:15")
        t = Trip.objects.get(pk=self.sumas.pk)
        self.client.post("/settings/save", json.dumps({"trip_id": t.pk, "revision": t.revision, "name": "x",
                                                       "shown_first": True}), content_type="application/json")
        self.assertEqual(Trip.objects.get(pk=self.sumas.pk).typical_drive_s, (3 * 60 + 15) * 60)
