"""Offline place names for section boundaries.

A bundled extract of GeoNames ``cities1000`` (CC BY 4.0, https://www.geonames.org/)
for BC, Washington, Idaho and Oregon. A boundary is named after the nearest town
within :data:`NEAR` metres, or "near <town>" beyond that. No network call.
"""
from __future__ import annotations

import gzip
import math
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data" / "towns.tsv.gz"
# Hand-picked places GeoNames cities1000 leaves out (too small) but that drivers name: passes, junctions.
EXTRA = Path(__file__).resolve().parent / "data" / "towns_extra.tsv"
NEAR = 15_000
ATTRIBUTION = "Place names from GeoNames (CC BY 4.0)."


def _read(fh, out):
    for line in fh:
        if line.startswith("#") or not line.strip():
            continue
        name, lat, lon, pop, _region = line.rstrip("\r\n").split("\t")
        out.append((name, float(lat), float(lon), int(pop)))


@lru_cache(maxsize=1)
def towns():
    """``[(name, lat, lon, population), ...]``: the GeoNames extract plus :data:`EXTRA`."""
    out = []
    with gzip.open(DATA, "rt", encoding="utf-8") as fh:
        _read(fh, out)
    with open(EXTRA, encoding="utf-8") as fh:
        _read(fh, out)
    return out


def _dist(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(a))


def nearest(lat, lon):
    """``(name, metres)`` of the closest town, or ``(None, inf)``."""
    best, best_d = None, math.inf
    for name, tlat, tlon, _ in towns():
        if abs(tlat - lat) > 2 or abs(tlon - lon) > 3:
            continue
        d = _dist(lat, lon, tlat, tlon)
        if d < best_d:
            best, best_d = name, d
    return best, best_d


def name_at(lat, lon):
    """The boundary name for a point: "Town", "near Town", or None far from any town."""
    name, d = nearest(lat, lon)
    if name is None:
        return None
    return name if d <= NEAR else f"near {name}"
