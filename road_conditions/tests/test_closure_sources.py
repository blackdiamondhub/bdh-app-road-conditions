"""One closure-expiry rule for every closure source (``state.CLOSURE_SOURCES``).

The class of bug: a closure that disappears only because the evidence for it lapsed turning back
into a drive time, through some source the rule forgot (a WSDOT pass report did, while the events
gate only watched the road-report feeds). Every source is a row in one table; a source added to
``CLOSURE_SOURCES`` without a row here fails ``test_every_closure_source_is_in_the_table``.

For each source, with only that source's evidence lapsing (everything else still current):
- before the lapse: Closed, no drive time;
- after it, on a fresh render, on the frozen page's steps and in the voice answer: the section is
  Unknown, there is no number, and the reason is "Checking for closures".

Also here: more closure changes than any step cap all reach the page, checked at every time the
server's answer can change, emitted as a step or not.
"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
from unittest import mock

from road_conditions import assistant, estimate, present, segments, state, store

from . import helpers as H
from . import variants as V
from .test_steps import CLOSURE, NOW, _banner_of, _event, _ms, _Steps, parse_steps, walk

SNOQUALMIE = "Snoqualmie"


def _pullman_trip():
    route = segments.route_from_osrm(H.load("osrm_pullman.json"))
    f = store.seed_fields()
    f.update(name="Mercer Island ↔ Pullman", origin_label="Mercer Island", origin_lat=47.57, origin_lon=-122.22,
             dest_label="Pullman", dest_lat=46.73, dest_lon=-117.18, crossing="", shown_first=False,
             position=1, route=route, sections=segments.build_sections(route, "Mercer Island", "Pullman"),
             route_source="osrm")
    return store.commit_trip(None, None, f)


def _events(test):
    """A no-end DriveBC closure on the Sumas trip; only the BC road-report feed lapses (at +30 min)."""
    data, meta, _ = V.build("closed")
    _event(data).update(intervals=[[(NOW - timedelta(hours=1)).isoformat(), None]], alt_intervals=[])
    lapse = state.lapse(meta["drivebc.events"]["checked_at"], state.EVENTS_STALE)
    return {"data": data, "meta": meta, "url": "/?dir=fwd", "trip": store.trips()[0], "say": "to the border",
            "lapse": lapse}


def _wsdot_pass(test):
    """A WSDOT closure of Snoqualmie Pass eastbound on the Pullman trip, its report 85 min old, so
    it lapses at +5 min while the WSDOT alerts feed (+30 min) and everything else stay current."""
    trip = _pullman_trip()
    data, meta, _ = V.build("open")
    rep = next(x for x in data["wsdot.passes"]["records"] if SNOQUALMIE in x["name"])
    at = NOW - timedelta(minutes=85)
    rep.update(reported_at=at.isoformat(),
               restrictions=[{"direction": "Eastbound", "text": "Pass closed due to collision.", "level": "closed"},
                             {"direction": "Westbound", "text": "No restrictions", "level": "none"}])
    return {"data": data, "meta": meta, "url": f"/?trip={trip.pk}&dir=fwd", "trip": trip, "say": "to Pullman",
            "lapse": state.lapse(at, state.PASS_STALE)}


SCENARIOS = {"events": _events, "wsdot_pass": _wsdot_pass}


class ClosureSourceTableTests(_Steps):
    def test_every_closure_source_is_in_the_table(self):
        self.assertEqual(set(SCENARIOS), set(state.CLOSURE_SOURCES))

    def _st(self, sc, t):
        store._match_cache.clear()
        with mock.patch.multiple("road_conditions.store", load_feeds=mock.Mock(return_value=(sc["data"], sc["meta"], [])),
                                 wsdot_code=mock.Mock(return_value="x")):
            return store.trip_state(store.get_trip(sc["trip"].pk), "fwd", t)

    def _voice(self, sc, t):
        store._match_cache.clear()
        with mock.patch.multiple("road_conditions.store", load_feeds=mock.Mock(return_value=(sc["data"], sc["meta"], [])),
                                 wsdot_code=mock.Mock(return_value="x")):
            return assistant.summary({"trip": sc["trip"].name, "direction": sc["say"]}, now=t, wait=0).answer

    def test_a_lapsed_closure_source_is_unknown_with_no_drive_time(self):
        for source, build in SCENARIOS.items():
            with self.subTest(source=source):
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
                self.assertFalse(st["estimate"]["ok"])
                self.assertIsNone(st["estimate"]["minutes"])
                self.assertEqual(st["estimate"]["why"], estimate.WHY_CHECKING)

                html = self.at(copy.deepcopy(sc["data"]), sc["meta"], after, sc["url"])
                self.assertEqual(_banner_of(html)[2], "No estimate")
                self.assertIn(estimate.WHY_CHECKING, html)

                said = self._voice(sc, after)
                self.assertIsNone(said["estimate_min"])
                self.assertIn(estimate.SPOKEN_CHECKING, said["say"])

    def test_the_frozen_page_never_shows_a_number_after_a_closure_source_lapses(self):
        for source, build in SCENARIOS.items():
            with self.subTest(source=source):
                sc = build(self)
                html = self.render(sc["data"], sc["meta"], sc["url"])
                self.assertIn(_ms(sc["lapse"]), [at for at, _ in parse_steps(html)], "the lapse is a step")
                seen = walk(self, sc["data"], sc["meta"], sc["url"])
                for at, page, server in seen:
                    with self.subTest(at=at):
                        self.assertEqual(page[2], "No estimate")
                        if at >= _ms(sc["lapse"]):
                            self.assertEqual(page[0], "unknown")
                            self.assertEqual(server[0], "unknown")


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
                                 wsdot_code=mock.Mock(return_value="x")):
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
