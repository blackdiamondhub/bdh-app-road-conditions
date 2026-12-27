"""Provider parsers against the recorded feeds (tests/fixtures, captured 2026-12-05)."""
import json
import unittest
from datetime import datetime, timedelta, timezone

from road_conditions.providers import FEEDS, REGIONS, border, drivebc, wsdot
from road_conditions.providers.base import ProviderError, backoff, parse_json, with_query

from . import helpers as H

NOW = H.CAPTURED


class Open511Tests(unittest.TestCase):
    def setUp(self):
        self.body = H.load("open511_events.json")
        self.events = {e["id"]: e for e in drivebc.parse_events([self.body["events"]], None, NOW)["records"]}

    def test_parses_every_event(self):
        self.assertGreater(len(self.events), 100)
        for ev in self.events.values():
            self.assertTrue(ev["id"].startswith("drivebc:"))
            self.assertIn(ev["severity"], ("MINOR", "MODERATE", "MAJOR", "UNKNOWN"))
            self.assertIn(ev["direction"], ("N", "S", "E", "W", "B"))

    def test_naive_intervals_are_utc(self):
        # RIDE-109100's prose says "Starting 7:00 AM PCT" (UTC-7); its interval says 14:00.
        ev = self.events["drivebc:RIDE-109100"]
        self.assertEqual(ev["intervals"][0][0], "2026-11-27T14:00:00+00:00")
        self.assertIs(drivebc.NAIVE_INTERVAL_ZONE, timezone.utc)
        # The Open511-contract reading (America/Vancouver) is kept alongside.
        self.assertEqual(ev["alt_intervals"][0][0], "2026-11-27T21:00:00+00:00")

    def _ev(self, *intervals, tz=None):
        raw = dict(self.body["events"][0], id="drivebc.ca/T-1",
                   schedule={"intervals": list(intervals)})
        if tz:
            raw["timezone"] = tz
        return drivebc.open511_event(raw, NOW)

    def test_naive_interval_is_active_under_either_reading(self):
        # 08:00–12:00 naive: UTC reading 08:00–12:00Z, BC reading (UTC-7) 15:00–19:00Z.
        ev = self._ev("2026-12-06T08:00/2026-12-06T12:00")
        at = lambda h, m=0: datetime(2026, 12, 6, h, m, tzinfo=timezone.utc)  # noqa: E731
        self.assertFalse(drivebc.is_active(ev, at(7, 59)))
        self.assertTrue(drivebc.is_active(ev, at(8)))         # start is inclusive (earliest reading)
        self.assertTrue(drivebc.is_active(ev, at(13)))        # between readings: still active (fail safe)
        self.assertTrue(drivebc.is_active(ev, at(18, 59)))
        self.assertFalse(drivebc.is_active(ev, at(19)))       # end is exclusive (latest reading)
        self.assertEqual(drivebc.starts_later(ev, at(7)), at(8))
        self.assertIsNone(drivebc.starts_later(ev, at(13)))

    def test_offset_intervals_have_one_reading_and_exact_boundaries(self):
        ev = self._ev("2026-12-06T08:00:00-07:00/2026-12-06T12:00:00-07:00")
        self.assertEqual(ev["alt_intervals"], [])
        start, end = datetime(2026, 12, 6, 15, tzinfo=timezone.utc), datetime(2026, 12, 6, 19, tzinfo=timezone.utc)
        self.assertTrue(drivebc.is_active(ev, start))
        self.assertFalse(drivebc.is_active(ev, end))
        self.assertTrue(drivebc.is_active(ev, end - timedelta(seconds=1)))

    def test_bc_permanent_utc7_across_the_2026_change(self):
        # Before and after 1 Nov 2026 the BC reading is UTC-7 (no fall-back to PST).
        for day in ("2026-10-31", "2026-11-02", "2027-03-15", "2027-07-01"):
            ev = self._ev(f"{day}T10:00/{day}T11:00")
            self.assertEqual(ev["alt_intervals"][0][0], f"{day}T17:00:00+00:00", day)

    def test_unreadable_schedule_fails_safe(self):
        for ev in (self._ev("2026-13-40T99:00/"), self._ev("nonsense"),
                   self._ev("2026-12-06T08:00/2026-12-06T12:00", tz="Mars/Olympus")):
            self.assertTrue(ev["interval_error"])
            self.assertTrue(drivebc.is_active(ev, NOW))
            self.assertIsNone(drivebc.starts_later(ev, NOW))

    def test_future_event_starts_later(self):
        # Hwy 11 construction in Abbotsford starts Monday 7 December, 7:00 AM.
        ev = self.events["drivebc:RIDE-108700"]
        self.assertFalse(drivebc.is_active(ev, NOW))
        self.assertEqual(drivebc.starts_later(ev, NOW), datetime(2026, 12, 7, 14, 0, tzinfo=timezone.utc))

    def test_next_update_from_prose(self):
        ev = self.events["drivebc:RIDE-109453"]
        self.assertEqual(ev["next_update"], "2026-12-05T23:00:00+00:00")
        self.assertEqual(ev["cause"], "Slippery sections")

    def test_page_must_echo_offset(self):
        page = {"events": [], "pagination": {"offset": "500"}}
        with self.assertRaises(ProviderError):
            drivebc.read_page(page, 0)
        with self.assertRaises(ProviderError):
            drivebc.read_page({"events": []}, 0)

    def test_repeated_id_fails(self):
        evs = self.body["events"][:3]
        with self.assertRaises(ProviderError):
            drivebc.parse_events([evs, evs[:1]], None, NOW)

    def test_unreadable_event_on_corridor_fails(self):
        evs = [dict(e) for e in self.body["events"][:20]]
        bad = dict(evs[0])
        bad.pop("roads", None)
        evs[0] = bad
        with self.assertRaises(ProviderError):
            drivebc.parse_events([evs], None, NOW)

    def test_a_record_that_is_not_an_object_fails_the_read(self):
        with self.assertRaises(ProviderError):
            drivebc.parse_events([self.body["events"][:5] + ["junk"]], None, NOW)

    def test_nothing_is_dropped_for_lacking_an_id_or_geometry(self):
        # The class of bug: a record skipped for a missing field can be the closure.
        evs = [dict(e) for e in self.body["events"][:20]]
        noid = dict(evs[0])
        noid.pop("id")
        nogeo = dict(evs[1])
        nogeo.pop("geography")
        nogeo.pop("roads")
        out = drivebc.parse_events([evs[2:] + [noid, nogeo]], None, NOW)["records"]
        self.assertEqual(len(out), 20)
        ids = {e["id"] for e in out}
        self.assertTrue(any(i.startswith("drivebc:noid-") for i in ids))
        kept = [e for e in out if e["geom"] is None]
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["roads"], [])

    def test_missing_lane_state_is_flagged_not_open(self):
        e = dict(self.body["events"][0])
        e["roads"] = [{k: v for k, v in r.items() if k != "state"} for r in e["roads"]]
        ev = drivebc.parse_events([[e]], None, NOW)["records"][0]
        self.assertFalse(ev["closed"])
        self.assertTrue(ev["state_missing"])
        e["roads"] = [dict(r, state="SOMETHING_NEW") for r in e["roads"]]
        self.assertTrue(drivebc.parse_events([[e]], None, NOW)["records"][0]["state_missing"])

    def test_an_event_crossing_the_corridor_with_both_ends_outside_is_kept(self):
        e = dict(self.body["events"][0])
        e["geography"] = {"type": "LineString", "coordinates": [[-121.0, 49.0], [-119.0, 51.0]]}
        bbox = (-120.2, 49.8, -119.8, 50.2)  # the line passes through it; no vertex inside
        self.assertEqual(len(drivebc.parse_events([[e]], bbox, NOW)["records"]), 1)
        e["geography"] = {"type": "LineString", "coordinates": [[-121.0, 49.0], [-121.0, 51.0]]}
        self.assertEqual(drivebc.parse_events([[e]], bbox, NOW)["records"], [])

    def _fake(self, total, clamp=None, end="1008"):
        sample = self.body["events"][0]
        calls = []

        class FakeHttp:
            def fetch(self, key, url, params, ok=(200,)):
                self.params = params
                off, lim = params["offset"], clamp or params["limit"]
                calls.append(off)
                n = max(0, min(lim, total - off))
                if n == 0 and off and end == "1008":
                    return 500, b'{"error": "Error processing OP5 event data", "error_code": 1008}'
                if n == 0 and off and end == "other500":
                    return 500, b'{"error": "boom"}'
                evs = [{**sample, "id": f"drivebc.ca/X-{off + i}"} for i in range(n)]
                return 200, json.dumps({"events": evs, "pagination": {"offset": str(off)}}).encode()

        return FakeHttp(), calls

    def _ctx(self, http, bbox=None):
        return type("C", (), {"http": http, "bbox": bbox, "now": NOW})()

    def test_a_short_page_is_the_end(self):
        http, calls = self._fake(177)
        out = drivebc.fetch_events(self._ctx(http, bbox=(-125, 45, -110, 55)))
        self.assertEqual(calls, [0])
        self.assertEqual(len(out["records"]), 177)
        # Open511 BC answers every bbox query with 500/1008, so the app never sends one.
        self.assertNotIn("bbox", http.params)

    def test_full_pages_keep_paging(self):
        http, calls = self._fake(1100)
        out = drivebc.fetch_events(self._ctx(http))
        self.assertEqual(calls, [0, 500, 1000])
        self.assertEqual(len(out["records"]), 1100)

    def test_full_page_then_empty_page_ends(self):
        http, calls = self._fake(500, end="empty")
        self.assertEqual(len(drivebc.fetch_events(self._ctx(http))["records"]), 500)
        self.assertEqual(calls, [0, 500])

    def test_1008_is_never_read_as_the_end(self):
        # 1008 is Open511 BC's generic processing error (bbox queries get it too).
        http, _ = self._fake(500, end="1008")
        with self.assertRaises(ProviderError):
            drivebc.fetch_events(self._ctx(http))

    def test_other_500_fails(self):
        http, _ = self._fake(500, end="other500")
        with self.assertRaises(ProviderError):
            drivebc.fetch_events(self._ctx(http))

    def test_an_empty_province_fails(self):
        http, _ = self._fake(0)
        with self.assertRaises(ProviderError):
            drivebc.fetch_events(self._ctx(http))

    def test_page_cap(self):
        http, _ = self._fake(10_000)
        with self.assertRaises(ProviderError):
            drivebc.fetch_events(self._ctx(http))

    def test_every_prose_start_time_agrees_with_utc_intervals(self):
        # Open511 says offsetless intervals are in the jurisdiction's zone (America/Vancouver),
        # but DriveBC writes them in UTC: every event whose prose gives a start time agrees.
        import re
        from datetime import datetime as dt

        checked = 0
        for e in self.body["events"]:
            m = re.search(r"Starting (\d{1,2}):(\d\d) ([AP]M) (PCT|PDT|PST) on \w+ (\w+) (\d+), (\d{4})",
                          e["description"])
            iv = e["schedule"].get("intervals") or []
            if not m or not iv:
                continue
            hour = int(m[1]) % 12 + (12 if m[3] == "PM" else 0)
            local = dt.strptime(f"{m[5]} {m[6]} {m[7]} {hour}:{m[2]}", "%B %d %Y %H:%M")
            offset = -8 if m[4] == "PST" else -7
            ev = self.events["drivebc:" + e["id"].split("/")[-1]]
            self.assertEqual(ev["intervals"][0][0],
                             (local - timedelta(hours=offset)).replace(tzinfo=timezone.utc).isoformat(), e["id"])
            checked += 1
        self.assertGreater(checked, 100)

