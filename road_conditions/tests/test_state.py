"""The banner and section state machine (exact rules), on real fixtures and labelled variants."""
import unittest
from datetime import timedelta
from zoneinfo import ZoneInfo

from road_conditions import match, state, text

from . import helpers as H
from . import variants as V

BC = text.Fmt(False, ZoneInfo("America/Vancouver"))
WA = text.Fmt(True, ZoneInfo("America/Los_Angeles"))
NOW = H.CAPTURED


def run(trip_fn, data, meta, direction="fwd", fmt=BC, now=NOW, starting=False):
    trip, secs, line = trip_fn()
    m = match.match_trip(H.roads(secs), secs, line, data)
    return state.evaluate(trip, secs, m, meta, direction, now, fmt,
                          H.borders(data) if trip["crossing"] else None, starting=starting)


def variant(name, trip_fn=H.sumas, direction="fwd", fmt=BC, **kw):
    data, meta, _ = V.build(name)
    return run(trip_fn, data, meta, direction, fmt, **kw)


class RecordedTests(unittest.TestCase):
    def test_recorded_sumas_is_open_with_the_slippery_note(self):
        st = variant("open")
        self.assertEqual((st["state"], st["word"]), ("open", "Open all the way"))
        # Rule 50: the sub-line never repeats the headline.
        self.assertRegex(st["reason"], r"^Watch for: slippery sections on the Coquihalla near (Kamloops|Merritt)\.$")
        self.assertEqual([r["state"] for r in st["rows"]], ["open"] * 6)

    def test_rows_follow_the_direction(self):
        fwd, rev = variant("open"), variant("open", direction="rev")
        self.assertEqual([r["idx"] for r in fwd["rows"]], [0, 1, 2, 3, 4, 5])
        self.assertEqual([r["idx"] for r in rev["rows"]], [5, 4, 3, 2, 1, 0])
        self.assertRegex(rev["reason"], r"^Watch for: line painting on Hwy 1 near \w+\.$")

    def test_pullman_rev_lists_the_other_direction_muted(self):
        st = variant("open", H.pullman, "rev", WA)
        self.assertEqual(st["reason"], "No closures or warnings on your route.")
        muted = [ln for r in st["rows"] for ln in r["lines"] if ln["other"]]
        self.assertTrue(muted)
        self.assertTrue(all(ln["text"].startswith("Other direction: ") for ln in muted))


