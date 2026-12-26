"""The guest page, its fragment and the camera proxy view, on the recorded fixtures."""
from __future__ import annotations

import re
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from django.test import TestCase

from road_conditions import present, store, views
from road_conditions.models import Trip

from . import helpers as H
from . import variants

SUN_PEAKS = SimpleNamespace(latitude=50.88, longitude=-119.89, has_coordinates=True, timezone="America/Vancouver")
APP = Path(__file__).resolve().parents[1]
STATIC = APP / "static" / "road_conditions"
TEMPLATES = APP / "templates" / "road_conditions"


def _load(name):
    # The match cache keys on feed times, and every variant shares the recording's times.
    store._match_cache.clear()
    data, meta, wsdot = variants.build(name)
    return mock.patch.multiple(
        "road_conditions.store", load_feeds=mock.Mock(return_value=(data, meta, [])),
        provider_key=mock.Mock(return_value="x" if wsdot else ""))


class _Base(TestCase):
    client_class = H.AppClient

    def setUp(self):
        store._match_cache.clear()
        for p in (mock.patch("bdh_sdk.location.location", return_value=SUN_PEAKS),
                  mock.patch("road_conditions.views._now", return_value=H.CAPTURED),
                  mock.patch("road_conditions.store.now_utc", return_value=H.CAPTURED),
                  mock.patch("road_conditions.worker.starting", return_value=False),
                  mock.patch("road_conditions.worker.refresh_now")):
            p.start()
            self.addCleanup(p.stop)

    def get(self, url="/", variant="open", steps=False):
        with _load(variant):
            resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        return html if steps else live(html)


def live(html):
    """The page as drawn now, without the later steps it carries (``<template class="rc-step">``)."""
    return re.sub(r'<template class="rc-(?:step|part)"[\s\S]*?</template>', "", html)


