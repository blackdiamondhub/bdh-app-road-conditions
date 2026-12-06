"""What the route map draws: per-section geometry, markers and cameras.

Nothing here decides a state. The map takes each section's status from its
row in the list (so the two can't disagree, even after a row expires on the
page); this module only says *where* things are. Every label is plain text:
map.js puts it in the page with ``textContent``, never as HTML.
"""
from __future__ import annotations

import math
from functools import lru_cache

from . import store
from .geo import R

# Douglas-Peucker tolerance: well under a line's width at the zooms the page fits a section to.
TOLERANCE_M = 25.0
MAX_MARKERS = 6          # status markers per section (the list carries the rest)
PLACES = 5               # ~1 m


def simplify(points, tol_m=TOLERANCE_M):
    """Douglas-Peucker on ``[(lat, lon), ...]`` in a local equirectangular projection (iterative)."""
    if len(points) < 3:
        return list(points)
    lat0 = math.radians(sum(p[0] for p in points) / len(points))
    kx, ky = math.cos(lat0) * math.pi / 180 * R, math.pi / 180 * R
    xy = [(p[1] * kx, p[0] * ky) for p in points]
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    tol2 = tol_m * tol_m
    while stack:
        i, j = stack.pop()
        (ax, ay), (bx, by) = xy[i], xy[j]
        dx, dy = bx - ax, by - ay
        seg2 = dx * dx + dy * dy
        best, at = -1.0, None
        for k in range(i + 1, j):
            px, py = xy[k]
            if seg2 == 0:
                d2 = (px - ax) ** 2 + (py - ay) ** 2
            else:
                t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / seg2))
                d2 = (px - ax - t * dx) ** 2 + (py - ay - t * dy) ** 2
            if d2 > best:
                best, at = d2, k
        if at is not None and best > tol2:
            keep[at] = True
            stack.append((i, at))
            stack.append((at, j))
    return [p for p, k in zip(points, keep) if k]


def _pt(p):
    return [round(p[0], PLACES), round(p[1], PLACES)]


@lru_cache(maxsize=8)
def _geometry(trip_id, revision, polyline, cuts):
    """Simplified points per section, keyed on the route itself (a new route draws new lines)."""
    line = store._line(trip_id, revision, polyline)
    return tuple(tuple(map(tuple, (_pt(p) for p in simplify(line.slice(a, b))))) for a, b in cuts)


def _clamp(c, sec):
    return max(sec["start"], min(sec["end"], c))


def section_markers(r, line):
    """Where a row's closures and warnings are. ``(markers, pass_kind)``.

    Only what makes the row Caution or Closed in your direction is drawn (the
    other direction, future and last-report lines stay in the list). A warning
    about the pass itself rides on the pass marker instead of a second glyph.
    Unknown and stale rows get one grey marker at the middle.
    """
    sec = r["section"]
    mid = (sec["start"] + sec["end"]) / 2
    state = r["state"]
    if state in ("unknown", "stale"):
        return [{"kind": "unknown", "at": _pt(line.point_at(mid))}], None
    if state not in ("caution", "closed"):
        return [], None
    pass_kind, seen, out = None, {}, []
    for ln in r["lines"]:
        if ln["other"] or ln.get("future") or ln.get("stale") or ln["kind"] not in ("caution", "closed"):
            continue
        if ln.get("has_place") and sec.get("pass"):
            pass_kind = "closed" if "closed" in (pass_kind, ln["kind"]) else "caution"
            continue
        at = _pt(line.point_at(_clamp(mid if ln.get("has_place") else ln["at"], sec)))
        key = (round(at[0], 3), round(at[1], 3))
        if key in seen:
            if ln["kind"] == "closed":
                seen[key]["kind"] = "closed"
            continue
        seen[key] = {"kind": ln["kind"], "at": at}
        out.append(seen[key])
    out.sort(key=lambda m: m["kind"] != "closed")
    if not out and not pass_kind:
        out = [{"kind": state, "at": _pt(line.point_at(mid))}]
    return out[:MAX_MARKERS], pass_kind


def marks(trip, st):
    """Per row, the markers and pass badge ``build`` would draw for ``st``: what a later step
    (``present.steps``) swaps into the map's JSON when the row's evidence changes."""
    line = store.line_of(trip)
    out = {}
    for r in st["rows"]:
        markers, pass_kind = section_markers(r, line)
        out[str(r["section"]["idx"])] = {"markers": markers, "pass": pass_kind}
    return out


def build(trip, st, rows, border, direction):
    """The ``rc-state`` JSON for map.js. ``rows`` are ``present.rows`` views (cameras, pass)."""
    line = store.line_of(trip)
    secs = [r["section"] for r in st["rows"]]
    cuts = tuple((s["start"], s["end"]) for s in secs)
    geom = _geometry(trip.pk, trip.revision, trip.route["polyline"], cuts)
    views = {v["idx"]: v for v in rows}
    out_secs, passes = [], []
    for r, pts in zip(st["rows"], geom):
        sec, v = r["section"], views.get(r["section"]["idx"]) or {}
        markers, pass_kind = section_markers(r, line)
        m = st["matched"]["sections"][sec["idx"]]
        if sec.get("pass"):
            p = sec["pass"]
            at = m.get("pass_at")
            passes.append({"row": str(sec["idx"]), "name": p["name"],
                           "elev": (v.get("pass") or {}).get("elev") or "",
                           "at": _pt(line.point_at(at)) if at is not None else [p["lat"], p["lon"]],
                           "kind": pass_kind})
        out_secs.append({
            "row": str(sec["idx"]), "from": v.get("from", sec["from"]), "to": v.get("to", sec["to"]),
            "road": sec["label"], "line": [list(p) for p in pts], "markers": markers,
            "cams": [{"id": c["id"], "name": c["name"], "at": [c["lat"], c["lon"]], "v": c["v"],
                      "look": c.get("look") or "", "t": c.get("t") or 0, "time": c["time"],
                      "stale": c["stale"]} for c in v.get("cams") or [] if c.get("lat") is not None],
        })
    ordered = sorted(secs, key=lambda s: s["start"])
    towns = [{"name": ordered[0]["from"], "at": _pt(line.point_at(0)), "end": True}]
    for i, s in enumerate(ordered):
        towns.append({"name": s["to"], "at": _pt(line.point_at(s["end"])), "end": i == len(ordered) - 1})
    b = None
    if border:
        crossing = store.crossing(trip.crossing) or {}
        at_end = trip.route.get("crossing_at_end", True)
        at = [crossing["lat"], crossing["lon"]] if "lat" in crossing else _pt(line.point_at(line.length if at_end else 0))
        b = {"at": at, "name": border["name"], "end": "dest" if at_end else "origin"}
        # The border marker labels that end of the route, so its town dot goes.
        towns = towns[:-1] if at_end else towns[1:]
    return {"dir": direction, "secs": out_secs, "towns": towns, "passes": passes, "border": b}