class DriveBCOtherTests(unittest.TestCase):
    def test_webcams(self):
        cams = drivebc.parse_webcams(H.load("drivebc_webcams.json"), None)["records"]
        self.assertGreater(len(cams), 500)
        for c in cams[:50]:
            self.assertTrue(c["image_url"].startswith("https://www.drivebc.ca/"))

    def test_stations(self):
        st = drivebc.parse_stations(H.load("drivebc_weather_current.json"), None)["records"]
        summit = [s for s in st if "Coquihalla Summit" in s["name"]]
        self.assertTrue(summit)
        self.assertIsNotNone(summit[0]["reported_at"])

    def test_hef(self):
        hef = drivebc.parse_hef(H.load("drivebc_weather_hef.json"))["records"]
        self.assertTrue(hef)
        for h in hef:
            self.assertIsInstance(h["warnings"], list)

    def test_html_is_not_json(self):
        with self.assertRaises(ProviderError):
            parse_json("drivebc.stations", b"<!doctype html><html></html>")


class WsdotTests(unittest.TestCase):
    def test_passes(self):
        passes = {p["name"]: p for p in wsdot.parse_passes(H.load("wsdot_passes.json"))["records"]}
        snoq = next(p for n, p in passes.items() if "Snoqualmie" in n)
        self.assertIsNotNone(snoq["reported_at"])
        self.assertEqual(len(snoq["restrictions"]), 2)

    def test_restriction_levels(self):
        cases = {
            "Pass closed": "closed",
            "Chains required on all vehicles except all wheel drive.": "chains",
            "Traction tires advised.": "advised",
            "Chains required on vehicles over 10,000 GVW.": "commercial",
            "No restrictions": "none",
        }
        for text, level in cases.items():
            self.assertEqual(wsdot.restriction_level(text), level, text)

    def test_winter_surface(self):
        self.assertTrue(wsdot.winter_surface("Compact snow and ice on the roadway"))
        self.assertTrue(wsdot.winter_surface("Slush in places"))
        self.assertFalse(wsdot.winter_surface("Bare and dry"))
        self.assertFalse(wsdot.winter_surface("No snow or ice on the roadway"))

    def test_alerts(self):
        alerts = wsdot.parse_alerts(H.load("wsdot_alerts.json"), None)["records"]
        self.assertTrue(alerts)
        for a in alerts:
            if a.get("info_only"):
                self.assertFalse(a["closed"])

    def test_cameras_only_wsdot_https(self):
        cams = wsdot.parse_cameras(H.load("wsdot_cameras.json"), None)["records"]
        self.assertTrue(cams)
        for c in cams:
            self.assertTrue(c["image_url"].startswith("https://images.wsdot.wa.gov/"), c["image_url"])

    def test_validate_code(self):
        class Resp:
            def __init__(self, status, body=b"[]"):
                self.status = status
                self.body = body

        class FakeHttp:
            def __init__(self, status, body=b"[]"):
                self.status, self.body = status, body

            def get(self, key, url, params=None, **kw):
                if self.status != 200:
                    raise ProviderError(key, f"HTTP {self.status}")
                return self.body

        self.assertTrue(wsdot.validate_code(FakeHttp(200, b'[{"MountainPassId": 11}]'), "x"))
        self.assertFalse(wsdot.validate_code(FakeHttp(200, b"[]"), "x"))
        self.assertFalse(wsdot.validate_code(FakeHttp(200, b"<html>bad</html>"), "x"))
        # Only 401/403 are a verdict on the code; any other status (a bare 400 included) is "no answer".
        for status in (401, 403):
            with self.subTest(status=status):
                self.assertFalse(wsdot.validate_code(FakeHttp(status), "x"))
        for status in (400, 404, 429, 500, 502):
            with self.subTest(status=status), self.assertRaises(ProviderError):
                wsdot.validate_code(FakeHttp(status), "x")
        self.assertEqual(wsdot.REFUSED, wsdot.POLL_REFUSED)   # save and poll agree