class StateRuleTests(unittest.TestCase):
    def test_closed(self):
        for d in ("fwd", "rev"):
            st = variant("closed", direction=d)
            self.assertEqual(st["state"], "closed")
            # Where first, then what; "Next update" stays in the row (rule 50).
            self.assertRegex(st["reason"], r"^Hwy 5 Coquihalla, \w+ → \w+: closed both ways ")
            self.assertNotIn("Next update", st["reason"])
            row = next(r for r in st["rows"] if r["state"] == "closed")
            self.assertTrue(any("Next update 3:00 PM" in ln["text"] for ln in row["lines"]))

    def test_closed_other_direction_does_not_close_the_banner(self):
        data, meta, _ = V.build("closed")
        ev = next(e for e in data["drivebc.events"]["records"] if e["id"] == "drivebc:RIDE-109453")
        ev["direction"] = "N"  # northbound only: Sun Peaks-bound
        trip, secs, line = H.sumas()
        ev_m = match.match_trip(H.roads(secs), secs, line, data)
        applies = {e["applies"] for s in ev_m["sections"].values() for e in s["events"] if e["id"] == ev["id"]}
        self.assertEqual(applies, {"rev"})
        self.assertNotEqual(run(H.sumas, data, meta, "fwd")["state"], "closed")
        self.assertEqual(run(H.sumas, data, meta, "rev")["state"], "closed")

    def test_caution_from_a_freezing_summit(self):
        st = variant("caution")
        self.assertEqual(st["state"], "caution")
        self.assertRegex(st["reason"], r"^Hwy 5 Coquihalla, \w+ → \w+: road −2°C and snowy at Coquihalla Summit\.$")
        self.assertEqual(st["rows"][3]["state"], "caution")

    def test_stale_station_never_drives_caution(self):
        data, meta, _ = V.build("caution")
        s = next(x for x in data["drivebc.stations"]["records"] if x["name"] == "Coquihalla Summit")
        s["reported_at"] = (NOW - state.DRIVEBC_STATION_STALE - timedelta(minutes=1)).isoformat()
        st = run(H.sumas, data, meta)
        self.assertEqual(st["state"], "unknown")
        self.assertEqual(st["word"], "Not updating")
        self.assertIn("Coquihalla Summit conditions haven’t updated since ", st["reason"])

    def test_stale_events_are_never_open(self):
        for minutes, expected in ((30, "open"), (31, "unknown")):
            data, meta, _ = V.build("open")
            meta["drivebc.events"]["checked_at"] = NOW - timedelta(minutes=minutes)
            st = run(H.sumas, data, meta)
            self.assertEqual(st["state"], expected, minutes)
        self.assertEqual(st["word"], "Not updating")
        self.assertEqual(st["reason"], "Road reports haven’t updated since 1:09 PM. Check DriveBC.ca before you leave.")

    def test_stale_closure_is_unknown_and_shown_as_the_last_report(self):
        data, meta, _ = V.build("closed")
        meta["drivebc.events"]["checked_at"] = NOW - timedelta(minutes=45)
        st = run(H.sumas, data, meta)
        self.assertEqual((st["state"], st["word"]), ("unknown", "Not updating"))
        self.assertIsNone(st["expires_at"])
        last = [ln for r in st["rows"] for ln in r["lines"] if ln["kind"] == "closed"]
        self.assertTrue(last and all(ln["stale"] and ln["text"].startswith("Last report: ") for ln in last))
        self.assertTrue(all(r["state"] != "closed" for r in st["rows"]))

    def test_no_wsdot_code(self):
        st = variant("no_wsdot", H.pullman, fmt=WA)
        self.assertEqual((st["state"], st["word"]), ("unknown", "No road data"))
        self.assertEqual(st["reason"],
                         "Road reports, cameras and pass conditions for Washington aren’t set up on this hub.")
        self.assertTrue(all(r["note"] == "No Washington road data on this hub" for r in st["rows"]))

    def test_checking_then_no_data(self):
        data, meta, _ = V.build("open")
        meta["drivebc.events"]["checked_at"] = None
        self.assertEqual(run(H.sumas, data, meta, starting=True)["state"], "checking")
        st = run(H.sumas, data, meta, starting=False)
        # Road reports down is Unknown, not "No data": the provider covers the trip, the rest still shows.
        self.assertEqual((st["state"], st["word"]), ("unknown", "Unknown"))
        self.assertEqual(st["reason"], "Road reports aren’t available right now. Check DriveBC.ca before you leave.")
        self.assertTrue(all(r["state"] == "unknown" and r["down"] for r in st["rows"]))
        self.assertEqual({r["note"] for r in st["rows"]}, {"Road reports unavailable"})

    def test_road_reports_down_keeps_cameras_and_a_freezing_summit_caution(self):
        data, meta, _ = V.build("caution")
        meta["drivebc.events"]["checked_at"] = None
        st = run(H.sumas, data, meta)
        self.assertEqual(st["state"], "caution")
        self.assertTrue(any(r["state"] == "unknown" and r["down"] for r in st["rows"]))

    def test_future_event_is_info_only(self):
        data, meta, _ = V.build("open")
        ev = next(e for e in data["drivebc.events"]["records"] if e["id"] == "drivebc:RIDE-109453")
        ev.update(closed=True, intervals=[[(NOW + timedelta(hours=5)).isoformat(), None]], alt_intervals=[])
        st = run(H.sumas, data, meta)
        self.assertEqual(st["state"], "open")
        future = [ln for r in st["rows"] for ln in r["lines"] if ln.get("future")]
        self.assertTrue(future)
        self.assertTrue(future[0]["text"].startswith("From 6:40 PM: "), future[0]["text"])

    def test_wsdot_pass_restriction_by_direction(self):
        fwd = variant("pass_chains", H.pullman, "fwd", WA)
        rev = variant("pass_chains", H.pullman, "rev", WA)
        self.assertEqual(fwd["state"], "caution")
        self.assertRegex(fwd["reason"], r"^I-90, [\w ]+ → [\w ]+: traction tires advised over Snoqualmie Pass\.$")
        self.assertEqual(rev["state"], "open")

    def test_wsdot_winter_road_is_caution(self):
        for surface in ("Snow and ice on the roadway", "Slush", "Compact snow"):
            data, meta, _ = V.build("open")
            p = next(x for x in data["wsdot.passes"]["records"] if "Snoqualmie" in x["name"])
            from road_conditions.providers import wsdot

            p.update(road_condition=surface, road_winter=wsdot.winter_surface(surface))
            st = run(H.pullman, data, meta, "fwd", WA)
            self.assertEqual(st["state"], "caution", surface)
            self.assertRegex(st["reason"], r"^I-90, [\w ]+ → [\w ]+: snow or ice on the road at Snoqualmie Pass\.$")

    def test_stale_pass_report_is_unknown(self):
        data, meta, _ = V.build("pass_chains")
        p = next(x for x in data["wsdot.passes"]["records"] if "Snoqualmie" in x["name"])
        p["reported_at"] = (NOW - state.PASS_STALE - timedelta(minutes=1)).isoformat()
        st = run(H.pullman, data, meta, "fwd", WA)
        self.assertEqual(st["state"], "unknown")

    def test_hef_snowfall_warning_respects_its_limit(self):
        for hours, expected in ((13, "caution"), (15, "open")):
            data, meta, _ = V.build("open")
            h = next(x for x in data["drivebc.hef"]["records"] if x["id"] == "drivebc:s0000847")
            h.update(warnings=["Snowfall warning in effect"], issued_at=(NOW - timedelta(hours=hours)).isoformat())
            self.assertEqual(run(H.sumas, data, meta)["state"], expected, hours)

    def test_hef_limit(self):
        self.assertEqual(state.HEF_STALE, timedelta(hours=14))

    def test_unplaced_event_is_unknown(self):
        data, meta, _ = V.build("open")
        trip, secs, line = H.sumas()
        m = match.match_trip(H.roads(secs), secs, line, data)
        m["unplaced"] = [{"id": "drivebc:X"}]
        st = state.evaluate(trip, secs, m, meta, "fwd", NOW, BC, H.borders(data))
        self.assertEqual(st["state"], "unknown")


