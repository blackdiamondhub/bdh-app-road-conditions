"""Tie feed records to a trip's sections.

Everything is matched to the road by chainage, not by raw distance: a
record counts only if it projects onto the route close enough *and* sits on
the same road number as the route at that point (records with no road
number match on geometry alone).

The result (:func:`match_trip`) is JSON-able and direction-neutral; each
event carries ``applies`` = ``fwd`` / ``rev`` / ``both`` relative to the
route's own direction (origin → destination).
"""
from __future__ import annotations

import json
import math
import os

from . import geo
from .geo import densify, haversine
from .providers import REGIONS, region_of_provider
from .segments import passes, section_at, spans_at

CAMERA_REACH = 250
EVENT_LINE_REACH = 200
EVENT_POINT_REACH = 300
EVENT_MIN_OVERLAP = 500
STATION_REACH = 1000
EXTENT_PAD = 1500      # metres around a WSDOT extent's bounding box
EXTENT_STEP = 250      # route sampling step when matching a WSDOT extent
UNPLACED_REACH = 5000   # a closure on the trip's road this close that can't be placed: don't say Open
SUMMIT_REACH = 8000
ON_ROUTE = 200
CHORD_MIN = 2000      # direction is judged over at least 2 km of route
DIR_COMPONENT = 0.38   # cos(67.5°): within ±22.5° of perpendicular the direction is ambiguous → both

_ORIENT = {"N": 0, "NE": 45, "E": 90, "SE": 135, "S": 180, "SW": 225, "W": 270, "NW": 315}


def _road_ok(keys, section, chainage):
    """A record on road(s) ``keys`` may sit on the route at ``chainage``."""
    if not keys:
        return True
    here = spans_at(section, chainage)
    return bool(set(keys) & set(here))


def applies(direction, bearing):
    """``fwd``/``rev``/``both`` for a compass direction letter against the route's forward bearing."""
    b = math.radians(bearing)
    comp = {"N": math.cos(b), "S": -math.cos(b), "E": math.sin(b), "W": -math.sin(b)}.get(direction)
    if comp is None:
        return "both"
    if comp > DIR_COMPONENT:
        return "fwd"
    if comp < -DIR_COMPONENT:
        return "rev"
    return "both"


def certain_way(direction, bearing):
    """``fwd``/``rev`` when a compass letter maps onto the route with certainty, else None.

    For evidence that a road is passable (see ``state.covers``): no letter, no bearing, or a
    bearing within the ambiguous band around perpendicular is not certain, where :func:`applies`
    would say "both" for a closure.
    """
    if direction not in ("N", "S", "E", "W") or bearing is None:
        return None
    way = applies(direction, bearing)
    return way if way in ("fwd", "rev") else None


def place_event(ev, line, sections):
    """``(c0, c1)`` chainage range of an event on the route, or None if it isn't on it."""
    geom = ev.get("geom")
    if not geom:
        return None
    keys = ev.get("roads") or []
    if geom["type"] == "MultiLineString":
        # Several separate lines (511 Alberta): each is placed like a line event; the event covers
        # the span of the lines that land on the route, like a winter road report.
        hits = [place_event({"geom": {"type": "LineString", "coordinates": pts}, "roads": keys}, line, sections)
                for pts in geom["coordinates"]]
        hits = [h for h in hits if h]
        return (min(h[0] for h in hits), max(h[1] for h in hits)) if hits else None
    if geom["type"] == "Point":
        lon, lat = geom["coordinates"]
        hit = line.project(lat, lon, EVENT_POINT_REACH)
        if hit and _road_ok(keys, section_at(sections, hit[0]), hit[0]):
            return (hit[0], hit[0])
        return None
    coords = geom["coordinates"]
    if geom.get("endpoints"):
        # WSDOT: a line is just its two ends. Each end that lands on the route on the same road counts;
        # a closure can also run past both ends of the piece the trip drives, so the trip's own stretch
        # of that road inside the extent counts too.
        hits = []
        for lon, lat in coords:
            hit = line.project(lat, lon, EVENT_POINT_REACH, near=hits[-1] if hits else None)
            if hit and _road_ok(keys, section_at(sections, hit[0]), hit[0]):
                hits.append(hit[0])
        hits += _road_within(coords, keys, line, sections)
        if not hits:
            return None
        return (min(hits), max(hits))
    pts, length = densify(coords, 100)
    if not pts:
        return None
    step = length / max(1, len(pts) - 1)
    matched, near = [], None
    for lat, lon in pts:
        hit = line.project(lat, lon, EVENT_LINE_REACH, near=near)
        if hit and _road_ok(keys, section_at(sections, hit[0]), hit[0]):
            matched.append(hit[0])
            near = hit[0]
    overlap = max(0.0, (len(matched) - 1) * step) if len(matched) > 1 else (step if matched else 0)
    if not matched or overlap < min(EVENT_MIN_OVERLAP, 0.5 * length):
        return None
    return (min(matched), max(matched))