class BorderTests(unittest.TestCase):
    def test_cbp_sumas(self):
        recs = {r["crossing"]: r for r in border.parse_cbp(H.load("cbp_bwtnew.json"), NOW)["records"]}
        sumas = recs["sumas"]
        self.assertEqual(sumas["into"], "US")
        # "At 8:00 am PST" on 5 December.
        self.assertEqual(sumas["reported_at"], datetime(2026, 12, 5, 16, 0, tzinfo=timezone.utc).isoformat())

    def test_cbp_time(self):
        t = border.cbp_time("12/5/2026", "At Noon PST", NOW)
        self.assertEqual(t, datetime(2026, 12, 5, 20, 0, tzinfo=timezone.utc))
        t = border.cbp_time("12/5/2026", "At Midnight PST", NOW)
        self.assertEqual(t, datetime(2026, 12, 5, 8, 0, tzinfo=timezone.utc))
        self.assertIsNone(border.cbp_time("12/5/2026", "garbage", NOW))

    def test_cbp_future_time_is_unknown_never_another_day(self):
        # The port's date is used exactly; a time ahead of now is unreadable, not "yesterday".
        self.assertIsNone(border.cbp_time("12/5/2026", "At 11:00 pm PST", NOW))
        self.assertIsNone(border.cbp_time("12/6/2026", "At 8:00 am PST", NOW))
        self.assertEqual(border.cbp_time("12/4/2026", "At 11:00 pm PST", NOW),
                         datetime(2026, 12, 5, 7, 0, tzinfo=timezone.utc))
        # Within the 15-minute clock slack it's accepted as written.
        self.assertEqual(border.cbp_time("12/5/2026", "At 12:50 pm PST", NOW),
                         datetime(2026, 12, 5, 20, 50, tzinfo=timezone.utc))

    def test_cbp_wait_with_a_future_time_shows_no_number(self):
        body = H.load("cbp_bwtnew.json")
        port = next(p for p in body if p.get("port_name") == "Sumas")
        port["passenger_vehicle_lanes"]["standard_lanes"].update(
            update_time="At 11:00 pm PST", delay_minutes="5", operational_status="delay")
        port["date"] = "12/5/2026"
        rec = next(r for r in border.parse_cbp(body, NOW)["records"] if r["crossing"] == "sumas")
        self.assertIsNone(rec["reported_at"])

    # A real early slot: Sumas, 12-07. The 00:03:53 PST read had no time; by 00:08:54 the port said
    # "At 2:00 am PST", and still did at 01:14 (fixture cbp_sumas_early_slot.json, read then).
    def _at(self, h, m, s=0):
        return datetime(2026, 12, 7, 8, 0, tzinfo=timezone.utc) + timedelta(hours=h, minutes=m, seconds=s)

    def _replay(self, polls, previous=None):
        """Feed ``(time, text, wait)`` polls of the real Sumas record through the parser, each with
        the read before it, and return ``(time, record, current)`` for each poll. ``wait`` None is a
        poll with no usable wait ("Update Pending")."""
        from road_conditions import state
        out = []
        for t, text, wait in polls:
            body = H.load("cbp_sumas_early_slot.json")
            body[0]["passenger_vehicle_lanes"]["standard_lanes"].update(
                update_time=text, delay_minutes="" if wait is None else str(wait),
                operational_status="Update Pending" if wait is None else "no delay")
            data = border.parse_cbp(body, t, previous)
            rec = next(r for r in data["records"] if r["crossing"] == "sumas")
            current = state.current(rec["reported_at"], "border.cbp", {"border.cbp": {"checked_at": t}}, t)
            out.append((t, rec, current))
            previous = (t, data)
        return out

    def test_cbp_real_sample_parses_as_an_early_slot(self):
        body = H.load("cbp_sumas_early_slot.json")
        self.assertEqual(body[0]["passenger_vehicle_lanes"]["standard_lanes"]["update_time"], "At 2:00 am PST")
        rec = border.parse_cbp(body, self._at(1, 14), None)["records"][0]
        self.assertEqual(rec["update_text"], "At 2:00 am PST")
        self.assertIsNone(rec["reported_at"])          # first read ever, stated ahead: unknown

    def test_cbp_early_slot_is_as_old_as_the_read_before_it_appeared(self):
        from road_conditions import state
        slot = "At 2:00 am PST"
        polls = self._replay([(self._at(0, 3, 53), "", None), (self._at(0, 8, 54), slot, 0),
                              (self._at(1, 14), slot, 0), (self._at(2, 5), slot, 0),
                              (self._at(0, 3, 53) + state.CBP_STALE + timedelta(minutes=1), slot, 0)])
        anchor = self._at(0, 3, 53).isoformat()
        self.assertEqual([r["reported_at"] for _, r, _ in polls[1:]], [anchor] * 4)
        self.assertEqual([c for _, _, c in polls[1:]], [True, True, True, False])

    def test_cbp_first_read_mid_slot_stays_unknown_after_the_stated_time(self):
        # The app starts at 00:08 with the slot already up: unknown, and still unknown at 02:05.
        slot = "At 2:00 am PST"
        polls = self._replay([(self._at(0, 8, 54), slot, 0), (self._at(1, 14), slot, 0), (self._at(2, 5), slot, 0)])
        self.assertEqual([r["reported_at"] for _, r, _ in polls], [None, None, None])
        self.assertEqual([c for _, _, c in polls], [False, False, False])

    def test_cbp_poll_without_a_usable_wait_keeps_the_entry_age(self):
        slot = "At 2:00 am PST"
        for gap_text in (slot, ""):            # the gap poll keeps the slot's text, or loses it
            with self.subTest(gap_text=gap_text):
                polls = self._replay([(self._at(0, 3, 53), "", None), (self._at(0, 8, 54), slot, 0),
                                      (self._at(1, 0), gap_text, None), (self._at(2, 5), slot, 0),
                                      (self._at(3, 15), slot, 0)])
                self.assertIsNone(polls[2][1]["reported_at"])
                self.assertEqual(polls[3][1]["reported_at"], self._at(0, 3, 53).isoformat())
                self.assertTrue(polls[3][2])
                # 03:15 is past the 00:03:53 entry's limit: never re-read as a fresh 02:00 entry.
                self.assertEqual(polls[4][1]["reported_at"], self._at(0, 3, 53).isoformat())
                self.assertFalse(polls[4][2])

    def test_cbp_unchanged_entry_never_gets_newer_when_the_date_rolls_over(self):
        # "At 9:00 pm PST" entered on 12-06 stays up past midnight; the port's date moves to 12-07.
        nine = datetime(2026, 12, 7, 5, 0, tzinfo=timezone.utc)
        prev = (self._at(0, -5), {"records": [{"id": "cbp:sumas", "update_text": "At 9:00 pm PST",
                                               "anchored": True, "anchor": nine.isoformat()}]})
        polls = self._replay([(self._at(0, 3), "At 9:00 pm PST", 0)], previous=prev)
        self.assertEqual(polls[0][1]["reported_at"], nine.isoformat())
        self.assertFalse(polls[0][2])

    def test_cbp_new_entry_on_time_uses_its_stated_time(self):
        polls = self._replay([(self._at(0, 3, 53), "", None), (self._at(1, 10), "At 1:00 am PST", 5)])
        self.assertEqual(polls[1][1]["reported_at"], self._at(1, 0).isoformat())
        self.assertTrue(polls[1][2])

    def test_cbp_time_far_ahead_is_unreadable(self):
        polls = self._replay([(self._at(0, 3, 53), "", None), (self._at(1, 4), "At 5:00 am PST", 0)])
        self.assertIsNone(polls[1][1]["reported_at"])

    def test_cbsa(self):
        recs = {r["crossing"]: r for r in border.parse_cbsa(H.text("cbsa_bwt.csv"), NOW)["records"]}
        sumas = recs["sumas"]
        self.assertEqual(sumas["into"], "CA")
        self.assertEqual(sumas["minutes"], 5)

    def test_cbsa_minutes(self):
        self.assertEqual(border.cbsa_minutes("No Delay"), 0)
        self.assertEqual(border.cbsa_minutes("5 minutes"), 5)
        self.assertEqual(border.cbsa_minutes("1 hour 10 minutes"), 70)
        self.assertIsNone(border.cbsa_minutes("Closed"))
        self.assertIsNone(border.cbsa_minutes("Not applicable"))


