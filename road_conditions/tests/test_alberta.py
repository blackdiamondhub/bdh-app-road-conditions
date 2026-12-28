"""511 Alberta: the parsers on recorded bodies, the key check, the Sun Peaks → Airdrie trip's
sections, winter road report lines, Travel Not Recommended, voice and the no-key / refused-key pages.

Fixtures: ``ab511_*.json.gz`` recorded 2026-12-26 08:32 PT and trimmed to the Golden–Airdrie
corridor (MANIFEST.json); ``osrm_airdrie.json.gz`` is the OSRM route Sun Peaks → Airdrie.
"""
from __future__ import annotations

import json
import unittest
from datetime import timedelta
from unittest import mock
from zoneinfo import ZoneInfo

import requests

from road_conditions import estimate, match, segments, state, store, text, voice
from road_conditions.models import ProviderCheck
from road_conditions.providers import REGIONS, ProviderError, ab511
from road_conditions.providers.base import KEY_REJECTED, Http

from . import helpers as H
from . import test_views as TV
from . import variants as V

BC = text.Fmt(False, ZoneInfo("America/Vancouver"))
NOW = H.CAPTURED
KEYLIKE = "k3y-SENTINEL-77"


class _Resp:
    def __init__(self, status, body=b""):
        self.status_code, self.body, self.headers = status, body, {}

    def iter_content(self, n):
        yield self.body

    def close(self):
        pass


class _Session:
    def __init__(self, answer):
        self.answer, self.headers, self.calls = answer, {}, []

    def get(self, url, **kw):
        self.calls.append((url, kw))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


# ── parsers ──

