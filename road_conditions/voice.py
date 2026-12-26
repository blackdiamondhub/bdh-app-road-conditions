"""The spoken trip summary (UX voice rules).

At most three sentences and about 40 words, in the order: closures in your
direction, then the pass, then at most one other caution, then the border
wait, then the drive-time estimate. Temperatures in words, 12-hour times without a zone, place names
only (no exits or km markers), and never agency free text.
"""
from __future__ import annotations

from datetime import timedelta

from . import estimate as E
from . import text as T
from .providers import BORDERS_SPOKEN, REGIONS
from .providers.base import parse_iso

SPOKEN_STALE_NOTE = timedelta(minutes=30)
INTO = {"US": "into the US", "CA": "into Canada"}
LEVEL_SPOKEN = {"closed": "is closed", "chains": "needs chains", "advised": "needs traction tires"}


def _cap(s):
    return s[:1].upper() + s[1:]


def _pass_name(name):
    """"Coquihalla Summit" → "the Coquihalla summit"; "Snoqualmie Pass" stays."""
    if name.lower().endswith(" summit"):
        return "the " + name[: -len(" summit")] + " summit"
    return name


def _closure(row, line, st, direction, fmt):
    sec = row["section"]
    ev = line.get("event") or {}
    who = _cap(T.where(sec))
    if line.get("source") == "WSDOT" and line.get("has_place"):
        return _cap(line["text"]) + "."
    ways = " both ways" if ev.get("direction") in ("B", None) else ""
    a, b = (_place(x) for x in T.ends(sec, direction))
    near = ""
    ps = row.get("pass_state")
    pass_at = ps.get("at") if ps else None
    if pass_at is not None and ev.get("range") and abs(ev["range"][0] - pass_at) < 10_000:
        near = " near the summit"
    else:
        near = f" between {a} and {b}"
    cause = (ev.get("cause") or "").lower()
    out = f"{who} is closed{ways}{near}" + (f" after {_article(cause)}" if cause and cause != "closure" else "")
    nxt = ev.get("next_update")
    if nxt and parse_iso(nxt) and parse_iso(nxt) > st["_now"]:
        out += f"; the next update is at {fmt.time_spoken(nxt)}"
    return out + "."


def _article(cause):
    return ("an " if cause[:1] in "aeiou" else "a ") + cause if not cause.endswith("s") else cause


def _pass_sentence(ps, fmt, now):
    name = _pass_name(ps["name"])
    live_alert = ps.get("live") and any(x["mine"] and x["level"] in LEVEL_SPOKEN for x in ps["restrictions"])
    if not ps["fresh"] and not live_alert:
        return f"{_cap(name)} report isn't updating."
    r = ps["reading"] or {}
    temp = fmt.temp_spoken(r.get("air_c"))
    if ps["kind"] == "wsdot":
        mine = [x for x in ps["restrictions"] if x["mine"] and x["level"] in LEVEL_SPOKEN]
        cond = (r.get("weather") or r.get("road_condition") or "").strip().rstrip(".").lower()
        if mine:
            x = mine[0]
            dirw = x["direction"].lower() if len(ps["restrictions"]) > 1 else ""
            s = f"{_cap(name)}{' ' + dirw if dirw else ''} {LEVEL_SPOKEN[x['level']]}"
            if temp:
                s += f"; it's {temp}" + (f" with {cond}" if cond else "")
            return s + "."
        road = (r.get("road_condition") or "").strip().rstrip(".").lower()
        if temp:
            return f"{_cap(name)} is {temp}" + (f" and {road}" if road else "") + "."
        return None
    surface = T.surface_adj(r.get("surface"))
    if temp is None:
        return None
    return f"{_cap(name)} is {temp}" + (f" and {surface}" if surface else "") + "."