def _road_within(coords, keys, line, sections, pad=EXTENT_PAD, step=EXTENT_STEP):
    """Chainages where the route runs on one of ``keys`` inside the extent's (padded) bounding box."""
    if not keys or len(coords) < 2:
        return []
    lats = [lat for _, lat in coords]
    lons = [lon for lon, _ in coords]
    dlat = pad / 111_320
    dlon = pad / (111_320 * max(0.2, math.cos(math.radians(sum(lats) / len(lats)))))
    s, n, w, e = min(lats) - dlat, max(lats) + dlat, min(lons) - dlon, max(lons) + dlon
    out = []
    c = 0.0
    while c <= line.length:
        lat, lon = line.point_at(c)
        if s <= lat <= n and w <= lon <= e and _road_ok(keys, section_at(sections, c), c):
            out.append(c)
        c += step
    return out


def _near_but_unplaced(ev, line, trip_roads):
    """A WSDOT closure or warning on one of the trip's roads, close to it, that couldn't be placed."""
    geom = ev.get("geom") or {}
    if not geom.get("endpoints") or ev.get("info_only") or not (set(ev.get("roads") or []) & trip_roads):
        return False
    if not (ev.get("closed") or ev.get("severity") == "MAJOR" or ev.get("chain")):
        return False
    return any(line.project(lat, lon, UNPLACED_REACH) for lon, lat in geom["coordinates"])


def _start_is_low(ev, rng, line):
    """Does the alert's start point sit at the low-chainage end of ``rng``? ``None`` if unresolved.

    Both endpoints must agree: the start nearer the low end *and* the end nearer the
    high end (or the reverse). Uses on-route projections when both ends project,
    otherwise straight-line distance to the range's ends (endpoints off the route).
    """
    geom = ev.get("geom") or {}
    coords = geom.get("coordinates") or []
    if geom.get("type") == "MultiLineString" or len(coords) < 2:
        return None
    (s_lon, s_lat), (e_lon, e_lat) = coords[0], coords[-1]
    hs = line.project(s_lat, s_lon, EVENT_POINT_REACH)
    he = line.project(e_lat, e_lon, EVENT_POINT_REACH)
    if hs is not None and he is not None and abs(hs[0] - he[0]) > 50:
        return hs[0] < he[0]
    lo_lat, lo_lon = line.point_at(rng[0])
    hi_lat, hi_lon = line.point_at(rng[1])
    s_lo, s_hi = geo.haversine(s_lat, s_lon, lo_lat, lo_lon), geo.haversine(s_lat, s_lon, hi_lat, hi_lon)
    e_lo, e_hi = geo.haversine(e_lat, e_lon, lo_lat, lo_lon), geo.haversine(e_lat, e_lon, hi_lat, hi_lon)
    if s_lo < s_hi and e_hi < e_lo:
        return True
    if s_hi < s_lo and e_lo < e_hi:
        return False
    return None


def event_applies(ev, rng, line):
    d = ev.get("direction") or "B"
    if d in ("I", "D"):
        mp = ev.get("milepost") or [None, None]
        if rng[1] - rng[0] > 50 and mp[0] is not None and mp[1] is not None and mp[0] != mp[1]:
            start_is_low = _start_is_low(ev, rng, line)
            if start_is_low is None:
                return "both"   # can't tell which way the mileposts run here: count it both ways
            increasing_fwd = (mp[1] > mp[0]) == start_is_low
            return "fwd" if (d == "I") == increasing_fwd else "rev"
        return "both"
    if d not in ("N", "S", "E", "W"):
        return "both"
    return applies(d, chord_bearing(line, rng[0], rng[1]))