class ParserTests(unittest.TestCase):
    def setUp(self):
        self.data = H.ab_feed_data()

    def test_recorded_bodies_parse(self):
        counts = {k: len(v["records"]) for k, v in self.data.items()}
        self.assertGreaterEqual(counts["ab511.events"], 50)
        self.assertGreaterEqual(counts["ab511.winterroads"], 80)
        self.assertGreaterEqual(counts["ab511.cameras"], 200)
        self.assertGreaterEqual(counts["ab511.stations"], 50)

    def test_every_condition_seen_is_known(self):
        kinds = {r["kind"] for r in self.data["ab511.winterroads"]["records"]}
        self.assertNotIn("other", kinds)
        self.assertTrue({"bare_dry", "partly_snow", "closed"} <= kinds, kinds)
        for r in self.data["ab511.winterroads"]["records"]:
            self.assertTrue(r["id"].startswith("ab511:wr:"))
            self.assertTrue(r["lines"] and all(len(pts) >= 2 for pts in r["lines"]))
            self.assertIn(r["visibility"], (None, "good", "fair", "poor"))

    def test_condition_words(self):
        self.assertEqual(ab511.condition_kind("Ptly Cvd Snw"), "partly_snow")
        self.assertEqual(ab511.condition_kind(" cvd  ICE "), "covered_ice")
        self.assertEqual(ab511.condition_kind("Travel Not Recommended"), "not_recommended")
        self.assertEqual(ab511.condition_kind("No Report"), "no_report")
        with self.assertLogs("road_conditions", "INFO"):
            self.assertEqual(ab511.condition_kind("Slushy"), "other")

    def test_times_are_unix_seconds(self):
        self.assertEqual(ab511.unix(1798302750).isoformat(), "2026-12-26T16:32:30+00:00")
        for junk in (None, "", 0, -5, "abc"):
            self.assertIsNone(ab511.unix(junk))

    def test_blank_and_none_polylines_are_skipped(self):
        good = H.load("ab511_winterroads_str.json")[0]
        for blank in (["None", ""], "None", "", None):
            with self.subTest(blank=blank):
                body = json.dumps([dict(good, Id=1, EncodedPolyline=blank), dict(good, Id=2)])
                recs = ab511.parse_winterroads(body, None)["records"]
                self.assertEqual([r["id"] for r in recs], ["ab511:wr:2"])

    def test_the_live_string_shape_parses(self):
        """The live API sends ``EncodedPolyline`` as one string (recorded 2026-12-27 00:55 UTC);
        0.3.0b1 iterated it as a list, decoded nothing and stored an empty, current snapshot."""
        body = H.raw("ab511_winterroads_str.json")
        sent = json.loads(body)
        self.assertTrue(sent and all(isinstance(w["EncodedPolyline"], str) for w in sent))
        recs = ab511.parse_winterroads(body, None)["records"]
        self.assertGreaterEqual(len(recs), 100)
        self.assertEqual(len(recs), sum(1 for w in sent if ab511._poly(w["EncodedPolyline"])))
        for r in recs:
            self.assertEqual(len(r["lines"]), 1)
            self.assertTrue(all(-120 < lon < -110 and 48 < lat < 60 for lon, lat in r["lines"][0]), r["id"])
        # Hwy 1 between the park gate and Canmore, the stretch Stefan saw without reports.
        near_canmore = [r for r in recs if any(-115.6 < lon < -115.2 and 50.9 < lat < 51.2
                                               for lon, lat in r["lines"][0])]
        self.assertTrue(near_canmore)
        kinds = {r["kind"] for r in recs}
        self.assertNotIn("other", kinds)
        self.assertTrue({"bare_dry", "partly_snow"} <= kinds, kinds)

    def test_both_polyline_shapes_give_the_same_lines(self):
        for w in H.load("ab511_winterroads_str.json")[:20]:
            text = w["EncodedPolyline"]
            one = ab511.parse_winterroads([w], None)["records"]
            many = ab511.parse_winterroads([dict(w, EncodedPolyline=[text, text])], None)["records"]
            tup = ab511.parse_winterroads([dict(w, EncodedPolyline=(text,))], None)["records"]
            self.assertEqual(one, many)
            self.assertEqual(one, tup)
        ev = H.load("ab511_events.json")
        e = next(e for e in ev if ab511._polys(e.get("EncodedPolyline")))
        text = e["EncodedPolyline"]
        self.assertIsInstance(text, str)                 # events are string-shaped in the recording
        (line,) = ab511._polys(text)
        for shape in (text, [text], [text, "None"]):
            (got,) = ab511.parse_events([dict(e, EncodedPolyline=shape)], None)["records"]
            self.assertEqual(got["geom"], {"type": "LineString", "coordinates": line})

    def test_a_body_whose_records_have_no_readable_location_fails_the_read(self):
        """The class of the 0.3.0b1 bug: the feed sent reports but the parser read no location from
        any of them, and stored an empty snapshot as a current read. Every 511 Alberta parser now
        fails such a read (the worker keeps the previous snapshot), whatever the unread shape."""
        wr = H.load("ab511_winterroads_str.json")[:5]
        ev = H.load("ab511_events.json")[:5]
        cams = H.load("ab511_cameras.json")[:5]
        stns = H.load("ab511_stations.json")[:5]
        cases = {
            "winterroads, polyline as an object": (
                ab511.parse_winterroads, [dict(w, EncodedPolyline={"points": w["EncodedPolyline"]}) for w in wr]),
            "winterroads, polyline as a number": (ab511.parse_winterroads, [dict(w, EncodedPolyline=7) for w in wr]),
            "winterroads, renamed field": (
                ab511.parse_winterroads, [{k if k != "EncodedPolyline" else "Polyline": v for k, v in w.items()}
                                          for w in wr]),
            "winterroads, every polyline None": (ab511.parse_winterroads, [dict(w, EncodedPolyline="None") for w in wr]),
            "cameras, no position": (ab511.parse_cameras, [dict(c, Latitude="", Longitude="") for c in cams]),
            "stations, no position": (ab511.parse_stations, [dict(s, Latitude=None, Longitude=None) for s in stns]),
            # Rows that lost their ID as well as their position: still rows, still a failed read.
            "cameras, no ID or position": (
                ab511.parse_cameras, [{k: v for k, v in c.items() if k not in ("Id", "Latitude", "Longitude")}
                                      for c in cams]),
            "stations, no ID or position": (
                ab511.parse_stations, [{k: v for k, v in s.items() if k not in ("Id", "Latitude", "Longitude")}
                                       for s in stns]),
            "cameras, ID null": (ab511.parse_cameras, [dict(c, Id=None) for c in cams]),
            "stations, ID null": (ab511.parse_stations, [dict(s, Id=None) for s in stns]),
        }
        for name, (parse, body) in cases.items():
            for shape in ("list", "bytes"):
                if shape == "bytes" and parse is not ab511.parse_winterroads:
                    continue
                with self.subTest(case=name, shape=shape):
                    with self.assertRaises(ProviderError) as cm:
                        parse(json.dumps(body).encode() if shape == "bytes" else body, None)
                    self.assertEqual(cm.exception.reason, "no report has a readable location")
        # An empty feed, and a readable feed with nothing in the corridor, are still good reads.
        far = (-60.0, 40.0, -59.0, 41.0)
        for parse, body in ((ab511.parse_winterroads, wr), (ab511.parse_events, ev),
                            (ab511.parse_cameras, cams), (ab511.parse_stations, stns)):
            with self.subTest(parse=parse.__name__):
                self.assertEqual(parse([], None)["records"], [])
                placed = [r for r in parse(body, far)["records"] if r.get("geom", True)]   # unplaced events stay
                self.assertEqual(placed, [])

    def test_an_events_feed_of_only_unplaced_events_is_a_good_read(self):
        """An event with no usable position is kept and listed as unplaced, never dropped and never a
        failed read, even when every event in the feed is like that."""
        no_pos = {"Latitude": None, "Longitude": None, "LatitudeSecondary": None, "LongitudeSecondary": None,
                  "RoadwayName": None}
        ev = H.load("ab511_events.json")[:6]
        for name, poly in (("object", {"x": 1}), ("None", None), ("blank", ""), ("number", 7)):
            with self.subTest(polyline=name):
                body = [dict(e, EncodedPolyline=poly, **no_pos) for e in ev]
                recs = ab511.parse_events(body, (-120.0, 49.0, -110.0, 53.0))["records"]
                self.assertEqual(len(recs), len(ev))
                self.assertTrue(all(r["geom"] is None for r in recs))
                _, _, secs, line = _trip()
                m = match.match_trip(H.roads(secs), secs, line, {"ab511.events": {"records": recs}})
                self.assertEqual(sorted(m["unplaced"]), sorted(r["id"] for r in recs))

    def test_an_event_uses_every_polyline(self):
        """511 Alberta may send several polylines for one event. All of them are kept and placed: a
        closure whose only on-route line is a later one still closes the section."""
        from road_conditions.geo import encode_polyline

        trip, _, secs, line = _trip()
        data, _, _ = V.build("open")
        m = match.match_trip(H.roads(secs), secs, line, data)
        on_ids = {r["id"] for s in secs for r in m["sections"][s["idx"]]["road_reports"]}
        pts = next(p for r in data["ab511.winterroads"]["records"] if r["id"] in on_ids for p in r["lines"]
                   if match.place_event({"geom": {"type": "LineString", "coordinates": p}}, line, secs))
        on_route = encode_polyline([(lat, lon) for lon, lat in pts])
        far = encode_polyline([(55.0, -118.0), (55.1, -118.1)])          # Grande Prairie way: off the route
        raw = dict(H.load("ab511_events.json")[0], ID="multi", EncodedPolyline=[far, on_route],
                   IsFullClosure=True, RoadwayName=None, EventType="closures", Latitude=55.0, Longitude=-118.0)
        recs = ab511.parse_events([raw], None)["records"]
        self.assertEqual(recs[0]["geom"]["type"], "MultiLineString")
        self.assertEqual(len(recs[0]["geom"]["coordinates"]), 2)
        m = match.match_trip(H.roads(secs), secs, line, {"ab511.events": {"records": recs}})
        hit = [s["idx"] for s in secs if any(e["id"] == "ab511:multi" for e in m["sections"][s["idx"]]["events"])]
        self.assertTrue(hit, "the closure on the second polyline should land on the route")
        self.assertTrue(all(secs[i]["region"] == "AB" for i in hit))
        ev = next(e for e in m["sections"][hit[0]]["events"] if e["id"] == "ab511:multi")
        self.assertTrue(ev["closed"])
        self.assertNotIn("geom", ev)
        # Control: with the first polyline alone (what reading one line did) it lands nowhere.
        one = ab511.parse_events([dict(raw, EncodedPolyline=[far])], None)["records"]
        m = match.match_trip(H.roads(secs), secs, line, {"ab511.events": {"records": one}})
        self.assertFalse(any(m["sections"][s["idx"]]["events"] for s in secs))
        # A single polyline stays a plain LineString.
        self.assertEqual(ab511.parse_events([dict(raw, EncodedPolyline=on_route)], None)["records"][0]["geom"]["type"],
                         "LineString")

    def test_streaming_parse_rejects_bad_bodies(self):
        for body in (b"<html>oops</html>", b'{"a": 1}', b"[{\"Id\": 1}", b"[1, }"):
            with self.subTest(body=body), self.assertRaises(ProviderError):
                list(ab511.iter_array("ab511.winterroads", body))
        self.assertEqual(list(ab511.iter_array("x", b' [ {"a": 1} , {"b": 2} ] ')), [{"a": 1}, {"b": 2}])

    def test_bbox_keeps_only_the_corridor(self):
        bbox = (-116.5, 50.9, -115.0, 51.5)            # Lake Louise – Canmore
        body = H.load("ab511_cameras.json")
        inside = ab511.parse_cameras(body, bbox)["records"]
        self.assertTrue(inside)
        self.assertLess(len(inside), len(self.data["ab511.cameras"]["records"]))
        self.assertTrue(all(bbox[0] <= c["lon"] <= bbox[2] and bbox[1] <= c["lat"] <= bbox[3] for c in inside))

    def test_camera_urls_are_allowlisted_and_keyless(self):
        cams = self.data["ab511.cameras"]["records"]
        for c in cams:
            self.assertTrue(c["image_url"].startswith("https://511.alberta.ca/map/Cctv/"), c["image_url"])
            self.assertNotIn("key=", c["image_url"])
            self.assertTrue(c["id"].startswith("ab511:"))
        evil = [{"Id": 9, "Latitude": 51.1, "Longitude": -115.5, "Location": "X", "Views": [
            {"Id": 1, "Status": "Enabled", "Url": "https://evil.example/map/Cctv/1"},
            {"Id": 2, "Status": "Enabled", "Url": "http://511.alberta.ca/map/Cctv/2"},
            {"Id": 3, "Status": "Enabled", "Url": "https://511.alberta.ca/map/Cctv/3?x=1"},
            {"Id": "4/../5", "Status": "Enabled", "Url": "https://511.alberta.ca/map/Cctv/4"},
            {"Id": 6, "Status": "Disabled", "Url": "https://511.alberta.ca/map/Cctv/6"}]}]
        self.assertEqual(ab511.parse_cameras(evil, None)["records"], [])

    def test_stations_are_celsius_and_named_for_a_town(self):
        recs = self.data["ab511.stations"]["records"]
        temps = [r["air_c"] for r in recs if r["air_c"] is not None]
        self.assertTrue(temps)
        # Late December in the Rockies: Celsius readings, not the docs' Fahrenheit.
        self.assertTrue(all(-45 <= t <= 20 for t in temps), (min(temps), max(temps)))
        self.assertTrue(all(r["name"] for r in recs))


