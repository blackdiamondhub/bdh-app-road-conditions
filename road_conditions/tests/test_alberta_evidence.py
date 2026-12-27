"""What a keyed, multi-feed provider's evidence may and may not say (511 Alberta, WSDOT).

The class of bug: a section called Open, or given a drive time, on evidence that isn't there, or a
current warning dropped because some other feed is late. Each rule is held through the page, the
state and voice, in both directions:

1. Winter road reports are a closure source. No current read (never read, a snapshot from an older
   corridor revision) or a matched "No Report" is no evidence: the stretch is Unknown, never Open,
   and the trip has no number.
2. A current Closed or Travel Not Recommended is relayed on its own two clocks while the events feed
   is down or stale. Travel Not Recommended takes the row's minutes like a closure. A lapsed one
   (report age or feed liveness) drives nothing.
3. A refusal is provider-wide: any one keyed feed refusing makes the provider's rows Unknown, the
   key "rejected" in Settings, and voice says the region isn't reporting. Replacing the key forgets
   every read and refusal made with the old one, including a read still in flight. A refused key
   hides the provider's cameras like no key, and the credit names a provider only while its data is
   on the page.
4. One estimate treatment for every section without usable reports (missing key, refused key,
   lapsed report): no number, "Some sections have no road reports", nothing promised.
5. A current caution elsewhere may lead the banner, but it says which region isn't reporting.
6. Station temperatures: °C as sent, unless the station names a unit; exact in both unit systems.
7. Stored trips are re-cut when the section rules or data change (``store.upgrade_sections``).
8. A snapshot stored by an older parser version is no read, and the feed is read again at once.
"""
from __future__ import annotations

import copy
import dataclasses
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from zoneinfo import ZoneInfo

from django.test import SimpleTestCase, TestCase

from road_conditions import assistant, estimate, match, segments, settings_views, state, store, text, worker
from road_conditions.models import FeedSnapshot, ProviderCheck, Trip
from road_conditions.providers import FEEDS, REGIONS, ProviderError, ab511, key_refused
from road_conditions.providers.base import KEY_REJECTED

from . import helpers as H
from . import variants as V
from .test_closure_sources import SNOQUALMIE, _airdrie_trip, _pullman_trip
from .test_steps import NOW, _banner_of, _ms, _Steps, parse_steps, walk

AB_KEY, WA_KEY = "ab511_key", "wsdot_access_code"
AB_FEEDS = sorted(k for k, f in FEEDS.items() if f.needs_key == AB_KEY)
WA_FEEDS = sorted(k for k, f in FEEDS.items() if f.needs_key == WA_KEY)
WR = "ab511.winterroads"
FIXTURES = Path(__file__).parent / "fixtures"


def _banner_html(html):
    html = re.sub(r'<template class="rc-(?:step|part)"[\s\S]*?</template>', "", html)
    return re.search(r'<section class="rc-banner[\s\S]*?</section>', html).group(0)


class _Trip(_Steps):
    """One stored trip and the recorded feeds, through the real store, page and voice."""

    make_trip = staticmethod(_airdrie_trip)
    dest = {"fwd": "to Airdrie", "rev": "to Sun Peaks"}

    def setUp(self):
        super().setUp()
        self.trip = self.make_trip()
        self.data, self.meta, _ = V.build("open")
        for r in self.data[WR]["records"]:
            r.update(reported_at=(NOW - timedelta(hours=1)).isoformat(), kind="bare_dry", condition="Bare Dry",
                     visibility="good", secondary=[])

    def matched(self, data=None):
        secs = self.trip.sections
        return match.match_trip(H.roads(secs), secs, segments.line_of(self.trip.route), data or self.data)

    def ab_reports(self, data=None):
        """``{section idx: [report ids]}`` for the Alberta sections with winter road reports."""
        m = self.matched(data)
        return {s["idx"]: [r["id"] for r in m["sections"][s["idx"]]["road_reports"]]
                for s in self.trip.sections if s["region"] == "AB" and m["sections"][s["idx"]]["road_reports"]}

    def report(self, rid, data=None):
        return next(r for r in (data or self.data)[WR]["records"] if r["id"] == rid)

    def _patched(self, data, meta, outdated, t):
        return mock.patch.multiple("road_conditions.store", now_utc=mock.Mock(return_value=t),
                                   load_feeds=mock.Mock(return_value=(copy.deepcopy(data), meta, list(outdated))),
                                   provider_key=mock.Mock(return_value="x"))

    def st(self, data=None, meta=None, direction="fwd", t=NOW, outdated=()):
        store._match_cache.clear()
        with self._patched(data or self.data, meta or self.meta, outdated, t):
            return store.trip_state(store.get_trip(self.trip.pk), direction, t)

    def page(self, data=None, meta=None, direction="fwd", t=NOW, outdated=()):
        store._match_cache.clear()
        with self._patched(data or self.data, meta or self.meta, outdated, t), \
                mock.patch("road_conditions.views._now", return_value=t):
            return self.client.get(f"/?trip={self.trip.pk}&dir={direction}").content.decode()

    def view(self, data=None, meta=None, direction="fwd", t=NOW):
        """The page's view data (``present.page``): rows, map and footer."""
        from road_conditions import present

        store._match_cache.clear()
        with self._patched(data or self.data, meta or self.meta, (), t):
            return present.page(store.get_trip(self.trip.pk), store.trips(), direction, t)

    def cams_shown(self, data=None, meta=None, direction="fwd", region=None):
        """``{row idx: camera ids}`` on the row strips and the map, for ``region``'s rows; and the
        camera ids in the page HTML."""
        p = self.view(data, meta, direction)
        idx = {s["idx"] for s in self.trip.sections if s["region"] == region}
        strips = {v["idx"]: [c["id"] for c in v["cams"]] for v in p["rows"] if v["idx"] in idx}
        markers = {int(s["row"]): [c["id"] for c in s["cams"]] for s in (p["map"] or {}).get("secs", [])
                   if int(s["row"]) in idx}
        html = self.page(data, meta, direction)
        return p, strips, markers, html

    def say(self, data=None, meta=None, direction="fwd", t=NOW, outdated=()):
        store._match_cache.clear()
        with self._patched(data or self.data, meta or self.meta, outdated, t):
            return assistant.summary({"trip": self.trip.name, "direction": self.dest[direction]},
                                     now=t, wait=0).answer

    def rows(self, st, region="AB"):
        return [r for r in st["rows"] if r["section"]["region"] == region]

    def row(self, st, idx):
        return next(r for r in st["rows"] if r["idx"] == idx)

    def assert_withheld(self, st, data, meta, direction, why=estimate.WHY_CHECKING, outdated=()):
        e = st["estimate"]
        self.assertFalse(e["ok"], e)
        self.assertIsNone(e["minutes"])
        self.assertEqual(e["why"], why)
        banner = _banner_html(self.page(data, meta, direction, outdated=outdated))
        self.assertIn("No estimate", banner)
        self.assertIn(why, banner)
        self.assertNotRegex(banner, r"About \d")
        said = self.say(data, meta, direction, outdated=outdated)
        self.assertIsNone(said["estimate_min"])
        return banner, said


# ── 1. no winter road evidence is never Open ──