def chord_bearing(line, a, b, min_span=CHORD_MIN):
    """The route's overall heading from chainage ``a`` to ``b`` (at least ``min_span`` long).

    A local bearing over a few hundred metres swings wildly on switchbacks and
    interchanges, so direction is judged on the chord across the event.
    """
    if b - a < min_span:
        mid = (a + b) / 2
        a, b = max(0.0, mid - min_span / 2), min(line.length, mid + min_span / 2)
    lat1, lon1 = line.point_at(a)
    lat2, lon2 = line.point_at(b)
    return geo.bearing(lat1, lon1, lat2, lon2)


def match_trip(trip_roads, sections, line, data):
    """Match every snapshot in ``data`` (feed key → ``{"records": [...]}``) to the sections.

    ``trip_roads`` is the set of road numbers on the route (for unplaced events).
    """
    out = {"sections": {s["idx"]: {"cameras": [], "events": [], "station": None, "summit": None,
                                   "pass_reports": [], "forecasts": [], "surfaces": [], "road_reports": []}
                        for s in sections},
           "unplaced": []}
    regions = {s["region"] for s in sections}
    by = out["sections"]

    for region, cfg in REGIONS.items():
        if region not in regions or not cfg.get("roads"):
            continue
        # Winter road reports (511 Alberta): each stretch is one or more polylines on one road. A
        # stretch counts where its lines lie along the route on that road, like a line event.
        for rep in (data.get(cfg["roads"]) or {}).get("records", []):
            hits = [place_event({"geom": {"type": "LineString", "coordinates": pts}, "roads": rep.get("roads")},
                                line, sections) for pts in rep.get("lines") or []]
            hits = [h for h in hits if h]
            if not hits:
                continue
            rng = (min(h[0] for h in hits), max(h[1] for h in hits))
            entry = {k: v for k, v in rep.items() if k != "lines"}
            entry["range"] = [round(rng[0], 1), round(rng[1], 1)]
            for s in sections:
                lo, hi = max(rng[0], s["start"]), min(rng[1], s["end"])
                if s["region"] == region and hi - lo >= EVENT_MIN_OVERLAP:
                    by[s["idx"]]["road_reports"].append(entry)
    for m in by.values():
        m["road_reports"].sort(key=lambda r: r["range"][0])

    for region, cfg in REGIONS.items():
        if region not in regions:
            continue
        key = cfg["events"]
        for ev in (data.get(key) or {}).get("records", []):
            rng = place_event(ev, line, sections)
            if rng is None:
                if not ev.get("geom") and not ev.get("info_only") and \
                        (not ev.get("roads") or set(ev["roads"]) & trip_roads):
                    out["unplaced"].append(ev["id"])
                elif _near_but_unplaced(ev, line, trip_roads):
                    out["unplaced"].append(ev["id"])
                continue
            entry = dict(ev, range=[round(rng[0], 1), round(rng[1], 1)], applies=event_applies(ev, rng, line))
            entry.pop("geom", None)
            for s in sections:
                if rng[1] >= s["start"] and rng[0] <= s["end"] and \
                        (rng[0] != rng[1] or section_at(sections, rng[0]) is s):
                    if entry.get("surface"):
                        by[s["idx"]]["surfaces"].append({"text": entry["surface"], "id": entry["id"]})
                    by[s["idx"]]["events"].append(entry)

    for key in (cfg["cameras"] for cfg in REGIONS.values()):
        for cam in (data.get(key) or {}).get("records", []):
            hit = line.project(cam["lat"], cam["lon"], CAMERA_REACH)
            if not hit:
                continue
            sec = section_at(sections, hit[0])
            if sec and _road_ok([cam["road"]] if cam.get("road") else [], sec, hit[0]):
                by[sec["idx"]]["cameras"].append(dict(cam, at=round(hit[0], 1), off=round(hit[1])))
    for m in by.values():
        m["cameras"].sort(key=lambda c: c["at"])

    stations = [s for cfg in REGIONS.values() for s in (data.get(cfg["stations"]) or {}).get("records", [])]
    placed = []
    for st in stations:
        hit = line.project(st["lat"], st["lon"], STATION_REACH)
        if hit:
            placed.append((hit[0], st))
    # Roster stations the feeds didn't deliver this time: the section expects a reading it hasn't got.
    have = {st["id"] for st in stations}
    expected = []
    for st in roster():
        if st["id"] in have or region_of_provider(st["provider"]) not in regions:
            continue
        hit = line.project(st["lat"], st["lon"], STATION_REACH)
        if hit:
            expected.append((hit[0], st))
    for s in sections:
        mid = (s["start"] + s["end"]) / 2
        mine = [(c, st) for c, st in placed if s["start"] <= c <= s["end"]]
        if mine:
            c, st = min(mine, key=lambda p: abs(p[0] - mid))
            by[s["idx"]]["station"] = dict(st, at=round(c, 1))
        else:
            gone = [(c, st) for c, st in expected if s["start"] <= c <= s["end"]]
            if gone:
                c, st = min(gone, key=lambda p: abs(p[0] - mid))
                by[s["idx"]]["station"] = dict(st, at=round(c, 1), missing=True, reported_at=None,
                                               air_c=None, road_c=None, surface=None)
        p = s.get("pass")
        if p:
            hit = line.project(p["lat"], p["lon"], SUMMIT_REACH, near=mid)
            by[s["idx"]]["pass_at"] = round(hit[0], 1) if hit else round(mid, 1)
            c = hit[0] if hit else mid
            by[s["idx"]]["pass_bearing"] = round(chord_bearing(line, c, c), 1)
            near_pass = [(c, st) for c, st in mine
                         if haversine(st["lat"], st["lon"], p["lat"], p["lon"]) <= SUMMIT_REACH]
            if near_pass:
                c, st = max(near_pass, key=lambda q: (q[1].get("elevation") or -1,
                                                      -haversine(q[1]["lat"], q[1]["lon"], p["lat"], p["lon"])))
                by[s["idx"]]["summit"] = dict(st, at=round(c, 1))
            reports = {r["id"]: r for r in (data.get("wsdot.passes") or {}).get("records", [])}
            by[s["idx"]]["pass_reports"] = [reports[i] for i in p.get("wsdot", []) if i in reports]
        hef_ids = (p or {}).get("hef", []) + (s.get("forecast_only") or {}).get("hef", [])
        if hef_ids:
            hef = {h["id"]: h for h in (data.get("drivebc.hef") or {}).get("records", [])}
            by[s["idx"]]["forecasts"] = [hef[i] for i in hef_ids if i in hef]

    return out