# ── the key ──

class ValidateKeyTests(unittest.TestCase):
    def check(self, answer):
        session = _Session(answer)
        return ab511.validate_key(Http(session=session), KEYLIKE), session

    def test_answers(self):
        ok, session = self.check(_Resp(200, H.raw("ab511_stations.json")))
        self.assertTrue(ok)
        url, kw = session.calls[0]
        self.assertTrue(url.startswith(ab511.STATIONS))
        self.assertFalse(self.check(_Resp(400, b'"Invalid Key"'))[0])
        self.assertFalse(self.check(_Resp(401, b""))[0])
        self.assertFalse(self.check(_Resp(200, b"[]"))[0])
        self.assertFalse(self.check(_Resp(200, b"<html></html>"))[0])

    def test_no_answer_and_rate_limits_raise(self):
        for answer, reason in ((_Resp(429, b""), "rate limited"), (_Resp(503, b""), "rate limited"),
                               (_Resp(500, b""), "no answer"), (requests.Timeout("t"), "no answer")):
            with self.subTest(reason=reason, answer=answer):
                with self.assertRaises(ProviderError) as cm:
                    self.check(answer)
                self.assertEqual(cm.exception.reason, reason)

    def test_a_refused_key_while_polling_is_key_rejected(self):
        session = _Session(_Resp(400, b'"Invalid Key"'))
        with self.assertRaises(ProviderError) as cm:
            ab511._body(Http(session=session), "ab511.events", ab511.EVENTS, KEYLIKE)
        self.assertEqual(cm.exception.reason, KEY_REJECTED)
        self.assertNotIn(KEYLIKE, str(cm.exception))

    def test_every_keyed_provider_reports_a_refused_key_while_polling(self):
        # Settings' "{provider} doesn't accept the saved key" and the guest's "Road reports
        # unavailable" hang off KEY_REJECTED: a provider that reports a refusal as a plain
        # HTTP error would show "Not answering" instead.
        from road_conditions.providers import FEEDS, FetchContext, wsdot

        # A refusal while polling is 401/403 for every keyed provider; 511 Alberta also answers an
        # unknown key with 400 "Invalid Key" (recorded). A bare 400 from WSDOT isn't a verdict on the
        # code (lead ruling): it stays "HTTP 400", so one bad request can't mark the code refused.
        cases = {"ab511_key": ((400, b'"Invalid Key"'), (401, b""), (403, b"")),
                 "wsdot_access_code": ((401, b""), (403, b""))}
        keyed = {f.needs_key for f in FEEDS.values() if f.needs_key}
        self.assertEqual(keyed, set(cases))
        for key_feed, f in ((k, f) for k, f in FEEDS.items() if f.needs_key):
            for status, body in cases[f.needs_key]:
                with self.subTest(feed=key_feed, status=status):
                    ctx = FetchContext(secrets={f.needs_key: KEYLIKE},
                                       http=Http(session=_Session(_Resp(status, body))))
                    with self.assertRaises(ProviderError) as cm:
                        f.fetch(ctx)
                    self.assertEqual(cm.exception.reason, KEY_REJECTED)
                    self.assertNotIn(KEYLIKE, str(cm.exception))
        for key_feed, f in ((k, f) for k, f in FEEDS.items() if f.needs_key == wsdot.KEY):
            with self.subTest(feed=key_feed, status="bare 400"):
                ctx = FetchContext(secrets={wsdot.KEY: KEYLIKE}, http=Http(session=_Session(_Resp(400, b""))))
                with self.assertRaises(ProviderError) as cm:
                    f.fetch(ctx)
                self.assertEqual(cm.exception.reason, "HTTP 400")
        ctx = FetchContext(secrets={wsdot.KEY: KEYLIKE}, http=Http(session=_Session(_Resp(500, b""))))
        with self.assertRaises(ProviderError) as cm:
            FEEDS["wsdot.alerts"].fetch(ctx)
        self.assertEqual(cm.exception.reason, "HTTP 500")