class MissingWinterRoadEvidenceTests(_Trip):
    def assert_gap(self, st, idx, note):
        row = self.row(st, idx)
        self.assertEqual((row["state"], row["note"]), ("unknown", note), idx)
        self.assertIs(row["closure_sources"]["road_report"], False)
        self.assertFalse(row["closure_current"])

    def test_baseline_bare_reports_open_alberta(self):
        st = self.st()
        for r in self.rows(st):
            self.assertTrue(r["closure_current"], r["idx"])
            self.assertIs(r["closure_sources"]["road_report"], True)

    def test_no_winter_road_snapshot(self):
        data, meta = copy.deepcopy(self.data), copy.deepcopy(self.meta)
        data[WR] = {"records": []}
        meta[WR] = dict(meta[WR], checked_at=None)
        for direction in ("fwd", "rev"):
            with self.subTest(direction=direction):
                st = self.st(data, meta, direction)
                ab = self.rows(st)
                self.assertTrue(ab)
                for r in ab:
                    self.assert_gap(st, r["idx"], state.NO_RECENT_REPORT)
                _, said = self.assert_withheld(st, data, meta, direction)
                self.assertIn(estimate.SPOKEN_CHECKING, said["say"])
                self.assertNotIn("open all the way", said["say"].lower())

    def test_winter_road_snapshot_from_an_older_corridor_revision(self):
        # The route was edited and the events read finished first: the winter road snapshot was read
        # for the old corridor, so load_feeds drops it and lists it as outdated.
        rev, bbox = store.corridor()
        for k, d in self.data.items():
            checked = self.meta[k]["checked_at"]
            if checked is None or k not in FEEDS:
                continue
            store.save_snapshot(k, d, checked, rev - 1 if k == WR else rev,
                                bbox if FEEDS[k].corridor else None)
        with mock.patch("road_conditions.store.provider_key", return_value="x"):
            data, meta, outdated = store.load_feeds()
        self.assertEqual(outdated, [WR])
        self.assertIsNone(meta[WR]["checked_at"])
        self.assertIsNotNone(meta["ab511.events"]["checked_at"])
        for direction in ("fwd", "rev"):
            with self.subTest(direction=direction):
                st = self.st(data, meta, direction, outdated=outdated)
                for r in self.rows(st):
                    self.assert_gap(st, r["idx"], state.NO_RECENT_REPORT)
                self.assert_withheld(st, data, meta, direction, outdated=outdated)

    def test_no_report_next_to_a_valid_report(self):
        reps = self.ab_reports()
        idx, ids = next((i, ids) for i, ids in reps.items() if len(ids) >= 2)
        data = copy.deepcopy(self.data)
        self.report(ids[0], data).update(kind="no_report", condition="No Report")
        for direction in ("fwd", "rev"):
            with self.subTest(direction=direction):
                st = self.st(data, None, direction)
                self.assert_gap(st, idx, "No winter road report")
                # The other Alberta stretches, with only valid reports, are still evidence.
                others = [r for r in self.rows(st) if r["idx"] != idx and r["idx"] in reps]
                self.assertTrue(others and all(r["closure_sources"]["road_report"] for r in others))
                self.assert_withheld(st, data, None, direction)

    def test_missing_or_lapsed_evidence_says_no_recent_road_report(self):
        """The row note for a stretch with no current winter road report promises nothing: "No recent
        road report", never "Checking for closures" (on the state and on the page)."""
        reps = self.ab_reports()
        lapsed = copy.deepcopy(self.data)
        for ids in reps.values():
            for rid in ids:
                self.report(rid, lapsed)["reported_at"] = (NOW - state.ROAD_REPORT_STALE - timedelta(hours=1)).isoformat()
        missing = dict(copy.deepcopy(self.meta), **{WR: dict(self.meta[WR], checked_at=None)})
        for name, (data, meta) in {"lapsed": (lapsed, None), "missing": (self.data, missing)}.items():
            for direction in ("fwd", "rev"):
                with self.subTest(case=name, direction=direction):
                    st = self.st(data, meta, direction)
                    for idx in reps:
                        self.assert_gap(st, idx, state.NO_RECENT_REPORT)
                    self.assertFalse(any(r["note"] == state.CLOSURE_NOTE for r in st["rows"]))
                    html = re.sub(r'<template class="rc-(?:step|part)"[\s\S]*?</template>', "",
                                  self.page(data, meta, direction))   # the page as shown now
                    self.assertIn(state.NO_RECENT_REPORT, html)
                    self.assertNotIn(state.CLOSURE_NOTE, html)


class UnreadableWinterRoadReadTests(_Trip):
    """A winter roads read whose reports all fail to decode (0.3.0b1 read the live string-shaped
    ``EncodedPolyline`` as a list) fails: it is never stored as a current, empty snapshot. The
    previous good snapshot stays, Settings says the feed isn't answering, and once that snapshot is
    past its live limit the stretch shows the usual gap with no estimate."""

    def _http(self, records):
        body = json.dumps(records).encode()
        http = mock.Mock()
        http.fetch.return_value = (200, body)
        return http

    def test_the_previous_snapshot_stays_and_lapses_as_usual(self):
        limit = state.feed_live_limit(WR)
        good_at, bad_at = NOW - limit - timedelta(minutes=1), NOW - timedelta(minutes=5)
        live = H.load("ab511_winterroads_str.json")
        stamp = int((good_at - timedelta(minutes=30)).timestamp())
        live = [dict(w, LastUpdated=stamp, **{"Primary Condition": "Bare Dry"}) for w in live]
        rev, bbox = store.corridor()
        for k, d in self.data.items():
            if k != WR and k in FEEDS and self.meta[k]["checked_at"] is not None:
                store.save_snapshot(k, d, self.meta[k]["checked_at"], rev, bbox if FEEDS[k].corridor else None)
        with mock.patch("road_conditions.store.provider_key", return_value="x"):
            self.assertTrue(worker.run_feed(WR, self._http(live), now=good_at))
            stored = store._snapshot(WR)
            self.assertTrue(stored[2]["records"])
            # Each unread shape: the string garbled into an object, a renamed field, a number.
            for name, bad in {
                    "object": [dict(w, EncodedPolyline={"points": w["EncodedPolyline"]}) for w in live],
                    "renamed": [{("Polyline" if k == "EncodedPolyline" else k): v for k, v in w.items()} for w in live],
                    "number": [dict(w, EncodedPolyline=1) for w in live]}.items():
                with self.subTest(shape=name):
                    self.assertFalse(worker.run_feed(WR, self._http(bad), now=bad_at))
                    self.assertEqual(store._snapshot(WR), stored)          # the good read is kept
                    chk = ProviderCheck.objects.get(key=WR)
                    self.assertEqual((chk.ok, chk.error), (False, "no report has a readable location"))
            data, meta, outdated = store.load_feeds()
        self.assertEqual(outdated, [])
        self.assertEqual(meta[WR]["checked_at"], good_at)

        # Settings: the usual "Not answering" line, with the last good read.
        fm = text.Fmt(False, ZoneInfo("America/Vancouver"))
        checks = {c.key: c for c in ProviderCheck.objects.all()}
        snaps = dict(FeedSnapshot.objects.values_list("key", "checked_at"))
        status = settings_views.source_status(AB_FEEDS, checks, snaps, fm, NOW, dict(REGIONS["AB"], region="AB"),
                                              {AB_KEY}, [])
        self.assertEqual(status["cls"], "amb", status)
        self.assertRegex(status["text"], r"^Not answering: 511 Alberta winter roads · tried .+ · last read ")
        self.assertFalse(status["rejected"])

        reps = self.ab_reports(data)
        self.assertTrue(reps, "the kept snapshot should cover the Alberta sections")
        # Control: the same snapshot, still live, is evidence.
        fresh = dict(copy.deepcopy(meta), **{WR: dict(meta[WR], checked_at=NOW - timedelta(minutes=1))})
        st = self.st(data, fresh)
        self.assertTrue(all(self.row(st, i)["closure_sources"]["road_report"] for i in reps))
        # Past its live limit it is not: the usual gap and no estimate, both directions.
        for direction in ("fwd", "rev"):
            with self.subTest(direction=direction):
                st = self.st(data, meta, direction)
                for idx in reps:
                    row = self.row(st, idx)
                    self.assertEqual((row["state"], row["note"]), ("unknown", state.NO_RECENT_REPORT), idx)
                    self.assertIs(row["closure_sources"]["road_report"], False)
                self.assert_withheld(st, data, meta, direction)


