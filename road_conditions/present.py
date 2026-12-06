"""Turn a trip's evaluated state into what the page templates draw.

Nothing here decides a state (that's ``state``); it picks, orders and words
what each row, card and the footer show, in hub units and hub time.
"""
from __future__ import annotations

from datetime import timedelta

from . import camproxy, estimate, mapdata, store
from . import text as T
from .match import chord_bearing, pick_cameras
from .providers import REGIONS
from .providers.base import parse_iso
from .state import HEF_STALE, SITES as SITE_NAMES, STATION_STALE, fresh, station_ok

CHIP = {"open": ("open", "Open"), "caution": ("caution", "Caution"), "closed": ("closed", "Closed"),
        "nodata": ("nodata", "No data"), "stale": ("unknown", "Stale"), "unknown": ("unknown", "Unknown"),
        "checking": ("checking", "Checking")}
BANNER_CLASS = {"open": "open", "caution": "caution", "closed": "closed", "unknown": "unknown", "checking": "checking"}
THUMBS_WIDE = 4          # thumbnails an open row shows before the "+N" tile (3 at mid widths)
THUMBS_MID = 3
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
                "name": st["name"], "surface": (st.get("surface") or "").strip().rstrip(".").capitalize(),
                "stale": not station_ok(st, now),
                "time": fmt.time(st.get("reported_at"))}
    if m.get("surfaces"):
        return {"kind": "surface", "surface": m["surfaces"][0]["text"]}
    return {"kind": "none"}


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
    worst = next((ln for ln in lines if ln["kind"] == "closed"), None) or \
        next((ln for ln in lines if ln["kind"] == "caution"), None)
    if worst:
        return dict(worst)
    if pass_line:
        return {"kind": "pass", "text": pass_line}
    if lines:
        return dict(lines[0])
    return {"kind": "open", "text": "No warnings in the last report" if view["stale"] else "No warnings"}


def rows(trip, st, fmt, now, direction, est=None):
    matched = st["matched"]
    line = store.line_of(trip)
    est = est or {}
    times, delays = est.get("rows") or {}, est.get("row_delays") or {}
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
        delay = delays.get(sec["idx"])
        view = {
            "idx": sec["idx"], "state": chip[0], "chip_word": chip[1], "road": sec["label"],
            "chip_icon": "clock" if not_updating else chip[0],
            "expires": _ms(r.get("expires_at")),
            "from": a, "to": b, "km": fmt.dist(sec["end"] - sec["start"]),
            "timed": sec["idx"] in times, "minutes": T.duration(times[sec["idx"]]) if times.get(sec["idx"]) else "",
            "delay": {"min": delay["min"], "expires": _ms(delay["expires_at"])} if delay else None,
            "lines": [{"kind": "info" if ln["other"] else ln["kind"], "text": ln["text"],
                       "detail": ln.get("detail") or "", "source": ln.get("source") or cfg.get("provider", ""),
                       "other": ln["other"], "stale": bool(ln.get("stale"))} for ln in mine],
            "note": r.get("note"), "down": r.get("down", False), "stale": r.get("stale", False) or r["state"] == "stale",
            "as_of": row_as_of,
            # The banner already says when reports stopped; a row repeats it only when its time differs.
            "stale_line": (r.get("stale") or r["state"] == "stale") and row_as_of != banner_as_of,
            "facts": _facts(sec, m, r, fmt, now),
            "cams": cams, "cams_more4": max(0, len(cams) - THUMBS_WIDE), "cams_more3": max(0, len(cams) - THUMBS_MID),
            "provider": cfg.get("provider", ""),
            "no_cams_note": (r.get("note") if r["state"] == "nodata" else "No cameras on this section"),
        }
        view["pass"] = _pass_view(sec, r, m, fmt, now, direction) if sec.get("pass") else None
        view["key"] = _key_line(view, view["pass"] and view["pass"].get("line"))
        out.append(view)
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