class PageTests(_Base):
    def test_road_reports_down_still_shows_cameras(self):
        # DriveBC events never read (e.g. rate-limited at start): Unknown, but cameras and the pass stay.
        store._match_cache.clear()
        data, meta, _ = variants.build("open")
        meta["drivebc.events"]["checked_at"] = None
        with mock.patch.multiple("road_conditions.store", load_feeds=mock.Mock(return_value=(data, meta, [])),
                                 provider_key=mock.Mock(return_value="")):
            html = self.client.get("/").content.decode()
        self.assertIn('data-rc-state="unknown"', html)
        self.assertIn("Road reports unavailable", html)
        self.assertIn("rc-thumb", html)
        self.assertNotIn("No data for this section", html)
        self.assertNotIn("WSDOT access code", html)

    def test_every_variant_renders(self):
        for name in variants.VARIANTS:
            with self.subTest(name):
                html = self.get("/", name)
                self.assertIn('class="rc-banner', html)
                self.assertIn("Coquihalla", html)

    def test_banner_state_per_variant(self):
        want = {"open": "open", "caution": "caution", "closed": "closed", "unknown": "unknown"}
        for name, cls in want.items():
            with self.subTest(name):
                html = self.get("/", name)
                self.assertRegex(html, rf'class="rc-banner {cls}"')

    def test_direction_toggle_and_default(self):
        html = self.get("/")
        self.assertRegex(html, r'dir=fwd" role="button" aria-pressed="true"')
        self.assertIn("To US border", html)
        self.assertIn("To Sun Peaks", html)
        html = self.get("/?dir=rev")
        self.assertRegex(html, r'dir=rev" role="button" aria-pressed="true"')

    def test_stop_row_follows_direction(self):
        fwd, rev = self.get("/?dir=fwd"), self.get("/?dir=rev")
        # The border is a row in route order: last going to it, first coming back.
        self.assertGreater(fwd.index('data-rc-row="border"'), fwd.index('data-rc-row="0"'))
        self.assertLess(rev.index('data-rc-row="border"'), rev.index('data-rc-row="0"'))

    def test_stop_row_sits_at_the_crossing_end_for_either_end_and_direction(self):
        # The class: the stop row placed by direction alone (wrong for a trip whose crossing is its origin).
        def order(html):
            rows = re.findall(r'<article class="rc-seg[^"]*" id="rc-row-\w+" data-rc-row="(\w+)"', html)
            return "first" if rows[0] == "border" else "last" if rows[-1] == "border" else "middle"

        t = store.trips()[0]
        cases = []
        for at_end in (True, False):
            t.route = dict(t.route, crossing_at_end=at_end)
            t.save()
            for d in ("fwd", "rev"):
                # Going towards the crossing it's the last row; leaving from it, the first.
                towards = (d == "fwd") == at_end
                cases.append((at_end, d, order(self.get("/?dir=" + d)), "last" if towards else "first"))
        for at_end, d, got, want in cases:
            with self.subTest(at_end=at_end, dir=d):
                self.assertEqual(got, want)

    def test_one_page_layout_no_side_cards(self):
        html = self.get("/", "caution")
        for gone in ("rc-side-panel", "rc-card", "rc-pass-img", "<aside"):
            self.assertNotIn(gone, html)
        self.assertIn('id="rc-map"', html)
        self.assertIn('id="rc-list"', html)

    def test_pass_sits_in_its_section_row(self):
        html = self.get("/", "caution")
        rows = re.split(r'(?=<article class="rc-seg )', html)
        with_pass = [r for r in rows if 'class="rc-pass"' in r]
        self.assertEqual(len(with_pass), 1, "one pass block, inside one section row")
        self.assertIn("Coquihalla Summit", with_pass[0])
        self.assertIn('class="rc-pbadge"', with_pass[0])

    def test_banner_carries_the_estimate_and_route(self):
        html = self.get("/", "open")
        banner = re.search(r'<section class="rc-banner[\s\S]*?</section>', html).group(0)
        self.assertIn('class="rc-est', banner)
        self.assertRegex(banner, r'class="rc-ev2">About \d+ h( \d+ min)?<')
        self.assertIn("Sun Peaks → US border", banner)
        self.assertEqual(html.count("As of"), 1)   # the banner, nothing else

    def test_rows_show_drive_time(self):
        html = self.get("/", "open")
        times = re.findall(r'<span class="rc-tm">(?:<span class="rc-rd2">[^<]*</span>)?[^<]*· <b>([^<]+)</b>', html)
        self.assertGreaterEqual(len(times), 3)
        for t in times:
            self.assertRegex(t, r"^(\d+ h( \d+ min)?|\d+ min)$")

    def test_closure_withholds_estimate_and_row_time(self):
        html = self.get("/", "closed")
        banner = re.search(r'<section class="rc-banner[\s\S]*?</section>', html).group(0)
        self.assertIn("No estimate", banner)
        self.assertIn("Shown again when it reopens", banner)
        self.assertIn("No time while closed", html)

    def test_estimate_chain_templates_exist(self):
        # Every estimate variant that expires points at a template that is on the page.
        for name in variants.VARIANTS:
            with self.subTest(name):
                html = self.get("/", name)
                for tpl in re.findall(r'class="rc-est[^"]*"[^>]*data-expired-tpl="([^"]+)"', html):
                    self.assertIn(f'<template id="{tpl}">', html)

    def test_chips_have_icon_and_word(self):
        html = self.get("/", "closed")
        for chip in re.findall(r'<span class="rc-chip [a-z]+">(.*?)</span>', html, re.S):
            self.assertIn("<svg", chip)
            self.assertRegex(re.sub(r"<svg.*?</svg>", "", chip, flags=re.S).strip(), r"[A-Za-z]")

    def test_agency_text_only_in_labelled_details(self):
        html = self.get("/", "closed")
        details = re.findall(r'<div class="rc-details">(.*?)</div>', html, re.S)
        self.assertTrue(details)
        for d in details:
            self.assertRegex(d, r'<span class="rc-from">From (DriveBC|WSDOT):</span>')
        data, _, _ = variants.build("closed")
        free = [e["text"] for e in data["drivebc.events"]["records"] if len(e.get("text") or "") > 40]
        outside = re.sub(r'<div class="rc-details">.*?</div>', "", html, flags=re.S)
        for text in free:
            self.assertNotIn(text[:40], outside)
        # Every agency paragraph is inside a closed "Details from …" disclosure (rule 31).
        blocks = re.findall(r'<details class="rc-agency[^"]*">([\s\S]*?)</details>', html)
        self.assertTrue(blocks)
        self.assertEqual(sum(b.count('<div class="rc-details">') for b in blocks), len(details))
        self.assertNotRegex(html, r'<details class="rc-agency[^"]*" open')
        for b in blocks:
            self.assertRegex(b, r"<summary>[\s\S]*?<span>Details from (DriveBC|WSDOT)( and (DriveBC|WSDOT))?</span></summary>")

    def test_pass_station_reading_shown_once(self):
        # Rule 50, one fact once: the pass card shows its summit station; the row doesn't repeat it.
        html = self.get("/", "caution")
        row = next(r for r in re.split(r'(?=<article class="rc-seg )', html) if 'class="rc-pass"' in r)
        self.assertNotIn("Coquihalla Summit weather station", row)
        # The reading itself, counted: the pass card's air temperature appears in the row exactly once.
        air = re.search(r'<div class="rc-v">([^<]+)</div><div class="rc-l">Air</div>', row)
        self.assertIsNotNone(air, "the pass card shows the station's air reading")
        self.assertEqual(row.count(air.group(1)), 1, f"{air.group(1)} shown more than once")

    def test_no_wsdot_code_on_the_pullman_trip(self):
        from road_conditions import segments
        route = segments.route_from_osrm(H.load("osrm_pullman.json"))
        f = store.seed_fields()
        f.update(name="Mercer Island ↔ Pullman", origin_label="Mercer Island", origin_lat=47.57, origin_lon=-122.22,
                 dest_label="Pullman", dest_lat=46.73, dest_lon=-117.18, crossing="", shown_first=False,
                 position=1, route=route, sections=segments.build_sections(route, "Mercer Island", "Pullman"),
                 route_source="osrm")
        t = store.commit_trip(None, None, f)
        html = self.get(f"/?trip={t.pk}", "no_wsdot")
        self.assertIn("No road data", html)
        # Guests never see key wording; an admin gets the one line, outside the banner.
        self.assertNotIn("access code", html)
        self.assertNotIn("rc-admin", html)
        with mock.patch("road_conditions.views.is_admin", return_value=True):
            admin = self.get(f"/?trip={t.pk}", "no_wsdot")
        self.assertIn('<p class="rc-admin">Add a WSDOT access code in Settings → Road Conditions.</p>', admin)
        self.assertIn("No data for this section", html)
        self.assertIn('aria-label="Trip"', html)   # two trips: the picker shows
        self.assertNotIn('rc-seg rc-stop', html)   # no crossing on this trip
        self.assertNotIn('data-rc-row="border"', html)
        html = self.get(f"/?trip={t.pk}", "open")
        self.assertIn("Snoqualmie", html)

    def test_night_class_from_hub_time(self):
        from datetime import timedelta
        with mock.patch("road_conditions.views._now", return_value=H.CAPTURED + timedelta(hours=10)):
            html = self.get("/")  # 20:40 UTC + 10 h = 22:40 PT
        self.assertRegex(html, r'<body class="[^"]*theme-night')
        html = self.get("/")  # 12:40 PT
        self.assertNotRegex(html, r'<body class="[^"]*theme-night')

    def test_compact_view(self):
        html = self.get("/?view=compact")
        self.assertRegex(html, r'<body class="[^"]*rc-compact')

    def test_fragment_is_the_body_only(self):
        html = self.get("/body/")
        self.assertNotIn("<html", html)
        self.assertIn('class="rc-banner', html)

    def test_trip_deleted_mid_render_shows_the_remaining_trip(self):
        first = store.trips()[0]
        other = store.commit_trip(None, None, dict(store.seed_fields(), name="Other", shown_first=False, position=9))
        real = store.trip_state

        def delete_then_read(trip, *a, **kw):
            if trip.pk == other.pk and store.get_trip(other.pk):
                o = store.get_trip(other.pk)
                store.delete_trip(o.pk, o.revision)
            return real(trip, *a, **kw)

        with mock.patch.object(store, "trip_state", delete_then_read):
            html = self.get(f"/?trip={other.pk}")
        self.assertIn(first.name.replace("↔", "&#8596;")[:8], html)
        self.assertNotIn(">Other<", html)

    def test_no_trips(self):
        Trip.objects.all().delete()  # no trips (the app never deletes the last one itself)
        html = self.get("/")
        self.assertIn("No trips yet", html)
        self.assertIn("Settings → Road Conditions", html)

    def test_page_never_waits_on_a_provider(self):
        """A provider that hangs (the poller's job) can't hold the page."""
        gate = threading.Event()
        self.addCleanup(gate.set)

        def hang(*a, **kw):
            gate.wait(5)
        with mock.patch("road_conditions.worker.wait_for", side_effect=hang), \
             mock.patch("road_conditions.worker.refresh_now", side_effect=lambda *a, **kw: None), \
             mock.patch("road_conditions.camproxy.download", side_effect=hang):
            t0 = time.monotonic()
            self.get("/")
            self.assertLess(time.monotonic() - t0, 0.3 + 0.7)  # 300 ms budget; slack for slow CI
        # The page only ever reads stored snapshots.
        src = (APP / "views.py").read_text()
        self.assertNotIn("wait_for", src)

    def test_get_only(self):
        with _load("open"):
            self.assertEqual(self.client.post("/").status_code, 405)