class ParserUpgradeTests(_Trip):
    """0.3.0b1 read the live string-shaped ``EncodedPolyline`` as a list and stored an empty winter
    roads snapshot as a current read. A snapshot stamped by an older parser version is no read at all:
    after the upgrade the Alberta stretches are a gap with no estimate (page and voice), the worker
    reads the feed again at once, and only a good read by the current parser clears it. A failed
    first read leaves it withheld."""

    def _save_old(self):
        rev, bbox = store.corridor()
        for k, d in self.data.items():
            checked = self.meta[k]["checked_at"]
            if checked is None or k not in FEEDS or k == WR:
                continue
            store.save_snapshot(k, d, checked, rev, bbox if FEEDS[k].corridor else None)
        # What 0.3.0b1 left behind: an empty read a minute old, stamped parser 1.
        store.save_snapshot(WR, {"records": []}, NOW - timedelta(minutes=1), rev, bbox)
        FeedSnapshot.objects.filter(key=WR).update(parser=1)
        store._snap_cache.clear()
        return rev, bbox

    def _load(self):
        store._snap_cache.clear()
        with mock.patch("road_conditions.store.provider_key", return_value="x"):
            return store.load_feeds()

    def assert_gap_everywhere(self, data, meta, outdated):
        for direction in ("fwd", "rev"):
            with self.subTest(direction=direction):
                st = self.st(data, meta, direction, outdated=outdated)
                for r in self.rows(st):
                    self.assertEqual((r["state"], r["note"]), ("unknown", state.NO_RECENT_REPORT), r["idx"])
                    self.assertIs(r["closure_sources"]["road_report"], False)
                self.assert_withheld(st, data, meta, direction, outdated=outdated)

    def test_the_winter_roads_parser_is_newer_than_0_3_0b1(self):
        from road_conditions.providers.base import parser_version

        self.assertGreaterEqual(parser_version(WR), 2)

    def test_an_empty_0_3_0b1_snapshot_is_no_read(self):
        self._save_old()
        self.assertEqual(store.outdated_parsers(), {WR})
        self.assertIsNone(store._snapshot(WR))
        data, meta, outdated = self._load()
        self.assertIsNone(meta[WR]["checked_at"])
        self.assertIsNotNone(meta["ab511.events"]["checked_at"])
        self.assert_gap_everywhere(data, meta, outdated)
        # Control: the same row read as current (what 0.3.0b1's stamp-less read did) calls Alberta
        # open with a number, which is the bug.
        FeedSnapshot.objects.filter(key=WR).update(parser=FEEDS[WR].parser)
        data, meta, outdated = self._load()
        self.assertEqual(meta[WR]["checked_at"], NOW - timedelta(minutes=1))
        self.assertTrue(self.st(data, meta, outdated=outdated)["estimate"]["ok"])

    def test_the_worker_reads_an_outdated_feed_now_unless_backing_off(self):
        self._save_old()
        later = datetime.now(timezone.utc) + timedelta(hours=1)
        for k in FEEDS:
            ProviderCheck.objects.update_or_create(key=k, defaults={"ok": True, "next_at": later})

        def tick():
            pool = mock.Mock()
            with mock.patch.object(worker, "_pool", pool), \
                    mock.patch("road_conditions.store.key_ok", return_value=True):
                worker._tick()
            keys = [c.args[1] for c in pool.submit.call_args_list]
            for k in keys:
                worker._feed_locks[k].release()
            return keys

        self.assertEqual(tick(), [WR])                      # due now, though its next poll is an hour away
        ProviderCheck.objects.filter(key=WR).update(ok=False)
        self.assertEqual(tick(), [])                        # a failing feed keeps its backoff
        ProviderCheck.objects.filter(key=WR).update(ok=True)
        rev, bbox = store.corridor()
        store.save_snapshot(WR, self.data[WR], NOW - timedelta(minutes=30), rev, bbox)
        self.assertEqual(store.outdated_parsers(), set())
        self.assertEqual(tick(), [])                        # read by this parser: back on its schedule

    def test_a_failed_first_read_stays_withheld_and_a_good_one_clears_it(self):
        rev, bbox = self._save_old()
        bad = json.dumps([dict(w, EncodedPolyline=7) for w in H.load("ab511_winterroads_str.json")]).encode()
        http = mock.Mock()
        http.fetch.return_value = (200, bad)
        with mock.patch("road_conditions.store.provider_key", return_value="x"):
            self.assertFalse(worker.run_feed(WR, http, now=NOW - timedelta(seconds=30)))
        self.assertEqual(store.outdated_parsers(), {WR})     # the old row stays, and stays no read
        data, meta, outdated = self._load()
        self.assertIsNone(meta[WR]["checked_at"])
        self.assert_gap_everywhere(data, meta, outdated)

        # A good read by this parser replaces the old row, even though the old row is newer.
        self.assertTrue(store.save_snapshot(WR, self.data[WR], NOW - timedelta(minutes=5), rev, bbox))
        self.assertEqual(FeedSnapshot.objects.get(key=WR).parser, FEEDS[WR].parser)
        data, meta, outdated = self._load()
        self.assertEqual(meta[WR]["checked_at"], NOW - timedelta(minutes=5))
        for direction in ("fwd", "rev"):
            with self.subTest(direction=direction):
                st = self.st(data, meta, direction, outdated=outdated)
                self.assertTrue(all(r["closure_current"] for r in self.rows(st)))
                self.assertTrue(st["estimate"]["ok"], st["estimate"])
                self.assertRegex(_banner_html(self.page(data, meta, direction)), r"About \d")
                self.assertIsNotNone(self.say(data, meta, direction)["estimate_min"])

    def test_the_worker_stamps_its_read_with_the_current_parser(self):
        self._save_old()
        live = H.load("ab511_winterroads_str.json")
        stamp = int((NOW - timedelta(hours=1)).timestamp())
        live = [dict(w, LastUpdated=stamp, **{"Primary Condition": "Bare Dry"}) for w in live]
        http = mock.Mock()
        http.fetch.return_value = (200, json.dumps(live).encode())
        with mock.patch("road_conditions.store.provider_key", return_value="x"):
            self.assertTrue(worker.run_feed(WR, http, now=NOW - timedelta(minutes=10)))
        self.assertEqual(FeedSnapshot.objects.get(key=WR).parser, FEEDS[WR].parser)
        self.assertEqual(store.outdated_parsers(), set())
        data, meta, _ = self._load()
        self.assertEqual(meta[WR]["checked_at"], NOW - timedelta(minutes=10))
        self.assertTrue(data[WR]["records"])


# ── 2. a current Closed / Travel Not Recommended speaks while events are down or stale ──

