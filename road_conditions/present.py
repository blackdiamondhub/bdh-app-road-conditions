"""Turn a trip's evaluated state into what the page templates draw.

Nothing here decides a state (that's ``state``); it picks, orders and words
what each row, card and the footer show, in hub units and hub time.
"""
from __future__ import annotations

import hashlib
import re
import threading
from datetime import datetime, timedelta, timezone

from . import camproxy, estimate, mapdata, store
from . import text as T
from .match import chord_bearing, pick_cameras
from .providers import REGIONS, provider_name, region_of_provider
from .providers.base import CAM_ID, parse_iso

CHIP = {"open": ("open", "Open"), "caution": ("caution", "Caution"), "closed": ("closed", "Closed"),
        "nodata": ("nodata", "No data"), "stale": ("unknown", "Stale"), "unknown": ("unknown", "Unknown"),
        "checking": ("checking", "Checking")}
BANNER_CLASS = {"open": "open", "caution": "caution", "closed": "closed", "unknown": "unknown", "checking": "checking"}
THUMBS_WIDE = 4          # thumbnails an open row shows before the "+N" tile (3 at mid widths)
THUMBS_MID = 3
CAM_STALE = timedelta(minutes=30)
INTO = {"US": "into the US", "CA": "into Canada"}
BORDER_NAME = {"US": "US border", "CA": "Canada border"}
SOURCES = {region: cfg["credit"] for region, cfg in REGIONS.items()}
COMPASS_WORD = {"N": "north", "S": "south", "E": "east", "W": "west", "NE": "northeast", "NW": "northwest",
                "SE": "southeast", "SW": "southwest"}


def _bare(label):
    """"the US border" → "US border" for buttons and titles."""
    return label[4:] if label.lower().startswith("the ") else label


def toolbar(trip, all_trips, direction):
    d = store.trip_dict(trip)
    return {
        "trip": trip, "name": trip.name,
        "distance": None, "sections": len(trip.sections),
        "multi": len(all_trips) > 1, "menu": len(all_trips) > 3,
        "trips": [{"id": t.pk, "name": t.name, "current": t.pk == trip.pk} for t in all_trips],
        "fwd_label": "To " + _bare(d["dest"]), "rev_label": "To " + _bare(d["origin"]),
        "direction": direction,
    }




def _bearing(line, sec, direction):
    b = chord_bearing(line, sec["start"], sec["end"])
    return b if direction == "fwd" else (b + 180) % 360


def _camera_view(cam, sec, fmt, now, direction):
    when = parse_iso(cam.get("image_time")) if cam.get("image_time") else None
    stale = bool(cam.get("stale")) or (when is not None and now - when > CAM_STALE)
    a, b = (sec["from"], sec["to"]) if direction == "fwd" else (sec["to"], sec["from"])
    look = COMPASS_WORD.get((cam.get("orientation") or "").upper())
    sub = [sec["label"], f"{a} → {b}"]
    if look:
        sub.append(f"looking {look}")
    if cam.get("elevation"):
        sub.append(fmt.elev(cam["elevation"]))
    v = camproxy.version(cam)
    return {"id": cam["id"], "name": cam["name"], "stale": stale, "v": v,
            "time": fmt.time(when) if when else "", "src": f"cam/{cam['id']}?v={v}",
            "provider": provider_name(cam.get("provider")),
            # Small stills (the provider's ``native_stills``): the viewer caps them at 2x their size.
            "native": bool((REGIONS.get(region_of_provider(cam.get("provider"))) or {}).get("native_stills")),
            "sub": " · ".join(sub),
            # For the map preview: where it is, which way it looks, and the picture's time (epoch ms).
            "lat": cam.get("lat"), "lon": cam.get("lon"),
            "look": ("Looking " + look) if look else "", "t": _ms(when) or 0}


