"""Sections and feed matching on the real Sun Peaks–Sumas seed and the Mercer Island–Pullman route."""
import unittest

from road_conditions import geo, match, segments

from . import helpers as H


def _match(trip_fn):
    trip, secs, line = trip_fn()
    return trip, secs, line, match.match_trip(H.roads(secs), secs, line, H.feed_data())


class SeedTests(unittest.TestCase):
    def test_seed_sections(self):
        seed = segments.seed()
        labels = [s["label"] for s in seed["sections"]]
        self.assertEqual(labels, ["Sun Peaks Rd", "Hwy 5", "Hwy 5 Coquihalla", "Hwy 5 Coquihalla", "Hwy 1", "Hwy 11"])
        self.assertEqual([s["where"] for s in seed["sections"]],
                         ["Sun Peaks Rd", "Hwy 5", "the Coquihalla", "the Coquihalla", "Hwy 1", "Hwy 11"])
        self.assertEqual(seed["sections"][3]["pass"]["name"], "Coquihalla Summit")
        self.assertTrue(all(s["region"] == "BC" for s in seed["sections"]))
        ends = [(s["start"], s["end"]) for s in seed["sections"]]
        for (a0, a1), (b0, b1) in zip(ends, ends[1:]):
            self.assertEqual(a1, b0)
        self.assertAlmostEqual(ends[-1][1] / 1000, 343.5, delta=1)

    def test_seed_ends_at_sumas(self):
        line = segments.line_of(segments.seed()["route"])
        lat, lon = line.point_at(line.length)
        self.assertLess(geo.haversine(lat, lon, 49.00225, -122.2651), 300)


class SumasMatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.trip, cls.secs, cls.line, cls.m = _match(H.sumas)
        cls.by = cls.m["sections"]

    def test_nothing_unplaced(self):
        self.assertEqual(self.m["unplaced"], [])

    def test_slippery_sections_on_the_coquihalla(self):
        ids = {e["id"] for i in (2, 3) for e in self.by[i]["events"]}
        self.assertIn("drivebc:RIDE-109453", ids)
        for i in (0, 1, 5):
            self.assertFalse(any("Slippery" in (e.get("cause") or "") for e in self.by[i]["events"]))

    def test_cross_road_event_not_placed(self):
        # RIDE-108700 is on Hwy 11 north of Hwy 1 (McCallum–Bateman), off this route.
        ids = {e["id"] for s in self.by.values() for e in s["events"]}
        self.assertNotIn("drivebc:RIDE-108700", ids)

    def test_summit_station(self):
        self.assertEqual(self.by[3]["summit"]["name"], "Coquihalla Summit")
        self.assertIsNone(self.by[0]["summit"])
        self.assertIn("pass_bearing", self.by[3])

    def test_cameras_follow_the_road(self):
        self.assertEqual(self.by[0]["cameras"], [])
        self.assertTrue(any("Huntingdon" in c["name"] for c in self.by[5]["cameras"]))
        for i, s in self.by.items():
            sec = self.secs[i]
            ats = [c["at"] for c in s["cameras"]]
            self.assertEqual(ats, sorted(ats))
            for at in ats:
                self.assertTrue(sec["start"] - 1 <= at <= sec["end"] + 1, (i, at))

    def test_chargers(self):
        names = [c["name"] for c in self.by[4]["chargers"]]
        self.assertTrue(any(n.startswith("Hope") for n in names))
        for s in self.by.values():
            for c in s["chargers"]:
                self.assertLessEqual(c["off"], 3000)
                self.assertEqual(c["on_route"], c["off"] < 200)


class PullmanMatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.trip, cls.secs, cls.line, cls.m = _match(H.pullman)
        cls.by = cls.m["sections"]

    def test_sections(self):
        self.assertEqual([s["label"] for s in self.secs][:4], ["I-90", "I-90", "SR 26", "SR 26"])
        self.assertEqual(self.secs[-1]["label"], "US 195")
        self.assertTrue(all(s["region"] == "WA" for s in self.secs))
        self.assertEqual(self.secs[0]["pass"]["name"], "Snoqualmie Pass")

    def test_pass_report_and_summit(self):
        self.assertEqual([p["name"] for p in self.by[0]["pass_reports"]], ["Snoqualmie Pass I-90"])
        self.assertIn("Snoqualmie", self.by[0]["summit"]["name"])

    def test_direction_by_milepost(self):
        evs = self.by[0]["events"]
        self.assertTrue(evs)
        self.assertTrue(all(e["applies"] in ("fwd", "rev", "both") for e in evs))

    def test_nothing_unplaced(self):
        self.assertEqual(self.m["unplaced"], [])

    def test_namer_renames_interior_cuts(self):
        _, secs, _ = H.pullman(namer=lambda lat, lon: "Town")
        self.assertEqual(secs[0]["from"], "Mercer Island")
        self.assertEqual(secs[0]["to"], "Town")
        self.assertEqual(secs[-1]["to"], "Pullman")


class DirectionTests(unittest.TestCase):
    def test_applies(self):
        self.assertEqual(match.applies("N", 0), "fwd")
        self.assertEqual(match.applies("N", 180), "rev")
        self.assertEqual(match.applies("S", 180), "fwd")
        self.assertEqual(match.applies("E", 0), "both")  # perpendicular: can't tell
        self.assertEqual(match.applies("B", 45), "both")

    def test_section_at_boundary_belongs_to_the_ending_section(self):
        secs = segments.seed()["sections"]
        self.assertEqual(segments.section_at(secs, secs[1]["end"])["idx"], 1)
        self.assertEqual(segments.section_at(secs, secs[1]["end"] + 1)["idx"], 2)

    def test_crossing_too_far_raises(self):
        route = segments.route_from_osrm(H.load("osrm_pullman.json"))
        with self.assertRaises(ValueError):
            segments.build_sections(route, "A", "B", crossing={"lat": 49.00225, "lon": -122.2651})
