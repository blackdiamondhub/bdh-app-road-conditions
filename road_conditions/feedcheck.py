"""Daily feed-shape check (``python -m road_conditions.feedcheck``).

Reads every live feed through the same parsers the app uses and fails when a
feed is unreachable, changed shape, or came back implausibly empty. Run by
``.github/workflows/feed-check.yml``; needs only ``requests``.
A keyed provider is checked only when its key is set (``WSDOT_ACCESS_CODE``, ``AB511_KEY``). Output
never holds URLs or keys.
"""
from __future__ import annotations

import logging
import os
import sys
import time
from datetime import datetime, timezone

from .providers import FEEDS, FetchContext, Http, ProviderError, drivebc, key_names

# The seeded corridors (Sun Peaks–Sumas, Mercer Island–Pullman) and Sun Peaks–Airdrie via Hwy 1, padded.
BBOX = (-122.9, 46.3, -113.6, 51.6)

MIN_RECORDS = {
    "drivebc.events": 1, "drivebc.webcams": 20, "drivebc.stations": 10, "drivebc.hef": 3,
    "wsdot.alerts": 1, "wsdot.passes": 5, "wsdot.cameras": 20, "wsdot.weather": 10,
    "ab511.events": 1, "ab511.winterroads": 20, "ab511.cameras": 20, "ab511.stations": 10,
    "border.cbp": 1, "border.cbsa": 1,
}
REQUIRED = {
    "drivebc.webcams": ("image_url", "lat", "lon"),
    "drivebc.stations": ("reported_at", "lat", "lon"),
    "drivebc.hef": ("issued_at", "lat", "lon"),
    "wsdot.passes": ("reported_at", "name"),
    "wsdot.weather": ("lat", "lon"),
    "ab511.winterroads": ("kind", "reported_at", "lines"),
    "ab511.cameras": ("image_url", "lat", "lon"),
    "ab511.stations": ("reported_at", "lat", "lon"),
}


def check(key, ctx):
    data = FEEDS[key].fetch(ctx)
    records = data.get("records")
    if not isinstance(records, list):
        return "no records list"
    if len(records) < MIN_RECORDS.get(key, 1):
        return f"only {len(records)} records"
    for field in REQUIRED.get(key, ()):
        missing = sum(1 for r in records if r.get(field) in (None, ""))
        if missing > len(records) * 0.2:
            return f"{missing} of {len(records)} records lack {field}"
    if key.startswith("border.") and not any(r.get("crossing") == "sumas" for r in records):
        return "Sumas / Abbotsford-Huntingdon missing"
    if key == "drivebc.events":
        return _events_extra(ctx, len(records))
    return None


def _events_extra(ctx, full_count):
    """Paging at 100 per page must find the same events, and naive intervals must still be UTC."""
    saved = drivebc.PAGE_LIMIT
    drivebc.PAGE_LIMIT = 100
    try:
        paged = len(_patient(lambda: drivebc.fetch_events(ctx))["records"])
    finally:
        drivebc.PAGE_LIMIT = saved
    if abs(paged - full_count) > max(3, full_count // 20):
        return f"paging at 100 found {paged} events, one page found {full_count}"
    raw = _patient(lambda: ctx.http.json("drivebc.events", drivebc.OPEN511,
                                         {"format": "json", "status": "ACTIVE", "limit": saved, "offset": 0}))
    checked, wrong = drivebc.prose_start_check(raw.get("events") or [])
    if checked < 5:
        return f"only {checked} events state a start time; can't confirm the interval zone"
    if wrong:
        return f"{wrong} of {checked} interval starts don't read as UTC (zone convention changed?)"
    return None


def _patient(read):
    """Open511 answers bursts (several requests within ~30 s) with 429. The app makes 2 per 5 min;
    this check makes more, so it pauses first and retries once after two minutes."""
    time.sleep(30)
    try:
        return read()
    except ProviderError as exc:
        if "429" not in exc.reason:
            raise
        time.sleep(120)
        return read()


def main(argv=None):
    from . import redact

    redact.install()
    logging.basicConfig(level=logging.DEBUG if "--debug" in (argv or []) else logging.WARNING)
    # Each provider key comes from the environment variable of the same name, upper-cased
    # (wsdot_access_code → WSDOT_ACCESS_CODE).
    keys = {name: os.environ.get(name.upper(), "").strip() for name in key_names()}
    ctx = FetchContext(bbox=BBOX, secrets={k: v for k, v in keys.items() if v}, http=Http(),
                       now=datetime.now(timezone.utc), page_delay=20.0)
    failures = 0
    for key, f in sorted(FEEDS.items()):
        if f.needs_key and not ctx.secrets.get(f.needs_key):
            print(f"SKIP {key}: no key set")
            continue
        try:
            problem = check(key, ctx)
        except ProviderError as exc:
            problem = exc.reason
        except Exception as exc:  # noqa: BLE001 - a parser bug is a shape change too
            problem = f"{type(exc).__name__} in the parser"
        if problem:
            failures += 1
            print(f"FAIL {key}: {problem}")
        else:
            print(f"ok   {key}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