CAMS_PER_SECTION = 8     # the viewer's "Camera n of N" never runs longer than this
SITE_GAP = 500           # metres: cameras closer than this along the route are one site
_roster = None


def roster():
    """Known weather stations (data/stations.json, rebuilt by tools/make_roster.py)."""
    global _roster
    if _roster is None:
        path = os.path.join(os.path.dirname(__file__), "data", "stations.json")
        with open(path, encoding="utf-8") as fh:
            _roster = json.load(fh)["stations"]
    return _roster


def pick_cameras(cameras, bearing, cap=CAMS_PER_SECTION):
    """One camera per site, facing the travel ``bearing``, at most ``cap`` spread along the section.

    A site is the provider's group (DriveBC's group, WSDOT's road + milepost) and,
    across providers, anything within :data:`SITE_GAP` of a camera already kept.
    """
    groups = {}
    for cam in cameras:
        groups.setdefault(cam.get("group") or cam["id"], []).append(cam)

    def diff(c):
        o = _ORIENT.get((c.get("orientation") or "").upper())
        return 360 if o is None else abs((o - bearing + 180) % 360 - 180)
    chosen = sorted((min(cams, key=lambda c: (diff(c), c["id"])) for cams in groups.values()),
                    key=lambda c: c["at"])
    sites = []
    for c in chosen:
        if sites and c["at"] - sites[-1]["at"] < SITE_GAP:
            if diff(c) < diff(sites[-1]):
                sites[-1] = c
            continue
        sites.append(c)
    if len(sites) <= cap:
        return sites
    # Evenly spread: the first, the last and cap-2 between.
    step = (len(sites) - 1) / (cap - 1)
    return [sites[round(k * step)] for k in range(cap)]


def pass_points():
    return passes()