class CurrentWarningWithoutEventsTests(_Trip):
    def setUp(self):
        super().setUp()
        self.idx, ids = next(iter(self.ab_reports().items()))
        self.rid = ids[0]

    def events(self, how):
        meta = copy.deepcopy(self.meta)
        if how == "down":
            meta["ab511.events"] = dict(meta["ab511.events"], checked_at=None, error="HTTP 503")
        else:
            meta["ab511.events"] = dict(meta["ab511.events"],
                                        checked_at=NOW - state.EVENTS_STALE - timedelta(minutes=15))
        return meta

    def with_kind(self, kind, age=timedelta(hours=1)):
        data = copy.deepcopy(self.data)
        self.report(self.rid, data).update(kind=kind, condition=kind, reported_at=(NOW - age).isoformat())
        return data

    def test_a_current_closed_is_relayed(self):
        data = self.with_kind("closed")
        for how in ("down", "stale"):
            meta = self.events(how)
            for direction in ("fwd", "rev"):
                with self.subTest(events=how, direction=direction):
                    st = self.st(data, meta, direction)
                    self.assertEqual(self.row(st, self.idx)["state"], "closed")
                    self.assertEqual(st["state"], "closed")
                    self.assertIsNone(st["estimate"]["rows"][self.idx])
                    self.assert_withheld(st, data, meta, direction, why=estimate.WHY_CLOSED)
                    said = self.say(data, meta, direction)
                    self.assertIn("closed", said["say"].lower())
                    self.assertEqual(said["state"], "closed")

    def test_a_current_travel_not_recommended_is_relayed_and_takes_the_row_minutes(self):
        data = self.with_kind("not_recommended")
        for how in ("down", "stale", None):
            meta = self.events(how) if how else self.meta
            for direction in ("fwd", "rev"):
                with self.subTest(events=how, direction=direction):
                    st = self.st(data, meta, direction)
                    row = self.row(st, self.idx)
                    self.assertEqual(row["state"], "caution")
                    mine = [ln for ln in row["lines"] if not ln["other"]]
                    self.assertTrue(mine[0].get("not_recommended"), [ln["text"] for ln in mine])
                    self.assertIsNone(st["estimate"]["rows"][self.idx])
                    self.assertEqual(st["state"], "caution")
                    self.assertIn("travel not recommended", st["reason"].lower())
                    self.assert_withheld(st, data, meta, direction, why=estimate.WHY_NOT_RECOMMENDED)
                    said = self.say(data, meta, direction)
                    self.assertIn(estimate.SPOKEN_NOT_RECOMMENDED, said["say"])
                    self.assertIn("travel not recommended", said["say"].lower())

    def test_a_lapsed_travel_not_recommended_drives_nothing(self):
        live = state.feed_live_limit(WR)
        cases = {
            "report age": (self.with_kind("not_recommended", state.ROAD_REPORT_STALE + timedelta(hours=1)), self.meta),
            "feed liveness": (self.with_kind("not_recommended"),
                              dict(copy.deepcopy(self.meta), **{WR: dict(self.meta[WR],
                                                                        checked_at=NOW - live - timedelta(minutes=1))})),
        }
        for name, (data, meta) in cases.items():
            for direction in ("fwd", "rev"):
                with self.subTest(lapsed=name, direction=direction):
                    st = self.st(data, meta, direction)
                    row = self.row(st, self.idx)
                    self.assertNotEqual(row["state"], "caution")
                    self.assertEqual(row["note"], state.NO_RECENT_REPORT)
                    self.assertFalse(row["closure_current"])
                    self.assertNotIn("travel not recommended", st["reason"].lower())
                    self.assertIsNotNone(st["estimate"]["rows"][self.idx])
                    self.assert_withheld(st, data, meta, direction)
                    said = self.say(data, meta, direction)
                    self.assertNotIn("travel not recommended", said["say"].lower())


class StartupWarningTests(_Trip):
    """The start-up minute (and a route edit) before the events read: a current Closed or Travel Not
    Recommended from a winter road read that finished first is relayed at once, not hidden behind
    "Checking" while an unrelated caution leads the banner."""

    CASES = (("closed", "closed", "closed", estimate.WHY_CLOSED),
             ("not_recommended", "caution", "travel not recommended", estimate.WHY_NOT_RECOMMENDED))

    def setUp(self):
        super().setUp()
        self.idx, ids = next(iter(self.ab_reports().items()))
        self.rid = ids[0]

    def with_kind(self, kind, age=timedelta(hours=1)):
        data = copy.deepcopy(self.data)
        self.report(self.rid, data).update(kind=kind, condition=kind, reported_at=(NOW - age).isoformat())
        return data

    def cold(self):
        meta = copy.deepcopy(self.meta)
        meta["ab511.events"] = dict(meta["ab511.events"], checked_at=None, error="")
        return meta

    def check(self, data, meta, outdated, want, words, why):
        for direction in ("fwd", "rev"):
            with self.subTest(direction=direction, kind=want):
                st = self.st(data, meta, direction, outdated=outdated)
                row = self.row(st, self.idx)
                self.assertEqual(row["state"], want)
                self.assertEqual(st["state"], want)
                self.assertIn(words, st["reason"].lower())
                self.assertIsNone(st["estimate"]["rows"][self.idx])
                banner, said = self.assert_withheld(st, data, meta, direction, why=why, outdated=outdated)
                self.assertIn(f'data-rc-state="{want}"', banner)
                self.assertEqual(said["state"], want)
                self.assertIn(words, said["say"].lower())
                # The other Alberta rows, with nothing standing, still wait for the events read.
                others = [r for r in self.rows(st) if r["idx"] != self.idx]
                self.assertTrue(others and all(r["state"] == "checking" for r in others))

    def test_cold_start_winter_read_before_events(self):
        meta = self.cold()
        with mock.patch("road_conditions.worker.starting", return_value=True):
            for kind, want, words, why in self.CASES:
                self.check(self.with_kind(kind), meta, (), want, words, why)
            # Nothing standing: the row waits ("Checking"), a lapsed Closed included.
            for data in (self.data, self.with_kind("closed", state.ROAD_REPORT_STALE + timedelta(hours=1))):
                st = self.st(data, meta)
                self.assertEqual(self.row(st, self.idx)["state"], "checking")

    def test_events_snapshot_from_an_older_corridor(self):
        # The route was edited and the winter road read finished first: the events snapshot is for the
        # old corridor, so load_feeds drops it and the trip is "starting" until events are re-read.
        rev, bbox = store.corridor()
        for kind, want, words, why in self.CASES:
            data = self.with_kind(kind)
            FeedSnapshot.objects.all().delete()
            for k, d in data.items():
                checked = self.meta[k]["checked_at"]
                if checked is None or k not in FEEDS:
                    continue
                store.save_snapshot(k, d, checked, rev - 1 if k == "ab511.events" else rev,
                                    bbox if FEEDS[k].corridor else None)
            with mock.patch("road_conditions.store.provider_key", return_value="x"):
                loaded, meta, outdated = store.load_feeds()
            self.assertEqual(outdated, ["ab511.events"])
            self.assertIsNone(meta["ab511.events"]["checked_at"])
            self.check(loaded, meta, outdated, want, words, why)