def _border_sentence(border, fmt, now):
    if not border:
        return None
    mine = next((w for w in border["waits"] if w["mine"]), None)
    if not mine:
        return None
    into = INTO[mine["into"]]
    if not mine["fresh"]:
        return f"The border wait {into} isn't updating."
    m = mine["minutes"]
    s = f"The border wait {into} is {m} minute{'s' if m != 1 else ''}" if m else f"There's no wait at the border {into}"
    at = parse_iso(mine["reported_at"]) if isinstance(mine["reported_at"], str) else mine["reported_at"]
    if at and now - at > SPOKEN_STALE_NOTE:
        s += f", updated at {fmt.time_spoken(at)}"
    return s + "."


def _caution_phrase(rows, direction, skip_ids):
    """"slippery sections on the Coquihalla between Kamloops and Hope", from the first caution."""
    first = None
    for row in rows:
        for line in row["lines"]:
            if line["other"] or line.get("future") or line.get("stale") or line["kind"] != "caution" \
                    or line["id"] in skip_ids:
                continue
            first = (row, line)
            break
        if first:
            break
    if not first:
        return None
    # Travel Not Recommended is said first wherever it is on the trip (lead ruling).
    tnr = next(((r, ln) for r in rows for ln in r["lines"] if ln.get("not_recommended") and not ln["other"]
                and not ln.get("stale") and ln["id"] not in skip_ids), None)
    row, line = tnr or first
    if line.get("has_place"):
        return line["text"][:1].lower() + line["text"][1:]
    cause = (line.get("cause") or "a road report").lower()
    where = T.where(row["section"])
    span = [r for r in rows if T.where(r["section"]) == where and
            any((ln.get("cause") or "").lower() == cause and not ln["other"] for ln in r["lines"])]
    a = _place(T.ends(span[0]["section"], direction)[0])
    b = _place(T.ends(span[-1]["section"], direction)[1])
    return f"{cause} on {where} between {a} and {b}"


def _place(name):
    """A section end as spoken: "the BC–Alberta border" for "BC/AB border"."""
    return BORDERS_SPOKEN.get(name, name)


MAX_WORDS = 40


def _estimate(st, now, border_said):
    """(sentence, minutes|None, includes the border wait) for the estimate as of ``now`` (lapsed waits
    and delays dropped)."""
    if not st.get("estimate") or st["state"] == "checking":
        return "", None, False
    est = E.live(st["estimate"], now)
    if not est["ok"]:
        return E.spoken(est), None, False
    return E.spoken(est, border_said), est["minutes"], any(p["kind"] == "border" for p in est["parts"])


def _fit(out, keep, last):
    """At most three sentences and MAX_WORDS words: drop from the middle first, then the estimate's
    "no drive time" line (the closure already says it), never the opener."""
    out = [s for s in out if s]
    while len(out) > 3 or (len(" ".join(out).split()) > MAX_WORDS and len(out) > 1):
        drop = next((i for i in range(len(out) - 1, 0, -1) if out[i] not in keep), None)
        if drop is None:
            drop = next((i for i in range(len(out) - 1, 0, -1) if out[i] == last), len(out) - 1)
        out.pop(drop)
    return " ".join(out)


def _gap_sentence(rows, dest):
    """What to say about sections without a current report. On a trip through several regions whose
    gaps are all in one, name the region (UX 9): "There's no road data for the Alberta part." when
    the hub has no key for it, "The Alberta part isn't reporting." when its reports are down or stale.
    Never keys, providers or Settings."""
    gaps = [r for r in rows if r["state"] not in ("open", "caution", "closed")]
    regions = {r["section"].get("region") for r in rows}
    where = {r["section"].get("region") for r in gaps}
    if len(regions) > 1 and len(where) == 1:
        cfg = REGIONS.get(next(iter(where)))
        if cfg:
            if all(r.get("no_key") for r in gaps):
                return f"There's no road data for the {cfg['name']} part."
            if not any(r.get("no_key") for r in gaps):
                return f"The {cfg['name']} part isn't reporting."
    return f"Part of the way to {dest} isn't reporting."


