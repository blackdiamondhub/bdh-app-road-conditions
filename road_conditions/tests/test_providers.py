"""Provider parsers against the recorded feeds (tests/fixtures, captured 2026-12-05)."""
import io
import json
import unittest
from datetime import datetime, timedelta, timezone

from road_conditions.providers import FEEDS, REGIONS, border, drivebc, superchargers, wsdot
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

    def test_many_unreadable_off_corridor_fails(self):
        evs = [{"id": f"x{i}"} for i in range(5)] + self.body["events"][:20]
        with self.assertRaises(ProviderError):
            drivebc.parse_events([evs], None, NOW)

    def _fake(self, total, clamp=None, end="1008"):
        sample = self.body["events"][0]
        calls = []

        class FakeHttp:
            def fetch(self, key, url, params, ok=(200,)):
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

    def _ctx(self, http):
        return type("C", (), {"http": http, "bbox": None, "now": NOW})()

    def test_terminal_check_after_the_last_page(self):
        http, calls = self._fake(177)
        out = drivebc.fetch_events(self._ctx(http))
        self.assertEqual(calls, [0, 177])
        self.assertEqual(len(out["records"]), 177)

    def test_clamped_server_keeps_paging(self):
        http, calls = self._fake(250, clamp=100)
        out = drivebc.fetch_events(self._ctx(http))
        self.assertEqual(calls, [0, 100, 200, 250])
        self.assertEqual(len(out["records"]), 250)

    def test_empty_terminal_page_also_ends(self):
        http, calls = self._fake(120, end="empty")
        self.assertEqual(len(drivebc.fetch_events(self._ctx(http))["records"]), 120)

    def test_other_500_fails(self):
        http, _ = self._fake(120, end="other500")
        with self.assertRaises(ProviderError):
            drivebc.fetch_events(self._ctx(http))

    def test_page_cap(self):
        http, _ = self._fake(10_000, clamp=100)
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
        self.assertFalse(wsdot.validate_code(FakeHttp(401), "x"))
        self.assertFalse(wsdot.validate_code(FakeHttp(200, b"<html>bad</html>"), "x"))
        with self.assertRaises(ProviderError):
            wsdot.validate_code(FakeHttp(502), "x")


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
        # Late in the evening the report date can trail: a time 15+ min ahead rolls back one day.
        t = border.cbp_time("12/5/2026", "At 11:00 pm PST", NOW)
        self.assertEqual(t, datetime(2026, 12, 5, 7, 0, tzinfo=timezone.utc))
        self.assertIsNone(border.cbp_time("12/5/2026", "garbage", NOW))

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


class SuperchargerTests(unittest.TestCase):
    def test_parse_bbox(self):
        bbox = (-122.9, 46.3, -116.8, 51.1)
        with open(H.FIX / "supercharge_allSites.json.gz", "rb") as fh:
            import gzip

            sites = superchargers.parse_sites(gzip.GzipFile(fileobj=fh), bbox)["records"]
        self.assertTrue(any("Hope" in s["name"] for s in sites))
        self.assertTrue(all(s["status"] in ("OPEN", "CONSTRUCTION", "CLOSED_TEMP") for s in sites))

    def test_too_few_sites_fails(self):
        body = json.dumps([{"id": 1, "name": "x", "status": "OPEN", "gps": {"latitude": 49, "longitude": -122}}])
        with self.assertRaises(ProviderError):
            superchargers.parse_sites(io.BytesIO(body.encode()), None)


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