def _facts(sec, m, row, fmt, now):
    if row["state"] == "nodata":
        return None
    st = m.get("station")
    if st:
        return {"kind": "station", "air": fmt.temp(st.get("air_c")) if st.get("air_c") is not None else None,
                "road": fmt.temp(st.get("road_c")) if st.get("road_c") is not None else None,
                "name": st["name"], "label": T.station_label(st["name"]),
                "surface": (st.get("surface") or "").strip().rstrip(".").capitalize(),
                "stale": not row.get("station_ok"),
                "time": fmt.time(st.get("reported_at"))}
    if m.get("surfaces"):
        cfg = REGIONS.get(sec["region"]) or {}
        return {"kind": "surface", "surface": m["surfaces"][0]["text"], "provider": cfg.get("provider", "")}
    return {"kind": "none"}


def _report_facts(row):
    """The winter road report facts line ("511 Alberta road report: bare and dry · 7:40 AM"), or
    "No winter road report"; None when the row's reports say something its lines already show."""
    if row["state"] == "nodata":
        return None
    return row.get("road_report")


def _key_line(view, pass_line):
    """The one line a collapsed row shows: its worst event, else the pass, else the first note."""
    st = view["state"]
    if st == "nodata":
        return {"kind": "nodata", "text": "No data for this section"}
    if st == "checking":
        return {"kind": "checking", "text": "Checking roads…"}
    lines = view["lines"]
    if view["down"] and not lines:
        return {"kind": "unknown", "text": "Road reports unavailable"}
    if view["state"] == "unknown" and view.get("note") and not lines:
        # An Unknown row never says "No warnings": it says why it is Unknown.
        return {"kind": "unknown", "text": view["note"]}
    worst = next((ln for ln in lines if ln["kind"] == "closed"), None) or \
        next((ln for ln in lines if ln["kind"] == "caution"), None)
    if worst:
        return dict(worst)
    if pass_line:
        return {"kind": "pass", "text": pass_line}
    if lines:
        return dict(lines[0])
    return {"kind": "open", "text": "No warnings in the last report" if view["stale"] else "No warnings"}


