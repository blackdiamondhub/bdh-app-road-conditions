"""The banner and section state machine.

States, worst first: ``closed`` > ``caution`` > ``unknown`` > ``open``, plus
``checking`` for the first minute before any data. Only the chosen
direction counts; the other direction's closures and restrictions show as
muted "Other direction:" lines. Never ``open`` on stale or missing data.
"""
from __future__ import annotations

from datetime import timedelta

from . import text as T
from .match import applies
from .providers import REGIONS
from .providers.base import parse_iso
from .providers.drivebc import is_active, starts_later

EVENTS_STALE = timedelta(minutes=30)
STATION_STALE = timedelta(minutes=60)
PASS_STALE = timedelta(minutes=90)
BORDER_STALE = timedelta(minutes=60)
# The DriveBC HEF limit is the largest observed gap between issues + 1 h.
# TODO(hef): provisional 13 h until the 24 h capture on builder.mi finishes.
HEF_STALE = timedelta(hours=13)
CHECKING_FOR = timedelta(seconds=60)

WINTER_SURFACES = ("wet", "snow", "snowy", "slush", "slushy", "ice", "icy", "frost", "frosty")
RANK = {"open": 0, "unknown": 1, "caution": 2, "closed": 3}
LINE_RANK = {"closed": 3, "caution": 2, "info": 1}
SITES = {"BC": "DriveBC.ca", "WA": "wsdot.com"}
REGION_NAMES = {"BC": "British Columbia", "WA": "Washington"}


def _age(value, now):
    dt = parse_iso(value) if isinstance(value, str) else value
    return None if dt is None else now - dt


def fresh(value, now, limit):
    age = _age(value, now)
    return age is not None and age <= limit


def evaluate(trip, sections, matched, feeds, direction, now, fmt, borders=None, starting=False):
    """The full page/voice state for one trip in one direction.

    ``feeds``: feed key → ``{"checked_at": datetime|None, "configured": bool, "error": str|None}``.
    ``borders``: ``{"US": record|None, "CA": record|None}`` for the trip's crossing.
    """
    order = sections if direction == "fwd" else list(reversed(sections))
    rows, causes = [], {"closed": [], "caution": [], "unknown": [], "info": []}
    as_of = []
    for sec in order:
        row = _section(sec, sections, matched["sections"][sec["idx"]], feeds, direction, now, fmt, starting)
        rows.append(row)
        if row.get("as_of"):
            as_of.append(row["as_of"])
        for line in row["lines"]:
            if not line["other"] and not line.get("future"):
                causes[line["kind"]].append((sec, line))
        if row["state"] in ("stale", "nodata", "unknown", "checking"):
            causes["unknown"].append((sec, row))

    unplaced = [u for u in matched.get("unplaced", [])]
    state, word, reason = _banner(trip, sections, rows, causes, unplaced, direction, now, fmt, starting)
    border = _border(trip, sections, borders or {}, direction, now)
    return {
        "state": state, "word": word, "reason": reason,
        "as_of": min(as_of) if as_of else None,
        "stale_banner": state == "unknown" and word == "Not updating",
        "rows": rows, "border": border, "direction": direction,
        "unplaced": unplaced,
    }