class BaseTests(unittest.TestCase):
    def test_bbox_commas_are_literal(self):
        url = with_query("https://api.open511.gov.bc.ca/events", {"bbox": "-1,2,3,4", "format": "json"})
        self.assertIn("bbox=-1,2,3,4", url)

    def test_error_never_carries_url(self):
        err = ProviderError("wsdot.passes", "HTTP 500")
        self.assertNotIn("http", str(err).lower().replace("http 500", ""))

    def test_backoff_bounds(self):
        self.assertLessEqual(backoff(50), timedelta(minutes=30).total_seconds())
        self.assertLessEqual(backoff(1, retry_after=10_000), 15 * 60)

    def test_regions_name_feeds(self):
        for cfg in REGIONS.values():
            for kind in ("events", "cameras", "stations"):
                self.assertIn(cfg[kind], FEEDS)
            for kind in ("forecasts", "passes", "roads"):
                if cfg.get(kind):
                    self.assertIn(cfg[kind], FEEDS)

    def test_regions_carry_every_field(self):
        """Code reads these from REGIONS instead of naming a region, so every region needs all of them."""
        for region, cfg in REGIONS.items():
            with self.subTest(region=region):
                for field in ("name", "country", "provider", "site", "credit", "needs_key", "native_stills"):
                    self.assertIn(field, cfg)
                self.assertIn(cfg["country"], ("CA", "US"))
                if cfg["needs_key"]:
                    self.assertTrue(cfg.get("key_label") and cfg.get("key_word"))
                    self.assertTrue(all(FEEDS[cfg[k]].needs_key == cfg["needs_key"]
                                        for k in ("events", "cameras", "stations")))

    def test_provider_lookups(self):
        from road_conditions.providers import provider_name, region_of_provider, station_feed_of

        self.assertEqual((region_of_provider("drivebc"), region_of_provider("wsdot"), region_of_provider("ab511")),
                         ("BC", "WA", "AB"))
        self.assertIsNone(region_of_provider("cbp"))
        self.assertEqual((provider_name("drivebc"), provider_name("wsdot")), ("DriveBC", "WSDOT"))
        self.assertEqual((station_feed_of("wsdot"), station_feed_of("drivebc"), station_feed_of(None)),
                         ("wsdot.weather", "drivebc.stations", "drivebc.stations"))

    def test_border_names(self):
        from road_conditions.providers import border_name

        self.assertEqual(border_name("BC", "WA"), "BC/WA border")
        self.assertEqual(border_name("WA", "BC"), "BC/WA border")
        self.assertEqual(border_name("WA", None), "End of coverage")
        self.assertEqual(border_name("BC", None), "End of coverage")
        self.assertEqual(border_name("AB", "BC"), "BC/AB border")    # BC first, whichever way
        self.assertEqual(border_name("BC", "AB"), "BC/AB border")
        self.assertEqual(border_name(None, "WA"), "End of coverage")  # entering coverage from outside
        self.assertEqual(border_name("AB", "WA"), "End of coverage")  # no shared edge


