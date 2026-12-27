"""One freshness rule for every source that reports a status: two clocks, both must be current.

The class of bug: a report that agencies update only when something changes (WSDOT's Snoqualmie
Pass report sat unchanged from 3:04 PM to 7:38 PM on a dry evening) was judged against a limit
shorter than its normal quiet gap, so the Pullman trip lost its drive time every evening, while
the feed itself was perfectly live. The fix splits the judgement:

- feed liveness (``state.FEED_LIVE``): our last good read of the feed, which catches an outage;
- report age (``state.REPORT_STALE``): the source's own time, against a limit measured from the
  live feeds' normal quiet gaps, with margin.

Every status feed is a row in one table; a feed added to ``REPORT_STALE`` without a row fails
``test_every_status_feed_is_in_the_table``.
"""
from __future__ import annotations

import copy
import unittest
from datetime import timedelta
from zoneinfo import ZoneInfo

from road_conditions import match, state, text

from . import helpers as H
from . import variants as V

NOW = H.CAPTURED
BC = text.Fmt(False, ZoneInfo("America/Vancouver"))
WA = text.Fmt(True, ZoneInfo("America/Los_Angeles"))


def _station(data, name):
    return next(s for s in data["drivebc.stations"]["records"] if s["name"] == name)


def _wsdot_stations(data):
    return data["wsdot.weather"]["records"]       # every station: the Pullman sections use several


def _pass(data):
    return next(x for x in data["wsdot.passes"]["records"] if "Snoqualmie" in x["name"])


def _cbp(data):
    return next(r for r in data["border.cbp"]["records"] if r["crossing"] == "sumas")


def _cbsa(data):
    return next(r for r in data["border.cbsa"]["records"] if r["crossing"] == "sumas")


def _set(field):
    def put(rec, at):
        for r in rec if isinstance(rec, list) else [rec]:
            r[field] = at.isoformat()
    return put


def _hef(data):
    return data["drivebc.hef"]["records"]      # every forecast area: the trip's is among them


def _row_of(st, pred):
    return next(r for r in st["rows"] if pred(r))


def _wait(st, into):
    return next(w for w in st["border"]["waits"] if w["into"] == into)


def _pass_row(st):
    return _row_of(st, lambda r: r["pass_state"] and r["pass_state"]["kind"] == "wsdot")


def _ab_rows(st):
    return [r for r in st["rows"] if r["section"]["region"] == "AB"]


def _ab_records(feed):
    return lambda d: d[feed]["records"]       # every record: the Alberta sections use several


def _summit_row(st):
    return _row_of(st, lambda r: r["pass_state"] and r["pass_state"]["kind"] == "station")


# feed → (trip, fmt, record, set its time, is the reading counted in this state?)
TABLE = {
    "drivebc.stations": (H.sumas, BC, lambda d: _station(d, "Coquihalla Summit"), _set("reported_at"),
                         lambda st: _summit_row(st)["pass_state"]["fresh"]),
    "wsdot.weather": (H.pullman, WA, _wsdot_stations, _set("reported_at"),
                      lambda st: any(r.get("station_ok") for r in st["rows"])),
    "wsdot.passes": (H.pullman, WA, _pass, _set("reported_at"),
                     lambda st: _pass_row(st)["pass_state"]["fresh"]),
    "border.cbp": (H.sumas, BC, _cbp, _set("reported_at"), lambda st: _wait(st, "US")["fresh"]),
    "border.cbsa": (H.sumas, BC, _cbsa, _set("reported_at"), lambda st: _wait(st, "CA")["fresh"]),
    "drivebc.hef": (H.sumas, BC, _hef, _set("issued_at"),
                    lambda st: any(r["forecasts_current"] for r in st["rows"])),
    "ab511.stations": (H.airdrie, BC, _ab_records("ab511.stations"), _set("reported_at"),
                       lambda st: any(r.get("station_ok") for r in _ab_rows(st))),
    # A winter road report is closure evidence: while one lapses its section has no current evidence.
    "ab511.winterroads": (H.airdrie, BC, _ab_records("ab511.winterroads"), _set("reported_at"),
                          lambda st: all(r["closure_current"] for r in _ab_rows(st))),
}


def _run(trip_fn, fmt, data, meta, now):
    trip, secs, line = trip_fn()
    m = match.match_trip(H.roads(secs), secs, line, data)
    return state.evaluate(trip, secs, m, meta, "fwd", now, fmt,
                          H.borders(data) if trip["crossing"] else None), (secs, m)


