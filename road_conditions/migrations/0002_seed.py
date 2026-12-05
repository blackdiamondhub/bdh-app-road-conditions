"""Seed the bundled Sun Peaks ↔ Sumas border trip and the corridor row.

The trip comes from ``data/seed_sumas.json`` (route and sections built by
``tools/build_data.py``), so it works with no routing call. Only runs on an
empty table: an admin who deletes the trip doesn't get it back on upgrade.
"""
from datetime import datetime, timezone

from django.db import migrations

CORRIDOR_PAD = 10_000


def seed(apps, schema_editor):
    from road_conditions import segments
    from road_conditions.geo import Line, decode_polyline

    Trip = apps.get_model("road_conditions", "Trip")
    Corridor = apps.get_model("road_conditions", "Corridor")
    if Trip.objects.exists():
        return
    data = segments.seed()
    route = dict(data["route"], crossing_at_end=True)
    Trip.objects.create(
        name=data["name"], origin_label=data["origin"]["name"], origin_lat=data["origin"]["lat"],
        origin_lon=data["origin"]["lon"], dest_label=data["dest"]["name"], dest_lat=data["dest"]["lat"],
        dest_lon=data["dest"]["lon"], crossing=data["crossing"] or "", shown_first=True, position=0,
        route=route, sections=data["sections"], route_source="bundled",
        built_at=datetime.now(timezone.utc))
    b = Line(decode_polyline(route["polyline"])).padded_bbox(CORRIDOR_PAD)
    bbox = [round(b[0], 4), round(b[1], 4), round(b[2], 4), round(b[3], 4)]
    Corridor.objects.update_or_create(pk=1, defaults={"rev": 1, "bbox": bbox})


class Migration(migrations.Migration):
    dependencies = [("road_conditions", "0001_initial")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
