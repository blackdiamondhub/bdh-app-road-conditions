"""Daily feed-shape check (``python -m road_conditions.feedcheck``).

Reads every live feed through the same parsers the app uses and fails when a
feed is unreachable, changed shape, or came back implausibly empty. Run by
``.github/workflows/feed-check.yml``; needs only ``requests`` and ``ijson``.
WSDOT is checked only when ``WSDOT_ACCESS_CODE`` is set. Output never holds
URLs or the access code.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone

from .providers import FEEDS, FetchContext, Http, ProviderError

# Both seeded corridors (Sun Peaks–Sumas and Mercer Island–Pullman), padded.
BBOX = (-122.9, 46.3, -116.8, 51.1)

MIN_RECORDS = {
    "drivebc.events": 1, "drivebc.webcams": 20, "drivebc.stations": 10, "drivebc.hef": 3,
    "wsdot.alerts": 1, "wsdot.passes": 5, "wsdot.cameras": 20, "wsdot.weather": 10,
    "border.cbp": 1, "border.cbsa": 1, "superchargers": 5,
}
REQUIRED = {
    "drivebc.webcams": ("image_url", "lat", "lon"),
    "drivebc.stations": ("reported_at", "lat", "lon"),
    "drivebc.hef": ("issued_at", "lat", "lon"),
    "wsdot.passes": ("reported_at", "name"),
    "wsdot.weather": ("lat", "lon"),
    "superchargers": ("lat", "lon", "status"),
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
    return None


def main(argv=None):
    code = os.environ.get("WSDOT_ACCESS_CODE", "").strip()
    ctx = FetchContext(bbox=BBOX, secrets={"wsdot_access_code": code} if code else {}, http=Http(),
                       now=datetime.now(timezone.utc))
    failures = 0
    for key, f in sorted(FEEDS.items()):
        if f.needs_key and not ctx.secrets.get(f.needs_key):
            print(f"SKIP {key}: no access code")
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