def _section(sec, sections, m, feeds, direction, now, fmt, starting):
    cfg = REGIONS.get(sec["region"])
    row = {"idx": sec["idx"], "section": sec, "lines": [], "state": "open", "note": None, "as_of": None,
           "pass_state": None}
    if cfg is None:
        row.update(state="nodata", note="No data for this section")
        return row
    ev_feed = feeds.get(cfg["events"]) or {}
    if cfg.get("needs_key") and not ev_feed.get("configured", True):
        row.update(state="nodata", note=f"{cfg['provider']} not set up")
        return row
    checked = ev_feed.get("checked_at")
    if checked is None and starting:
        row.update(state="checking")
        return row
    # Never read after the start-up minute: the provider covers this section but its road reports are down.
    # That is Unknown, not "No data": cameras, stations and the pass still show.
    down = checked is None
    row["down"] = down
    row["as_of"] = checked
    stale = not down and now - checked > EVENTS_STALE

    lines = []
    for ev in [] if down else m["events"]:
        if ev.get("info_only"):
            continue
        mine = ev.get("applies", "both") in ("both", direction)
        kind = "closed" if ev.get("closed") else "caution" if (ev.get("severity") == "MAJOR" or ev.get("chain") == "all") else "info"
        line = {"kind": kind, "other": not mine, "id": ev["id"], "at": ev["range"][0],
                "text": T.event_text(ev, sec, direction, fmt, now), "detail": ev.get("text") or "",
                "source": ev.get("source"), "cause": ev.get("cause"), "event": ev}
        if not is_active(ev, now):
            start = starts_later(ev, now)
            if start is None:
                continue
            line.update(kind="info", future=True, text=T.future_prefix(start, fmt, now) + line["text"])
        if not mine:
            line["text"] = "Other direction: " + line["text"]
        lines.append(line)

    pass_state = None
    p = sec.get("pass")
    if p:
        pass_state = _pass(sec, p, m, direction, now, fmt, lines)
        row["pass_state"] = pass_state
    for h in m.get("forecasts") or []:
        if fresh(h.get("issued_at"), now, HEF_STALE) and any("snowfall" in w.lower() for w in h.get("warnings") or []):
            lines.append({"kind": "caution", "other": False, "id": h["id"], "at": sec["start"],
                          "text": f"Snowfall warning for {T.where(sec)}", "detail": "; ".join(h["warnings"]),
                          "source": "DriveBC", "cause": "Snowfall warning", "has_place": True})

    lines.sort(key=lambda ln: (ln["other"], -LINE_RANK[ln["kind"]],
                               ln["at"] if direction == "fwd" else -ln["at"]))
    row["lines"] = lines
    mine_kinds = {ln["kind"] for ln in lines if not ln["other"] and not ln.get("future")}
    if "closed" in mine_kinds:
        row["state"] = "closed"
    elif "caution" in mine_kinds:
        row["state"] = "caution"
    elif stale:
        row["state"] = "stale"
    elif down:
        row.update(state="unknown", note="Road reports unavailable")
    elif pass_state and not pass_state["fresh"]:
        row["state"] = "unknown"
    row["stale"] = stale
    return row


def _pass(sec, p, m, direction, now, fmt, lines):
    """Pass readings for this section; adds caution/closed lines. Returns the pass card state."""
    name = p["name"]
    out = {"name": name, "fresh": False, "kind": None, "reading": None, "restrictions": [], "reported_at": None,
           "at": m.get("pass_at")}
    if sec["region"] == "WA" and p.get("wsdot"):
        reports = m.get("pass_reports") or []
        rep = reports[0] if reports else None
        out.update(kind="wsdot", reading=rep)
        if rep:
            out["reported_at"] = rep["reported_at"]
            out["fresh"] = fresh(rep["reported_at"], now, PASS_STALE)
        if rep and out["fresh"]:
            for r in rep["restrictions"]:
                letter = (r["direction"][:1] or "").upper()
                way = applies(letter, m.get("pass_bearing", 90.0)) if letter and letter in "NSEW" else "both"
                mine = way in ("both", direction)
                out["restrictions"].append(dict(r, mine=mine))
                if r["level"] in ("closed", "chains", "advised"):
                    kind = "closed" if r["level"] == "closed" else "caution"
                    phrase = {"closed": f"{name} closed {r['direction'].lower()}",
                              "chains": f"Chains required over {name}",
                              "advised": f"Traction tires advised over {name}"}[r["level"]]
                    if "except all" in r["text"].lower() and r["level"] == "chains":
                        phrase += ", except all-wheel drive"
                    lines.append({"kind": kind, "other": not mine, "id": f"{rep['id']}:{r['direction']}",
                                  "at": sec["start"], "has_place": True, "source": "WSDOT",
                                  "text": ("" if mine else "Other direction: ") + phrase,
                                  "detail": r["text"], "cause": phrase})
            if rep.get("road_winter"):
                lines.append({"kind": "caution", "other": False, "id": rep["id"] + ":road", "at": sec["start"],
                              "has_place": True, "source": "WSDOT", "text": f"Snow or ice on the road at {name}",
                              "detail": rep.get("road_condition") or "", "cause": "Snow or ice on the road"})
    else:
        st = m.get("summit")
        out.update(kind="station", reading=st)
        if st:
            out["reported_at"] = st["reported_at"]
            out["fresh"] = fresh(st["reported_at"], now, STATION_STALE)
        if st and out["fresh"] and st.get("road_c") is not None and st["road_c"] <= 0 and \
                (st.get("surface") or "").lower() in WINTER_SURFACES:
            lines.append({"kind": "caution", "other": False, "id": st["id"] + ":road", "at": sec["start"],
                          "has_place": True, "source": "DriveBC",
                          "text": f"Road {fmt.temp(st['road_c'])} and {T.surface_adj(st['surface'])} at {name}",
                          "detail": "", "cause": "Freezing road"})
    return out