def rows(trip, st, fmt, now, direction, est=None, cams_of=None):
    """Row views. ``cams_of`` (idx → camera views) reuses cameras already picked for this page:
    the later steps (``steps``) don't redraw the strip, only the row's words and state."""
    matched = st["matched"]
    line = store.line_of(trip)
    est = est or {}
    times, delays = est.get("rows") or {}, est.get("row_delays") or {}
    out = []
    for r in st["rows"]:
        sec = r["section"]
        m = matched["sections"][sec["idx"]]
        chip = CHIP.get(r["state"], CHIP["unknown"])
        # A refused key reads Unknown on every row it covers (UX), whatever its stations last said.
        not_updating = r["state"] == "stale" or (r["state"] == "unknown" and not r.get("rejected") and (
            r.get("station_stale") or (r.get("pass_state") and r["pass_state"]["reported_at"]
                                       and not r["pass_state"]["fresh"])))
        if not_updating:
            chip = CHIP["stale"]
        row_as_of = fmt.time(r["as_of"]) if r.get("as_of") else ""
        banner_as_of = fmt.time(st["as_of"]) if st.get("as_of") else ""
        a, b = (sec["from"], sec["to"]) if direction == "fwd" else (sec["to"], sec["from"])
        mine = [ln for ln in r["lines"]]
        # No key and a refused key look the same to a guest: the provider's cameras aren't shown
        # (no thumbnails, no count, no map markers), whatever its last camera read held (lead ruling).
        hide_cams = r["state"] == "nodata" or bool(r.get("rejected"))
        cams = []
        if hide_cams:
            pass
        elif cams_of is not None:
            cams = cams_of.get(sec["idx"]) or []
        else:
            cams = [_camera_view(c, sec, fmt, now, direction)
                    for c in pick_cameras(m["cameras"], _bearing(line, sec, direction))
                    if CAM_ID.fullmatch(str(c.get("id") or ""))]       # cached feeds from before the check
            if direction == "rev":
                cams.reverse()
        cfg = REGIONS.get(sec["region"]) or {}
        delay = delays.get(sec["idx"])
        view = {
            "idx": sec["idx"], "state": chip[0], "chip_word": chip[1], "road": sec["label"],
            "chip_icon": "clock" if not_updating else chip[0],
            "from": a, "to": b, "km": fmt.dist(sec["end"] - sec["start"]),
            "timed": sec["idx"] in times, "minutes": T.duration(times[sec["idx"]]) if times.get(sec["idx"]) else "",
            "delay": {"min": delay["min"]} if delay else None,
            "lines": [{"kind": "info" if ln["other"] else ln["kind"], "text": ln["text"],
                       "detail": ln.get("detail") or "", "source": ln.get("source") or cfg.get("provider", ""),
                       "other": ln["other"], "stale": bool(ln.get("stale"))} for ln in mine],
            "note": r.get("note"), "down": r.get("down", False), "stale": r.get("stale", False) or r["state"] == "stale",
            "as_of": row_as_of,
            # The banner already says when reports stopped; a row repeats it only when its time differs.
            "stale_line": (r.get("stale") or r["state"] == "stale") and row_as_of != banner_as_of,
            "facts": _facts(sec, m, r, fmt, now),
            "report": _report_facts(r),
            "cams": cams, "cams_more4": max(0, len(cams) - THUMBS_WIDE), "cams_more3": max(0, len(cams) - THUMBS_MID),
            "cams_hidden": hide_cams,
            "provider": cfg.get("provider", ""),
            "no_cams_note": (r.get("note") if r["state"] == "nodata" else "No cameras on this section"),
        }
        view["pass"] = _pass_view(sec, r, m, fmt, now, direction) if sec.get("pass") else None
        view["key"] = _key_line(view, view["pass"] and view["pass"].get("line"))
        # The agencies' own words go in one "Details from …" disclosure per row (rule 31).
        srcs = []
        for ln in view["lines"]:
            if ln["detail"] and ln["source"] not in srcs:
                srcs.append(ln["source"])
        view["detail_from"] = " and ".join(srcs)
        view["detail_mixed"] = len(srcs) > 1
        # Rule 50, one fact once: the pass card already shows its summit station's reading.
        st_, summit = m.get("station"), m.get("summit")
        view["facts_dup"] = bool(view["pass"] and view["pass"].get("kind") == "station" and st_ and summit
                                 and st_.get("id") == summit.get("id"))
        out.append(view)
    return out


def _hef_lines(forecasts):
    """The first current forecast's periods (``forecasts``: the row's ``forecasts_current``)."""
    out = []
    for h in forecasts:
        for f in (h.get("forecasts") or [])[:2]:
            out.append({"label": f["label"], "text": f["summary"]})
        break
    return out