# ── the trip ──

def _trip():
    route = segments.route_from_osrm(H.load("osrm_airdrie.json"))
    trip, secs, line = H.airdrie()
    trip = dict(trip, id=13, revision=1, route_key="airdrie", typical_drive_s=None)
    return trip, route, secs, line


def _bare(data, hours=1):
    for r in data["ab511.winterroads"]["records"]:
        r.update(reported_at=(NOW - timedelta(hours=hours)).isoformat(), kind="bare_dry", condition="Bare Dry",
                 visibility="good", secondary=[])


class AirdrieSectionTests(unittest.TestCase):
    def test_sections_cross_into_alberta_at_the_named_border(self):
        _, _, secs, _ = _trip()
        regions = [s["region"] for s in secs]
        self.assertEqual(regions[0], "BC")
        self.assertEqual(regions[-1], "AB")
        first_ab = regions.index("AB")
        self.assertTrue(all(r == "BC" for r in regions[:first_ab]))
        self.assertTrue(all(r == "AB" for r in regions[first_ab:]))
        self.assertEqual(secs[first_ab - 1]["to"], "BC/AB border")
        self.assertEqual(secs[first_ab]["from"], "BC/AB border")
        names = {s["from"] for s in secs} | {s["to"] for s in secs}
        self.assertNotIn("End of coverage", names)
        self.assertTrue(names & {"Lake Louise", "Banff", "Canmore", "near Lake Louise", "near Banff",
                                 "near Canmore"}, names)

    def test_reports_match_only_alberta_sections(self):
        trip, _, secs, line = _trip()
        data, _, _ = V.build("open")
        m = match.match_trip(H.roads(secs), secs, line, data)
        on = [s for s in secs if m["sections"][s["idx"]]["road_reports"]]
        self.assertTrue(on)
        self.assertTrue(all(s["region"] == "AB" for s in on))
        for s in on:
            for rep in m["sections"][s["idx"]]["road_reports"]:
                lo, hi = rep["range"]
                self.assertLess(lo, s["end"])
                self.assertGreater(hi, s["start"])