class WsdotNameTests(unittest.TestCase):
    def test_camera_short_names(self):
        from road_conditions.providers.wsdot import short_name
        self.assertEqual(short_name("SR 26 at MP 82.9: Washtucna (2)"), ("Washtucna", 82.9))
        self.assertEqual(short_name("I-90 MP 110: I-90 @ I-82 Int"), ("I-90 @ I-82 Int", 110.0))
        self.assertEqual(short_name("Snoqualmie Summit"), ("Snoqualmie Summit", None))

    def test_station_names(self):
        from road_conditions.providers.wsdot import station_name
        self.assertEqual(station_name("Snoqualmie River Bridge on I-90 at mp 37.75 station"), "Snoqualmie River Bridge")
        self.assertEqual(station_name("Rocky Canyon on I-90 at mp 103.10"), "Rocky Canyon")
        self.assertEqual(station_name("S 144th St on SB I-5 at mp 155.32"), "S 144th St")
        self.assertEqual(station_name("SR 9 / SR 547 (Sumas at Front St) at mp 97.50"), "Sumas at Front St")
        self.assertEqual(station_name("US 395 at MP 167.90: Wandermere Rd"), "Wandermere Rd")

    def test_no_fixture_station_keeps_a_milepost(self):
        from .helpers import feed_data
        for s in feed_data()["wsdot.weather"]["records"]:
            with self.subTest(name=s["name"]):
                self.assertNotRegex(s["name"], r"(?i)\bat mp\b|\bMP\s*\d|\bstation$")