class FreshnessTests(unittest.TestCase):
    """Every input that decides a verdict has a source time and a limit; past it, never Open/Caution/Closed."""

    def _matched_station(self, data, trip_fn=H.sumas):
        trip, secs, line = trip_fn()
        m = match.match_trip(H.roads(secs), secs, line, data)
        for s in secs:
            st = m["sections"][s["idx"]]["station"]
            if st and not s.get("pass"):
                return next(x for key in ("drivebc.stations", "wsdot.weather")
                            for x in data[key]["records"] if x["id"] == st["id"])
        self.fail("no station matched to a non-pass section")

    def test_section_station_limit_is_its_report_limit(self):
        limit = state.DRIVEBC_STATION_STALE
        for age, expected in ((limit, "open"), (limit + timedelta(minutes=1), "unknown")):
            data, meta, _ = V.build("open")
            self._matched_station(data)["reported_at"] = (NOW - age).isoformat()
            st = run(H.sumas, data, meta)
            self.assertEqual(st["state"], expected, age)
        self.assertEqual(st["word"], "Not updating")
        self.assertIn("weather station hasn’t updated since", st["reason"])

    def test_section_stations_past_their_limit_are_never_open(self):
        data, meta, _ = V.build("open")
        for key in ("drivebc.stations", "wsdot.weather"):
            for s in data[key]["records"]:
                s["reported_at"] = (NOW - state.REPORT_STALE[key] - timedelta(minutes=1)).isoformat()
        for trip_fn, fmt in ((H.sumas, BC), (H.pullman, WA)):
            for d in ("fwd", "rev"):
                self.assertEqual(run(trip_fn, data, meta, d, fmt)["state"], "unknown", (trip_fn.__name__, d))

    def test_future_and_incomplete_station_readings_are_not_fresh(self):
        for change, expected in (({"reported_at": (NOW + timedelta(minutes=4)).isoformat()}, "open"),
                                 ({"reported_at": (NOW + timedelta(minutes=10)).isoformat()}, "unknown"),
                                 ({"air_c": None, "road_c": None}, "unknown")):
            data, meta, _ = V.build("open")
            self._matched_station(data).update(change)
            self.assertEqual(run(H.sumas, data, meta)["state"], expected, change)

    def test_future_or_timestamp_only_pass_report_is_unknown(self):
        for change in ({"reported_at": (NOW + timedelta(hours=1)).isoformat()},
                       {"road_condition": "", "air_c": None, "restrictions": []}):
            data, meta, _ = V.build("pass_chains")
            p = next(x for x in data["wsdot.passes"]["records"] if "Snoqualmie" in x["name"])
            p.update(change)
            self.assertEqual(run(H.pullman, data, meta, "fwd", WA)["state"], "unknown", change)

    def test_future_summit_reading_never_drives_caution(self):
        data, meta, _ = V.build("caution")
        next(x for x in data["drivebc.stations"]["records"] if x["name"] == "Coquihalla Summit")["reported_at"] = \
            (NOW + timedelta(hours=2)).isoformat()
        self.assertEqual(run(H.sumas, data, meta)["state"], "unknown")

    def test_missing_road_state_is_caution(self):
        data, meta, _ = V.build("open")
        ev = next(e for e in data["drivebc.events"]["records"] if e["id"] == "drivebc:RIDE-109453")
        ev.update(state_missing=True, severity="MINOR", closed=False, chain=None)
        self.assertEqual(run(H.sumas, data, meta)["state"], "caution")

    def test_no_verdict_outlives_its_expiry(self):
        """The class test: at ``expires_at`` + 1 s the same data never gives the same decided verdict for free,
        and two hours on (past every limit but the HEF's) nothing is decided at all."""
        cases = [(name, H.sumas, BC, d) for name in ("open", "caution", "closed", "stale_border") for d in ("fwd", "rev")]
        cases += [(name, H.pullman, WA, d) for name in ("open", "pass_chains") for d in ("fwd", "rev")]
        for name, trip_fn, fmt, d in cases:
            data, meta, _ = V.build(name)
            st = run(trip_fn, data, meta, d, fmt)
            if st["state"] not in ("open", "caution", "closed"):
                continue
            self.assertIsNotNone(st["expires_at"], (name, d))
            later = run(trip_fn, data, meta, d, fmt, now=st["expires_at"] + timedelta(seconds=1))
            if later["state"] in ("open", "caution", "closed"):
                self.assertGreater(later["expires_at"], st["expires_at"], (name, d, later["reason"]))
            gone = run(trip_fn, data, meta, d, fmt, now=NOW + timedelta(hours=2))
            self.assertEqual(gone["state"], "unknown", (name, d, gone["reason"]))

    def test_expiry_is_the_earliest_input(self):
        data, meta, _ = V.build("open")
        st = run(H.sumas, data, meta)
        self.assertLessEqual(st["expires_at"], NOW + state.EVENTS_STALE)
        self.assertTrue(all(r["expires_at"] for r in st["rows"]))


