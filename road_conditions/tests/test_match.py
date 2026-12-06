"""Sections and feed matching on the real Sun Peaks–Sumas seed and the Mercer Island–Pullman route."""
import re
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


class SectionNamingTests(unittest.TestCase):
    """Boundaries are towns or "near <town>", never a kilometre marker or a road number (UX 1)."""

    BAD = re.compile(r"(?i)^(km|mi|mp|milepost)\s?\d|^(hwy|highway|sr|us|i|route|interstate)[- ]?\d+[a-z]?\b|^\d")

    def _check(self, secs):
        roads = {s["label"].lower() for s in secs}
        for s in secs:
            for end in (s["from"], s["to"]):
                with self.subTest(end=end):
                    self.assertFalse(self.BAD.search(end), end)
                    self.assertNotIn(end.lower(), roads)
            self.assertNotEqual(s["from"], s["to"])

    def test_pullman(self):
        _, secs, _ = H.pullman()
        self._check(secs)
        names = [secs[0]["from"]] + [s["to"] for s in secs]
        self.assertEqual(names[0], "Mercer Island")
        self.assertIn("Cle Elum", names)
        self.assertIn("Colfax", names)
        self.assertEqual(names[-1], "Pullman")

    def test_seeded_sumas(self):
        _, secs, _ = H.sumas()
        self._check(secs)

    def test_sumas_route_rebuilt_from_scratch(self):
        seed = segments.seed()
        secs = segments.build_sections(seed["route"], "Sun Peaks", "the US border")
        self._check(secs)

    def test_far_from_town_says_near(self):
        from road_conditions import towns
        self.assertEqual(towns.name_at(47.1954, -120.9393), "Cle Elum")
        far = towns.name_at(48.6, -121.0)      # North Cascades, ~59 km from Darrington
        self.assertTrue(far.startswith("near "), far)

    def test_hand_picked_places_name_boundaries(self):
        # Small places drivers use (UX, #3) aren't in cities1000; towns_extra.tsv adds them.
        from road_conditions import towns
        for name, lat, lon in (("Vantage", 46.948, -119.988), ("George", 47.079, -119.855),
                               ("Snoqualmie Pass", 47.424, -121.413), ("Coquihalla Summit", 49.598, -121.091),
                               ("Ritzville", 47.127, -118.380)):
            with self.subTest(name):
                self.assertEqual(towns.name_at(lat, lon), name)
        extra = [line.split("\t")[0] for line in towns.EXTRA.read_text(encoding="utf-8").splitlines()
                 if line.strip() and not line.startswith("#")]
        base = {t[0] for t in towns.towns()[:-len(extra)]}
        self.assertFalse(set(extra) & base, "a hand-picked place duplicates a GeoNames one")

    def test_checker_catches_bad_names(self):
        for bad in ("km 105", "Hwy 97C", "SR 26", "I-90", "mp 82"):
            self.assertTrue(self.BAD.search(bad), bad)


class CameraStripTests(unittest.TestCase):
    """One camera per site, capped per section, with short names (UX 2)."""

    MP = re.compile(r"(?i)^(I|SR|US)[- ]?\d+[A-Z]?\s+(at\s+)?MP\s*[\d.]+")

    def _all_picks(self, fn):
        trip, secs, line, m = _match(fn)
        for s in secs:
            for direction_bearing in (0, 90, 180, 270):
                yield s, match.pick_cameras(m["sections"][s["idx"]]["cameras"], direction_bearing)

    def test_cap_sites_and_spread(self):
        for fn in (H.sumas, H.pullman):
            for sec, picks in self._all_picks(fn):
                with self.subTest(trip=fn.__name__, section=sec["idx"]):
                    self.assertLessEqual(len(picks), match.CAMS_PER_SECTION)
                    groups = [c.get("group") for c in picks]
                    self.assertEqual(len(groups), len(set(groups)))
                    ats = [c["at"] for c in picks]
                    self.assertEqual(ats, sorted(ats))
                    self.assertTrue(all(b - a >= match.SITE_GAP for a, b in zip(ats, ats[1:])))

    def test_pullman_i90_spans_the_section(self):
        trip, secs, line, m = _match(H.pullman)
        cams = m["sections"][0]["cameras"]
        picks = match.pick_cameras(cams, 90)
        self.assertEqual(len(picks), match.CAMS_PER_SECTION)
        self.assertEqual(picks[0]["at"], min(c["at"] for c in cams))
        self.assertEqual(picks[-1]["at"], max(c["at"] for c in cams))

    def test_one_washtucna(self):
        trip, secs, line, m = _match(H.pullman)
        names = [c["name"] for s in secs for c in match.pick_cameras(m["sections"][s["idx"]]["cameras"], 90)]
        self.assertEqual(sum(n.startswith("Washtucna") for n in names), 1)

    def test_no_milepost_prefix_in_any_wsdot_name(self):
        for c in H.feed_data()["wsdot.cameras"]["records"]:
            with self.subTest(name=c["name"]):
                self.assertFalse(self.MP.search(c["name"]))
                self.assertFalse(re.search(r"\(\d+\)$", c["name"]))