class CameraViewTests(_Base):
    def test_unmatched_camera_is_404(self):
        with _load("open"):
            self.assertEqual(self.client.get("/cam/drivebc:999999").status_code, 404)
            self.assertEqual(self.client.get("/cam/https:%2F%2Fevil.example").status_code, 404)

    def test_matched_camera_headers(self):
        with _load("open"):
            cam = next(c for r in present.page(store.trips()[0], store.trips(), "fwd", H.CAPTURED)["rows"] for c in r["cams"])
        with _load("open"), mock.patch("road_conditions.camproxy.image",
                                       return_value=(b"\xff\xd8jpeg", "text/html", None)):
            resp = self.client.get("/cam/" + cam["id"])
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Content-Type"], "image/jpeg")
        self.assertEqual(resp["X-Content-Type-Options"], "nosniff")
        self.assertEqual(resp["Cache-Control"], "max-age=60")

    def test_no_image_is_404(self):
        with _load("open"):
            cam = next(c for r in present.page(store.trips()[0], store.trips(), "fwd", H.CAPTURED)["rows"] for c in r["cams"])
        with _load("open"), mock.patch("road_conditions.camproxy.image", return_value=None):
            self.assertEqual(self.client.get("/cam/" + cam["id"]).status_code, 404)

    # The class: a camera id that isn't a plain provider token never reaches the proxy, the page or a URL.
    HOSTILE = ("..", "drivebc:..", "drivebc:a.b", "drivebc:a%2Fb", "wsdot:<b>", "drivebc:" + "9" * 41,
               "other:123", "drivebc:", "drivebc:1?x=1", "drivebc:1#x", "drivebc:a b")

    def test_rendered_camera_urls_survive_hub_signing_as_sent(self):
        """The class: a camera URL whose bytes differ from the path the app verifies.

        A signer that signs the path as the browser sent it (the shoot harness, any proxy that
        doesn't re-normalise) gets 403 for ``cam/drivebc%3A608`` because the app checks
        ``get_full_path()``, which shows ``:``. Every URL the page renders must sign as sent.
        """
        from django.test import RequestFactory

        from bdh_sdk.identity import signed_headers, verify

        html = self.get(variant="open")
        srcs = set(re.findall(r'src="(cam/[^"]+)"', html))
        self.assertTrue(srcs)

        def survives(sent):
            req = RequestFactory().get(sent)
            return verify("t", "GET", req.get_full_path(), signed_headers("t", "GET", sent)) is not None

        for src in srcs:
            with self.subTest(src):
                sent = "/road_conditions/" + src.replace("&amp;", "&")
                self.assertTrue(survives(sent), sent)
        self.assertFalse(survives("/road_conditions/" + next(iter(srcs)).replace(":", "%3A")),
                         "the escaped form must be the failing one, or this test proves nothing")

    def test_malformed_ids_are_rejected_before_any_lookup(self):
        with _load("open"), mock.patch("road_conditions.store.camera") as lookup:
            for bad in self.HOSTILE:
                with self.subTest(bad):
                    from urllib.parse import quote
                    resp = self.client.get("/cam/" + quote(bad, safe=""))
                    self.assertIn(resp.status_code, (404, 400))
            lookup.assert_not_called()

    def test_parsers_drop_hostile_ids(self):
        from road_conditions.providers import drivebc, wsdot
        from road_conditions.providers.base import CAM_ID

        good = {"id": 123, "name": "x", "location": {"coordinates": [-121.0, 49.5]},
                "links": {"imageDisplay": "/images/123.jpg"}}
        bad = [dict(good, id=v) for v in ("../settings/", "1/2", "a.b", "<img src=x>", "9" * 50)]
        goods = [dict(good, id=100 + i) for i in range(60)]   # the parser tolerates up to 10% unreadable
        out = drivebc.parse_webcams(goods + bad, None)["records"]
        self.assertEqual(len(out), 60)
        self.assertTrue(all(CAM_ID.fullmatch(c["id"]) for c in out))
        ws = {"CameraID": 9, "IsActive": True, "ImageURL": "https://images.wsdot.wa.gov/x.jpg",
              "CameraLocation": {"Latitude": 47.4, "Longitude": -121.4, "RoadName": "I-90"}, "Title": "Pass"}
        out = wsdot.parse_cameras([ws] + [dict(ws, CameraID=v) for v in ("../x", "a/b", "1?2")], None)["records"]
        self.assertEqual([c["id"] for c in out], ["wsdot:9"])

    def test_page_drops_cached_cameras_with_bad_ids(self):
        store._match_cache.clear()
        data, meta, _ = variants.build("open")
        for c in data["drivebc.webcams"]["records"]:
            c["id"] = "drivebc:../../settings/" + str(c["id"]).split(":")[-1]
        with mock.patch.multiple("road_conditions.store", load_feeds=mock.Mock(return_value=(data, meta, [])),
                                 provider_key=mock.Mock(return_value="x")):
            page = present.page(store.trips()[0], store.trips(), "fwd", H.CAPTURED)
        self.assertFalse([c for r in page["rows"] for c in r["cams"]])
        self.assertFalse([c for s in page["map"]["secs"] for c in s["cams"]])


