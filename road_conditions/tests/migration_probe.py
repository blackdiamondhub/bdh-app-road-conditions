"""Run one step of the real-migration test in its own process, on a file-backed SQLite.

``python -m road_conditions.tests.migration_probe <step>`` with
``DJANGO_SETTINGS_MODULE`` pointing at settings whose default database is a
file. Each step prints a JSON dump of every app table, so the test compares
real rows across separate process starts (the way the runtime starts the app).

Steps:
  old     migrate to 0002 (the 0.1.x schema) and write 0.1.x-shaped rows
  latest  migrate everything (an upgrade)
  back    migrate back to 0002 (a rollback)
  start   migrate everything, then do what the worker does on start: re-cut trips saved
          under older section rules, check the schema and read one feed (stubbed) into a snapshot
"""
from __future__ import annotations

import base64
import json
import sys
from datetime import datetime, timezone

import django

T0 = datetime(2026, 12, 5, 20, 0, tzinfo=timezone.utc)


def _dump():
    from django.db import connection

    out = {}
    with connection.cursor() as cur:
        tables = sorted(t for t in connection.introspection.table_names(cur) if t.startswith("road_conditions_"))
        for t in tables:
            cur.execute(f'SELECT * FROM "{t}" ORDER BY id')
            cols = [c[0] for c in cur.description]
            rows = []
            for r in cur.fetchall():
                rows.append({c: (base64.b64encode(bytes(v)).decode() if isinstance(v, (bytes, memoryview)) else v)
                             for c, v in zip(cols, r)})
            out[t] = rows
    return out


def _untimed(route):
    route = {k: v for k, v in route.items() if k != "durations"}
    route["steps"] = [{k: v for k, v in s.items() if k != "duration"} for s in route["steps"]]
    return route


def _cached_trip(apps):
    """A 0.1.x OSRM trip whose route answer is still in the HTTP cache (Mercer Island ↔ Pullman)."""
    import gzip
    from pathlib import Path

    from road_conditions import routing, segments

    body = json.load(gzip.open(Path(__file__).parent / "fixtures" / "osrm_pullman.json.gz"))
    (olon, olat), (dlon, dlat) = body["waypoints"][0]["location"], body["waypoints"][-1]["location"]
    o, d = (round(olat, 5), round(olon, 5)), (round(dlat, 5), round(dlon, 5))
    apps.get_model("road_conditions", "Trip").objects.create(
        name="Cached", origin_label="Mercer Island", origin_lat=o[0], origin_lon=o[1], dest_label="Pullman",
        dest_lat=d[0], dest_lon=d[1], crossing="", shown_first=False, position=2, revision=5,
        route=_untimed(segments.route_from_osrm(body)), sections=[{"idx": 0, "start": 0, "end": 1}],
        route_source="osrm", built_at=T0)
    apps.get_model("road_conditions", "HttpCache").objects.create(
        key=routing._key("osrm", routing.route_url([o, d])), created_at=T0, body=body)


def _airdrie_0_2_trip(apps):
    """Sun Peaks → Airdrie as 0.2.0b7 saved it: the OSRM route, and the sections 0.2.0b7's
    build_sections cut from it (fixture made by running v0.2.0b7's code), BC then "End of coverage"."""
    import gzip
    from pathlib import Path

    from road_conditions import segments

    fix = Path(__file__).parent / "fixtures"
    route = segments.route_from_osrm(json.load(gzip.open(fix / "osrm_airdrie.json.gz")))
    sections = json.loads((fix / "airdrie_sections_0_2_0b7.json").read_text(encoding="utf-8"))
    apps.get_model("road_conditions", "Trip").objects.create(
        name="Airdrie", origin_label="Sun Peaks", origin_lat=50.88, origin_lon=-119.89, dest_label="Airdrie",
        dest_lat=51.29, dest_lon=-114.01, crossing="", shown_first=False, position=3, revision=4,
        route=_untimed(route), sections=sections, route_source="osrm", built_at=T0)


def _old():
    from django.core.management import call_command
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    call_command("migrate", "road_conditions", "0002_seed", verbosity=0)
    apps = MigrationExecutor(connection).loader.project_state(("road_conditions", "0002_seed")).apps
    Trip = apps.get_model("road_conditions", "Trip")
    seed = Trip.objects.get()
    # 0.1.x stored no step durations: strip what today's bundled seed carries.
    seed.route = _untimed(seed.route)
    seed.save()
    _cached_trip(apps)
    _airdrie_0_2_trip(apps)
    Trip.objects.create(
        name="Custom", origin_label="A", origin_lat=47.57, origin_lon=-122.22, dest_label="B", dest_lat=46.73,
        dest_lon=-117.18, crossing="", shown_first=False, position=1, revision=3,
        route={"polyline": "_p~iF~ps|U_ulLnnqC", "distance": 1234.5, "steps": []},
        sections=[{"idx": 0, "start": 0, "end": 1234.5}], route_source="osrm", built_at=T0)
    Snap = apps.get_model("road_conditions", "FeedSnapshot")
    for key, payload in (("superchargers", b"\x78\x9c" + b"S" * 4000), ("drivebc.events", b"\x78\x9cevents"),
                         ("border.cbp", b"\x78\x9ccbp")):
        Snap.objects.create(key=key, checked_at=T0, corridor_rev=1, bbox=[-123, 48, -119, 51], payload=payload,
                            size=len(payload))
    Check = apps.get_model("road_conditions", "ProviderCheck")
    for key in ("superchargers", "drivebc.events", "wsdot.alerts"):
        Check.objects.create(key=key, checked_at=T0, ok=key != "wsdot.alerts", error="", failures=0, next_at=T0)
    apps.get_model("road_conditions", "CamImage").objects.create(
        key="drivebc:123", fetched_at=T0, used_at=T0, image_time=T0, content_type="image/jpeg", size=10,
        file="ab/cd.jpg")
    apps.get_model("road_conditions", "HttpCache").objects.create(key="osrm:abc", created_at=T0,
                                                                  body={"routes": [{"distance": 1}]})
    apps.get_model("road_conditions", "RouteDraft").objects.create(
        token="tok", trip_id=seed.pk, base_revision=seed.revision, inputs_hash="h", inputs={}, route={},
        sections=[], created_at=T0)


def _start():
    from django.core.management import call_command

    call_command("migrate", verbosity=0)
    from road_conditions import worker
    from road_conditions.providers import FEEDS
    from road_conditions.providers.base import Feed

    assert worker.schema_ready()
    from road_conditions import store

    store.upgrade_sections()     # what worker._loop does first
    o = FEEDS["border.cbp"]
    FEEDS["border.cbp"] = Feed(o.key, o.provider, o.label, o.interval_s, o.stale_s,
                               lambda ctx: {"records": [{"port": "Sumas", "minutes": 5}]}, o.needs_key, o.corridor)
    worker.run_feed("border.cbp", http=None, now=datetime.now(timezone.utc))


def main(step):
    django.setup()
    if step == "old":
        _old()
    elif step == "latest":
        from django.core.management import call_command

        call_command("migrate", verbosity=0)
    elif step == "back":
        from django.core.management import call_command

        call_command("migrate", "road_conditions", "0002_seed", verbosity=0)
    elif step == "start":
        _start()
    else:
        raise SystemExit(f"unknown step {step}")
    json.dump(_dump(), sys.stdout, sort_keys=True, default=str)


if __name__ == "__main__":
    main(sys.argv[1])