def _pass_view(sec, r, m, fmt, now, direction):
    """The pass block inside its section's row (UX 0.2: no side card)."""
    p, ps = sec["pass"], r["pass_state"]
    if r["state"] == "nodata":
        # Guests never see key wording; the admin line (``admin_line``) says what to do.
        return {"name": p["name"], "nodata": True, "note": "No pass report for this section.",
                "site": (REGIONS.get(sec["region"]) or {}).get("site", "")}
    card = {"name": p["name"], "nodata": False, "kind": ps["kind"] if ps else None,
            "fresh": bool(ps and ps["fresh"]), "time": fmt.time(ps["reported_at"]) if ps and ps["reported_at"] else ""}
    reading = ps["reading"] if ps else None
    if card["kind"] == "wsdot" and reading:
        card.update(elev=fmt.elev(reading.get("elevation_m")), air=fmt.temp(reading.get("air_c")),
                    road=(reading.get("road_condition") or "").rstrip("."), weather=reading.get("weather") or "",
                    restrictions=[{"direction": rr["direction"], "text": rr["text"], "mine": rr["mine"],
                                   "level": {"none": 0, "advised": 1, "chains": 1, "closed": 2}.get(rr["level"], 1)}
                                  for rr in sorted(ps["restrictions"], key=lambda x: not x["mine"])],
                    source="WSDOT")
    elif reading:
        card.update(elev=fmt.elev(reading.get("elevation")),
                    air=fmt.temp(reading.get("air_c")) if reading.get("air_c") is not None else None,
                    road=fmt.temp(reading.get("road_c")) if reading.get("road_c") is not None else None,
                    surface=(reading.get("surface") or "").strip().rstrip(".").capitalize(),
                    source="DriveBC")
    card["forecast"] = _hef_lines(r.get("forecasts_current") or [])
    # The collapsed row's summary: name, elevation, the road reading, and the restriction your way.
    if card["kind"] and card["fresh"]:
        bits = [p["name"] + (f" {card['elev']}" if card.get("elev") else "")]
        if card["kind"] == "wsdot":
            if card.get("road"):
                bits.append(card["road"])
            mine = next((rr for rr in card.get("restrictions") or [] if rr["mine"]), None)
            if mine:
                bits.append(f"{mine['direction']}: {mine['text']}")
        else:
            if card.get("road"):
                bits.append("road " + card["road"])
            elif card.get("air"):
                bits.append("air " + card["air"])
            if card.get("surface"):
                bits.append(card["surface"].lower())
        card["line"] = " · ".join(bits)
    return card


def border_card(trip, st, fmt, now):
    b = st.get("border")
    if not b:
        return None
    crossing = store.crossing(b["crossing"]) or {"name": b["crossing"]}
    waits = []
    for w in b["waits"]:
        waits.append({
            "into": INTO[w["into"]], "mine": w["mine"], "fresh": w["fresh"],
            "minutes": w["minutes"], "last_minutes": w["last_minutes"],
            "time": fmt.time(w["reported_at"]) if w["reported_at"] else "",
            "source": "CBP" if w["into"] == "US" else "CBSA", "known": w["reported_at"] is not None,
        })
    mine = waits[0]
    return {"name": crossing["name"], "mine": mine, "other": waits[1] if len(waits) > 1 else None,
            "first": b["first"], "stop": BORDER_NAME[b["yours"]]}


def _est_words(e):
    if not e["ok"]:
        # No promise for "Some sections have no road reports": a missing key won't fix itself (lead ruling).
        return {"ok": False, "headline": estimate.headline(e), "why": e["why"] or "",
                "note": {estimate.WHY_CLOSED: "Shown again when it reopens",
                         estimate.WHY_NOT_RECOMMENDED: "Shown again when the advisory ends"}.get(e["why"], "")}
    parts = [{"text": f"{T.duration(p['min'])} {p['label']}", "bold": p["kind"] == "delay"} for p in e["parts"]]
    return {"ok": True, "headline": estimate.headline(e), "parts": parts,
            "note": " · ".join(e["notes"] + [e["basis"]])}


def estimate_view(st, now):
    """The banner estimate's words at ``now`` (None when the page shows no estimate). What it
    becomes later, as its inputs lapse, comes with the rest of the page in ``steps``."""
    est = st.get("estimate")
    if not est:
        return None
    return _est_words(est)


def shown_regions(st_rows, views):
    """The regions whose provider's data the page shows (credit only what is on screen).

    A row with no data (no key, no provider) shows nothing of its provider's. A refused key shows no
    road reports or cameras; only a last station reading may still be on its row."""
    out = set()
    for r, v in zip(st_rows, views):
        if r["state"] == "nodata":
            continue
        if r.get("rejected") and (v.get("facts") or {}).get("kind") != "station":
            continue
        out.add(r["section"]["region"])
    return out


def footer(trip, fmt, now, shown=None):
    """The credit line: each region's provider in route order, ``shown`` (default all) only."""
    regions = []
    for s in trip.sections:
        if s["region"] in SOURCES and s["region"] not in regions and (shown is None or s["region"] in shown):
            regions.append(s["region"])
    parts = [SOURCES[g] for g in regions]
    if trip.crossing:
        parts.append("Border waits: CBP, CBSA")
    if getattr(trip, "route_source", "bundled") != "bundled":
        parts.append("Routes: OSRM, © OpenStreetMap contributors · Place names: GeoNames (CC BY 4.0)")
    return {"sources": " · ".join(parts), "zone": fmt.zone_note(now)}