class RoadReportLineTests(unittest.TestCase):
    """Each winter road condition's line on the row (UX 4)."""

    def run_with(self, kind, visibility="good", direction="fwd", second=None):
        trip, route, secs, line = _trip()
        data, meta, _ = V.build("open")
        _bare(data)
        m = match.match_trip(H.roads(secs), secs, line, data)
        sec = next(s for s in secs if m["sections"][s["idx"]]["road_reports"])
        reps = m["sections"][sec["idx"]]["road_reports"]
        reps[0].update(kind=kind, visibility=visibility, condition=kind)
        if second:
            reps[-1].update(kind=second)
        st = state.evaluate(trip, secs, m, meta, direction, NOW, BC)
        row = next(r for r in st["rows"] if r["idx"] == sec["idx"])
        return st, row, reps[0], (trip, route, secs)

    def lines_for(self, row, rid):
        return [ln for ln in row["lines"] if ln["id"].startswith(rid)]

    def test_conditions(self):
        cases = {
            "partly_snow": ("caution", "Snow-covered sections "),
            "partly_ice": ("caution", "Icy sections "),
            "partly_snow_ice": ("caution", "Snowy or icy sections "),
            "covered_snow": ("caution", "Snow-covered road "),
            "covered_ice": ("caution", "Ice-covered road "),
            "covered_snow_ice": ("caution", "Snow- or ice-covered road "),
            "not_recommended": ("caution", "Travel not recommended "),
            "closed": ("closed", "Closed "),
        }
        for kind, (lk, start) in cases.items():
            with self.subTest(kind):
                st, row, rep, _ = self.run_with(kind)
                (ln,) = self.lines_for(row, rep["id"])
                self.assertEqual(ln["kind"], lk)
                self.assertTrue(ln["text"].startswith(start), ln["text"])
                self.assertRegex(ln["text"], r" for [\d.]+ km from | between ")
                self.assertTrue(ln["detail"])
                self.assertEqual(ln["source"], "511 Alberta")

    def test_bare_and_no_report_give_no_line(self):
        for kind in ("bare_dry", "bare_wet", "no_report"):
            with self.subTest(kind):
                st, row, rep, _ = self.run_with(kind)
                self.assertEqual(self.lines_for(row, rep["id"]), [])

    def test_no_report_never_implies_open(self):
        trip, route, secs, line = _trip()
        data, meta, _ = V.build("open")
        _bare(data)
        m = match.match_trip(H.roads(secs), secs, line, data)
        sec = next(s for s in secs if m["sections"][s["idx"]]["road_reports"])
        for rep in m["sections"][sec["idx"]]["road_reports"]:
            rep["kind"] = "no_report"
        st = state.evaluate(trip, secs, m, meta, "fwd", NOW, BC)
        row = next(r for r in st["rows"] if r["idx"] == sec["idx"])
        self.assertEqual(row["road_report"], {"kind": "no_report"})
        # No Report is no evidence: the stretch is Unknown, never Open, and the trip has no number.
        self.assertIs(row["closure_sources"]["road_report"], False)
        self.assertEqual((row["state"], row["note"]), ("unknown", "No winter road report"))
        e = estimate.for_trip(trip, route, secs, st, NOW)
        self.assertIsNone(e["minutes"])
        self.assertEqual(e["why"], estimate.WHY_CHECKING)

    def test_other_condition_is_info(self):
        st, row, rep, _ = self.run_with("other")
        (ln,) = self.lines_for(row, rep["id"])
        self.assertEqual((ln["kind"], ln["text"]), ("info", "Road report: other condition"))

    def test_visibility(self):
        st, row, rep, _ = self.run_with("covered_snow", "poor")
        (ln,) = self.lines_for(row, rep["id"])
        self.assertTrue(ln["text"].startswith("Snow-covered road and poor visibility "), ln["text"])
        st, row, rep, _ = self.run_with("bare_dry", "fair")
        (ln,) = self.lines_for(row, rep["id"])
        self.assertEqual(ln["kind"], "info")
        self.assertTrue(ln["text"].startswith("Reduced visibility "), ln["text"])
        st, row, rep, _ = self.run_with("bare_dry", "poor")
        (ln,) = self.lines_for(row, rep["id"])
        self.assertEqual(ln["kind"], "caution")

    def test_a_closed_report_closes_the_row(self):
        st, row, _, _ = self.run_with("closed")
        self.assertEqual(row["state"], "closed")
        self.assertEqual(st["state"], "closed")

    def test_travel_not_recommended_leads_and_hides_the_drive_time(self):
        st, row, rep, (trip, route, secs) = self.run_with("partly_snow", second="not_recommended")
        mine = [ln for ln in row["lines"] if not ln["other"]]
        self.assertTrue(mine[0].get("not_recommended"), [ln["text"] for ln in mine])
        est = estimate.for_trip(trip, route, secs, st, NOW)
        self.assertFalse(est["ok"])
        self.assertEqual(est["why"], estimate.WHY_NOT_RECOMMENDED)
        st["estimate"] = est
        say = voice.spoken(trip, st, BC, NOW)["say"]
        self.assertIn("travel not recommended", say.lower())
        self.assertIn(estimate.SPOKEN_NOT_RECOMMENDED, say)

    def test_the_facts_line_for_bare_roads(self):
        st, row, _, _ = self.run_with("bare_dry")
        self.assertEqual(row["road_report"]["provider"], "511 Alberta")
        self.assertEqual(row["road_report"]["words"], "bare and dry")
        self.assertFalse(row["road_report"]["stale"])
        st, row, _, _ = self.run_with("bare_dry", second="bare_wet")
        self.assertEqual(row["road_report"]["words"], "bare")

    def test_old_reports_are_shown_as_last_report_and_make_the_row_unknown(self):
        trip, _, secs, line = _trip()
        data, meta, _ = V.build("open")
        _bare(data, hours=49)
        m = match.match_trip(H.roads(secs), secs, line, data)
        sec = next(s for s in secs if m["sections"][s["idx"]]["road_reports"])
        m["sections"][sec["idx"]]["road_reports"][0]["kind"] = "partly_snow"
        st = state.evaluate(trip, secs, m, meta, "fwd", NOW, BC)
        row = next(r for r in st["rows"] if r["idx"] == sec["idx"])
        self.assertFalse(row["closure_current"])
        self.assertIn(row["state"], ("unknown", "closed"))
        stale = [ln for ln in row["lines"] if ln.get("road_report")]
        self.assertTrue(stale and all(ln["text"].startswith("Last report: ") for ln in stale))


