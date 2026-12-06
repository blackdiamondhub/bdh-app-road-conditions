"""Turn a trip's evaluated state into what the page templates draw.

Nothing here decides a state (that's ``state``); it picks, orders and words
what each row, card and the footer show, in hub units and hub time.
"""
from __future__ import annotations

from datetime import timedelta

from . import camproxy, store
from .match import chord_bearing, pick_cameras
from .providers import REGIONS
from .providers.base import parse_iso
from .state import HEF_STALE, SITES as SITE_NAMES, STATION_STALE, fresh, station_ok

CHIP = {"open": ("open", "Open"), "caution": ("caution", "Caution"), "closed": ("closed", "Closed"),
        "nodata": ("nodata", "No data"), "stale": ("unknown", "Stale"), "unknown": ("unknown", "Unknown"),
        "checking": ("checking", "Checking")}
BANNER_CLASS = {"open": "open", "caution": "caution", "closed": "closed", "unknown": "unknown", "checking": "checking"}
BOUNDARY = 3000          # m: a charger this close to a section boundary belongs to the section ending there
THUMBS_WIDE = 2          # thumbnails a row shows on wide screens before the "+N" tile
CAM_STALE = timedelta(minutes=30)
INTO = {"US": "into the US", "CA": "into Canada"}
BORDER_NAME = {"US": "US border", "CA": "Canada border"}
SOURCES = {"BC": "Roads, cameras and weather: DriveBC (Open Government Licence – British Columbia)",
           "WA": "Roads, cameras and passes: WSDOT"}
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


def _chargers(sections, matched, direction):
    """Chargers per section index, with boundary sites moved to the section that ends there."""
    out = {s["idx"]: [] for s in sections}
    by_idx = {s["idx"]: i for i, s in enumerate(sections)}
    for s in sections:
        for c in matched["sections"][s["idx"]]["chargers"]:
            if c["status"] in ("PLAN", "CLOSED_PERM"):
                continue
            i = by_idx[s["idx"]]
            if direction == "fwd" and i > 0 and c["at"] - s["start"] <= BOUNDARY:
                i -= 1
            elif direction == "rev" and i + 1 < len(sections) and s["end"] - c["at"] <= BOUNDARY:
                i += 1
            out[sections[i]["idx"]].append(c)
    for idx, lst in out.items():
        lst.sort(key=lambda c: c["at"], reverse=direction == "rev")
    return out


def _charger_view(c, fmt):
    status = {"OPEN": ("ok", "Open"), "CLOSED_TEMP": ("tc", "Temporarily closed"),
              "CONSTRUCTION": ("soon", "Being built")}.get(c["status"], ("soon", c["status"].title()))
    return {"name": c["name"], "stalls": c.get("stalls"), "kw": c.get("kw"), "off": fmt.off_route(c["off"]),
            "status": status[0], "status_word": status[1]}


def _charger_summary(chargers):
    open_ = [c for c in chargers if c["status"] == "OPEN"]
    closed = [c for c in chargers if c["status"] == "CLOSED_TEMP"]
    kw = max((c.get("kw") or 0 for c in open_), default=0)
    return {"open": len(open_), "kw": kw, "closed": len(closed), "none": not open_ and not closed}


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
    return {"id": cam["id"], "name": cam["name"], "stale": stale,
            "time": fmt.time(when) if when else "", "src": f"cam/{cam['id']}?v={camproxy.version(cam)}",
            "provider": "DriveBC" if cam.get("provider") == "drivebc" else "WSDOT",
            "sub": " · ".join(sub)}


def _facts(sec, m, row, fmt, now):
    if row["state"] == "nodata":
        return None
    st = m.get("station")
    if st:
        return {"kind": "station", "air": fmt.temp(st.get("air_c")) if st.get("air_c") is not None else None,
                "road": fmt.temp(st.get("road_c")) if st.get("road_c") is not None else None,
                "name": st["name"], "surface": (st.get("surface") or "").strip().rstrip(".").capitalize(),
                "stale": not station_ok(st, now),
                "time": fmt.time(st.get("reported_at"))}
    if m.get("surfaces"):
        return {"kind": "surface", "surface": m["surfaces"][0]["text"]}
    return {"kind": "none"}