class PresentTests(_Base):
    def page(self, direction="fwd", variant="open"):
        with _load(variant):
            t = store.trips()[0]
            return present.page(t, store.trips(), direction, H.CAPTURED)

    def test_rows_in_travel_order(self):
        fwd, rev = self.page("fwd"), self.page("rev")
        self.assertEqual([r["idx"] for r in fwd["rows"]], [r["idx"] for r in reversed(rev["rows"])])
        self.assertEqual(fwd["rows"][0]["from"], rev["rows"][-1]["to"])

    def test_cameras_in_travel_order(self):
        with _load("open"):
            t = store.trips()[0]
            st = store.trip_state(t, "fwd", H.CAPTURED)
        at = {c["id"]: c["at"] for s in st["matched"]["sections"].values() for c in s["cameras"]}
        for direction in ("fwd", "rev"):
            rows = self.page(direction)["rows"]
            self.assertTrue(any(len(r["cams"]) > 1 for r in rows))
            for r in rows:
                pos = [at[c["id"]] for c in r["cams"]]
                self.assertEqual(pos, sorted(pos, reverse=direction == "rev"), (direction, r["road"]))

    def test_highway_sections_have_cameras(self):
        rows = self.page()["rows"]
        # Sun Peaks Rd has no DriveBC camera; every highway section does.
        missing = [(r["road"], r["from"]) for r in rows if not r["cams"]]
        self.assertEqual(missing, [("Sun Peaks Rd", "Sun Peaks")])

    def test_border_card(self):
        p = self.page("fwd", "stale_border")
        self.assertFalse(p["border"]["mine"]["fresh"])
        self.assertEqual(p["border"]["stop"], "US border")
        self.assertEqual(self.page("rev")["border"]["stop"], "Canada border")

    def test_footer_credits(self):
        f = self.page()["footer"]["sources"]
        self.assertIn("Open Government Licence – British Columbia", f)
        self.assertIn("CBP, CBSA", f)
        self.assertNotIn("supercharge", f.lower())

    def test_one_as_of_label(self):
        # The banner time reads "As of" fresh, stale and in the client-side "Not updating" template (UX, #3).
        for variant in ("open", "stale_border", "unknown"):
            with self.subTest(variant):
                html = self.get("/", variant)
                self.assertNotRegex(html, r"(?i)last checked|>\s*checked\b")
                for m in re.findall(r'<div class="rc-asof">(.*?)<b>', html, re.S):
                    self.assertEqual(m.strip(), "As of")