# ── no key, refused key ──

class KeyStateTests(unittest.TestCase):
    def evaluate(self, configured=True, error=None):
        trip, route, secs, line = _trip()
        data, meta, _ = V.build("open")
        for k in ("ab511.events", "ab511.winterroads", "ab511.cameras", "ab511.stations"):
            meta[k] = dict(meta[k], configured=configured, error=error,
                           checked_at=meta[k]["checked_at"] if configured and not error else None)
        m = match.match_trip(H.roads(secs), secs, line, data)
        st = state.evaluate(trip, secs, m, meta, "fwd", NOW, BC)
        st["estimate"] = estimate.for_trip(trip, route, secs, st, NOW)
        return trip, st

    def test_no_key(self):
        trip, st = self.evaluate(configured=False)
        ab = [r for r in st["rows"] if r["section"]["region"] == "AB"]
        self.assertTrue(ab and all(r["state"] == "nodata" and r.get("no_key") for r in ab))
        self.assertTrue(all(r["note"] == "No Alberta road data on this hub" for r in ab))
        say = voice.spoken(trip, st, BC, NOW)["say"]
        self.assertIn("There's no road data for the Alberta part.", say)
        for word in ("key", "511", "Settings"):
            self.assertNotIn(word, say)

    def test_refused_key(self):
        trip, st = self.evaluate(error=KEY_REJECTED)
        ab = [r for r in st["rows"] if r["section"]["region"] == "AB"]
        self.assertTrue(ab and all(r["state"] == "unknown" and r["rejected"] for r in ab))
        self.assertTrue(all(r["note"] == "Road reports unavailable" for r in ab))
        say = voice.spoken(trip, st, BC, NOW)["say"]
        self.assertIn("The Alberta part isn't reporting.", say)
        self.assertNotIn("key", say)

    def test_refused_key_rows_read_unknown_even_with_old_station_readings(self):
        # The page path (present.rows), not just state: a refused key keeps the last station
        # snapshot, which ages past its limit, and that must not turn a row's chip into "Stale".
        trip, route, secs, line = _trip()
        data, meta, _ = V.build("open")
        for st in data["ab511.stations"]["records"]:
            st["reported_at"] = (NOW - timedelta(hours=6)).isoformat()
        for k in ("ab511.events", "ab511.winterroads", "ab511.cameras", "ab511.stations"):
            meta[k] = dict(meta[k], error=KEY_REJECTED, checked_at=None)
        m = match.match_trip(H.roads(secs), secs, line, data)
        st = state.evaluate(trip, secs, m, meta, "fwd", NOW, BC)
        ab = [r for r in st["rows"] if r["section"]["region"] == "AB"]
        self.assertTrue(any(r.get("station_stale") for r in ab), "fixture should age a station")
        st["matched"] = m
        from road_conditions import present
        with mock.patch.object(store, "line_of", return_value=line):
            views = present.rows(trip, st, BC, NOW, "fwd")
        ab_idx = {r["section"]["idx"] for r in ab}
        chips = [(v["chip_word"], v["chip_icon"]) for v in views if v["idx"] in ab_idx]
        self.assertTrue(chips)
        self.assertTrue(all(c == ("Unknown", "unknown") for c in chips), chips)

    def test_spoken_border(self):
        self.assertEqual(voice._place("BC/AB border"), "the BC–Alberta border")
        self.assertEqual(voice._place("Banff"), "Banff")


class RegionConfigTests(unittest.TestCase):
    def test_alberta_names(self):
        ab = REGIONS["AB"]
        self.assertEqual((ab["name"], ab["provider"], ab["site"]), ("Alberta", "511 Alberta", "511.alberta.ca"))
        self.assertEqual(ab["credit"], "Roads, cameras and weather: 511 Alberta")
        self.assertEqual(ab["needs_key"], "ab511_key")
        self.assertEqual(REGIONS["BC"]["name"], "BC")
        self.assertEqual(REGIONS["WA"]["name"], "Washington")


if __name__ == "__main__":
    unittest.main()