def rows(trip, st, fmt, now, direction):
    matched = st["matched"]
    line = store.line_of(trip)
    chargers = _chargers(trip.sections, matched, direction)
    out = []
    for r in st["rows"]:
        sec = r["section"]
        m = matched["sections"][sec["idx"]]
        chip = CHIP.get(r["state"], CHIP["unknown"])
        not_updating = r["state"] == "stale" or (r["state"] == "unknown" and (
            r.get("station_stale") or (r.get("pass_state") and r["pass_state"]["reported_at"]
                                       and not r["pass_state"]["fresh"])))
        if not_updating:
            chip = CHIP["stale"]
        row_as_of = fmt.time(r["as_of"]) if r.get("as_of") else ""
        banner_as_of = fmt.time(st["as_of"]) if st.get("as_of") else ""
        a, b = (sec["from"], sec["to"]) if direction == "fwd" else (sec["to"], sec["from"])
        mine = [ln for ln in r["lines"]]
        cams = []
        if r["state"] != "nodata":
            cams = [_camera_view(c, sec, fmt, now, direction)
                    for c in pick_cameras(m["cameras"], _bearing(line, sec, direction))]
            if direction == "rev":
                cams.reverse()
        cfg = REGIONS.get(sec["region"]) or {}
        out.append({
            "idx": sec["idx"], "state": chip[0], "chip_word": chip[1], "road": sec["label"],
            "chip_icon": "clock" if not_updating else chip[0],
            "expires": _ms(r.get("expires_at")),
            "from": a, "to": b, "km": fmt.dist(sec["end"] - sec["start"]),
            "lines": [{"kind": "info" if ln["other"] else ln["kind"], "text": ln["text"],
                       "detail": ln.get("detail") or "", "source": ln.get("source") or cfg.get("provider", ""),
                       "other": ln["other"], "stale": bool(ln.get("stale"))} for ln in mine],
            "first": mine[0] if mine else None, "more": max(0, len(mine) - 1),
            "note": r.get("note"), "down": r.get("down", False), "stale": r.get("stale", False) or r["state"] == "stale",
            "as_of": row_as_of,
            # The banner already says when reports stopped; a row repeats it only when its time differs.
            "stale_line": (r.get("stale") or r["state"] == "stale") and row_as_of != banner_as_of,
            "facts": _facts(sec, m, r, fmt, now),
            "chargers": [_charger_view(c, fmt) for c in chargers[sec["idx"]]],
            "charger_sum": _charger_summary(chargers[sec["idx"]]),
            "cams": cams, "cams_more": max(0, len(cams) - THUMBS_WIDE),
            "provider": cfg.get("provider", ""),
            "no_cams_note": (r.get("note") if r["state"] == "nodata" else "No cameras on this section"),
        })
    return out


def _hef_lines(forecasts, now):
    out = []
    for h in forecasts:
        if not fresh(h.get("issued_at"), now, HEF_STALE):
            continue
        for f in (h.get("forecasts") or [])[:2]:
            out.append({"label": f["label"], "text": f["summary"]})
        break
    return out


