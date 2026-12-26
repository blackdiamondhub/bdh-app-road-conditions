"""One closure-expiry rule for every closure source (``state.CLOSURE_SOURCES``).

The class of bug: a closure that disappears only because the evidence for it lapsed turning back
into a drive time, through some source or some direction the rule forgot (a WSDOT pass report did:
first on any later timestamp, then on a fresh report that spoke only of the other direction).

The rule (``state.covers``), asymmetric: when a direction is uncertain, closure evidence applies to
both directions and reopening evidence to neither. Evidence restores a drive time only for a
direction it covers explicitly and unambiguously; "no direction" counts as every direction only
where the source genuinely means that (a whole-feed events read with the closure gone), never when
our bearing match is unsure. Every closure feed is a row in one table, and a source
added to ``CLOSURE_SOURCES`` without a row fails ``test_every_closure_source_is_in_the_table``.

For each row, with only that row's evidence lapsing (everything else current):
- before the lapse: Closed, no drive time;
- after it (fresh render, the frozen page's steps, voice): Unknown, no number, "Checking for closures"
  (or "No recent road report" for a lapsed winter road report);
- an unrelated fresh update (another feed for the same section) changes nothing;
- the direction-mismatch row: a report covering only the other direction leaves mine without a
  drive time while the other direction counts it; a source whose reports carry no direction (a
  whole-feed read) lapses and reopens both directions together;
- an applicable reopening (my direction, certainly matched; or a whole-feed read) brings the drive
  time back;
- the certainty table (source × evidence direction × bearing: matched, opposite, ambiguous,
  unknown): the drive time comes back only when the evidence certainly covers my direction.

Also here: more closure changes than any step cap all reach the page, checked at every time the
server's answer can change, emitted as a step or not.
"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
from unittest import mock

from road_conditions import assistant, estimate, present, segments, state, store
from road_conditions.providers import wsdot

from . import helpers as H
from . import variants as V
from .test_steps import CLOSURE, NOW, _banner_of, _event, _ms, _Steps, parse_steps, walk

SNOQUALMIE = "Snoqualmie"
NO_RESTRICTIONS = "No restrictions"


def _pullman_trip():
    route = segments.route_from_osrm(H.load("osrm_pullman.json"))
    f = store.seed_fields()
    f.update(name="Mercer Island ↔ Pullman", origin_label="Mercer Island", origin_lat=47.57, origin_lon=-122.22,
             dest_label="Pullman", dest_lat=46.73, dest_lon=-117.18, crossing="", shown_first=False,
             position=1, route=route, sections=segments.build_sections(route, "Mercer Island", "Pullman"),
             route_source="osrm")
    return store.commit_trip(None, None, f)


def _undirected_feed(feed, closure_id):
    """Refreshes for a whole-feed read: it has no direction, so the only reopening is ``none``."""
    def refresh(data, meta, t, scope):
        if scope != "none":
            return False
        meta[feed]["checked_at"] = t
        data[feed]["records"] = [e for e in data[feed]["records"] if e["id"] != closure_id]
        return True
    return refresh


def _drivebc_events(test):
    """A no-end DriveBC closure on the Sumas trip; only the BC road-report feed lapses (at +30 min)."""
    data, meta, _ = V.build("closed")
    _event(data).update(intervals=[[(NOW - timedelta(hours=1)).isoformat(), None]], alt_intervals=[])
    return {"source": "events", "data": data, "meta": meta, "trip": store.trips()[0], "say": "to the border",
            "url": "/?dir=fwd", "lapse": state.lapse(meta["drivebc.events"]["checked_at"], state.EVENTS_STALE),
            "unrelated": "drivebc.stations", "refresh": _undirected_feed("drivebc.events", CLOSURE), "whole_feed": True}


WSDOT_CLOSURE = {
    "AlertID": 990001, "EventCategory": "Closure", "Priority": "Highest",
    "HeadlineDescription": "I-90 is closed in both directions near Snoqualmie Pass due to a collision.",
    "StartRoadwayLocation": {"RoadName": "090", "Direction": "Both", "MilePost": 47.0,
                             "Latitude": 47.4040, "Longitude": -121.4640},
    "EndRoadwayLocation": {"RoadName": "090", "Direction": "Both", "MilePost": 55.0,
                           "Latitude": 47.4290, "Longitude": -121.3800},
    "StartTime": f"/Date({int((NOW - timedelta(hours=1)).timestamp() * 1000)}-0800)/", "EndTime": None,
}


def _wsdot_alerts(test):
    """A WSDOT highway-alert closure of I-90 near Snoqualmie on the Pullman trip; the alerts read is
    25 min old, so it lapses at +5 min while the pass report and everything else stay current."""
    trip = _pullman_trip()
    data, meta, _ = V.build("open")
    data["wsdot.alerts"]["records"] = data["wsdot.alerts"]["records"] + \
        wsdot.parse_alerts([WSDOT_CLOSURE], None)["records"]
    meta["wsdot.alerts"]["checked_at"] = NOW - timedelta(minutes=25)
    return {"source": "events", "data": data, "meta": meta, "trip": trip, "say": "to Pullman",
            "url": f"/?trip={trip.pk}&dir=fwd", "lapse": state.lapse(meta["wsdot.alerts"]["checked_at"],
                                                                     state.EVENTS_STALE),
            "unrelated": "wsdot.weather", "refresh": _undirected_feed("wsdot.alerts", "wsdot:990001"), "whole_feed": True}


def _pass_refresh(data, meta, t, scope):
    """A newer Snoqualmie report whose only restriction line is for ``scope``: ``other`` (westbound,
    the Pullman trip's reverse), ``mine`` (eastbound) or ``none`` (no direction)."""
    rep = next(x for x in data["wsdot.passes"]["records"] if SNOQUALMIE in x["name"])
    way = {"other": "Westbound", "mine": "Eastbound", "none": ""}[scope]
    rep.update(reported_at=t.isoformat(), restrictions=[{"direction": way, "text": NO_RESTRICTIONS, "level": "none"}])
    return True


def _wsdot_pass(test):
    """A WSDOT closure of Snoqualmie Pass eastbound on the Pullman trip, its report 5 min short of the
    report-age limit, so it lapses at +5 min while the WSDOT alerts feed (+30 min) and everything else
    stay current."""
    trip = _pullman_trip()
    data, meta, _ = V.build("open")
    rep = next(x for x in data["wsdot.passes"]["records"] if SNOQUALMIE in x["name"])
    at = NOW - state.PASS_STALE + timedelta(minutes=5)
    rep.update(reported_at=at.isoformat(),
               restrictions=[{"direction": "Eastbound", "text": "Pass closed due to collision.", "level": "closed"},
                             {"direction": "Westbound", "text": NO_RESTRICTIONS, "level": "none"}])
    return {"source": "wsdot_pass", "data": data, "meta": meta, "trip": trip, "say": "to Pullman",
            "url": f"/?trip={trip.pk}&dir=fwd", "lapse": state.lapse(at, state.PASS_STALE),
            "unrelated": "wsdot.weather", "refresh": _pass_refresh, "whole_feed": False}


def _wsdot_pass_feed(test):
    """The same pass closure with a fresh report (10 min old), but the passes feed last read 25 min
    ago: the feed's liveness lapses at +5 min, and with it the report's word."""
    sc = _wsdot_pass(test)
    rep = next(x for x in sc["data"]["wsdot.passes"]["records"] if SNOQUALMIE in x["name"])
    rep.update(reported_at=(NOW - timedelta(minutes=10)).isoformat())
    read = NOW - timedelta(minutes=25)
    sc["meta"]["wsdot.passes"]["checked_at"] = read
    sc["lapse"] = state.lapse(read, state.feed_live_limit("wsdot.passes"))

    def refresh(data, meta, t, scope):
        _pass_refresh(data, meta, t, scope)
        meta["wsdot.passes"]["checked_at"] = t
        return True
    sc["refresh"] = refresh
    return sc


def _airdrie_trip():
    route = segments.route_from_osrm(H.load("osrm_airdrie.json"))
    f = store.seed_fields()
    f.update(name="Sun Peaks ↔ Airdrie", origin_label="Sun Peaks", origin_lat=50.88, origin_lon=-119.89,
             dest_label="Airdrie", dest_lat=51.29, dest_lon=-114.01, crossing="", shown_first=False,
             position=1, route=route, sections=segments.build_sections(route, "Sun Peaks", "Airdrie"),
             route_source="osrm")
    return store.commit_trip(None, None, f)


def _ab_road_report(test):
    """A 511 Alberta winter road report saying Closed on the Airdrie trip's first Alberta stretch, its
    report 5 min short of its limit (``state.ROAD_REPORT_STALE``), so it lapses at +5 min while every other report (an hour
    old), the Alberta events read and everything else stay current. Reports carry no direction."""
    from road_conditions import match

    trip = _airdrie_trip()
    data, meta, _ = V.build("open")
    for r in data["ab511.winterroads"]["records"]:
        r.update(reported_at=(NOW - timedelta(hours=1)).isoformat(), kind="bare_dry", condition="Bare Dry",
                 visibility="good")
    secs = trip.sections
    m = match.match_trip(H.roads(secs), secs, segments.line_of(trip.route), data)
    first_ab = next(s for s in secs if s["region"] == "AB")
    rid = m["sections"][first_ab["idx"]]["road_reports"][0]["id"]
    at = NOW - state.ROAD_REPORT_STALE + timedelta(minutes=5)
    rep = next(r for r in data["ab511.winterroads"]["records"] if r["id"] == rid)
    rep.update(reported_at=at.isoformat(), kind="closed", condition="Closed")

    def refresh(data, meta, t, scope):
        if scope != "none":
            return False
        rep = next(r for r in data["ab511.winterroads"]["records"] if r["id"] == rid)
        rep.update(reported_at=t.isoformat(), kind="bare_dry", condition="Bare Dry")
        meta["ab511.winterroads"]["checked_at"] = t
        return True
    return {"source": "road_report", "data": data, "meta": meta, "trip": trip, "say": "to Airdrie",
            "url": f"/?trip={trip.pk}&dir=fwd", "lapse": state.lapse(at, state.ROAD_REPORT_STALE),
            "unrelated": "ab511.stations", "refresh": refresh, "whole_feed": True,
            # The recorded trip has current cautions elsewhere (DriveBC and 511 Alberta events), and a
            # current caution outranks an Unknown section in the banner (state._banner). The rule held
            # here is the number: never back once the report lapses.
            "after": ("unknown", "caution")}


# feed → (closure source, scenario)
SCENARIOS = {"drivebc.events": ("events", _drivebc_events), "wsdot.alerts": ("events", _wsdot_alerts),
             "wsdot.passes": ("wsdot_pass", _wsdot_pass), "wsdot.passes feed": ("wsdot_pass", _wsdot_pass_feed),
             "ab511.winterroads": ("road_report", _ab_road_report)}


class ClosureSourceTableTests(_Steps):
    def test_every_closure_source_is_in_the_table(self):
        self.assertEqual({src for src, _ in SCENARIOS.values()}, set(state.CLOSURE_SOURCES))

    def _st(self, sc, t, direction="fwd", data=None, meta=None):
        store._match_cache.clear()
        loaded = (data or sc["data"], meta or sc["meta"], [])
        with mock.patch.multiple("road_conditions.store", load_feeds=mock.Mock(return_value=loaded),
                                 provider_key=mock.Mock(return_value="x")):
            return store.trip_state(store.get_trip(sc["trip"].pk), direction, t)

    def _voice(self, sc, t):
        store._match_cache.clear()
        with mock.patch.multiple("road_conditions.store", load_feeds=mock.Mock(return_value=(sc["data"], sc["meta"], [])),
                                 provider_key=mock.Mock(return_value="x")):
            return assistant.summary({"trip": sc["trip"].name, "direction": sc["say"]}, now=t, wait=0).answer

    def _no_time(self, st, msg):
        self.assertFalse(st["estimate"]["ok"], msg)
        self.assertIsNone(st["estimate"]["minutes"], msg)
        self.assertEqual(st["estimate"]["why"], estimate.WHY_CHECKING, msg)
        self.assertTrue(any(r["note"] in (state.CLOSURE_NOTE, state.NO_RECENT_REPORT) or r["state"] == "stale"
                            for r in st["rows"]), msg)

    def _a_time(self, st, msg):
        self.assertTrue(all(r["closure_current"] for r in st["rows"]), msg)
        self.assertIsNotNone(st["estimate"]["minutes"], (msg, st["estimate"]))
        self.assertNotEqual(st["state"], "closed", msg)

    def test_a_lapsed_closure_source_is_unknown_with_no_drive_time(self):
        for feed, (source, build) in SCENARIOS.items():
            with self.subTest(feed=feed):
                sc = build(self)
                before, after = sc["lapse"] - timedelta(seconds=1), sc["lapse"] + timedelta(seconds=1)
                # Only this source lapses in the window: every other closure source is still current.
                for t in (before, after):
                    for row in self._st(sc, t)["rows"]:
                        self.assertLessEqual(set(row["closure_sources"]), set(state.CLOSURE_SOURCES))
                        others = {k: v for k, v in row["closure_sources"].items() if k != source}
                        self.assertTrue(all(others.values()), (t, row["idx"], others))

                st = self._st(sc, before)
                self.assertEqual(st["state"], "closed")
                self.assertFalse(st["estimate"]["ok"])
                closed = [r["idx"] for r in st["rows"] if r["state"] == "closed"]
                self.assertTrue(closed)
                self.assertTrue(any(r["closure_sources"].get(source) for r in st["rows"] if r["idx"] in closed))

                st = self._st(sc, after)
                self.assertNotEqual(st["state"], "closed")
                self.assertNotEqual(st["state"], "open")
                lapsed = [r for r in st["rows"] if r["closure_sources"].get(source) is False]
                self.assertTrue(lapsed, "the source's evidence lapsed")
                for r in lapsed:
                    self.assertIn(r["state"], ("unknown", "stale"), r["idx"])
                    self.assertFalse(r["closure_current"])
                self._no_time(st, "after the lapse")

                html = self.at(copy.deepcopy(sc["data"]), sc["meta"], after, sc["url"])
                self.assertEqual(_banner_of(html)[2], "No estimate")
                self.assertIn(estimate.WHY_CHECKING, html)

                said = self._voice(sc, after)
                self.assertIsNone(said["estimate_min"])
                self.assertIn(estimate.SPOKEN_CHECKING, said["say"])

    def _updated(self, sc, t, scope=None, unrelated=False):
        data, meta = copy.deepcopy(sc["data"]), copy.deepcopy(sc["meta"])
        if unrelated:
            meta[sc["unrelated"]]["checked_at"] = t
        ok = True if scope is None else sc["refresh"](data, meta, t, scope)
        return ok, data, meta

    def test_only_evidence_for_my_direction_brings_the_drive_time_back(self):
        for feed, (source, build) in SCENARIOS.items():
            with self.subTest(feed=feed):
                sc = build(self)
                t = sc["lapse"] + timedelta(seconds=30)
                at = t + timedelta(seconds=1)

                # expired closure → unrelated fresh update: still no drive time
                _, data, meta = self._updated(sc, t, unrelated=True)
                self._no_time(self._st(sc, at, data=data, meta=meta), "after an unrelated update")

                # the direction-mismatch row
                ok, data, meta = self._updated(sc, t, scope="other")
                if ok:
                    mine = self._st(sc, at, "fwd", data, meta)
                    self._no_time(mine, "a report for the other direction only")
                    self.assertTrue(any(r["closure_evidence"].get(source) == ["rev"] for r in mine["rows"]))
                    rev = self._st(sc, at, "rev", data, meta)
                    self.assertTrue(all(r["closure_sources"].get(source, True) for r in rev["rows"]),
                                    "the other direction counts it")
                else:
                    # No direction on the source's reports: the lapse holds both directions...
                    self._no_time(self._st(sc, at, "rev"), "the lapse covers the other direction too")
                    # ...and its fresh read reopens both.
                    _, data, meta = self._updated(sc, t, scope="none")
                    self._a_time(self._st(sc, at, "rev", data, meta), "a read with no direction covers rev")

                # an applicable reopening: my direction (certainly matched), or a whole-feed read.
                # A directional report's line with no direction is unsure: it reopens nothing.
                for scope in ("mine", "none"):
                    ok, data, meta = self._updated(sc, t, scope=scope)
                    if not ok:
                        continue
                    st = self._st(sc, at, "fwd", data, meta)
                    if scope == "mine" or sc["whole_feed"]:
                        self._a_time(st, f"reopened ({scope})")
                    else:
                        self._no_time(st, "a line with no direction is no reopening")

    # Bearing certainty for the Pullman trip's Snoqualmie section, travelling fwd (eastbound):
    # the route's bearing there, as the matcher would report it.
    BEARINGS = {"matched": 90.0, "opposite": 270.0, "ambiguous": 0.0, "unknown": None}
    EVIDENCE = {"mine": "E", "other": "W", "none": ""}

    def _with_bearing(self, bearing):
        real = store.matched

        def matched(trip, data, meta):
            hit = copy.deepcopy(real(trip, data, meta))
            for m in hit["sections"].values():
                if "pass_bearing" in m:
                    m["pass_bearing"] = bearing
            return hit
        return mock.patch.object(store, "matched", matched)

    def test_the_drive_time_comes_back_only_when_the_evidence_certainly_covers_me(self):
        """source × evidence direction × bearing certainty. A whole-feed read is the one source that
        genuinely means every direction; everything else needs a certain match onto fwd."""
        for feed, (source, build) in SCENARIOS.items():
            sc = build(self)
            t = sc["lapse"] + timedelta(seconds=30)
            at = t + timedelta(seconds=1)
            for scope, letter in self.EVIDENCE.items():
                for certainty, bearing in self.BEARINGS.items():
                    with self.subTest(feed=feed, evidence=scope, bearing=certainty):
                        ok, data, meta = self._updated(sc, t, scope=scope)
                        if not ok:
                            continue        # a whole-feed source has no directional reports
                        with self._with_bearing(bearing):
                            st = self._st(sc, at, "fwd", data, meta)
                        if sc["whole_feed"]:
                            # The whole-feed read is certain for both directions whatever the bearing...
                            self.assertTrue(all(r["closure_sources"].get(source, True) for r in st["rows"]))
                            # ...but the Pullman trip's pass report shares the section, and its lines
                            # count only under a certain bearing: no drive time otherwise.
                            certain = sc["trip"].name != "Mercer Island ↔ Pullman" or \
                                certainty in ("matched", "opposite")
                        else:
                            from road_conditions.match import certain_way
                            certain = certain_way(letter, bearing) == "fwd"
                            # The table only passes if the uncertain cells really are uncertain.
                            self.assertEqual(certain, (scope, certainty) in {("mine", "matched"),
                                                                             ("other", "opposite")})
                        if certain:
                            self._a_time(st, "certain evidence for my direction")
                        else:
                            self._no_time(st, "uncertain or other-direction evidence restored nothing")
                            self.assertFalse(any(r["state"] == "open" for r in st["rows"]
                                                 if r["closure_sources"].get(source) is False))

    def test_the_frozen_page_never_shows_a_number_after_a_closure_source_lapses(self):
        for feed, (source, build) in SCENARIOS.items():
            with self.subTest(feed=feed):
                sc = build(self)
                html = self.render(sc["data"], sc["meta"], sc["url"])
                self.assertIn(_ms(sc["lapse"]), [at for at, _ in parse_steps(html)], "the lapse is a step")
                seen = walk(self, sc["data"], sc["meta"], sc["url"])
                for at, page, server in seen:
                    with self.subTest(at=at):
                        self.assertEqual(page[2], "No estimate")
                        if at >= _ms(sc["lapse"]):
                            self.assertIn(page[0], sc.get("after", ("unknown",)))
                            self.assertEqual(server[0], page[0])


class DenseClosureTests(_Steps):
    """More closure starts and ends than any step cap: all of them are steps, and at every time the
    server's answer can change (a step or not) the page and the server agree on closures."""

    def test_every_closure_change_reaches_the_page(self):
        data, meta, _ = V.build("open")
        base = _event(V.build("closed")[0])
        data["drivebc.events"]["records"] = [e for e in data["drivebc.events"]["records"] if e["id"] != CLOSURE]
        for i in range(40):
            ev = copy.deepcopy(base)
            s = NOW + timedelta(seconds=2 + i * 6)
            ev.update(id=f"drivebc:SHORT-{i}", intervals=[[s.isoformat(), (s + timedelta(seconds=3)).isoformat()]],
                      alt_intervals=[])
            data["drivebc.events"]["records"].append(ev)
        store._match_cache.clear()
        with mock.patch.multiple("road_conditions.store", load_feeds=mock.Mock(return_value=(data, meta, [])),
                                 provider_key=mock.Mock(return_value="x")):
            st = store.trip_state(store.trips()[0], "fwd", NOW)
            kinds = store.change_times(st, NOW, kinds=True)
        crit = {_ms(t) for t, c in kinds if c}
        self.assertGreater(len(crit), present.MAX_STEPS)

        html = self.render(data, meta)
        steps = parse_steps(html)
        self.assertLessEqual(crit, {at for at, _ in steps}, "no closure time is left out")

        page = _banner_of(html)
        applied = iter(steps)
        pending = next(applied, None)
        closed_at = set()
        for at in sorted({a for t, _ in kinds for a in (_ms(t) - 1000, _ms(t))}):
            while pending is not None and pending[0] <= at:
                s = pending[1]
                if s["banner"]:
                    page = (s["banner"], s["word"], s["est"])
                pending = next(applied, None)
            t = datetime.fromtimestamp(at / 1000, timezone.utc)
            if t <= NOW:
                continue
            server = _banner_of(self.at(copy.deepcopy(data), meta, t))
            with self.subTest(at=t.isoformat(), page=page, server=server):
                self.assertEqual(page[0] == "closed", server[0] == "closed")
                if page[2] and page[2].startswith("About"):
                    self.assertEqual(page[2], server[2])
            if page[0] == "closed":
                closed_at.add(at)
        starts = {_ms(NOW + timedelta(seconds=2 + i * 6)) for i in range(40)}
        self.assertLessEqual(starts, closed_at, "every closure was on the page")
