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
        self.assertEqual((st["state"], st["word"]), ("open", "Open"))
        self.assertEqual(st["reason"], "No closures. Slippery sections on the Coquihalla.")
        self.assertEqual([r["state"] for r in st["rows"]], ["open"] * 6)

    def test_rows_follow_the_direction(self):
        fwd, rev = variant("open"), variant("open", direction="rev")
        self.assertEqual([r["idx"] for r in fwd["rows"]], [0, 1, 2, 3, 4, 5])
        self.assertEqual([r["idx"] for r in rev["rows"]], [5, 4, 3, 2, 1, 0])
        self.assertEqual(rev["reason"], "No closures. Line painting on Hwy 1.")

    def test_pullman_rev_lists_the_other_direction_muted(self):
        st = variant("open", H.pullman, "rev", WA)
        self.assertEqual(st["reason"], "No closures or warnings from Pullman to Mercer Island.")
        muted = [ln for r in st["rows"] for ln in r["lines"] if ln["other"]]
        self.assertTrue(muted)
        self.assertTrue(all(ln["text"].startswith("Other direction: ") for ln in muted))


class StateRuleTests(unittest.TestCase):
    def test_closed(self):
        for d in ("fwd", "rev"):
            st = variant("closed", direction=d)
            self.assertEqual(st["state"], "closed")
            self.assertTrue(st["reason"].startswith("The Coquihalla closed both ways"), st["reason"])
            self.assertIn("Next update 3:00 PM", st["reason"])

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
        self.assertEqual(st["reason"], "Road −2°C and snowy at Coquihalla Summit.")
        self.assertEqual(st["rows"][3]["state"], "caution")

    def test_stale_station_never_drives_caution(self):
        data, meta, _ = V.build("caution")
        s = next(x for x in data["drivebc.stations"]["records"] if x["name"] == "Coquihalla Summit")
        s["reported_at"] = (NOW - timedelta(minutes=61)).isoformat()
        st = run(H.sumas, data, meta)
        self.assertEqual(st["state"], "unknown")
        self.assertEqual(st["word"], "Not updating")
        self.assertIn("Coquihalla Summit conditions haven’t updated since 12:39 PM", st["reason"])

    def test_stale_events_are_never_open(self):
        for minutes, expected in ((30, "open"), (31, "unknown")):
            data, meta, _ = V.build("open")
            meta["drivebc.events"]["checked_at"] = NOW - timedelta(minutes=minutes)
            st = run(H.sumas, data, meta)
            self.assertEqual(st["state"], expected, minutes)
        self.assertEqual(st["word"], "Not updating")
        self.assertEqual(st["reason"], "Road reports haven’t updated since 1:09 PM. Check DriveBC.ca before you leave.")

    def test_closure_still_shows_on_stale_data(self):
        data, meta, _ = V.build("closed")
        meta["drivebc.events"]["checked_at"] = NOW - timedelta(minutes=45)
        self.assertEqual(run(H.sumas, data, meta)["state"], "closed")

    def test_no_wsdot_code(self):
        st = variant("no_wsdot", H.pullman, fmt=WA)
        self.assertEqual((st["state"], st["word"]), ("unknown", "No road data"))
        self.assertEqual(st["reason"],
                         "Road reports, cameras and pass conditions for Washington aren’t set up on this hub.")
        self.assertTrue(all(r["note"] == "WSDOT not set up" for r in st["rows"]))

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
        ev.update(closed=True, intervals=[[(NOW + timedelta(hours=5)).isoformat(), None]])
        st = run(H.sumas, data, meta)
        self.assertEqual(st["state"], "open")
        future = [ln for r in st["rows"] for ln in r["lines"] if ln.get("future")]
        self.assertTrue(future)
        self.assertTrue(future[0]["text"].startswith("From 6:40 PM: "), future[0]["text"])

    def test_wsdot_pass_restriction_by_direction(self):
        fwd = variant("pass_chains", H.pullman, "fwd", WA)
        rev = variant("pass_chains", H.pullman, "rev", WA)
        self.assertEqual(fwd["state"], "caution")
        self.assertEqual(fwd["reason"], "Traction tires advised over Snoqualmie Pass.")
        self.assertEqual(rev["state"], "open")

    def test_wsdot_winter_road_is_caution(self):
        for surface in ("Snow and ice on the roadway", "Slush", "Compact snow"):
            data, meta, _ = V.build("open")
            p = next(x for x in data["wsdot.passes"]["records"] if "Snoqualmie" in x["name"])
            from road_conditions.providers import wsdot

            p.update(road_condition=surface, road_winter=wsdot.winter_surface(surface))
            st = run(H.pullman, data, meta, "fwd", WA)
            self.assertEqual(st["state"], "caution", surface)
            self.assertEqual(st["reason"], "Snow or ice on the road at Snoqualmie Pass.")

    def test_stale_pass_report_is_unknown(self):
        data, meta, _ = V.build("pass_chains")
        p = next(x for x in data["wsdot.passes"]["records"] if "Snoqualmie" in x["name"])
        p["reported_at"] = (NOW - timedelta(minutes=91)).isoformat()
        st = run(H.pullman, data, meta, "fwd", WA)
        self.assertEqual(st["state"], "unknown")

    def test_hef_snowfall_warning_respects_its_limit(self):
        for hours, expected in ((12, "caution"), (14, "open")):
            data, meta, _ = V.build("open")
            h = next(x for x in data["drivebc.hef"]["records"] if x["id"] == "drivebc:s0000847")
            h.update(warnings=["Snowfall warning in effect"], issued_at=(NOW - timedelta(hours=hours)).isoformat())
            self.assertEqual(run(H.sumas, data, meta)["state"], expected, hours)

    def test_hef_limit(self):
        # TODO(hef): pin to the measured issue interval + 1 h when the builder.mi capture finishes.
        self.assertEqual(state.HEF_STALE, timedelta(hours=13))

    def test_unplaced_event_is_unknown(self):
        data, meta, _ = V.build("open")
        trip, secs, line = H.sumas()
        m = match.match_trip(H.roads(secs), secs, line, data)
        m["unplaced"] = [{"id": "drivebc:X"}]
        st = state.evaluate(trip, secs, m, meta, "fwd", NOW, BC, H.borders(data))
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

    def test_border_limit_is_60_minutes(self):
        data, meta, _ = V.build("open")
        r = next(x for x in data["border.cbp"]["records"] if x["crossing"] == "sumas")
        for minutes, fresh in ((60, True), (61, False)):
            r["reported_at"] = (NOW - timedelta(minutes=minutes)).isoformat()
            us = next(w for w in run(H.sumas, data, meta)["border"]["waits"] if w["into"] == "US")
            self.assertEqual(us["fresh"], fresh, minutes)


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
