"""0.2 drive times: route identity, the one-try backfill marker and the typical-time override.

The data step fills step durations for routes stored by 0.1.x, with **no
network I/O and no revision bump**:

1. a bundled trip whose polyline *and* waypoints still equal the bundled seed's
   gets the seed's step durations;
2. otherwise a cached OSRM answer for the trip's own waypoints (``HttpCache``)
   is used only if :func:`durations.same_route` says it is this route;
3. otherwise the route is ``durations: "pending"``: the worker makes one OSRM
   try for it later (``backfill_key``), and Settings offers a rebuild.

Reverse drops the columns; the extra ``duration``/``durations`` keys in the
route JSON are ignored by 0.1.x.
"""
from django.db import migrations, models


def fill(apps, schema_editor):
    from road_conditions import durations as D
    from road_conditions import routing, segments

    Trip = apps.get_model("road_conditions", "Trip")
    HttpCache = apps.get_model("road_conditions", "HttpCache")
    seed = segments.seed()
    for t in Trip.objects.all():
        route = dict(t.route)
        if D.state(route) not in (D.OK, D.INVALID):
            route["durations"] = D.PENDING
            filled = _from_seed(t, route, seed, D) or _from_cache(t, route, HttpCache, routing, segments, D)
            if filled:
                route = filled
        key = D.route_key((t.origin_lat, t.origin_lon), (t.dest_lat, t.dest_lon), route["polyline"])
        Trip.objects.filter(pk=t.pk).update(route=route, route_key=key, backfill_key=None)


def _close(a, b):
    return abs(a[0] - b[0]) < 1e-5 and abs(a[1] - b[1]) < 1e-5


def _from_seed(t, route, seed, D):
    s = seed["route"]
    if t.route_source != "bundled" or route.get("polyline") != s["polyline"]:
        return None
    if not (_close((t.origin_lat, t.origin_lon), (seed["origin"]["lat"], seed["origin"]["lon"]))
            and _close((t.dest_lat, t.dest_lon), (seed["dest"]["lat"], seed["dest"]["lon"]))):
        return None
    if len(route.get("steps") or []) != len(s["steps"]) or D.state(s) != D.OK:
        return None
    if any(a["start"] != b["start"] or a["length"] != b["length"] for a, b in zip(route["steps"], s["steps"])):
        return None
    return D.with_durations(route, s)


def _from_cache(t, route, HttpCache, routing, segments, D):
    points = [(t.origin_lat, t.origin_lon), (t.dest_lat, t.dest_lon)]
    hit = HttpCache.objects.filter(key=routing._key("osrm", routing.route_url(points))).first()
    if hit is None or not route.get("steps"):
        return None
    try:
        fresh = segments.route_from_osrm(hit.body)
    except (KeyError, TypeError, ValueError, IndexError):
        return None
    if not D.same_route(route, fresh, points[0], points[1], D.osrm_waypoints(hit.body)):
        return None
    return D.with_durations(route, fresh)


class Migration(migrations.Migration):
    dependencies = [("road_conditions", "0003_drop_superchargers")]
    operations = [
        migrations.AddField("trip", "route_key", models.CharField(max_length=64, blank=True, default="")),
        migrations.AddField("trip", "backfill_key", models.CharField(max_length=64, null=True, blank=True)),
        migrations.AddField("trip", "backfill_gen", models.PositiveIntegerField(default=0)),
        migrations.AddField("trip", "typical_drive_s", models.PositiveIntegerField(null=True, blank=True)),
        migrations.RunPython(fill, migrations.RunPython.noop),
    ]