class WinterFeedLapseStepTests(_Trip):
    """The winter road feed's liveness is closure evidence even when no report matched a section; its
    lapse is a page step, so an open page drops Open and the estimate without a refresh."""

    def test_zero_matched_reports_lapse_before_events(self):
        data, meta = copy.deepcopy(self.data), copy.deepcopy(self.meta)
        data[WR] = dict(data[WR], records=[])
        live = state.feed_live_limit(WR)
        meta[WR] = dict(meta[WR], checked_at=NOW - live + timedelta(minutes=5))
        lapse_at = state.lapse(meta[WR]["checked_at"], live)
        self.assertGreater(state.lapse(meta["ab511.events"]["checked_at"], state.EVENTS_STALE), lapse_at)
        ab = {str(s["idx"]) for s in self.trip.sections if s["region"] == "AB"}
        for direction in ("fwd", "rev"):
            with self.subTest(direction=direction):
                url = f"/?trip={self.trip.pk}&dir={direction}"
                st = self.st(data, meta, direction)
                self.assertTrue(all(r["state"] == "open" and r["closure_sources"]["road_report"]
                                    for r in self.rows(st)))
                self.assertLessEqual(st["expires_at"], state.expiry(meta[WR]["checked_at"], live))
                html = self.render(data, meta, url)
                self.assertTrue(_banner_of(html)[2].startswith("About"), _banner_of(html))
                steps = dict(parse_steps(html))
                self.assertIn(_ms(lapse_at), steps, "the winter feed's lapse is a step")
                step = steps[_ms(lapse_at)]
                self.assertEqual(step["est"], "No estimate")
                self.assertTrue(ab <= set(step["rows"]), (ab, sorted(step["rows"])))
                self.assertTrue(all(step["rows"][i][0] != "open" for i in ab))
                walk(self, data, meta, url)


# ── 3. one provider-wide refusal ──

class _Refusal:
    key = feeds = region = None

    def refused(self, feed):
        meta = copy.deepcopy(self.meta)
        meta[feed] = dict(meta[feed], error=KEY_REJECTED)        # the other feeds keep fresh snapshots
        return meta

    def test_each_keyed_feed_refusing_alone(self):
        for feed in self.feeds:
            meta = self.refused(feed)
            self.assertTrue(all(meta[k]["checked_at"] for k in self.feeds if k != feed))
            for direction in ("fwd", "rev"):
                with self.subTest(feed=feed, direction=direction):
                    st = self.st(None, meta, direction)
                    mine = self.rows(st, self.region)
                    self.assertTrue(mine)
                    for r in mine:
                        self.assertTrue(r["rejected"], r["idx"])
                        self.assertEqual((r["state"], r["note"]), ("unknown", "Road reports unavailable"))
                        self.assertFalse(r["closure_current"])
                    self.assertNotEqual(st["state"], "open")
                    self.assert_withheld(st, self.data, meta, direction)
                    said = self.say(None, meta, direction)
                    for word in ("key", "code", "511", "WSDOT", "Settings"):
                        self.assertNotIn(word, said["say"])

    def cached_warnings(self):
        """``{name: (data, words)}``: current, cached closure or restriction evidence read with the
        key, and the words it would put on the banner or in voice."""
        raise NotImplementedError

    def test_a_refusal_comes_before_cached_closures_and_restrictions(self):
        """Each feed refusing alone, with a still-current closure, restriction or warning in a cached
        snapshot read with the same key: the provider's rows are Unknown, nothing it said reaches the
        banner or voice, and the trip has no number."""
        for name, (data, words) in self.cached_warnings().items():
            for direction in ("fwd", "rev"):
                base = self.st(data, None, direction)
                with self.subTest(case=name, direction=direction, refused=None):
                    # The evidence is current: without the refusal it sets the region's rows.
                    self.assertTrue(any(r["state"] in ("closed", "caution") for r in self.rows(base, self.region)))
                    self.assertTrue(any(words in ln["text"].lower() for r in self.rows(base, self.region)
                                        for ln in r["lines"]))
                for feed in self.feeds:
                    meta = self.refused(feed)
                    with self.subTest(case=name, direction=direction, refused=feed):
                        st = self.st(data, meta, direction)
                        for r in self.rows(st, self.region):
                            self.assertEqual((r["state"], r["note"]), ("unknown", "Road reports unavailable"), r["idx"])
                            self.assertEqual([ln["text"] for ln in r["lines"]], [])
                            if r["pass_state"]:
                                self.assertEqual((r["pass_state"]["reading"], r["pass_state"]["restrictions"]),
                                                 (None, []))
                        self.assertNotEqual(st["state"], "closed")
                        self.assertNotIn(words, st["reason"].lower())
                        self.assert_withheld(st, data, meta, direction)
                        said = self.say(data, meta, direction)
                        self.assertNotEqual(said["state"], "closed")
                        self.assertNotIn(words, said["say"].lower())

    def test_a_refused_key_hides_cameras_like_no_key(self):
        """No thumbnails, counts or map markers for the provider's cameras, whatever its last camera
        read held: a refused key looks like no key (lead ruling). Each feed refusing alone, both ways."""
        no_key = copy.deepcopy(self.meta)
        for k in self.feeds:
            no_key[k] = dict(no_key[k], configured=False, checked_at=None)
        for direction in ("fwd", "rev"):
            _, strips, markers, html = self.cams_shown(None, None, direction, self.region)
            ids = {c for v in strips.values() for c in v}
            self.assertTrue(ids, "the recorded feeds should give this region cameras")
            self.assertEqual({c for v in markers.values() for c in v}, ids)
            cases = {"no key": no_key, **{f"{feed} refused": self.refused(feed) for feed in self.feeds}}
            for name, meta in cases.items():
                with self.subTest(case=name, direction=direction):
                    p, strips, markers, html = self.cams_shown(None, meta, direction, self.region)
                    self.assertTrue(strips)
                    self.assertEqual({k: v for k, v in strips.items() if v}, {})
                    self.assertEqual({k: v for k, v in markers.items() if v}, {})
                    self.assertTrue(all(v["cams_hidden"] for v in p["rows"] if v["idx"] in strips))
                    for cam in ids:
                        self.assertNotIn(cam, html)          # no thumbnail, map marker or proxy URL
                    for idx in strips:
                        row = re.search(rf'<article class="rc-seg[^"]*" id="rc-row-{idx}"[\s\S]*?</article>', html)
                        self.assertNotIn('class="rc-camn"', row.group(0))    # no camera count
                        self.assertIn("No cameras<", row.group(0))

    def test_settings_uses_the_same_rule_and_replacement_forgets_it(self):
        fm = text.Fmt(False, ZoneInfo("America/Vancouver"))
        cfg = dict(REGIONS[self.region], region=self.region)
        rev, bbox = store.corridor()
        for feed in self.feeds:
            with self.subTest(feed=feed):
                ProviderCheck.objects.all().delete()
                FeedSnapshot.objects.all().delete()
                for k in self.feeds:
                    store.save_snapshot(k, self.data[k], NOW - timedelta(minutes=2), rev,
                                        bbox if FEEDS[k].corridor else None)
                    ProviderCheck.objects.create(key=k, checked_at=NOW, ok=k != feed,
                                                 error=KEY_REJECTED if k == feed else "")
                self.assertEqual(store.key_state(self.key, keys={self.key}), "rejected")
                checks = {c.key: c for c in ProviderCheck.objects.all()}
                self.assertTrue(key_refused(self.key, {k: c.error for k, c in checks.items()}))
                status = settings_views.source_status(self.feeds, checks, {k: NOW for k in self.feeds}, fm, NOW,
                                                      cfg, {self.key}, [])
                self.assertTrue(status["rejected"], status)
                self.assertEqual(status["cls"], "err")

                store.forget_key_reads(self.key)
                self.assertEqual(store.key_state(self.key, keys={self.key}), "ok")
                self.assertFalse(FeedSnapshot.objects.filter(key__in=self.feeds).exists())
                for c in ProviderCheck.objects.filter(key__in=self.feeds):
                    self.assertEqual((c.checked_at, c.ok, c.error, c.failures), (None, False, "", 0))
                with mock.patch("road_conditions.store.provider_key", return_value="x"):
                    _, meta, _ = store.load_feeds()
                self.assertTrue(all(meta[k]["checked_at"] is None and not meta[k]["error"] for k in self.feeds))

    def test_a_read_in_flight_when_the_key_is_replaced_is_dropped(self):
        for feed in self.feeds:
            f = FEEDS[feed]
            for outcome in ("refused", "good"):
                with self.subTest(feed=feed, outcome=outcome):
                    ProviderCheck.objects.all().delete()
                    FeedSnapshot.objects.all().delete()

                    def fetch(ctx, feed=feed, outcome=outcome):
                        store.forget_key_reads(self.key)      # replaced while this read was out
                        if outcome == "refused":
                            raise ProviderError(feed, KEY_REJECTED)
                        return {"records": []}

                    with mock.patch.dict(FEEDS, {feed: dataclasses.replace(f, fetch=fetch)}), \
                            mock.patch("road_conditions.store.provider_key", return_value="x"):
                        self.assertFalse(worker.run_feed(feed, None))
                    self.assertFalse(FeedSnapshot.objects.filter(key=feed).exists())
                    self.assertFalse(ProviderCheck.objects.filter(key=feed).exclude(error="").exists())
                    self.assertEqual(store.key_state(self.key, keys={self.key}), "ok")

    def test_a_read_with_the_current_key_is_stored(self):
        feed = self.feeds[0]
        f = FEEDS[feed]
        with mock.patch.dict(FEEDS, {feed: dataclasses.replace(f, fetch=lambda ctx: {"records": []})}), \
                mock.patch("road_conditions.store.provider_key", return_value="x"):
            self.assertTrue(worker.run_feed(feed, None))
            with mock.patch.dict(FEEDS, {feed: dataclasses.replace(
                    f, fetch=mock.Mock(side_effect=ProviderError(feed, KEY_REJECTED)))}):
                worker.run_feed(feed, None)
        self.assertEqual(store.key_state(self.key, keys={self.key}), "rejected")