class TwoClockTests(unittest.TestCase):
    def setUp(self):
        self.data, self.meta, _ = V.build("open")
        # Every border record has a wait to judge.
        for key in ("border.cbp", "border.cbsa"):
            for r in self.data[key]["records"]:
                if r["crossing"] == "sumas" and r.get("minutes") is None:
                    r.update(minutes=5, status="5 minutes")

    def _with(self, feed, report_age, read_age):
        data, meta = copy.deepcopy(self.data), copy.deepcopy(self.meta)
        trip_fn, fmt, rec, put, counted = TABLE[feed]
        put(rec(data), NOW - report_age)
        meta[feed]["checked_at"] = NOW - read_age
        st, _ = _run(trip_fn, fmt, data, meta, NOW)
        return counted(st)

    def test_every_status_feed_is_in_the_table(self):
        self.assertEqual(set(TABLE), set(state.REPORT_STALE))

    def test_a_reading_counts_only_while_both_clocks_are_current(self):
        for feed in TABLE:
            limit, live = state.REPORT_STALE[feed], state.feed_live_limit(feed)
            short = timedelta(minutes=1)
            with self.subTest(feed=feed):
                self.assertTrue(self._with(feed, limit - short, live - short), "both current")
                self.assertFalse(self._with(feed, limit + short, timedelta(0)), "report too old, feed live")
                self.assertFalse(self._with(feed, timedelta(0), live + short), "fresh report, feed down")

    def test_feed_liveness_is_the_30_minute_rule_or_two_polls(self):
        from road_conditions.providers import FEEDS

        for feed in TABLE:
            with self.subTest(feed=feed):
                self.assertEqual(state.feed_live_limit(feed),
                                 max(state.FEED_LIVE, 2 * timedelta(seconds=FEEDS[feed].interval_s)))
        self.assertEqual(state.FEED_LIVE, timedelta(minutes=30))

    def test_both_clocks_are_page_steps(self):
        """The frozen page changes when either clock lapses: both are change times."""
        for feed in TABLE:
            data, meta = copy.deepcopy(self.data), copy.deepcopy(self.meta)
            trip_fn, fmt, rec, put, _ = TABLE[feed]
            at, read = NOW - timedelta(minutes=3), NOW - timedelta(minutes=2)
            if state.REPORT_STALE[feed] > timedelta(hours=20):
                # Winter road reports keep for 24 h: put the lapse inside change_times' 24 h horizon.
                at = NOW - state.REPORT_STALE[feed] + timedelta(hours=1)
            put(rec(data), at)
            meta[feed]["checked_at"] = read
            with self.subTest(feed=feed):
                _, (secs, m) = _run(trip_fn, fmt, data, meta, NOW)
                times = state.change_times(secs, m, meta, H.borders(data) if trip_fn()[0]["crossing"] else None, NOW)
                self.assertIn(state.lapse(at, state.REPORT_STALE[feed]), times)
                self.assertIn(state.lapse(read, state.feed_live_limit(feed)), times)


class QuietGapTests(unittest.TestCase):
    """The evening blackouts this rule removes, from the real quiet gaps."""

    def test_an_unchanged_pass_report_on_a_live_feed_keeps_the_pullman_drive_time(self):
        data, meta, _ = V.build("open")
        _pass(data)["reported_at"] = (NOW - timedelta(minutes=274)).isoformat()   # 3:04 → 7:38 PM, 12-06
        st, _ = _run(H.pullman, WA, data, meta, NOW)
        self.assertTrue(_pass_row(st)["pass_state"]["fresh"])
        self.assertNotEqual(_pass_row(st)["state"], "unknown")
        self.assertTrue(all(r["closure_current"] for r in st["rows"]))

    def test_an_hourly_drivebc_station_between_issues_keeps_sun_peaks_open(self):
        data, meta, _ = V.build("open")
        s = _station(data, "Coquihalla Summit")
        s["reported_at"] = (NOW - timedelta(minutes=98)).isoformat()   # the hourly reading, published late
        st, _ = _run(H.sumas, BC, data, meta, NOW)
        self.assertEqual(st["state"], "open")
        self.assertTrue(_summit_row(st)["pass_state"]["fresh"])

    def test_a_live_report_on_a_dead_feed_is_not_current(self):
        data, meta, _ = V.build("open")
        _pass(data)["reported_at"] = (NOW - timedelta(minutes=5)).isoformat()
        meta["wsdot.passes"]["checked_at"] = NOW - state.FEED_LIVE - timedelta(minutes=1)
        st, _ = _run(H.pullman, WA, data, meta, NOW)
        row = _pass_row(st)
        self.assertFalse(row["pass_state"]["fresh"])
        self.assertEqual(row["state"], "unknown")
        self.assertFalse(row["closure_current"])


if __name__ == "__main__":
    unittest.main()
