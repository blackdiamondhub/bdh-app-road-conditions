"""Serve the real app in the SDK runtime for screenshots, live or on a recorded fixture state.

Not shipped and not used by the app. ``tools/shoot.py`` starts one of these per hub:

    python tools/serve.py --hub sp|mi --port 8811 --control /tmp/rc-sp.json

The control file (JSON, re-read on every request) picks what the page shows:
``{"variant": "live" | "open" | "caution" | ..., "night": false}``. ``live``
polls the real feeds; any other name is a variant from ``road_conditions.tests.variants``
at the recording's time. The WSDOT code for live mode comes from the
``RC_WSDOT_CODE`` environment variable and goes only into the fake broker's vault.
Requests must be signed like the hub signs them (``BDH_APP_TOKEN=shoot``).
"""
from __future__ import annotations

import argparse
import json
import os
import tempfile
from unittest import mock

HUBS = {
    "sp": {"name": "Sun Peaks", "region": "BC", "country": "CA", "latitude": 50.88, "longitude": -119.89,
           "timezone": "America/Vancouver", "units": "metric"},
    "mi": {"name": "Mercer Island", "region": "WA", "country": "US", "latitude": 47.57, "longitude": -122.22,
           "timezone": "America/Los_Angeles", "units": "imperial"},
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hub", choices=HUBS, default="sp")
    ap.add_argument("--port", type=int, default=8811)
    ap.add_argument("--control", required=True)
    args = ap.parse_args()
    hub = HUBS[args.hub]

    os.environ.update(BDH_APP_ID="road_conditions", BDH_APP_TOKEN="shoot", BDH_PORT=str(args.port),
                      BDH_DATA_DIR=tempfile.mkdtemp(prefix=f"rc-{args.hub}-"), BDH_TIME_ZONE=hub["timezone"],
                      BDH_HUB_BRAND=json.dumps({"name": "Shoot hub", "subtitle": hub["name"]}))
    from bdh_sdk.runtime import app_spec
    from bdh_sdk.testing import FakeBroker

    broker = FakeBroker.for_plugin(app_spec(), install=True).start()
    broker.settings[("hub", "location")] = {k: hub[k] for k in
                                            ("name", "region", "country", "latitude", "longitude", "timezone")}
    broker.settings[("hub", "units")] = hub["units"]

    from bdh_sdk import runtime

    runtime.setup()
    from django.core.management import call_command

    call_command("migrate", interactive=False, verbosity=0)
    call_command("collectstatic", interactive=False, verbosity=0)  # the image build does this

    from road_conditions import store, views
    from road_conditions.tests import helpers as H
    from road_conditions.tests import variants

    code = os.environ.pop("RC_WSDOT_CODE", "")
    if code:
        broker.secrets[("road_conditions", store.WSDOT_SECRET)] = code
    ab_key = os.environ.pop("RC_AB511_KEY", "")
    if ab_key:
        broker.secrets[("road_conditions", "ab511_key")] = ab_key
    if args.hub == "mi":
        _add_pullman(store, H)
    else:
        _add_airdrie(store, H)

    def control():
        try:
            with open(args.control, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {"variant": "live"}

    from road_conditions import settings_views
    from road_conditions.providers.base import KEY_REJECTED

    real_load, real_key, real_now, real_vnow = store.load_feeds, store.provider_key, store.now_utc, views._now
    real_night, real_key_state, real_status = views.night, store.key_state, settings_views.source_status

    def load_feeds():
        c = control()
        if c.get("variant", "live") == "live" and not c.get("ab"):
            return real_load()
        if c.get("variant", "live") == "live":
            data, meta, extra = real_load()
        else:
            data, meta, _ = variants.build(c["variant"])
            extra = []
        store._match_cache.clear()
        if c.get("ab") in ("none", "rejected"):   # no 511 Alberta key, or the key turned down
            for k in [k for k in meta if k.startswith("ab511.")]:
                meta[k] = dict(meta[k], checked_at=None, configured=c["ab"] == "rejected",
                               error=KEY_REJECTED if c["ab"] == "rejected" else None)
        if c.get("ab_detail"):
            _ab_detail(data)
        return data, meta, extra

    def ab_off(c):
        return c.get("ab") == "none" or c.get("ab_status") in ("none", "none_notrip")

    def provider_key(name, refresh=False):
        c = control()
        if name == "ab511_key" and ab_off(c):
            return ""
        if c.get("variant", "live") == "live":
            return real_key(name, refresh)
        if c["variant"] == "no_wsdot":
            return ""
        # The worker keeps polling live while a variant is shown: give it the real key when there is
        # one, else a stand-in that only marks the provider as set up (it is refused if polled).
        return real_key(name, refresh) or "fixture"

    def key_state(name, keys=None, checks=None):
        c = control()
        if name == "ab511_key" and (c.get("ab") == "rejected" or c.get("ab_status") == "rejected"):
            return "rejected"
        if name == "ab511_key" and c.get("ab_status"):   # the trip rows agree with the canned source row
            from road_conditions.models import ProviderCheck
            canned = _ab_status(c["ab_status"], store.now_utc())[0]
            real = ProviderCheck.objects.all() if checks is None else checks
            checks = [k for k in real if not k.key.startswith("ab511.")] + list(canned.values())
        return real_key_state(name, keys, checks)

    def source_status(feeds, checks, snaps, fm, now, cfg=None, keys=(), trips=()):
        c = control()
        if cfg and cfg.get("region") == "AB" and c.get("ab_status"):
            checks, snaps = _ab_status(c["ab_status"], now)
            if c["ab_status"] == "none_notrip":
                trips = [t for t in trips if not any(s.get("region") == "AB" for s in t.sections)]
        return real_status(feeds, checks, snaps, fm, now, cfg, keys, trips)

    def fixed(real):
        return lambda: real() if control().get("variant", "live") == "live" else H.CAPTURED

    def night(fmt, now):
        c = control()
        return bool(c["night"]) if "night" in c else real_night(fmt, now)

    for p in (mock.patch.object(store, "load_feeds", load_feeds), mock.patch.object(store, "provider_key", provider_key),
              mock.patch.object(store, "key_state", key_state),
              mock.patch.object(settings_views, "source_status", source_status),
              mock.patch.object(store, "now_utc", fixed(real_now)), mock.patch.object(views, "_now", fixed(real_vnow)),
              mock.patch.object(views, "night", night)):
        p.start()

    from road_conditions import worker

    worker.start()  # the runtime's own entry point would start it; this script isn't that entry point
    import uvicorn

    uvicorn.run("bdh_sdk.runtime.asgi:application", host="127.0.0.1", port=args.port, workers=1,
                lifespan="off", access_log=False)


AB_STATUSES = ("none", "none_notrip", "saved", "working", "rejected", "down", "ratelimited")

# BC/AB border → Canmore (Kicking Horse Pass to Canmore), for the "every detail" shot.
_BORDER_CANMORE = (-116.6, 50.9, -115.3, 51.5)


def _ab_detail(data):
    """Bare winter road reports on BC/AB border → Canmore, the first with fair visibility and
    secondary conditions, and a weather station below zero named as 511 Alberta stations are: the row
    then shows the station line, "511 Alberta road report: …" and the "Details from 511 Alberta" box."""
    from datetime import timedelta

    from road_conditions.tests import helpers as H

    lo_x, lo_y, hi_x, hi_y = _BORDER_CANMORE

    def inside(lon, lat):
        return lo_x <= lon <= hi_x and lo_y <= lat <= hi_y

    from road_conditions import segments

    first = True
    for r in data.get("ab511.winterroads", {}).get("records", []):
        if not any(inside(*p) for line in r.get("lines") or [] for p in line):
            continue
        r.update(kind="bare_dry", condition="Bare Dry", visibility="good", secondary=[],
                 reported_at=(H.CAPTURED - timedelta(minutes=52)).isoformat())
        if first:
            r.update(visibility="fair", secondary=["Drifting snow", "Frost"])
            first = False
    # The recorded feed has no station on this stretch: add one on the route itself, below zero, so
    # the station line shows its true minus signs.
    route = segments.route_from_osrm(H.load("osrm_airdrie.json"))
    on_road = [(lat, lon) for lat, lon in segments.decode_polyline(route["polyline"]) if inside(lon, lat)]
    stations = data.setdefault("ab511.stations", {}).setdefault("records", [])
    if on_road:
        from road_conditions.providers.ab511 import station_name

        lat, lon = on_road[len(on_road) // 2]
        stations.append({
            "id": "ab511:shot-1", "provider": "ab511",
            "name": station_name(lat, lon),      # the real name for that point (towns.name_at)
            "lat": lat, "lon": lon, "elevation": None,
            "air_c": -8.4, "road_c": -11.2, "surface": None, "snow_cm": None,
            "reported_at": (H.CAPTURED - timedelta(minutes=12)).isoformat(), "forecast": []})


def _ab_status(status, now):
    """Canned ``(checks, snaps)`` for the 511 Alberta Data sources row ("checking" is the page's own)."""
    from datetime import timedelta
    from types import SimpleNamespace as NS

    from road_conditions.providers.base import KEY_REJECTED

    feeds = ("ab511.events", "ab511.winterroads", "ab511.cameras", "ab511.stations")

    def ago(m):
        return now - timedelta(minutes=m)

    def chk(k, m, ok=True, error=""):
        return NS(key=k, checked_at=ago(m) if m is not None else None, ok=ok, error=error)

    ok = {k: chk(k, 2) for k in feeds}
    if status in ("none", "none_notrip"):
        return {}, {}
    if status == "saved":
        return {k: chk(k, None, ok=False) for k in feeds}, {}
    if status == "working":
        return ok, {k: ago(2) for k in feeds}
    if status == "rejected":
        return dict(ok, **{"ab511.events": chk("ab511.events", 1, False, KEY_REJECTED)}), \
            {"ab511.events": now - timedelta(days=2, hours=3)}
    if status == "down":
        return dict(ok, **{"ab511.winterroads": chk("ab511.winterroads", 1, False, "HTTP 503")}), \
            {k: ago(31) for k in feeds}
    if status == "ratelimited":
        return dict(ok, **{"ab511.events": chk("ab511.events", 1, False, "HTTP 429")}), {k: ago(6) for k in feeds}
    raise ValueError(status)


def _add_airdrie(store, H):
    from road_conditions import segments

    if any(t.name.endswith("Airdrie") for t in store.trips()):
        return
    route = segments.route_from_osrm(H.load("osrm_airdrie.json"))
    f = store.seed_fields()
    f.update(name="Airdrie", origin_label="Sun Peaks", origin_lat=50.88, origin_lon=-119.89,
             dest_label="Airdrie", dest_lat=51.29, dest_lon=-114.01, crossing="", shown_first=False, position=1,
             route=route, sections=segments.build_sections(route, "Sun Peaks", "Airdrie"), route_source="osrm")
    store.commit_trip(None, None, f)


def _add_pullman(store, H):
    from road_conditions import segments

    if any(t.name.startswith("Mercer Island") for t in store.trips()):
        return
    route = segments.route_from_osrm(H.load("osrm_pullman.json"))
    f = store.seed_fields()
    f.update(name="Mercer Island ↔ Pullman", origin_label="Mercer Island", origin_lat=47.57, origin_lon=-122.22,
             dest_label="Pullman", dest_lat=46.73, dest_lon=-117.18, crossing="", shown_first=True, position=1,
             route=route, sections=segments.build_sections(route, "Mercer Island", "Pullman"), route_source="osrm")
    store.commit_trip(None, None, f)


if __name__ == "__main__":
    main()
