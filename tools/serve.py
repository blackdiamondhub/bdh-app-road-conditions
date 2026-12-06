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
    if args.hub == "mi":
        _add_pullman(store, H)

    def control():
        try:
            with open(args.control, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {"variant": "live"}

    real_load, real_code, real_now, real_vnow = store.load_feeds, store.wsdot_code, store.now_utc, views._now
    real_night = views.night

    def load_feeds():
        c = control()
        if c.get("variant", "live") == "live":
            return real_load()
        store._match_cache.clear()
        data, meta, _ = variants.build(c["variant"])
        return data, meta, []

    def wsdot_code(refresh=False):
        c = control()
        if c.get("variant", "live") == "live":
            return real_code(refresh)
        return "" if c["variant"] == "no_wsdot" else "fixture"

    def fixed(real):
        return lambda: real() if control().get("variant", "live") == "live" else H.CAPTURED

    def night(fmt, now):
        c = control()
        return bool(c["night"]) if "night" in c else real_night(fmt, now)

    for p in (mock.patch.object(store, "load_feeds", load_feeds), mock.patch.object(store, "wsdot_code", wsdot_code),
              mock.patch.object(store, "now_utc", fixed(real_now)), mock.patch.object(views, "_now", fixed(real_vnow)),
              mock.patch.object(views, "night", night)):
        p.start()

    from road_conditions import worker

    worker.start()  # the runtime's own entry point would start it; this script isn't that entry point
    import uvicorn

    uvicorn.run("bdh_sdk.runtime.asgi:application", host="127.0.0.1", port=args.port, workers=1,
                lifespan="off", access_log=False)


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