class ResponseKindTests(_Base):
    """The app never streams: under ASGI a sync streaming body logs a warning and ties up a thread."""

    def test_page_body_and_camera_are_plain_responses(self):
        from django.http import HttpResponse
        with _load("open"):
            cam = next(c for r in present.page(store.trips()[0], store.trips(), "fwd", H.CAPTURED)["rows"] for c in r["cams"])
            responses = [self.client.get("/"), self.client.get("/body/")]
        with _load("open"), mock.patch("road_conditions.camproxy.image", return_value=(b"\xff\xd8jpeg", "image/jpeg", None)):
            responses.append(self.client.get("/cam/" + cam["id"]))
        for resp in responses:
            with self.subTest(resp.request["PATH_INFO"]):
                self.assertEqual(resp.status_code, 200)
                self.assertFalse(resp.streaming)
                self.assertIsInstance(resp, HttpResponse)


class StaticRuleTests(TestCase):
    def files(self):
        return list(STATIC.rglob("*.css")) + list(STATIC.rglob("*.js")) + list(TEMPLATES.rglob("*.html"))

    def test_no_backdrop_filter(self):
        for f in self.files():
            self.assertNotIn("backdrop-filter", f.read_text(encoding="utf-8"), f.name)

    def test_night_keeps_status_fills(self):
        css = (STATIC / "road.css").read_text(encoding="utf-8")
        for block in re.findall(r"theme-night[^{]*\{([^}]*)\}", css):
            self.assertNotIn("--f-", block)

    def test_no_native_dialogs(self):
        for name in ("road.js", "map.js"):
            js = (STATIC / name).read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"(?<![.\w])(alert|confirm|prompt)\(", js), name)

    def test_map_puts_labels_in_as_text(self):
        # Camera names, towns and pass names come from feeds and admins: never parsed as HTML.
        js = (STATIC / "map.js").read_text(encoding="utf-8")
        for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "html: `", "html: '", 'html: "'):
            self.assertNotIn(bad, js)

    def test_map_touch_targets(self):
        js = (STATIC / "map.js").read_text(encoding="utf-8")
        css = (STATIC / "road.css").read_text(encoding="utf-8")
        # Every tappable marker is 48 x 48; only the non-interactive town dots are smaller.
        sizes = re.findall(r"iconSize: \[(\d+), (\d+)\]", js)
        self.assertIn(("48", "48"), sizes)
        self.assertEqual([s for s in sizes if s != ("48", "48")], [("18", "18")])
        self.assertRegex(js, r"interactive: false, keyboard: false,\s*icon: L\.divIcon\(\{ className: 'rc-mkw', iconSize: \[18, 18\]")
        self.assertRegex(js, r"weight: 48, opacity: 0, className: 'rc-hit'")
        self.assertRegex(css, r"\.rc-mbtn \{[^}]*min-height: 48px")
        self.assertRegex(css, r"\.rc-pv-x \{[^}]*width: 48px; height: 48px")
        self.assertRegex(css, r"\.leaflet-bar a \{[^}]*width: 48px !important; height: 48px !important")

    def test_leaflet_is_vendored_and_pinned(self):
        import base64
        import hashlib
        for f in TEMPLATES.rglob("*.html"):
            self.assertNotRegex(f.read_text(encoding="utf-8"), r"unpkg|cdnjs|jsdelivr", f.name)
        want = {"leaflet.js": "20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo=",
                "leaflet.css": "p4NxAoJBhIIN+hmNHrzRCf9tD/miZyoHS5obTRR9BMY="}
        for name, sri in want.items():
            data = (STATIC / "vendor" / "leaflet" / name).read_bytes()
            self.assertEqual(base64.b64encode(hashlib.sha256(data).digest()).decode(), sri, name)

    def test_touch_targets(self):
        css = (STATIC / "road.css").read_text(encoding="utf-8")
        self.assertRegex(css, r"\.rc-vw-close \{[^}]*width: 64px; height: 64px")
        self.assertRegex(css, r"\.rc-vw-nav \.rc-b \{[^}]*width: 72px; height: 72px")
        self.assertRegex(css, r"\.rc-vw-pnav button \{[^}]*min-height: 56px")
        self.assertRegex(css, r"\.rc-seg-ctl a \{[^}]*min-height: 48px")

    def test_camera_names_wrap_to_two_lines(self):
        css = (STATIC / "road.css").read_text(encoding="utf-8")
        rule = re.search(r"\.rc-thumb \.rc-n \{([^}]*)\}", css).group(1)
        self.assertIn("-webkit-line-clamp: 2", rule)
        self.assertNotIn("nowrap", rule)

    def test_visually_hidden_does_not_need_the_cdn(self):
        css = (STATIC / "road.css").read_text(encoding="utf-8")
        rule = re.search(r"(?m)^\.visually-hidden \{([^}]*)\}", css).group(1)
        for decl in ("position: absolute", "width: 1px", "height: 1px", "clip: rect(0, 0, 0, 0)", "overflow: hidden"):
            self.assertIn(decl, rule)

    def test_every_camera_image_has_the_unavailable_fallback(self):
        # Each <img> showing a proxied camera (src from /cam/) must sit in a frame road.js marks
        # "Image unavailable" on error, or a failed image shows the browser's broken-image icon.
        js = (STATIC / "road.js").read_text(encoding="utf-8")
        frames = set(re.findall(r"\.(rc-[\w-]+)", re.search(r"CAM_FRAMES = '([^']+)'", js).group(1)))
        swept = set(re.findall(r"\.(rc-[\w-]+) > img", re.search(r"function sweepImgs[\s\S]*?\n  \}", js).group(0)))
        found = 0
        for f in TEMPLATES.rglob("*.html"):
            html = re.sub(r"\{%.*?%\}", " ", f.read_text(encoding="utf-8"))  # tags may hold ">"
            for m in re.finditer(r"<img\b[^>]*\bsrc=\"\{\{[^}]*\.src \}\}\"", html):
                found += 1
                parent = re.findall(r"<(?:button|div|a|span)\b[^>]*class=\"([^\"]+)\"[^>]*>(?:(?!</?(?:button|div|a|span)\b)[\s\S])*$",
                                    html[:m.start()])
                self.assertTrue(parent, f"{f.name}: camera <img> with no framing element")
                cls = set(parent[-1].split())
                self.assertTrue(cls & frames, f"{f.name}: camera <img> in {cls} has no 'Image unavailable' fallback")
                self.assertTrue(cls & swept, f"{f.name}: camera <img> in {cls} isn't re-checked after load")
            css = (STATIC / "road.css").read_text(encoding="utf-8")
            self.assertIn(".rc-noimg::after", css)
        self.assertGreaterEqual(found, 1)  # the strip; the map preview builds its frames in map.js


del views  # imported for the patch targets' module load