def _pass_view(sec, r, m, fmt, now, direction):
    """The pass block inside its section's row (UX 0.2: no side card)."""
    p, ps = sec["pass"], r["pass_state"]
    if r["state"] == "nodata":
        needs_key = (REGIONS.get(sec["region"]) or {}).get("needs_key")
        return {"name": p["name"], "nodata": True,
                "note": ("No pass report. Washington conditions need a WSDOT access code; an admin can add it "
                         "in Settings → Road Conditions.") if needs_key else "No pass report for this section."}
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
    card["forecast"] = _hef_lines(m.get("forecasts") or [], now)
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
            "expires": _ms(w.get("expires_at")),
        })
    mine = waits[0]
    return {"name": crossing["name"], "mine": mine, "other": waits[1] if len(waits) > 1 else None,
            "first": b["first"], "stop": BORDER_NAME[b["yours"]]}


def _as_dt(v):
    return parse_iso(v) if isinstance(v, str) else v


def _est_words(e):
    if not e["ok"]:
        return {"ok": False, "headline": estimate.headline(e), "why": e["why"] or "",
                "note": "Shown again when it reopens" if e["why"] == estimate.WHY_CLOSED else ""}
    parts = [{"text": f"{T.duration(p['min'])} {p['label']}", "bold": p["kind"] == "delay"} for p in e["parts"]]
    return {"ok": True, "headline": estimate.headline(e), "parts": parts,
            "note": " · ".join(e["notes"] + [e["basis"]])}


def estimate_view(st, now):
    """The banner estimate, plus what it becomes at each later time its inputs lapse.

    ``[{..words.., "expires": ms}]``: the first is shown now; road.js swaps in the next one when
    ``expires`` passes, so the page drops a lapsed border wait or delay (and withholds the time once a
    known closure starts) with no server round trip, exactly as ``estimate.live`` does for voice."""
    est = st.get("estimate")
    if not est:
        return []
    banner_exp = _as_dt(st.get("expires_at"))
    cuts = {_as_dt(p.get("expires_at")) for p in est["parts"]} | {est.get("withhold_at"), banner_exp}
    cuts = sorted(t for t in cuts if t and t > now)
    out = []
    for t in [now] + cuts:
        e = estimate.live(est, t)
        if e["ok"] and banner_exp and t >= banner_exp and estimate.NOTE_STALE not in e["notes"]:
            e = dict(e, notes=e["notes"] + [estimate.NOTE_STALE])
        words = _est_words(e)
        if out and {k: v for k, v in out[-1].items() if k != "expires"} == words:
            continue
        if out:
            out[-1]["expires"] = _ms(t)
        out.append(dict(words, expires=""))
    for i, v in enumerate(out):
        v["tpl"] = f"rc-x-est-{i + 1}" if v["expires"] else ""
        v["n"] = i
    return out


def footer(trip, fmt, now):
    regions = []
    for s in trip.sections:
        if s["region"] in SOURCES and s["region"] not in regions:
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
    region = next((s["region"] for s in trip.sections if s["region"] in SITE_NAMES), None)
    return {"cls": cls, "word": st["word"], "reason": st["reason"],
            # The banner time is when we last checked the road reports (not a source "as of" time).
            "as_of": fmt.time(as_of) if as_of and cls != "checking" else "",
            "as_of_word": AS_OF,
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
    est = st.get("estimate")
    rv = rows(trip, st, fmt, now, direction, est)
    tb = dict(toolbar(trip, all_trips, direction), distance=fmt.dist(trip.route.get("distance")))
    d = store.trip_dict(trip)
    a, b = (d["origin"], d["dest"]) if direction == "fwd" else (d["dest"], d["origin"])
    bc = border_card(trip, st, fmt, now)
    return {
        "map": mapdata.build(trip, st, rv, bc, direction) if st.get("matched") and st["rows"] else None,
        "toolbar": tb,
        "banner": dict(banner(st, fmt, trip, store.regions_needing_setup(trip), now), route=f"{_bare(a)} → {_bare(b)}"),
        "estimate": estimate_view(st, now),
        "now_ms": _ms(now),
        "rows": rv, "border": bc,
        "footer": footer(trip, fmt, now), "direction": direction, "trip_id": trip.pk, "trip": trip,
        "checking": st["state"] == "checking",
    }