class AlbertaRefusalTests(_Refusal, _Trip):
    key, feeds, region = AB_KEY, AB_FEEDS, "AB"

    def cached_warnings(self):
        out = {}
        rid = next(iter(self.ab_reports().values()))[0]
        for kind, words in (("closed", "closed"), ("not_recommended", "travel not recommended"),
                            ("covered_ice", "ice-covered road")):
            data = copy.deepcopy(self.data)
            self.report(rid, data).update(kind=kind, condition=kind, reported_at=(NOW - timedelta(hours=1)).isoformat())
            out[f"winter road {kind}"] = (data, words)
        return out

    def test_voice_names_the_region(self):
        said = self.say(None, self.refused(AB_FEEDS[-1]))["say"]
        self.assertIn("The Alberta part isn't reporting.", said)

    def test_the_credit_names_511_alberta_only_while_its_data_is_shown(self):
        AB, BC = REGIONS["AB"]["credit"], REGIONS["BC"]["credit"]
        no_key = copy.deepcopy(self.meta)
        for k in AB_FEEDS:
            no_key[k] = dict(no_key[k], configured=False, checked_at=None)
        refused = copy.deepcopy(self.meta)
        for k in AB_FEEDS:
            refused[k] = dict(refused[k], error=KEY_REJECTED)
        no_stations = copy.deepcopy(self.data)
        no_stations["ab511.stations"] = {"records": []}
        ab_idx = {s["idx"] for s in self.trip.sections if s["region"] == "AB"}
        for direction in ("fwd", "rev"):
            with self.subTest(case="working", direction=direction):
                credit = self.view(None, None, direction)["footer"]["sources"]
                self.assertIn(AB, credit)
                self.assertIn(BC, credit)
                self.assertLess(credit.index(BC), credit.index(AB))    # the trip's region order
            for name, data, meta in (("no key", None, no_key), ("refused", no_stations, refused),
                                     ("no key, no stations", no_stations, no_key)):
                with self.subTest(case=name, direction=direction):
                    credit = self.view(data, meta, direction)["footer"]["sources"]
                    self.assertNotIn("511 Alberta", credit)
                    self.assertIn(BC, credit)
                    html = self.page(data, meta, direction)
                    self.assertNotIn(AB, html)
            with self.subTest(case="refused, a last station reading still shown", direction=direction):
                p = self.view(None, refused, direction)
                shown = [v for v in p["rows"] if v["idx"] in ab_idx and (v["facts"] or {}).get("kind") == "station"]
                self.assertTrue(shown, "the recorded feeds should put a station on an Alberta row")
                self.assertIn(AB, p["footer"]["sources"])       # its data is on screen, so it is credited


class WashingtonRefusalTests(_Refusal, _Trip):
    key, feeds, region = WA_KEY, WA_FEEDS, "WA"
    make_trip = staticmethod(_pullman_trip)
    dest = {"fwd": "to Pullman", "rev": "to Mercer Island"}

    def cached_warnings(self):
        out = {}
        for level, words in (("closed", "closed"), ("chains", "chains required over")):
            data = copy.deepcopy(self.data)
            rep = next(x for x in data["wsdot.passes"]["records"] if SNOQUALMIE in x["name"])
            rep.update(reported_at=(NOW - timedelta(minutes=10)).isoformat(),
                       restrictions=[{"direction": d, "text": f"{level} {d}", "level": level}
                                     for d in ("Eastbound", "Westbound")])
            out[f"pass {level}"] = (data, words)
        data = copy.deepcopy(self.data)
        rep = next(x for x in data["wsdot.passes"]["records"] if SNOQUALMIE in x["name"])
        rep.update(reported_at=(NOW - timedelta(minutes=10)).isoformat(), road_winter=True,
                   road_condition="Compact snow and ice")
        out["pass road winter"] = (data, "snow or ice on the road")
        return out


# ── 4. one estimate treatment for every section without usable reports ──

class EstimateTreatmentTests(_Trip):
    def causes(self):
        missing = copy.deepcopy(self.meta)
        refused = copy.deepcopy(self.meta)
        for k in AB_FEEDS:
            missing[k] = dict(missing[k], configured=False, checked_at=None)
        refused[AB_FEEDS[0]] = dict(refused[AB_FEEDS[0]], error=KEY_REJECTED)
        lapsed = copy.deepcopy(self.data)
        for r in lapsed[WR]["records"]:
            r["reported_at"] = (NOW - state.ROAD_REPORT_STALE - timedelta(hours=1)).isoformat()
        return {"missing key": (self.data, missing), "refused key": (self.data, refused),
                "lapsed report": (lapsed, self.meta)}

    def test_every_cause_gets_the_same_treatment(self):
        for cause, (data, meta) in self.causes().items():
            for direction in ("fwd", "rev"):
                with self.subTest(cause=cause, direction=direction):
                    st = self.st(data, meta, direction)
                    banner, said = self.assert_withheld(st, data, meta, direction)
                    self.assertEqual(estimate.WHY_CHECKING, "Some sections have no road reports")
                    self.assertNotIn("Shown again", banner)
                    self.assertNotIn(state.CLOSURE_NOTE, banner)
                    self.assertIn(estimate.SPOKEN_CHECKING, said["say"])


# ── 5. a caution elsewhere may lead, but says which region isn't reporting ──

