"""Turn a route into sections.

A *route* is a normalised dict (see :func:`route_from_osrm`)::

    {"polyline": "<encoded, precision 5>", "distance": m,
     "steps": [{"start": m, "length": m, "ref": "TCH 1; BC 5", "name": "Trans-Canada Highway"}, ...]}

A *section* is a JSON-able dict::

    {"idx": 0, "start": m, "end": m, "label": "Hwy 5", "road": "5", "from": "Kamloops", "to": "Merritt",
     "region": "BC", "spans": [[start, end, ["5", "1"]], ...],
     "pass": {"name": "Coquihalla Summit", "hef": ["drivebc:s0000846"], "wsdot": [], "lat": .., "lon": ..} | None}

Rules (plan): split where the road changes, at coverage edges and at the
border crossing; merge pieces under 5 km into a neighbour in the same region;
split anything over 120 km evenly. Seeded trips ship hand-checked sections.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from functools import lru_cache
from pathlib import Path

from .geo import Line, decode_polyline, encode_polyline, point_in_polygon
from .providers import BORDERS, END_OF_COVERAGE, REGIONS, border_name
from .providers.base import road_key

DATA = Path(__file__).resolve().parent / "data"
MIN_SECTION = 5_000
MAX_SECTION = 120_000
RAMP = 600            # steps shorter than this don't start a new road span
CROSSING_REACH = 500  # metres; a border crossing must be this close to the route
HEF_REACH = 8_000
WSDOT_PASS_REACH = 3_000
REGION_SAMPLE = 250


# Bump when the rules in build_sections() change in a way that should re-cut stored trips.
SECTION_RULES = 2   # 2: regions beyond BC/WA (Alberta), "BC/AB border"
# Everything a stored trip's sections were cut from, besides its route.
SECTION_INPUTS = ("coverage.json", "passes.json", "towns.tsv.gz", "towns_extra.tsv", "crossings.json",
                  "seed_sumas.json")


@lru_cache(maxsize=1)
def sections_key():
    """The identity of the section rules and data. A trip stored under another key is re-cut on start
    (:func:`store.upgrade_sections`), so a new region or town list reaches trips saved before it."""
    h = hashlib.sha256(f"rules {SECTION_RULES}\n".encode())
    for name in SECTION_INPUTS:
        h.update(name.encode() + b"\0" + (DATA / name).read_bytes() + b"\0")
    h.update(json.dumps([sorted(REGIONS), sorted(BORDERS.values()), END_OF_COVERAGE]).encode())
    return h.hexdigest()


@lru_cache(maxsize=1)
def coverage():
    with open(DATA / "coverage.json", encoding="utf-8") as fh:
        doc = json.load(fh)
    return [(f["properties"]["region"], f["geometry"]["coordinates"][0]) for f in doc["features"]]


@lru_cache(maxsize=1)
def passes():
    with open(DATA / "passes.json", encoding="utf-8") as fh:
        return json.load(fh)


def region_at(lat, lon):
    for region, ring in coverage():
        if point_in_polygon(lat, lon, ring):
            return region
    return None


def route_from_osrm(resp):
    """An OSRM ``route`` response (``overview=full``, ``steps=true``) → a normalised route.

    Each step keeps its OSRM ``duration``. The zero-length "arrive" step at each
    waypoint is skipped; any other step without a usable duration marks the
    route ``durations: "invalid"`` (no drive-time estimate, never a partial sum).
    """
    from . import durations as D

    route = resp["routes"][0]
    geometry = route["geometry"]
    pts = decode_polyline(geometry)
    if any(abs(lat) > 90 or abs(lon) > 180 for lat, lon in pts):
        geometry = encode_polyline(decode_polyline(geometry, 6))   # polyline6 → our precision 5
    steps, at, timed, carry = [], 0.0, True, 0.0
    for leg in route["legs"]:
        for s in leg["steps"]:
            if D.is_arrival(s):
                continue
            dur = s.get("duration")
            if not D.usable(dur):
                timed = False
                dur = None
            if s["distance"] > 0:
                steps.append({"start": round(at, 1), "length": round(s["distance"], 1),
                              "ref": s.get("ref") or "", "name": s.get("name") or "",
                              "duration": None if dur is None else round(dur + carry, 1)})
                carry = 0.0
            elif dur is not None:
                # A zero-length step that still takes time (a ferry ramp, a turn): keep its time.
                if steps and steps[-1]["duration"] is not None:
                    steps[-1]["duration"] = round(steps[-1]["duration"] + dur, 1)
                else:
                    carry += dur
            at += s["distance"]
    if not steps:
        timed = False
    return {"polyline": geometry, "distance": route["distance"], "steps": steps,
            "durations": D.OK if timed else D.INVALID}


def line_of(route):
    return Line(decode_polyline(route["polyline"]))


def keys_of(ref, name=""):
    keys = [road_key(part) for part in re.split(r"[;,/]", ref or "") if part.strip()]
    keys = [k for k in keys if k]
    if not keys and name:
        m = re.search(r"\b(?:Highway|Hwy|Route|Interstate|State Route|SR|US|I)[- ]?(\d+[A-Z]?)\b", name)
        if m:
            keys = [road_key(m.group(1))]
    return keys


def label_of(ref, name, region):
    keys = keys_of(ref, name)
    if keys:
        first = (ref or "").split(";")[0].strip().upper()
        k = keys[0]
        if (REGIONS.get(region) or {}).get("country") == "US" or first.startswith(("I ", "I-", "SR", "US")):
            if first.startswith(("I ", "I-")):
                return f"I-{k}"
            if first.startswith("US"):
                return f"US {k}"
            return f"SR {k}"
        return f"Hwy {k}"
    return name or "Local road"


def road_spans(route, line):
    """``[[start, end, [keys], ref, name], ...]`` in line chainage, ramps folded into the previous span."""
    scale = line.length / route["distance"] if route.get("distance") else 1.0
    spans = []
    for s in route["steps"]:
        start, end = s["start"] * scale, (s["start"] + s["length"]) * scale
        keys = keys_of(s["ref"], s["name"])
        same = spans and set(keys) == set(spans[-1][2]) and (keys or s["name"] == spans[-1][4])
        if spans and (s["length"] < RAMP or same):
            spans[-1][1] = end
            continue
        spans.append([start, end, keys, s["ref"], s["name"]])
    if spans:
        spans[0][0], spans[-1][1] = 0.0, line.length
    return spans


def _road_runs(spans):
    """Group spans into runs of the same road (keys overlap → the road continues)."""
    runs = []
    for sp in spans:
        if runs and (set(sp[2]) & runs[-1]["keys"] or (not sp[2] and not runs[-1]["keys"])):
            runs[-1]["end"] = sp[1]
            runs[-1]["keys"] &= set(sp[2]) or runs[-1]["keys"]
            continue
        runs.append({"start": sp[0], "end": sp[1], "keys": set(sp[2]), "ref": sp[3], "name": sp[4]})
    return runs


def _region_breaks(line):
    breaks, prev = [], None
    n = max(2, int(line.length // REGION_SAMPLE))
    for k in range(n + 1):
        c = line.length * k / n
        reg = region_at(*line.point_at(c))
        if prev is not None and reg != prev[1]:
            breaks.append((c, reg))
        if prev is None:
            breaks.append((0.0, reg))
        prev = (c, reg)
    return breaks


def build_sections(route, origin_name, dest_name, crossing=None, namer=None):
    """Auto-generated sections for an admin-made trip. ``crossing`` is a crossings.json entry or None.

    ``namer(lat, lon)`` returns a place name for a cut point or None; it
    defaults to the bundled GeoNames gazetteer (:func:`towns.name_at`), so every
    interior boundary is a town ("Cle Elum") or "near <town>", never a road
    number or a kilometre marker. Crossings and the BC/WA line keep their names.

    Raises ValueError("crossing") if the crossing isn't within 500 m of the route.
    """
    if namer is None:
        from .towns import name_at as namer
    line = line_of(route)
    spans = road_spans(route, line)
    runs = _road_runs(spans)
    cuts = {0.0: origin_name, line.length: dest_name}
    for run in runs[1:]:
        cuts.setdefault(run["start"], label_of(run["ref"], run["name"], region_at(*line.point_at(run["start"]))))
    breaks = _region_breaks(line)
    for (_, before), (c, reg) in zip(breaks, breaks[1:]):
        cuts.setdefault(c, border_name(before, reg))
    if crossing:
        hit = line.project(crossing["lat"], crossing["lon"], CROSSING_REACH)
        if hit is None:
            raise ValueError("crossing")
        if 1000 < hit[0] < line.length - 1000:
            cuts[hit[0]] = crossing["short"] + " crossing"
    points = sorted(cuts)
    pieces = [[a, b, cuts[a], cuts[b]] for a, b in zip(points, points[1:]) if b - a > 1]
    pieces = _merge_short(pieces, line)
    pieces = _split_long(pieces, line)
    keep = {*BORDERS.values(), END_OF_COVERAGE}
    names = {}
    for p in pieces:
        for c, idx in ((p[0], 2), (p[1], 3)):
            if 0 < c < line.length and not str(p[idx]).endswith(" crossing") and p[idx] not in keep:
                if c not in names:
                    names[c] = namer(*line.point_at(c))
                if names[c]:
                    p[idx] = names[c]
    pieces = _merge_same_names(pieces, line)
    return [_section(i, p, spans, line) for i, p in enumerate(pieces)]


def _merge_short(pieces, line):
    out = []
    for p in pieces:
        reg = region_at(*line.point_at((p[0] + p[1]) / 2))
        if out and (p[1] - p[0] < MIN_SECTION or out[-1][1] - out[-1][0] < MIN_SECTION) \
                and region_at(*line.point_at((out[-1][0] + out[-1][1]) / 2)) == reg:
            out[-1][1], out[-1][3] = p[1], p[3]
            continue
        out.append(list(p))
    return out


def _split_long(pieces, line=None):
    """Split pieces over MAX_SECTION evenly; each interior cut slides up to a fifth
    of a step to the point on the route closest to a town, so it gets a real name."""
    from .towns import nearest

    out = []
    for a, b, fa, tb in pieces:
        n = max(1, math.ceil((b - a) / MAX_SECTION))
        step = (b - a) / n
        cuts = [a]
        for k in range(1, n):
            c = a + k * step
            if line is not None:
                window = step / 5
                cands = [c + d * 1000 for d in range(-int(window // 1000), int(window // 1000) + 1)]
                c = min(cands, key=lambda x: (round(nearest(*line.point_at(x))[1] / 1000), abs(x - (a + k * step))))
            cuts.append(c)
        cuts.append(b)
        for k in range(n):
            s, e = cuts[k], cuts[k + 1]
            out.append([s, e, fa if k == 0 else f"km {round(s / 1000)}", tb if k == n - 1 else f"km {round(e / 1000)}"])
    return out


def _merge_same_names(pieces, line):
    """A piece that starts and ends at the same town says nothing: fold it into a neighbour."""
    out = []
    for p in pieces:
        if p[2] == p[3] and out and region_at(*line.point_at(p[0])) == region_at(*line.point_at(out[-1][0])):
            out[-1][1], out[-1][3] = p[1], p[3]
            continue
        if out and out[-1][2] == out[-1][3] and region_at(*line.point_at(p[0])) == region_at(*line.point_at(out[-1][0])):
            p = [out[-1][0], p[1], out[-1][2], p[3]]
            out.pop()
        out.append(list(p))
    return out


def _section(idx, piece, spans, line):
    start, end, frm, to = piece
    mid = (start + end) / 2
    region = region_at(*line.point_at(mid))
    mine = [[max(start, s[0]), min(end, s[1]), s[2], s] for s in spans
            if min(end, s[1]) - max(start, s[0]) >= 1]
    main = max(mine, key=lambda s: s[1] - s[0]) if mine else None
    label = label_of(main[3][3], main[3][4], region) if main else "Road"
    sec = {"idx": idx, "start": round(start, 1), "end": round(end, 1), "label": label,
           "road": main[2][0] if main and main[2] else None, "from": frm, "to": to, "region": region,
           "spans": [[round(s[0], 1), round(s[1], 1), s[2]] for s in mine]}
    sec["pass"] = find_pass(sec, line)
    return sec


def find_pass(sec, line):
    """The mountain pass on this section (from bundled passes.json), or None."""
    hef, wsdot, best = [], [], None
    for p in passes():
        reach = HEF_REACH if p["kind"] == "hef" else WSDOT_PASS_REACH
        hit = line.project(p["lat"], p["lon"], reach, near=(sec["start"] + sec["end"]) / 2)
        if hit is None or not (sec["start"] <= hit[0] <= sec["end"]):
            continue
        (hef if p["kind"] == "hef" else wsdot).append(p["id"])
        if best is None or (p["kind"] == "wsdot" and best["kind"] == "hef"):
            best = p
    if best is None:
        return None
    return {"name": best["pass_name"], "hef": hef, "wsdot": wsdot, "lat": best["lat"], "lon": best["lon"]}


def spans_at(section, chainage):
    """Road keys at ``chainage`` in this section."""
    for s, e, keys in section["spans"]:
        if s - 1 <= chainage <= e + 1:
            return keys
    return []


def section_at(sections, chainage):
    """The section holding ``chainage``; a point on a boundary belongs to the section that ends there."""
    for sec in sections:
        if sec["start"] < chainage <= sec["end"] or (sec["idx"] == 0 and chainage <= sec["end"]):
            return sec
    return sections[-1] if sections and chainage > sections[-1]["end"] else None


@lru_cache(maxsize=1)
def seed():
    with open(DATA / "seed_sumas.json", encoding="utf-8") as fh:
        return json.load(fh)
