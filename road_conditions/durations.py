"""Drive times: OSRM step durations, calibrated, per section.

OSRM's public car profile is slow on open highway: the Sun Peaks → Sumas
route comes out at 4 h 10 min against about 3 h 30 min of real driving on
clean roads (Stefan). The calibration is a *one-trip speed-band heuristic*:
each OSRM step's own speed (distance ÷ duration) puts it in a band, and each
band has a factor (``data/calibration.json``). Only the fast band (≥ 80 km/h,
the highways) was fitted, so that Sumas reproduces its reference time;
slower steps keep OSRM's time. ``tools/build_data.py --calibrate`` re-derives
the factor from the Sumas fixture, and a test holds the Pullman route out
against Stefan's typical time for it.

Routes carry ``route["durations"]``:

* ``"ok"``: every step has a usable duration;
* ``"invalid"``: OSRM gave a step without one, so there is no estimate (never a partial sum);
* ``"pending"`` (or no key, a 0.1.x route): not known yet; the worker tries once per route
  (``Trip.backfill_key``), Settings shows "Rebuild the route to get a drive time";
* ``"failed"``: the one try didn't give a matching route.
"""
from __future__ import annotations

import hashlib
import json
import math
from functools import lru_cache
from pathlib import Path

from .geo import Line, decode_polyline, haversine

DATA = Path(__file__).resolve().parent / "data" / "calibration.json"

OK, INVALID, PENDING, FAILED = "ok", "invalid", "pending", "failed"

# same_route() tolerances (plan delta 2): a cached or fresh OSRM answer may only fill in the
# durations of a stored route if it is that route.
STEP_START_M = 5.0
DISTANCE_FRAC = 0.005
SAMPLE_M = 200.0
GEOMETRY_M = 25.0
WAYPOINT_M = 50.0


@lru_cache(maxsize=1)
def calibration():
    with open(DATA, encoding="utf-8") as fh:
        doc = json.load(fh)
    bands = sorted(doc["bands"], key=lambda b: -b["min_kmh"])
    return {"bands": bands, "doc": doc}


def factor_for(speed_kmh):
    for b in calibration()["bands"]:
        if speed_kmh >= b["min_kmh"]:
            return b["factor"]
    return 1.0


def usable(value):
    """A step duration we may add up: a finite number above zero."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0


def is_arrival(step):
    """OSRM's zero-length "arrive" step at each waypoint: no road, no time, ignored."""
    return (step.get("maneuver") or {}).get("type") == "arrive" and step.get("distance") == 0 \
        and step.get("duration") == 0


def state(route):
    return (route or {}).get("durations") or PENDING


def has_durations(route):
    return state(route) == OK


def route_key(origin, dest, polyline):
    """The route's identity: its waypoints (to 1e-5°) and its geometry. Changes only when the route does."""
    pts = [[round(float(origin[0]), 5), round(float(origin[1]), 5)],
           [round(float(dest[0]), 5), round(float(dest[1]), 5)]]
    return hashlib.sha256(json.dumps([pts, polyline], separators=(",", ":")).encode()).hexdigest()


def trip_route_key(trip_or_fields):
    get = trip_or_fields.get if isinstance(trip_or_fields, dict) else lambda k: getattr(trip_or_fields, k)
    return route_key((get("origin_lat"), get("origin_lon")), (get("dest_lat"), get("dest_lon")),
                     get("route")["polyline"])


def step_seconds(route):
    """Calibrated seconds per step, or None when the route has no usable durations."""
    if not has_durations(route):
        return None
    out = []
    for s in route["steps"]:
        d = s.get("duration")
        if not usable(d):
            return None
        out.append(d * factor_for(s["length"] / d * 3.6))
    return out


def raw_seconds(route):
    if not has_durations(route):
        return None
    return sum(s["duration"] for s in route["steps"])