def _ms(dt):
    """Epoch milliseconds for the page's expiry clock ("" for none)."""
    dt = parse_iso(dt) if isinstance(dt, str) else dt
    return int(dt.timestamp() * 1000) if dt else ""


# The one label for the banner time, fresh or stale (UX: never "Checked" / "Last checked").
AS_OF = "As of"


def banner(st, fmt, trip, needs_setup, now=None):
    cls = BANNER_CLASS.get(st["state"], "unknown")
    as_of = st.get("as_of")
    stale = st.get("stale_banner")
    return {"cls": cls, "word": st["word"], "reason": st["reason"],
            # The banner time is when we last checked the road reports (not a source "as of" time).
            "as_of": fmt.time(as_of) if as_of and cls != "checking" else "",
            "as_of_word": AS_OF,
            "zone": fmt.zone_short(now),
            "icon": "clock" if stale else {"open": "open", "caution": "caution", "closed": "closed"}.get(cls, "unknown"),
            "checking": cls == "checking",
            }


def admin_line(trip):
    """What an admin should do about this trip's keyed providers ("Add a 511 Alberta key in Settings →
    Road Conditions."), or "". Shown to admins only (``views``): guests never see key wording, and
    the cached steps never carry it."""
    out = []
    for cfg, state in store.key_problems(trip):
        if state == "missing":
            out.append(f"Add a {cfg['key_label']} in Settings → Road Conditions.")
        else:
            out.append(f"{cfg['provider']} doesn't accept the saved {cfg['key_word'].split()[-1]}. "
                       "Replace it in Settings → Road Conditions.")
    return " ".join(out)


def _view_at(trip, st, fmt, now, direction, needs_setup, route, cams_of=None):
    """The parts of the page that can change as data lapses: banner (with its estimate), rows,
    the border stop and the map's per-row marks."""
    est = st.get("estimate")
    rv = rows(trip, st, fmt, now, direction, est, cams_of=cams_of)
    return {
        "banner": dict(banner(st, fmt, trip, needs_setup, now), route=route),
        "estimate": estimate_view(st, now),
        "rows": rv,
        "border": border_card(trip, st, fmt, now),
        "marks": mapdata.marks(trip, st) if st.get("matched") and st["rows"] else None,
    }


MAX_STEPS = 64


def budget(times, limit=MAX_STEPS):
    """Which change times the page gets, as ``[(time, held)]``.

    ``times`` is ``[(time, closure)]`` (``state.change_times(kinds=True)``). Every closure time (a
    closure start or end, any closure source's evidence lapsing) is always sent, however many: they
    are bounded by the events matched on the route within their freshness windows, and a closure the
    page never learns of is the one thing it must not miss. ``limit`` caps only the other times:
    they fill what room is left, earliest first, and from the first one left out every step is
    ``held`` (``store.state_at``: Unknown, no drive time, closures exact), so a skipped lapse can
    never leave a verdict or a number on screen past its data."""
    if len(times) <= limit:
        return [(t, False) for t, _ in times]
    crit = {t for t, c in times if c}
    room = max(limit - len(crit) - 1, 0)              # one step for the hold itself
    others = [t for t, c in times if not c]
    if len(others) <= room:                           # only closure times over the limit: send them all
        return [(t, False) for t, _ in times]
    keep = crit | set(others[:room])
    cut = others[room]
    return [(t, t >= cut) for t in sorted(keep | {cut})]