def spoken(trip, st, fmt, now):
    """The answer for ``trip_summary``: {"say", "state", "estimate_min"}."""
    st = dict(st, _now=now)
    direction = st["direction"]
    dest = trip["dest"] if direction == "fwd" else trip["origin"]
    rows = st["rows"]
    border = _border_sentence(st.get("border"), fmt, now)
    est_s, est_min, est_border = _estimate(st, now, border_said=bool(border))
    if est_border and border and ", updated at " not in border:
        border = None   # "…, including ten minutes at the border" says it; the pass keeps its place.
        # An older report keeps its own sentence: when it was updated matters more than the pass.

    if st["state"] in ("unknown", "checking"):
        if st["state"] == "checking":
            first = "I'm still checking the roads; ask me again in a minute."
        elif st["word"] == "No road data":
            first = f"I don't have road reports for the way to {dest}."
        else:
            first = f"Road reports for the way to {dest} aren't updating, so I can't say if it's clear."
        part = _gap_sentence(rows, dest)
        if not part.startswith("Part of") and any(r["state"] in ("open", "caution", "closed") for r in rows):
            # Only one region of a cross-border trip is missing: say which, not "the way".
            first = f"{part} I can't say if the way to {dest} is clear."
        return {"say": _fit([first, border, est_s], {first, border, est_s}, est_s), "state": st["state"],
                "estimate_min": est_min}

    sentences, used = [], set()
    gap_s = None
    closures = [(r, ln) for r in rows for ln in r["lines"]
                if ln["kind"] == "closed" and not ln["other"] and not ln.get("future") and not ln.get("stale")]
    if closures:
        r, ln = closures[0]
        sentences.append(_closure(r, ln, st, direction, fmt))
        used.add(ln["id"])

    pass_rows = [r for r in rows if r.get("pass_state")]
    pass_s = None
    if pass_rows:
        ps = pass_rows[0]["pass_state"]
        pass_s = _pass_sentence(ps, fmt, now)
        for ln in pass_rows[0]["lines"]:
            if ln.get("has_place"):
                used.add(ln["id"])

    if st["state"] == "open":
        opener = f"Roads are open all the way to {dest}."
        out = [opener] + ([pass_s] if pass_s else []) + ([border] if border else [])
    elif st["state"] == "caution":
        caution = _caution_phrase(rows, direction, used)
        restricted = pass_s and any(w in pass_s for w in LEVEL_SPOKEN.values())
        # Sections without a current report: never call them open.
        gaps = any(r["state"] not in ("open", "caution", "closed") for r in rows)
        gap_s = _gap_sentence(rows, dest) if gaps else None
        if restricted:
            out = [pass_s]
            if caution:
                out.append(f"Watch for {caution}.")
            elif gaps:
                out.append(gap_s)
            else:
                out.append(f"The rest of the way to {dest} is open.")
        else:
            lead = "Caution" if gaps else "Roads are open with caution"
            if caution:
                opener = f"{lead}: {caution}."
            elif pass_rows:
                opener = f"{lead} at {_pass_name(pass_rows[0]['pass_state']['name'])}."
            else:
                opener = f"Roads to {dest} need caution." if gaps else f"Roads to {dest} are open with caution."
            out = [opener]
            if pass_s:
                out.append(pass_s)
            if gaps:
                out.append(gap_s)
        if border:
            out.append(border)
    else:  # closed
        out = sentences
        if pass_s and "is closed" not in sentences[0]:
            out.append(pass_s)
        if border:
            out.append(border)

    out = [s for s in out if s] + ([est_s] if est_s else [])
    # Keep the opener, the "isn't reporting" note, the border and the estimate; drop from the middle.
    keep = {out[0], border, gap_s, est_s}
    return {"say": _fit(out, keep, est_s), "state": st["state"], "estimate_min": est_min}