class CautionLeadsWhileAlbertaIsSilentTests(_Trip):
    TAIL_DOWN = "Alberta road reports aren’t available right now."
    TAIL_NO_KEY = "Alberta road reports aren’t set up on this hub."

    def check(self, data, meta, tail, spoken, states):
        for direction in ("fwd", "rev"):
            with self.subTest(direction=direction):
                st = self.st(data, meta, direction)
                self.assertEqual(st["state"], "caution", st["reason"])
                self.assertTrue(st["reason"].endswith(tail), st["reason"])
                self.assertEqual(st["reason"].count(tail), 1)
                self.assertTrue(all(r["state"] in states for r in self.rows(st)))
                self.assertTrue(any(r["state"] == "caution" for r in self.rows(st, "BC")))
                self.assert_withheld(st, data, meta, direction)
                said = self.say(data, meta, direction)["say"]
                self.assertIn(spoken, said)

    def test_refused(self):
        meta = copy.deepcopy(self.meta)
        meta["ab511.cameras"] = dict(meta["ab511.cameras"], error=KEY_REJECTED)
        self.check(self.data, meta, self.TAIL_DOWN, "The Alberta part isn't reporting.", ("unknown",))

    def test_stale(self):
        meta = copy.deepcopy(self.meta)
        meta["ab511.events"] = dict(meta["ab511.events"], checked_at=NOW - state.EVENTS_STALE - timedelta(minutes=5))
        self.check(self.data, meta, self.TAIL_DOWN, "The Alberta part isn't reporting.", ("stale", "unknown"))

    def test_no_key(self):
        meta = copy.deepcopy(self.meta)
        for k in AB_FEEDS:
            meta[k] = dict(meta[k], configured=False, checked_at=None)
        self.check(self.data, meta, self.TAIL_NO_KEY, "There's no road data for the Alberta part.", ("nodata",))

    def test_no_key_on_a_quiet_trip_is_the_whole_banner(self):
        """With nothing to caution about in BC, the same words are the whole Unknown banner; the
        all-sections wording stays for a trip with no data at all."""
        meta = copy.deepcopy(self.meta)
        for k in AB_FEEDS:
            meta[k] = dict(meta[k], configured=False, checked_at=None)
        data = copy.deepcopy(self.data)
        for k in ("drivebc.events", "drivebc.hef"):
            data[k] = dict(data[k], records=[])
        for direction in ("fwd", "rev"):
            with self.subTest(direction=direction):
                st = self.st(data, meta, direction)
                self.assertFalse([r["idx"] for r in self.rows(st, "BC") if r["state"] != "open"])
                self.assertEqual((st["state"], st["reason"]), ("unknown", self.TAIL_NO_KEY))
                self.assertIn(self.TAIL_NO_KEY, _banner_html(self.page(data, meta, direction)))
        # Every section without data: the all-sections banner is unchanged.
        st = state._banner(None, [{"region": "AB"}], [{"state": "nodata", "section": {"region": "AB"}, "no_key": True}],
                           {"closed": [], "caution": [], "info": []}, [], "fwd", NOW, None, False)
        self.assertEqual(st, ("unknown", "No road data", "Road reports and cameras for Alberta aren’t set up on this hub."))

    def test_a_lapsed_travel_not_recommended_never_drives_the_banner(self):
        data = copy.deepcopy(self.data)
        for r in data[WR]["records"]:
            r.update(kind="not_recommended", condition="Travel Not Recommended",
                     reported_at=(NOW - state.ROAD_REPORT_STALE - timedelta(minutes=1)).isoformat())
        for direction in ("fwd", "rev"):
            with self.subTest(direction=direction):
                st = self.st(data, None, direction)
                self.assertEqual(st["state"], "caution")
                self.assertNotIn("travel not recommended", st["reason"].lower())
                self.assertTrue(all(r["state"] == "unknown" for r in self.rows(st) if r["idx"] in self.ab_reports(data)))
                self.assert_withheld(st, data, None, direction)


# ── 6. station temperatures ──

class StationUnitTests(SimpleTestCase):
    METRIC = text.Fmt(False, ZoneInfo("America/Edmonton"))
    IMPERIAL = text.Fmt(True, ZoneInfo("America/Edmonton"))

    def station(self, sid):
        body = H.load("ab511_stations.json")
        return next(r for r in ab511.parse_stations(body, None)["records"] if r["id"] == f"ab511:{sid}")

    def test_recorded_values_are_celsius_as_sent(self):
        st = self.station(3261)                       # recorded '-13.4' and '-12.21'
        self.assertEqual((st["air_c"], st["road_c"]), (-13.4, -12.21))
        self.assertEqual((self.METRIC.temp(st["air_c"]), self.METRIC.temp(st["road_c"])), ("−13°C", "−12°C"))
        self.assertEqual((self.IMPERIAL.temp(st["air_c"]), self.IMPERIAL.temp(st["road_c"])), ("8°F", "10°F"))
        st = self.station(3266)                       # '-3.9' and '-7.81'
        self.assertEqual((self.METRIC.temp(st["air_c"]), self.METRIC.temp(st["road_c"])), ("−4°C", "−8°C"))
        self.assertEqual((self.IMPERIAL.temp(st["air_c"]), self.IMPERIAL.temp(st["road_c"])), ("25°F", "18°F"))

    def test_an_explicit_unit_is_honoured(self):
        base = {"Id": 1, "Latitude": 51.1, "Longitude": -115.4, "LastUpdated": 1798302750}
        cases = [({"TemperatureUnit": "°F", "AirTemperature": "14", "PavementTemperature": "-4"}, (-10.0, -20.0)),
                 ({"Units": "Fahrenheit", "AirTemperature": "41", "PavementTemperature": "32"}, (5.0, 0.0)),
                 ({"TemperatureUnit": "C", "AirTemperature": "-8.5", "PavementTemperature": "-11"}, (-8.5, -11.0)),
                 ({"AirTemperature": "-8.5", "PavementTemperature": None}, (-8.5, None))]
        for extra, want in cases:
            with self.subTest(extra=extra):
                (st,) = ab511.parse_stations([dict(base, **extra)], None)["records"]
                self.assertEqual((st["air_c"], st["road_c"]), want)
        (st,) = ab511.parse_stations([dict(base, TemperatureUnit="F", AirTemperature="10")], None)["records"]
        self.assertAlmostEqual(st["air_c"], -12.222222, places=5)    # not rounded at parse time
        self.assertEqual((self.METRIC.temp(st["air_c"]), self.IMPERIAL.temp(st["air_c"])), ("−12°C", "10°F"))

    def test_only_known_unit_fields_are_honoured(self):
        base = {"Id": 1, "Latitude": 51.1, "Longitude": -115.4, "LastUpdated": 1798302750,
                "AirTemperature": "-8.5", "PavementTemperature": "-11"}
        # Fields that merely contain "unit", or name another quantity's unit: °C as sent.
        for extra in ({"WindSpeedUnit": "F"}, {"VisibilityUnits": "Fahrenheit"}, {"CommunityUnit": "F"},
                      {"MaintenanceUnitName": "F"}, {"Unitless": "F"}):
            with self.subTest(extra=extra):
                (st,) = ab511.parse_stations([dict(base, **extra)], None)["records"]
                self.assertEqual((st["air_c"], st["road_c"]), (-8.5, -11.0))
        for name in sorted(ab511.UNIT_FIELDS) + ["TEMPERATUREUNIT", "TemperatureUnit"]:
            with self.subTest(field=name):
                (st,) = ab511.parse_stations([dict(base, **{name: "F", "AirTemperature": "14"})], None)["records"]
                self.assertEqual(st["air_c"], -10.0)