def steps(trip, st, fmt, now, direction, first, needs_setup, route):
    """What the page becomes at each later time its evidence lapses (``state.change_times``), as
    only the parts that change: road.js applies each one when its time comes, so a refresh that
    fails or is held (viewer open) can't leave a verdict past its data, and each piece of evidence
    lapses on its own (an unrelated reading expiring doesn't touch a current closure). Each step is
    the server's own render at that time, so banner, rows, estimate and map always agree.

    Returns ``(plan, steps, pieces)``: the change times considered, the steps that change
    something, and the markup they name (each part's ``ref`` and a step's ``marks_ref`` are
    references into ``pieces``; see ``Pieces``)."""
    from django.template.loader import render_to_string
    from django.utils.html import json_script

    times = store.change_times(st, now, kinds=True)
    plan = budget(times)
    cams_of = {v["idx"]: v["cams"] for v in first["rows"]}
    prev, out, pieces = first, [], Pieces()
    for t, held in plan:
        s = store.state_at(st, t, fmt, held=held)
        cur = _view_at(trip, s, fmt, t, direction, needs_setup, route, cams_of)
        parts = []
        if (cur["banner"], cur["estimate"]) != (prev["banner"], prev["estimate"]):
            parts.append({"kind": "banner", "row": None, "ref": pieces.ref(render_to_string(
                "road_conditions/_banner.html", {"banner": cur["banner"], "estimate": cur["estimate"]}))})
        before = {v["idx"]: v for v in prev["rows"]}
        for v in cur["rows"]:
            if before.get(v["idx"]) != v:
                html = (render_to_string("road_conditions/_rowhead.html", {"r": v})
                        + '<div class="rc-info">' + render_to_string("road_conditions/_rowinfo.html", {"r": v})
                        + "</div>")
                parts.append({"kind": "row", "row": v["idx"], "cls": v["state"], "ref": pieces.ref(html)})
        if cur["border"] and cur["border"] != prev["border"]:
            parts.append({"kind": "stop", "row": None, "ref": pieces.ref(
                render_to_string("road_conditions/_stop.html", {"border": cur["border"]}))})
        marks = pieces.ref(json_script(cur["marks"])) if cur["marks"] != prev["marks"] and cur["marks"] else None
        if parts or marks:
            out.append({"at": _ms(t), "parts": parts, "marks_ref": marks})
        prev = cur
    return plan, out, pieces


class Pieces:
    """Each distinct piece of step markup, once. A closure day's steps differ by little (a row
    listing the day's closures loses one line per step), so each part is cut before every
    ``<div`` and the page carries each distinct piece once, as one JSON list
    (``<template class="rc-part"><script type="application/json">``). A step's part names its
    pieces in order (``data-ref="3 17 18"``) and road.js joins them: every step and every closure
    change is still sent, and the build never holds more than one copy of a piece."""

    CUT = re.compile(r"(?=<div[ >])")

    def __init__(self):
        self.table, self.ids = [], {}

    def ref(self, html):
        seq = []
        for piece in self.CUT.split(str(html)):
            if not piece:
                continue
            i = self.ids.get(piece)
            if i is None:
                i = self.ids[piece] = len(self.table)
                self.table.append(piece)
            seq.append(str(i))
        return " ".join(seq)

    def markup(self):
        import json

        from django.utils.safestring import mark_safe

        if not self.table:
            return ""
        # Inside a script only "</" and "<!--" can end or upset it; JSON lets "/" and "!" be escaped.
        blob = json.dumps(self.table, ensure_ascii=False, separators=(",", ":"))
        blob = blob.replace("</", "<\\/").replace("<!--", "<\\u0021--")
        return mark_safe(f'<template class="rc-part"><script type="application/json">{blob}</script></template>')


# The rendered steps, shared by every request for the same trip, direction, data and starting view
# until the first change time passes (nothing on the page can change before it). A dense closure
# day (40 short windows) makes ~80 steps and 1.7 MB of markup: building that per request measured
# 13 MiB of Python objects for one render, so it is built once and every page and fragment reuses
# the one string. Two entries: the page being looked at in each direction.
STEPS_KEPT = 2
_steps_cache: dict = {}
_steps_lock = threading.Lock()
_FAR = datetime.max.replace(tzinfo=timezone.utc)