def pass_card(trip, st, fmt, now, direction, row_views):
    """The side card for the first section with a pass, else None."""
    for r in st["rows"]:
        sec = r["section"]
        if not sec.get("pass"):
            continue
        p, ps = sec["pass"], r["pass_state"]
        m = st["matched"]["sections"][sec["idx"]]
        if r["state"] == "nodata":
            needs_key = (REGIONS.get(sec["region"]) or {}).get("needs_key")
            return {"name": p["name"], "nodata": True,
                    "note": ("No pass report. Washington conditions need a WSDOT access code; an admin can add it "
                             "in Settings → Road Conditions.") if needs_key else "No pass report for this section."}
        view = next(v for v in row_views if v["idx"] == sec["idx"])
        cam = None
        if view["cams"]:
            at = m.get("pass_at") or (sec["start"] + sec["end"]) / 2
            by_id = {c["id"]: c for c in m["cameras"]}
            cam = min(view["cams"], key=lambda c: abs(by_id[c["id"]]["at"] - at))
        card = {"name": p["name"], "nodata": False, "cam": cam, "kind": ps["kind"] if ps else None,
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
                        source="Summit station")
        card["forecast"] = _hef_lines(m.get("forecasts") or [], now)
        return card
    return None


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
            "expires": _ms(w.get("expires_at")),
        })
    mine = waits[0]
    return {"name": crossing["name"], "mine": mine, "other": waits[1] if len(waits) > 1 else None,
            "first": b["first"], "stop": BORDER_NAME[b["yours"]]}


def footer(trip, fmt, now):
    regions = []
    for s in trip.sections:
        if s["region"] in SOURCES and s["region"] not in regions:
            regions.append(s["region"])
    parts = [SOURCES[g] for g in regions]
    if trip.crossing:
        parts.append("Border waits: CBP, CBSA")
    parts.append("Superchargers: supercharge.info")
    if getattr(trip, "route_source", "bundled") != "bundled":
        parts.append("Routes: OSRM, © OpenStreetMap contributors · Place names: GeoNames (CC BY 4.0)")
    return {"sources": " · ".join(parts), "zone": fmt.zone_note(now)}


def _ms(dt):
    """Epoch milliseconds for the page's expiry clock ("" for none)."""
    dt = parse_iso(dt) if isinstance(dt, str) else dt
    return int(dt.timestamp() * 1000) if dt else ""


def banner(st, fmt, trip, needs_setup, now=None):
    cls = BANNER_CLASS.get(st["state"], "unknown")
    as_of = st.get("as_of")
    stale = st.get("stale_banner")
    region = next((s["region"] for s in trip.sections if s["region"] in SITE_NAMES), None)
    return {"cls": cls, "word": st["word"], "reason": st["reason"],
            # The banner time is when we last checked the road reports (not a source "as of" time).
            "as_of": fmt.time(as_of) if as_of and cls != "checking" else "",
            "as_of_word": "Last checked" if stale else "Checked",
            "zone": fmt.zone_short(now),
            "admin": (f"An admin can add a {needs_setup[0]} access code in Settings → Road Conditions."
                      if needs_setup and st["word"] == "No road data" else ""),
            "icon": "clock" if stale else {"open": "open", "caution": "caution", "closed": "closed"}.get(cls, "unknown"),
            "checking": cls == "checking",
            "expires": _ms(st.get("expires_at")),
            # What the page shows by itself once ``expires`` passes without a refresh.
            "expired_reason": (f"These reports haven’t updated since {fmt.time(as_of)}. "
                               f"Check {SITE_NAMES.get(region, 'the road authority')} before you leave."
                               if as_of else "These reports aren’t updating."),
            }


def page(trip, all_trips, direction, now, st=None, fmt=None):
    fmt = fmt or store.fmt()
    st = st or store.trip_state(trip, direction, now)
    trip = st.get("trip") or trip  # the row the verdict was pinned to
    rv = rows(trip, st, fmt, now, direction)
    return {
        "toolbar": dict(toolbar(trip, all_trips, direction), distance=fmt.dist(trip.route.get("distance"))),
        "banner": banner(st, fmt, trip, store.regions_needing_setup(trip), now),
        "now_ms": _ms(now),
        "rows": rv, "pass": pass_card(trip, st, fmt, now, direction, rv), "border": border_card(trip, st, fmt, now),
        "footer": footer(trip, fmt, now), "direction": direction, "trip_id": trip.pk, "trip": trip,
        "checking": st["state"] == "checking",
    }