class ParserToVerdictTests(unittest.TestCase):
    """Raw feed record → parser → snapshot → match → verdict. A record the parser
    can't fully read must never leave the trip Open."""

    CLOSURE = "RIDE-109453"  # the Coquihalla slippery-sections report, on the route

    def _run(self, mutate, wsdot=False):
        from road_conditions.providers import drivebc

        raw = H.load("open511_events.json")["events"]
        target = next(e for e in raw if e["id"].endswith(self.CLOSURE))
        mutate(target)
        data, meta, _ = V.build("open")
        data["drivebc.events"] = drivebc.parse_events([raw], None, NOW)
        return run(H.sumas, data, meta)

    def test_baseline_is_open(self):
        self.assertEqual(self._run(lambda e: None)["state"], "open")

    def test_closure_without_an_id_still_closes(self):
        def m(e):
            e.pop("id")
            for r in e["roads"]:
                r["state"] = "CLOSED"
        self.assertEqual(self._run(m)["state"], "closed")

    def test_closure_without_geometry_or_roads_is_unknown(self):
        def m(e):
            e.pop("geography")
            e.pop("roads")
            for k in ("severity",):
                e[k] = "MAJOR"
        st = self._run(m)
        self.assertEqual(st["state"], "unknown")
        self.assertIn("couldn’t be placed", st["reason"])

    def test_closure_without_geometry_on_a_trip_road_is_unknown(self):
        def m(e):
            e.pop("geography")
            for r in e["roads"]:
                r["state"] = "CLOSED"
        self.assertEqual(self._run(m)["state"], "unknown")

    def test_missing_lane_state_is_caution_not_open(self):
        def m(e):
            for r in e["roads"]:
                r.pop("state", None)
        self.assertEqual(self._run(m)["state"], "caution")

    def test_wsdot_alert_without_id_or_coordinates_is_never_open(self):
        from road_conditions.providers import wsdot

        raw = H.load("wsdot_alerts.json")
        closure = {"EventCategory": "Closure", "Priority": "Highest",
                   "HeadlineDescription": "I-90 is closed in both directions.",
                   "StartRoadwayLocation": {"RoadName": "090", "Direction": "Both"},
                   "EndRoadwayLocation": {"RoadName": "090"}}
        data, meta, _ = V.build("open")
        self.assertNotEqual(run(H.pullman, data, meta, fmt=WA)["state"], "unknown")
        data["wsdot.alerts"] = wsdot.parse_alerts(raw + [closure], None)
        st = run(H.pullman, data, meta, fmt=WA)
        self.assertEqual(st["state"], "unknown")