def _steps_key(trip, st, fmt, direction, first, needs_setup, route):
    """Everything the steps are a function of, besides the change times after ``now``: the data
    version, the hub's units and zone, and the view the steps are differences from."""
    seen = hashlib.sha1(repr((first["banner"], first["estimate"], first["rows"], first["border"],
                              first["marks"])).encode()).hexdigest()
    m, _meta, borders = st["inputs"]
    # ``id(m)``: the shared match for this data version (store.matched), kept alive by the entry.
    return (trip.revision, store.data_version(st["meta"]), id(m), repr(borders), fmt.imperial, str(fmt.tz),
            tuple(needs_setup), route, seen)


def steps_html(trip, st, fmt, now, direction, first, needs_setup, route):
    """The page's ``<template class="rc-step">`` markup, built once and shared (see above)."""
    from django.template.loader import render_to_string
    from django.utils.safestring import mark_safe

    slot, key = (trip.pk, direction), _steps_key(trip, st, fmt, direction, first, needs_setup, route)

    def hit():
        got = _steps_cache.get(slot)
        return got[3] if got is not None and got[0] == key and got[1] <= now < got[2] else None

    html = hit()
    if html is not None:
        return html
    with _steps_lock:
        html = hit()
        if html is not None:
            return html
        plan, out, pieces = steps(trip, st, fmt, now, direction, first, needs_setup, route)
        html = mark_safe(render_to_string("road_conditions/_steps.html", {"steps": out, "parts": pieces.markup()}))
        del out, pieces
        _steps_cache.pop(slot, None)
        while len(_steps_cache) >= STEPS_KEPT:
            _steps_cache.pop(next(iter(_steps_cache)))
        _steps_cache[slot] = (key, now, plan[0][0] if plan else _FAR, html, st["inputs"][0])
    return html

def page(trip, all_trips, direction, now, st=None, fmt=None):
    fmt = fmt or store.fmt()
    st = st or store.trip_state(trip, direction, now)
    trip = st.get("trip") or trip  # the row the verdict was pinned to
    tb = dict(toolbar(trip, all_trips, direction), distance=fmt.dist(trip.route.get("distance")))
    d = store.trip_dict(trip)
    a, b = (d["origin"], d["dest"]) if direction == "fwd" else (d["dest"], d["origin"])
    needs_setup, route = store.regions_needing_setup(trip), f"{_bare(a)} → {_bare(b)}"
    v = _view_at(trip, st, fmt, now, direction, needs_setup, route)
    rv, bc = v["rows"], v["border"]
    return {
        "map": mapdata.build(trip, st, rv, bc, direction) if st.get("matched") and st["rows"] else None,
        "toolbar": tb,
        "banner": v["banner"],
        "estimate": v["estimate"],
        "steps": steps_html(trip, st, fmt, now, direction, v, needs_setup, route) if "inputs" in st else "",
        "now_ms": _ms(now),
        # Which trip, direction and sections the page shows: a selection survives a refresh only
        # while this stays the same (an edited route can reuse a row number for another place).
        "sel_key": _sel_key(trip, direction, st),
        # What the banner says if a step can't be applied (road.js holds the page, as the server does).
        "held_reason": store.HELD_REASON, "held_note": store.HELD_NOTE,
        "rows": rv, "border": bc,
        "footer": footer(trip, fmt, now, shown_regions(st["rows"], rv)), "direction": direction, "trip_id": trip.pk,
        "trip": trip,
        "checking": st["state"] == "checking",
    }


def _sel_key(trip, direction, st):
    import hashlib

    secs = [(r["section"]["idx"], round(r["section"]["start"]), round(r["section"]["end"]),
             r["section"].get("from"), r["section"].get("to")) for r in st["rows"]]
    h = hashlib.sha1(repr((trip.pk, direction, getattr(trip, "route_key", ""), secs)).encode()).hexdigest()
    return h[:16]