def section_seconds(route, sections):
    """Calibrated drive seconds per section (prorated by length where a step crosses a boundary), or None."""
    secs = step_seconds(route)
    if secs is None or not sections:
        return None
    total_len = sections[-1]["end"]
    scale = total_len / route["distance"] if route.get("distance") else 1.0
    out = [0.0] * len(sections)
    for s, t in zip(route["steps"], secs):
        a, b = s["start"] * scale, (s["start"] + s["length"]) * scale
        if b <= a:
            continue
        for i, sec in enumerate(sections):
            lo, hi = max(a, sec["start"]), min(b, sec["end"])
            if hi > lo:
                out[i] += t * (hi - lo) / (b - a)
    # Steps past the last section end (rounding) land in the last section.
    covered = sum(out)
    whole = sum(secs)
    if covered < whole:
        out[-1] += whole - covered
    return out


def calibrated_total(route, sections):
    parts = section_seconds(route, sections)
    return None if parts is None else sum(parts)


def scaled(parts, typical_s):
    """Section seconds scaled to an admin's "typical drive time" for the trip (None: unchanged)."""
    if parts is None or not typical_s:
        return parts
    total = sum(parts)
    if total <= 0:
        return parts
    k = typical_s / total
    return [p * k for p in parts]


OVERRIDE_RANGE = (0.6, 1.5)


def override_ok(typical_s, calibrated_s):
    """An admin's typical time must stay within 0.6–1.5× the calibrated one (catches h:mm typos)."""
    if not calibrated_s:
        return False
    return OVERRIDE_RANGE[0] <= typical_s / calibrated_s <= OVERRIDE_RANGE[1]


# ── does an OSRM answer describe this stored route? ──

def _samples(line, step=SAMPLE_M):
    n = max(1, int(line.length // step))
    return [line.point_at(line.length * k / n) for k in range(n + 1)]


def _within(points, line, reach):
    return all(line.project(lat, lon, reach) is not None for lat, lon in points)


def same_route(stored, fresh, origin=None, dest=None, fresh_waypoints=None):
    """True only when ``fresh`` (a normalised route) is the stored route: the same steps
    (count and road names/numbers), step starts within 5 m, distance within 0.5 %, and
    geometry within 25 m both ways at 200 m samples. A different route of the same length fails."""
    a, b = stored.get("steps") or [], fresh.get("steps") or []
    if len(a) != len(b) or not a:
        return False
    if [(s.get("ref") or "", s.get("name") or "") for s in a] != [(s.get("ref") or "", s.get("name") or "") for s in b]:
        return False
    if any(abs(x["start"] - y["start"]) > STEP_START_M for x, y in zip(a, b)):
        return False
    da, db = float(stored.get("distance") or 0), float(fresh.get("distance") or 0)
    if da <= 0 or abs(da - db) > DISTANCE_FRAC * da:
        return False
    if fresh_waypoints and origin and dest:
        first, last = fresh_waypoints[0], fresh_waypoints[-1]
        if haversine(origin[0], origin[1], first[0], first[1]) > WAYPOINT_M or \
                haversine(dest[0], dest[1], last[0], last[1]) > WAYPOINT_M:
            return False
    la, lb = Line(decode_polyline(stored["polyline"])), Line(decode_polyline(fresh["polyline"]))
    return _within(_samples(la), lb, GEOMETRY_M) and _within(_samples(lb), la, GEOMETRY_M)


def with_durations(stored, fresh):
    """``stored`` with ``fresh``'s step durations (call only after :func:`same_route`)."""
    route = dict(stored)
    route["steps"] = [dict(s, duration=f.get("duration")) for s, f in zip(stored["steps"], fresh["steps"])]
    route["durations"] = fresh.get("durations") or INVALID
    if route["durations"] == OK and not all(usable(s["duration"]) for s in route["steps"]):
        route["durations"] = INVALID
    return route


def osrm_waypoints(resp):
    """``[(lat, lon), ...]`` OSRM snapped the request to, or None."""
    try:
        return [(w["location"][1], w["location"][0]) for w in resp.get("waypoints") or []] or None
    except (KeyError, TypeError, IndexError):
        return None