class StationLabelTests(SimpleTestCase):
    """"{Town} weather station" within towns.NEAR of a town, "Weather station near {Town}" further
    out; the line never starts with a lowercase "near"."""

    def render(self, name):
        from django.template.loader import render_to_string

        r = {"state": "open", "lines": [], "facts": {"kind": "station", "name": name, "label": text.station_label(name),
                                                      "air": "−8°C", "road": "−11°C", "stale": True, "time": "11:48 AM"}}
        html = render_to_string("road_conditions/_rowinfo.html", {"r": r})
        return re.sub(r"<[^>]+>|\s+", " ", re.search(r'<div class="rc-stn">[\s\S]*?</div>', html).group(0)).split()

    def test_both_forms(self):
        from road_conditions import towns

        self.assertEqual(text.station_label("Lake Louise"), "Lake Louise weather station")
        self.assertEqual(text.station_label("near Canmore"), "Weather station near Canmore")
        self.assertEqual(text.station_label("near Canmore", False), "weather station near Canmore")
        self.assertEqual(text.station_label("Weather station"), "Weather station")
        self.assertEqual(text.station_label(""), "Weather station")
        self.assertEqual(text.station_label("Coquihalla Summit"), "Coquihalla Summit weather station")
        # Real names for real points on the Airdrie route: one in a town, one between towns.
        route = segments.route_from_osrm(H.load("osrm_airdrie.json"))
        pts = segments.decode_polyline(route["polyline"])
        near_pt = next(p for p in pts if towns.nearest(*p)[1] > towns.NEAR)
        in_pt = next(p for p in pts if towns.nearest(*p)[1] < towns.NEAR / 3)
        far, close = ab511.station_name(*near_pt), ab511.station_name(*in_pt)
        town = towns.nearest(*near_pt)[0]
        self.assertEqual(far, f"near {town}")
        self.assertEqual(text.station_label(far), f"Weather station near {town}")
        self.assertEqual(text.station_label(close), f"{towns.nearest(*in_pt)[0]} weather station")
        for name, label in ((far, f"Weather station near {town}"), (close, f"{close} weather station")):
            with self.subTest(name=name):
                line = " ".join(self.render(name))
                self.assertTrue(line.startswith(label + ": air −8°C, road −11°C"), line)
                self.assertFalse(line.lower().startswith("near"), line)

    def test_the_report_time_never_splits(self):
        from django.template.loader import render_to_string

        for stale in (False, True):
            r = {"state": "open", "lines": [], "report": {"kind": "report", "provider": "511 Alberta",
                                                         "words": "bare and dry", "time": "11:48 AM", "stale": stale}}
            html = render_to_string("road_conditions/_rowinfo.html", {"r": r})
            self.assertRegex(html, r'<span class="[^"]*\brc-nw\b[^"]*">(?:(?!</span>)[\s\S])*11:48 AM\s*</span>')
        css = (Path(__file__).parents[1] / "static" / "road_conditions" / "road.css").read_text(encoding="utf-8")
        self.assertRegex(css, r"\.rc-nw\s*\{\s*white-space:\s*nowrap")


# ── 7. stored trips are re-cut for the current regions ──

class UpgradeSectionsTests(TestCase):
    def setUp(self):
        self.trip = _airdrie_trip()
        self.old = json.loads((FIXTURES / "airdrie_sections_0_2_0b7.json").read_text("utf-8"))
        Trip.objects.filter(pk=self.trip.pk).update(sections=self.old, sections_key="")
        self.rev = Trip.objects.get(pk=self.trip.pk).revision

    def test_commit_trip_records_the_key(self):
        t = _pullman_trip()
        self.assertEqual(t.sections_key, segments.sections_key())

    def test_recut_once_then_idempotent(self):
        self.assertEqual(store.upgrade_sections(), [self.trip.pk])
        t = Trip.objects.get(pk=self.trip.pk)
        self.assertEqual(t.revision, self.rev + 1)
        self.assertEqual(t.sections_key, segments.sections_key())
        self.assertIn("AB", {s["region"] for s in t.sections})
        self.assertEqual(store.upgrade_sections(), [])
        self.assertEqual(Trip.objects.get(pk=self.trip.pk).revision, self.rev + 1)

    def test_unchanged_sections_only_record_the_key(self):
        secs = segments.build_sections(self.trip.route, "Sun Peaks", "Airdrie")
        Trip.objects.filter(pk=self.trip.pk).update(sections=secs, sections_key="old")
        self.assertEqual(store.upgrade_sections(), [])
        t = Trip.objects.get(pk=self.trip.pk)
        self.assertEqual((t.revision, t.sections_key), (self.rev, segments.sections_key()))

    def test_an_edit_during_the_recut_wins(self):
        real = segments.build_sections

        def edited_meanwhile(*a, **kw):
            Trip.objects.filter(pk=self.trip.pk).update(revision=self.rev + 5, sections=[{"edited": True}])
            return real(*a, **kw)

        with mock.patch("road_conditions.segments.build_sections", side_effect=edited_meanwhile):
            self.assertEqual(store.upgrade_sections(), [])
        t = Trip.objects.get(pk=self.trip.pk)
        self.assertEqual((t.revision, t.sections, t.sections_key), (self.rev + 5, [{"edited": True}], ""))

    def test_a_trip_that_cant_be_cut_keeps_its_sections(self):
        for effect in (ValueError("crossing gone"), lambda *a, **kw: []):
            with self.subTest(effect=effect), \
                    mock.patch("road_conditions.segments.build_sections", side_effect=effect), \
                    self.assertLogs("road_conditions", "WARNING"):
                self.assertEqual(store.upgrade_sections(), [])
            t = Trip.objects.get(pk=self.trip.pk)
            self.assertEqual((t.sections, t.sections_key, t.revision), (self.old, "", self.rev))
        self.assertEqual(store.upgrade_sections(), [self.trip.pk])      # and is tried again next start

    def test_the_key_changes_with_the_section_data(self):
        k = segments.sections_key()
        segments.sections_key.cache_clear()
        try:
            with mock.patch.object(segments, "SECTION_RULES", segments.SECTION_RULES + 1):
                self.assertNotEqual(segments.sections_key(), k)
        finally:
            segments.sections_key.cache_clear()
        self.assertEqual(segments.sections_key(), k)


class _Stop(BaseException):
    pass


class WorkerStartTests(SimpleTestCase):
    def run_loop(self, upgrade):
        wake = SimpleNamespace(clear=mock.Mock(side_effect=_Stop), wait=mock.Mock(), set=mock.Mock())
        with mock.patch.object(worker, "wait_for_schema"), mock.patch.object(worker, "close_old_connections"), \
                mock.patch.object(worker, "_wake", wake), \
                mock.patch("road_conditions.store.upgrade_sections", upgrade), self.assertRaises(_Stop):
            worker._loop()
        return wake

    def test_the_worker_recuts_trips_before_polling(self):
        upgrade = mock.Mock(return_value=[])
        wake = self.run_loop(upgrade)
        upgrade.assert_called_once_with()
        wake.clear.assert_called_once()           # then the poll loop starts

    def test_a_failed_recut_never_stops_polling(self):
        with self.assertLogs("road_conditions", "ERROR"):
            wake = self.run_loop(mock.Mock(side_effect=RuntimeError("db")))
        wake.clear.assert_called_once()