class BorderTests(unittest.TestCase):
    def test_into_and_order(self):
        fwd, rev = variant("open"), variant("open", direction="rev")
        self.assertEqual((fwd["border"]["yours"], fwd["border"]["first"]), ("US", False))
        self.assertEqual((rev["border"]["yours"], rev["border"]["first"]), ("CA", True))

    def test_stale_border_shows_no_number(self):
        st = variant("stale_border")
        us = next(w for w in st["border"]["waits"] if w["into"] == "US")
        self.assertFalse(us["fresh"])
        self.assertIsNone(us["minutes"])
        self.assertEqual(us["last_minutes"], 0)
        self.assertEqual(st["state"], "open")  # the border never changes the road state

    def test_border_limit_is_its_report_limit(self):
        data, meta, _ = V.build("open")
        r = next(x for x in data["border.cbp"]["records"] if x["crossing"] == "sumas")
        for age, fresh in ((state.CBP_STALE, True), (state.CBP_STALE + timedelta(minutes=1), False)):
            r["reported_at"] = (NOW - age).isoformat()
            us = next(w for w in run(H.sumas, data, meta)["border"]["waits"] if w["into"] == "US")
            self.assertEqual(us["fresh"], fresh, age)


class TextTests(unittest.TestCase):
    def test_zone_notes(self):
        self.assertEqual(BC.zone_note(NOW), "Times are UTC-7.")
        self.assertEqual(WA.zone_note(NOW), "Times are PST (UTC-8).")

    def test_units(self):
        self.assertEqual(BC.temp(-2.0), "−2°C")
        self.assertEqual(WA.temp(-2.0), "28°F")
        self.assertEqual(BC.dist(25_400), "25 km")
        self.assertEqual(WA.dist(25_400), "16 mi")
        self.assertEqual(BC.temp_spoken(-1), "minus one degrees")