def _banner(trip, sections, rows, causes, unplaced, direction, now, fmt, starting):
    if causes["closed"]:
        sec, line = causes["closed"][0]
        return "closed", "Closed", _sentence(_place_line(sec, line))
    if causes["caution"]:
        sec, line = causes["caution"][0]
        extra = len(causes["caution"]) - 1
        text = _place_line(sec, line)
        return "caution", "Caution", _sentence(text) + (f" {extra} more on this trip." if extra else "")
    if all(r["state"] == "checking" for r in rows) or (starting and any(r["state"] == "checking" for r in rows)):
        return "checking", "Checking roads…", ""
    nodata = [r for r in rows if r["state"] == "nodata"]
    if nodata and len(nodata) == len(rows):
        regions = sorted({r["section"]["region"] for r in nodata if r["section"]["region"]})
        if regions and all(REGIONS.get(g, {}).get("needs_key") for g in regions):
            names = " and ".join(REGION_NAMES.get(g, g) for g in regions)
            return "unknown", "No road data", f"Road reports, cameras and pass conditions for {names} aren’t set up on this hub."
        return "unknown", "No road data", "There’s no road data for this trip."
    stale = [r for r in rows if r["state"] == "stale"]
    if stale:
        r = stale[0]
        region = r["section"]["region"]
        who = "Road reports" if region == "BC" else "Washington road reports"
        return "unknown", "Not updating", (f"{who} haven’t updated since {fmt.time(r['as_of'])}. "
                                           f"Check {SITES.get(region, 'the provider')} before you leave.")
    down = [r for r in rows if r.get("down")]
    if down:
        region = down[0]["section"]["region"]
        who = "Road reports" if region == "BC" else "Washington road reports"
        return "unknown", "Unknown", (f"{who} aren’t available right now. "
                                      f"Check {SITES.get(region, 'the provider')} before you leave.")
    if nodata:
        r = nodata[0]
        return "unknown", "Unknown", f"No road data for {T.where(r['section'])}: {r['note'] or 'no provider'}."
    if unplaced:
        region = sections[0]["region"]
        return "unknown", "Unknown", (f"A road report couldn’t be placed on the route. "
                                      f"Check {SITES.get(region, 'the provider')} before you leave.")
    unk = [r for r in rows if r["state"] == "unknown"]
    if unk:
        ps = unk[0]["pass_state"]
        if ps and ps["reported_at"]:
            return "unknown", "Not updating", f"{ps['name']} conditions haven’t updated since {fmt.time(ps['reported_at'])}."
        return "unknown", "Unknown", f"No recent reading from {ps['name'] if ps else T.where(unk[0]['section'])}."
    if any(r["state"] == "checking" for r in rows):
        return "checking", "Checking roads…", ""
    a, b = (trip["origin"], trip["dest"]) if direction == "fwd" else (trip["dest"], trip["origin"])
    if causes["info"]:
        sec, line = causes["info"][0]
        return "open", "Open", f"No closures. {line['cause'] or 'Road report'} on {T.where(sec)}."
    return "open", "Open", f"No closures or warnings from {a} to {b}."


def _place_line(sec, line):
    text = line["text"]
    if line.get("has_place"):
        return text
    if text.startswith("Closed"):
        return f"{T.where(sec)} closed{text[len('Closed'):]}"
    return f"{text} on {T.where(sec)}"


def _sentence(text):
    text = text.strip()
    text = text[:1].upper() + text[1:]
    return text if text.endswith((".", "!", "?")) else text + "."


def border_into(sections, crossing_at_end, direction, home_region):
    """"US" or "CA": the country you enter at the crossing when travelling ``direction``."""
    heading_to_crossing = (direction == "fwd") == crossing_at_end
    home_is_ca = home_region == "BC"
    leaving_home = heading_to_crossing
    return ("US" if home_is_ca else "CA") if leaving_home else ("CA" if home_is_ca else "US")


def _border(trip, sections, borders, direction, now):
    crossing = trip.get("crossing")
    if not crossing:
        return None
    at_end = trip.get("crossing_at_end", True)
    home = sections[0]["region"] if at_end else sections[-1]["region"]
    yours = border_into(sections, at_end, direction, home)
    out = {"crossing": crossing, "yours": yours, "first": not ((direction == "fwd") == at_end), "waits": []}
    for into in (yours, "CA" if yours == "US" else "US"):
        rec = borders.get(into)
        minutes = rec.get("minutes") if rec else None
        reported = rec.get("reported_at") if rec else None
        is_fresh = minutes is not None and fresh(reported, now, BORDER_STALE)
        out["waits"].append({"into": into, "minutes": minutes if is_fresh else None, "fresh": is_fresh,
                             "reported_at": reported, "last_minutes": minutes,
                             "status": rec.get("status") if rec else None, "mine": into == yours})
    return out


def worst(a, b):
    return a if RANK.get(a, 0) >= RANK.get(b, 0) else b
