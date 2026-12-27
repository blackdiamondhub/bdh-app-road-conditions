"""The banner and section state machine.

States, worst first: ``closed`` > ``caution`` > ``unknown`` > ``open``, plus
``checking`` for the first minute before any data. Only the chosen
direction counts; the other direction's closures and restrictions show as
muted "Other direction:" lines. Never ``open`` on stale or missing data.
"""
from __future__ import annotations

from datetime import timedelta

from . import text as T
from .match import applies, certain_way
from .providers import FEEDS, REGIONS, key_refused, station_feed_of
from .providers.base import parse_iso
from .providers.drivebc import is_active, starts_later

EVENTS_STALE = timedelta(minutes=30)

# Every source that reports a status is judged on two clocks, and both must be current:
# - feed liveness: our last good read of its feed, within FEED_LIVE (never less than two poll
#   intervals, so a feed read every 30 min isn't dead between reads). This catches an outage.
# - report age: the source's own "as of" time, within the limit below. Agencies update some
#   reports only when something changes (a WSDOT pass report can sit unchanged for hours on a dry
#   evening), so each limit is a normal quiet gap measured from the live feeds, with margin; not
#   the worst case. Measurements: README "Freshness limits".
FEED_LIVE = timedelta(minutes=30)
# Measured 12-06 19:37 to 12-07 01:37 PT, every 5 min (HEF: 12-05 12:50 to 12-07 00:20, every 30 min).
# DriveBC stations issue on the hour and show up ~14 min later (typical age 74 min, p95 114):
# one missed issue is tolerated.
DRIVEBC_STATION_STALE = timedelta(minutes=120)
# WSDOT stations read every 15 min (age never past 30 min).
WSDOT_STATION_STALE = timedelta(minutes=60)
# WSDOT pass reports change only when the road does: the main passes (Snoqualmie, Stevens, White,
# Manastash, Blewett) sat for up to 274 min on a dry evening.
PASS_STALE = timedelta(hours=6)
# CBP Sumas is entered by hand every 1-2 h in the evening (age up to 2 h 15 min).
CBP_STALE = timedelta(hours=3)
# CBSA posts every 20 min (age never past 35 min).
CBSA_STALE = timedelta(minutes=60)
# DriveBC high-elevation forecasts: largest gap between issues + 1 h. Issues at about 04:00, 10:00
# and 15:00 (plus corrections); the largest gap is the overnight one, 15:00 to 04:00 = 13 h.
HEF_STALE = timedelta(hours=14)
# 511 Alberta stations: one snapshot 12-26 16:32 PT, 116 stations, median age 13 min, max 33.
AB511_STATION_STALE = timedelta(minutes=60)
# 511 Alberta winter road reports are entered by the maintenance contractors when the road changes:
# measured 12-26 over 1,223 stretches, median age 4.9 h, p95 7.8 h (a few remote roads far older).
# UX/lead ruling: a report counts for 24 h (about 3x the p95).
ROAD_REPORT_STALE = timedelta(hours=24)
# Feed key → report-age limit. Every status reading names its feed (``feed_of``).
REPORT_STALE = {
    "drivebc.stations": DRIVEBC_STATION_STALE, "wsdot.weather": WSDOT_STATION_STALE,
    "wsdot.passes": PASS_STALE, "border.cbp": CBP_STALE, "border.cbsa": CBSA_STALE,
    "drivebc.hef": HEF_STALE, "ab511.stations": AB511_STATION_STALE,
    "ab511.winterroads": ROAD_REPORT_STALE,
}
BORDER_FEEDS = {"US": "border.cbp", "CA": "border.cbsa"}
CHECKING_FOR = timedelta(seconds=60)
# A source time this far ahead of the hub clock is accepted (clock skew); further is not fresh.
FUTURE_SLACK = timedelta(minutes=5)

# Every source that can say a section is closed, with how long its word lasts. One rule for all of
# them: once a source's evidence lapses (stale, down or not read yet) the section is Unknown and the
# trip has no drive time, until that source reports again. A new closure source is added here, and
# the table test (tests/test_closure_sources.py) refuses to pass until it has a scenario for it.
CLOSURE_SOURCES = {
    "events": EVENTS_STALE,     # DriveBC/Open511 events, WSDOT highway alerts: the region's road reports
    "wsdot_pass": PASS_STALE,   # a WSDOT mountain pass report (restrictions can say Closed)
    "road_report": ROAD_REPORT_STALE,  # a 511 Alberta winter road report (its condition can be Closed)
}
CLOSURE_NOTE = "Checking for closures"
# A section whose winter road report is missing or has lapsed (a closure source without evidence).
NO_RECENT_REPORT = "No recent road report"
DIRECTIONS = ("fwd", "rev")


def covers(*ways):
    """The travel directions that evidence a road is passable speaks for: the one asymmetric rule.

    When a direction is uncertain, *closure* evidence applies to both directions and *reopening*
    evidence applies to neither. Evidence may restore a drive time only for a direction it covers
    explicitly and unambiguously:

    - ``"fwd"`` / ``"rev"``: a direction the report names *and* we map onto the route with
      certainty (``match.certain_way``);
    - ``"both"``: only where the source genuinely means every direction (a whole-feed events read
      with the closure gone), never as a stand-in for an unsure bearing match;
    - ``None`` (no direction on a directional report, no bearing, a bearing near perpendicular):
      covers nothing.

    The closing side of the rule lives with each closure (``match.applies``: unsure → both).
    """
    out = set()
    for w in ways:
        out |= set(DIRECTIONS) if w == "both" else {w} & set(DIRECTIONS)
    return out

WINTER_SURFACES = ("wet", "snow", "snowy", "slush", "slushy", "ice", "icy", "frost", "frosty")
RANK = {"open": 0, "unknown": 1, "caution": 2, "closed": 3}
LINE_RANK = {"closed": 3, "caution": 2, "info": 1}
SITES = {region: cfg["site"] for region, cfg in REGIONS.items()}
REGION_NAMES = {region: cfg["name"] for region, cfg in REGIONS.items()}


def _age(value, now):
    dt = parse_iso(value) if isinstance(value, str) else value
    return None if dt is None else now - dt


def fresh(value, now, limit):
    """True only for a known source time no older than ``limit`` and not in the future (beyond skew)."""
    age = _age(value, now)
    return age is not None and -FUTURE_SLACK <= age <= limit


# The page steps at millisecond resolution (``data-at``); a reading is still fresh at exactly its
# limit, so it lapses one tick later. Stepping at the limit itself would change nothing.
TICK = timedelta(milliseconds=1)


def lapse(value, limit):
    """The first step time at which a reading at ``value`` is no longer :func:`fresh`."""
    return _shift(value, limit + TICK)


def expiry(value, limit):
    """When a reading at ``value`` stops being fresh (None for no time)."""
    dt = parse_iso(value) if isinstance(value, str) else value
    return None if dt is None else dt + limit


def feed_live_limit(key):
    """How long a feed's last good read keeps it live: FEED_LIVE, or two poll intervals if longer."""
    f = FEEDS.get(key)
    return max(FEED_LIVE, 2 * timedelta(seconds=f.interval_s)) if f else FEED_LIVE


def _checked(feeds, key):
    return (feeds.get(key) or {}).get("checked_at") if feeds else None


def current(value, key, feeds, now):
    """The one freshness rule for a status reading from feed ``key``: the feed is live *and* the
    report's own time is within its measured limit. Either clock lapsing makes it not current."""
    return fresh(value, now, REPORT_STALE[key]) and fresh(_checked(feeds, key), now, feed_live_limit(key))


def good_until(value, key, feeds):
    """When a current reading stops being current (the earlier of its two clocks)."""
    return _earliest(expiry(value, REPORT_STALE[key]), expiry(_checked(feeds, key), feed_live_limit(key)))


def station_feed(st):
    return station_feed_of((st or {}).get("provider"))


def station_ok(st, now, feeds):
    """A station reading may count: current and carrying at least one temperature."""
    return bool(st) and current(st.get("reported_at"), station_feed(st), feeds, now) and \
        (st.get("air_c") is not None or st.get("road_c") is not None)


def pass_report_live(rep, now, feeds):
    """The report is current, so any closure or warning in it counts (even if other fields are blank)."""
    return bool(rep) and current(rep.get("reported_at"), "wsdot.passes", feeds, now)


def pass_report_ok(rep, now, mine, feeds):
    """A WSDOT pass report may say Open: fresh, with a road condition *and* a restriction status
    that covers my direction (``mine(restriction)``).

    A temperature alone says nothing about whether the pass is passable, and a
    report whose restriction lines cover only the other direction can't rule out
    a closure or chains on mine.
    """
    if not pass_report_live(rep, now, feeds):
        return False
    covered = any((r.get("text") or "").strip() and mine(r) for r in rep.get("restrictions") or [])
    return bool((rep.get("road_condition") or "").strip()) and covered


def _earliest(*times):
    times = [t for t in times if t is not None]
    return min(times) if times else None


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
            # A line from a stale read is shown as the last report but never decides a state.
            if not line["other"] and not line.get("future") and not line.get("stale"):
                causes[line["kind"]].append((sec, line))
        if row["state"] in ("stale", "nodata", "unknown", "checking"):
            causes["unknown"].append((sec, row))

    unplaced = [u for u in matched.get("unplaced", [])]
    state, word, reason = _banner(trip, sections, rows, causes, unplaced, direction, now, fmt, starting)
    border = _border(trip, sections, borders or {}, direction, now, feeds)
    return {
        "state": state, "word": word, "reason": reason,
        "as_of": min(as_of) if as_of else None,
        "stale_banner": state == "unknown" and word == "Not updating",
        # The verdict is only good until its first input goes stale; the page downgrades itself then.
        "expires_at": _earliest(*(r["expires_at"] for r in rows)) if state in ("open", "caution", "closed") else None,
        "rows": rows, "border": border, "direction": direction,
        "unplaced": unplaced,
    }


def _section(sec, sections, m, feeds, direction, now, fmt, starting):
    cfg = REGIONS.get(sec["region"])
    row = {"idx": sec["idx"], "section": sec, "lines": [], "state": "open", "note": None, "as_of": None,
           "pass_state": None, "expires_at": None, "station_stale": None, "road_report": None}
    # Readings the page shows whatever the section's state, judged by the same two-clock rule.
    row["forecasts_current"] = [h for h in (m or {}).get("forecasts") or []
                                if current(h.get("issued_at"), "drivebc.hef", feeds, now)]
    row["station_ok"] = station_ok((m or {}).get("station"), now, feeds)
    if cfg is None:
        row.update(state="nodata", note="No data for this section", closure_sources={}, closure_current=True)
        return row
    ev_feed = feeds.get(cfg["events"]) or {}
    if cfg.get("needs_key") and not ev_feed.get("configured", True):
        row.update(state="nodata", note=f"No {cfg['name']} road data on this hub", closure_sources={},
                   closure_current=True, no_key=True)
        return row
    checked = ev_feed.get("checked_at")
    # The provider turned the saved key down on its latest read of *any* feed that needs it (the one
    # rule Settings and voice use too): its road reports are down until the key is replaced, whatever
    # the last good reads were (cameras and stations keep their last snapshot).
    rejected = key_refused(cfg.get("needs_key"), {k: v.get("error") for k, v in (feeds or {}).items()})
    row["rejected"] = rejected
    if rejected:
        checked = None
        # The refusal comes before any evidence read with that key: a cached pass report (a WSDOT
        # closure, say) or summit reading says nothing for this provider until the key is replaced.
        m = _without_keyed_pass(m, cfg["needs_key"])
    elif checked is None and starting and not _standing_warning(sec, m, direction, now, fmt, feeds, cfg):
        # Start-up (or a route edit) before the events read: "Checking", unless a current Closed or
        # Travel Not Recommended already stands on its own clocks; that is relayed at once.
        row.update(state="checking", closure_sources={"events": False}, closure_current=False)
        return row
    # Never read after the start-up minute: the provider covers this section but its road reports are down.
    # That is Unknown, not "No data": cameras, stations and the pass still show.
    down = checked is None
    row["down"] = down
    row["as_of"] = checked
    stale = not down and not fresh(checked, now, EVENTS_STALE)
    expires = [] if down or stale else [expiry(checked, EVENTS_STALE)]

    lines = []
    for ev in [] if down else m["events"]:
        if ev.get("info_only"):
            continue
        mine = ev.get("applies", "both") in ("both", direction)
        kind = "closed" if ev.get("closed") else "caution" if _caution_event(ev) else "info"
        line = {"kind": kind, "other": not mine, "id": ev["id"], "at": ev["range"][0],
                "text": T.event_text(ev, sec, direction, fmt, now), "detail": ev.get("text") or "",
                "source": ev.get("source"), "cause": ev.get("cause"), "event": ev}
        if not is_active(ev, now):
            start = starts_later(ev, now)
            if start is None:
                continue
            if mine and kind != "info" and not stale:
                # The verdict ends when a known closure or warning starts, whatever the page is doing then.
                expires.append(start)
            line.update(kind="info", future=True, text=T.future_prefix(start, fmt, now) + line["text"])
        if not mine:
            line["text"] = "Other direction: " + line["text"]
        if stale:
            line.update(stale=True, text="Last report: " + line["text"])
        lines.append(line)

    pass_state = None
    p = sec.get("pass")
    if p:
        pass_state = _pass(sec, p, m, direction, now, fmt, lines, feeds)
        row["pass_state"] = pass_state
        if pass_state["fresh"] or pass_state.get("live"):
            key = "wsdot.passes" if pass_state["kind"] == "wsdot" else station_feed(pass_state["reading"])
            expires.append(good_until(pass_state["reported_at"], key, feeds))
    for h in row["forecasts_current"]:
        if any("snowfall" in w.lower() for w in h.get("warnings") or []):
            lines.append({"kind": "caution", "other": False, "id": h["id"], "at": sec["start"],
                          "text": f"Snowfall warning for {T.where(sec)}", "detail": "; ".join(h["warnings"]),
                          "source": "DriveBC", "cause": "Snowfall warning", "has_place": True})
            expires.append(good_until(h["issued_at"], "drivebc.hef", feeds))

    st = m.get("station")
    station_bad = bool(st) and not row["station_ok"]
    if st and not station_bad:
        expires.append(good_until(st["reported_at"], station_feed(st), feeds))
    if station_bad:
        row["station_stale"] = st

    road_evidence = road_note = None
    if cfg.get("roads") and not rejected:
        # Winter road reports stand on their own two clocks: a current Closed or Travel Not
        # Recommended is relayed even while the events feed is down or stale. Only saying Open needs
        # every source, events included.
        rr_lines, road_evidence, row["road_report"], rr_exp, road_note = _road_reports(
            sec, m, direction, now, fmt, feeds, cfg["roads"])
        lines += rr_lines
        expires += rr_exp

    # Travel Not Recommended leads its row, ahead of other cautions (lead ruling).
    lines.sort(key=lambda ln: (ln["other"], -LINE_RANK[ln["kind"]], not ln.get("not_recommended"),
                               ln["at"] if direction == "fwd" else -ln["at"]))
    row["lines"] = lines
    # The one closure rule. Each source that could close this section gives the directions its
    # current evidence covers; a report with no direction covers both. The section's closure
    # evidence is current only when every source covers the direction being travelled, or the
    # section is Unknown (a closure could be there unseen) and the trip has no drive time. An
    # events read is a whole-feed snapshot with no direction: it covers both, or neither once lapsed.
    evidence = {"events": set() if down or stale else covers("both")}
    if pass_state and pass_state["kind"] == "wsdot":
        evidence["wsdot_pass"] = set(pass_state["covers"])
    if road_evidence is not None:
        evidence["road_report"] = road_evidence
    row["closure_evidence"] = {k: sorted(v) for k, v in evidence.items()}
    sources = {k: direction in v for k, v in evidence.items()}
    row["closure_sources"] = sources
    row["closure_current"] = all(sources.values())
    mine_kinds = {ln["kind"] for ln in lines if not ln["other"] and not ln.get("future") and not ln.get("stale")}
    not_recommended = any(ln.get("not_recommended") and not ln["other"] and not ln.get("stale") for ln in lines)
    # Closed > Caution > Unknown. A current Closed or Travel Not Recommended speaks on its own clocks,
    # whatever the other sources are doing; every other caution waits for the section's sources.
    if "closed" in mine_kinds:
        row["state"] = "closed"
    elif not_recommended:
        row["state"] = "caution"
        if down:
            row["note"] = "Road reports unavailable"
    elif stale:
        row["state"] = "stale"
    elif down:
        row.update(state="unknown", note="Road reports unavailable")
    elif not row["closure_current"]:
        row.update(state="unknown", note=road_note if sources.get("road_report") is False and road_note
                   else CLOSURE_NOTE)
    elif "caution" in mine_kinds:
        row["state"] = "caution"
    elif pass_state and not pass_state["fresh"]:
        row["state"] = "unknown"
    elif station_bad:
        row.update(state="unknown", note="Weather station not updating")
    row["stale"] = stale
    # A row that is Unknown for want of a closure source can still hold a current warning (a snowfall
    # forecast) that sets the banner; that warning lapses too, so the row keeps its expiry.
    if row["state"] in ("open", "caution", "closed") or mine_kinds & {"caution", "closed"}:
        row["expires_at"] = _earliest(*expires)
    return row


# 511 Alberta winter road conditions (``ab511.CONDITIONS`` kinds): the row line each gives, and the
# condition in words for "Details from 511 Alberta". Bare roads and "No Report" give no line.
ROAD_LINE = {
    "partly_snow": ("caution", "Snow-covered sections"), "partly_ice": ("caution", "Icy sections"),
    "partly_snow_ice": ("caution", "Snowy or icy sections"),
    "covered_snow": ("caution", "Snow-covered road"), "covered_ice": ("caution", "Ice-covered road"),
    "covered_snow_ice": ("caution", "Snow- or ice-covered road"),
    "not_recommended": ("caution", "Travel not recommended"), "closed": ("closed", "Closed"),
}
ROAD_WORDS = {
    "bare_dry": "Bare dry", "bare_wet": "Bare wet", "partly_snow": "Partly covered snow",
    "partly_ice": "Partly covered ice", "partly_snow_ice": "Partly covered snow/ice",
    "covered_snow": "Covered snow", "covered_ice": "Covered ice", "covered_snow_ice": "Covered snow/ice",
    "not_recommended": "Travel not recommended", "closed": "Closed", "no_report": "No report",
}
BARE = ("bare_dry", "bare_wet")


def _road_reports(sec, m, direction, now, fmt, feeds, key="ab511.winterroads"):
    """Lines, closure evidence, the facts line, expiries and a row note from a section's winter road
    reports (feed ``key``).

    The winter road reports are a closure source (``CLOSURE_SOURCES["road_report"]``): a report can
    say Closed, so the section can be called open only on a current read of the feed. A report has no
    direction: current evidence covers both ways.

    - the feed isn't live (never read, down, or its snapshot is from an older corridor) → no
      evidence: nothing says this stretch is passable;
    - a matched "No Report" → no evidence: that stretch has no report and never implies Open;
    - every matched report current → covers both;
    - any matched report not current → no evidence;
    - the feed is live and no report touches the section → covers both (the contractors report the
      highways; a live read with nothing here says nothing is closed here).

    Returns ``(lines, evidence, facts | None, expiries, note | None)``."""
    reports = m.get("road_reports") or []
    lines, exp = [], []
    said = [r for r in reports if r.get("kind") != "no_report"]
    for rep in said:
        ok = current(rep.get("reported_at"), key, feeds, now)
        if ok:
            exp.append(good_until(rep["reported_at"], key, feeds))
        kind, what = ROAD_LINE.get(rep.get("kind"), (None, None))
        if rep.get("kind") == "other":
            kind, what = "info", "Road report: other condition"
        vis = rep.get("visibility")
        if vis == "poor":
            if what and rep.get("kind") != "other":
                what = f"{what} and poor visibility"
            elif not what:
                kind, what = "caution", "Poor visibility"
        rng = rep["range"]
        place = T.place_phrase(rng, sec, direction, fmt, True)
        words = ROAD_WORDS.get(rep.get("kind")) or rep.get("condition") or "Other"
        detail = " · ".join([p for p in [rep.get("where")] if p] + [words] + list(rep.get("secondary") or [])
                            + ([f"Visibility {vis}"] if vis else [])
                            + [f"reported {fmt.day_time(rep.get('reported_at'), now)}"])
        base = {"other": False, "at": rng[0], "detail": detail, "source": "511 Alberta", "has_place": False,
                "road_report": True}
        if what:
            text = what if rep.get("kind") == "other" else f"{what} {place}"
            line = dict(base, kind=kind, id=rep["id"], text=text, cause=what.split(" and poor")[0],
                        not_recommended=rep.get("kind") == "not_recommended")
            if not ok:
                line.update(stale=True, text="Last report: " + text)
            lines.append(line)
        if vis == "fair":
            text = f"Reduced visibility {place}"
            line = dict(base, kind="info", id=rep["id"] + ":vis", text=text, cause="Reduced visibility",
                        detail="" if what else detail)
            if not ok:
                line.update(stale=True, text="Last report: " + text)
            lines.append(line)
    live = fresh(_checked(feeds, key), now, feed_live_limit(key))
    if live:
        # The feed's own liveness is evidence even when no report touches the section ("nothing is
        # closed here"): the verdict ends when it lapses, reports or none.
        exp.append(expiry(_checked(feeds, key), feed_live_limit(key)))
    no_report = any(r.get("kind") == "no_report" for r in reports)
    note = None
    if not live:
        # Missing evidence (never read, down, or read for an older corridor): nothing is being checked
        # right now, so the note doesn't say "Checking for closures" (lead ruling).
        evidence, note = set(), NO_RECENT_REPORT
    elif no_report:
        evidence, note = set(), "No winter road report"
    elif said and not all(current(r.get("reported_at"), key, feeds, now) for r in said):
        evidence, note = set(), NO_RECENT_REPORT    # a matched report has lapsed
    else:
        evidence = covers("both")
    facts = None
    if said and all(r.get("kind") in BARE for r in said):
        kinds = {r["kind"] for r in said}
        oldest = min(said, key=lambda r: r.get("reported_at") or "")
        facts = {"kind": "report", "provider": "511 Alberta",
                 "words": "bare and dry" if kinds == {"bare_dry"} else "bare and wet" if kinds == {"bare_wet"} else "bare",
                 "time": fmt.day_time(oldest.get("reported_at"), now),
                 "stale": not all(current(r.get("reported_at"), key, feeds, now) for r in said)}
    elif reports and not said:
        facts = {"kind": "no_report"}
    return lines, evidence, facts, exp, note


def _standing_warning(sec, m, direction, now, fmt, feeds, cfg):
    """A current Closed or Travel Not Recommended for my direction in the section's winter road
    reports: evidence that stands without an events read."""
    if not cfg.get("roads"):
        return False
    lines = _road_reports(sec, m, direction, now, fmt, feeds, cfg["roads"])[0]
    return any((ln["kind"] == "closed" or ln.get("not_recommended")) and not ln["other"] and not ln.get("stale")
               for ln in lines)


def _without_keyed_pass(m, key):
    """``m`` without the pass evidence read with ``key`` (a refused key's pass reports and summit)."""
    m = dict(m or {})
    if FEEDS.get("wsdot.passes") and FEEDS["wsdot.passes"].needs_key == key:
        m["pass_reports"] = []
    summit = m.get("summit")
    if summit and getattr(FEEDS.get(station_feed(summit)), "needs_key", None) == key:
        m["summit"] = None
    return m


def _caution_event(ev):
    if ev.get("severity") == "MAJOR" or ev.get("chain") == "all":
        return True
    # A road whose state the agency didn't report isn't known to be open.
    return bool(ev.get("state_missing"))


def _pass(sec, p, m, direction, now, fmt, lines, feeds):
    """Pass readings for this section; adds caution/closed lines. Returns the pass card state."""
    name = p["name"]
    out = {"name": name, "fresh": False, "kind": None, "reading": None, "restrictions": [], "reported_at": None,
           "at": m.get("pass_at"), "covers": []}
    if sec["region"] == "WA" and p.get("wsdot"):
        reports = m.get("pass_reports") or []
        rep = reports[0] if reports else None
        out.update(kind="wsdot", reading=rep)

        bearing = m.get("pass_bearing")

        def letter_of(r):
            return ((r.get("direction") or "").strip()[:1]).upper()

        def way_of(r):
            # Closing side: a restriction applies to me unless it surely names the other direction.
            letter = letter_of(r)
            return applies(letter, bearing) if letter in ("N", "S", "E", "W") and bearing is not None else "both"

        def is_mine(r):
            return way_of(r) in ("both", direction)

        def sure_mine(r):
            # Reopening side: only a line that certainly names my direction (see ``covers``).
            return certain_way(letter_of(r), bearing) == direction

        if rep:
            out["reported_at"] = rep["reported_at"]
            out["live"] = pass_report_live(rep, now, feeds)
            out["fresh"] = pass_report_ok(rep, now, sure_mine, feeds)
            if out["live"]:
                # What the report says something about, under the one asymmetric rule (``covers``):
                # a line counts for a direction only when it certainly names that direction. A
                # time-fresh report silent on, or unsure about, my direction is no evidence that
                # my direction reopened.
                out["covers"] = sorted(covers(*(certain_way(letter_of(r), bearing)
                                                for r in rep.get("restrictions") or []
                                                if (r.get("text") or "").strip())))
        if rep and out.get("live"):
            # Closures and warnings count whenever the report is current, even if the
            # report is too incomplete to say Open.
            for r in rep["restrictions"]:
                mine = is_mine(r)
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
            out["fresh"] = station_ok(st, now, feeds)
        if st and out["fresh"] and st.get("road_c") is not None and st["road_c"] <= 0 and \
                (st.get("surface") or "").lower() in WINTER_SURFACES:
            lines.append({"kind": "caution", "other": False, "id": st["id"] + ":road", "at": sec["start"],
                          "has_place": True, "source": "DriveBC",
                          "text": f"Road {fmt.temp(st['road_c'])} and {T.surface_adj(st['surface'])} at {name}",
                          "detail": "", "cause": "Freezing road"})
    return out


def gap(row):
    """A section without a full current report: not Open/Caution/Closed, or a Caution that stands
    only on its own current warning (Travel Not Recommended) while the section's other closure
    evidence is down, stale or missing."""
    return row["state"] not in ("open", "caution", "closed") or (
        row["state"] == "caution" and not row.get("closure_current", True))


def _banner(trip, sections, rows, causes, unplaced, direction, now, fmt, starting):
    # Rule 50: the headline is the status phrase and the sub-line never repeats it; where first, then
    # what; "Next update" stays in the row.
    if causes["closed"]:
        sec, line = causes["closed"][0]
        return "closed", "Closed", _sentence(_what(sec, line, direction, fmt, now))
    if causes["caution"]:
        # Travel Not Recommended outranks every other caution (lead ruling), wherever it is.
        causes["caution"].sort(key=lambda c: not c[1].get("not_recommended"))
        sec, line = causes["caution"][0]
        extra = len(causes["caution"]) - 1
        text = _what(sec, line, direction, fmt, now)
        # A caution may lead while another region isn't reporting; the banner says so (lead ruling).
        return "caution", "Caution", (_sentence(text) + (f" {extra} more on this trip." if extra else "")
                                      + _gap_tail(sections, rows))
    if all(r["state"] == "checking" for r in rows) or (starting and any(r["state"] == "checking" for r in rows)):
        return "checking", "Checking roads…", ""
    nodata = [r for r in rows if r["state"] == "nodata"]
    if nodata and len(nodata) == len(rows):
        regions = sorted({r["section"]["region"] for r in nodata if r["section"]["region"]})
        if regions and all(REGIONS.get(g, {}).get("needs_key") for g in regions):
            names = " and ".join(REGION_NAMES.get(g, g) for g in regions)
            what = ("Road reports, cameras and pass conditions" if any(REGIONS[g].get("passes") for g in regions)
                    else "Road reports and cameras")
            return "unknown", "No road data", f"{what} for {names} aren’t set up on this hub."
        return "unknown", "No road data", "There’s no road data for this trip."
    stale = [r for r in rows if r["state"] == "stale"]
    if stale:
        r = stale[0]
        region = r["section"]["region"]
        who = _reports_word(sections, region)
        return "unknown", "Not updating", (f"{who} haven’t updated since {fmt.time(r['as_of'])}. "
                                           f"Check {SITES.get(region, 'the provider')} before you leave.")
    down = [r for r in rows if r.get("down")]
    if down:
        region = down[0]["section"]["region"]
        who = _reports_word(sections, region)
        return "unknown", "Unknown", (f"{who} aren’t available right now. "
                                      f"Check {SITES.get(region, 'the provider')} before you leave.")
    if nodata:
        r = nodata[0]
        if r.get("no_key"):
            name = REGION_NAMES.get(r["section"]["region"], r["section"]["region"])
            return "unknown", "Unknown", f"{name} road reports aren’t set up on this hub."
        return "unknown", "Unknown", f"No road data for {T.where(r['section'])}: {r['note'] or 'no provider'}."
    if unplaced:
        region = sections[0]["region"]
        return "unknown", "Unknown", (f"A road report couldn’t be placed on the route. "
                                      f"Check {SITES.get(region, 'the provider')} before you leave.")
    unk = [r for r in rows if r["state"] == "unknown"]
    if unk:
        ps = unk[0]["pass_state"]
        if ps and not ps["fresh"]:
            if ps["reported_at"]:
                return "unknown", "Not updating", f"{ps['name']} conditions haven’t updated since {fmt.time(ps['reported_at'])}."
            return "unknown", "Unknown", f"No recent reading from {ps['name']}."
        st = unk[0].get("station_stale")
        if st:
            when = parse_iso(st.get("reported_at")) if st.get("reported_at") else None
            if when is not None and when <= now + FUTURE_SLACK:
                return "unknown", "Not updating", (f"The {T.station_label(st['name'], False)} hasn’t updated since "
                                                   f"{fmt.time(when)}.")
            return "unknown", "Unknown", f"No usable reading from the {T.station_label(st['name'], False)}."
        return "unknown", "Unknown", f"No recent reading from {T.where(unk[0]['section'])}."
    if any(r["state"] == "checking" for r in rows):
        return "checking", "Checking roads…", ""
    if causes["info"]:
        sec, line = causes["info"][0]
        a, b = T.ends(sec, direction)
        start = sec["start"] if direction == "fwd" else sec["end"]
        rng = (line.get("event") or {}).get("range") or (line["at"], line["at"])
        mid = (max(rng[0], sec["start"]) + min(rng[1], sec["end"])) / 2
        near = a if abs(mid - start) <= abs(mid - (sec["end"] + sec["start"] - start)) else b
        return "open", "Open all the way", f"Watch for: {_lower_first(line['cause'] or 'road report')} on {T.where(sec)} near {near}."
    return "open", "Open all the way", "No closures or warnings on your route."


def _gap_regions(sections, rows):
    """On a trip through several regions, ``[(region, no_key)]`` (route order) for the regions none
    of whose sections has usable road reports: the key is missing or refused, or the reports
    (closure evidence) are stale, down or not read. One-region trips say it in the rows and the
    estimate."""
    regions = [g for g in dict.fromkeys(s["region"] for s in sections) if g in REGIONS]
    if len(regions) < 2:
        return []
    out = []
    for g in regions:
        mine = [r for r in rows if r["section"]["region"] == g]
        if mine and all(r["state"] != "checking" and (r.get("no_key") or not r.get("closure_current", True))
                        for r in mine):
            out.append((g, all(r.get("no_key") for r in mine)))
    return out


def _gap_tail(sections, rows):
    """The banner's extra sentences for regions that aren't reporting (UX 8 wording)."""
    out = ""
    for g, no_key in _gap_regions(sections, rows):
        if no_key:
            out += f" {REGION_NAMES[g]} road reports aren’t set up on this hub."
        else:
            out += f" {_reports_word(sections, g)} aren’t available right now."
    return out


def _reports_word(sections, region):
    """Whose road reports a banner means: "Road reports" on a trip in one region, else the region's
    ("Alberta road reports"), so a two-region trip says which part isn't reporting."""
    regions = {s["region"] for s in sections if s["region"] in REGIONS}
    if len(regions) > 1 and region in REGION_NAMES:
        return f"{REGION_NAMES[region]} road reports"
    return "Road reports"


def _what(sec, line, direction, fmt, now):
    """"Hwy 5 Coquihalla, Merritt → Hope: slippery sections for 26 km, …": the road and place, then the line."""
    ev = line.get("event")
    text = T.event_text(ev, sec, direction, fmt, now, next_update=False) if ev else line["text"]
    a, b = T.ends(sec, direction)
    return f"{sec.get('label') or T.where(sec)}, {a} → {b}: {_lower_first(text)}"


def _lower_first(text):
    """Lower-case an ordinary first word ("Slippery" → "slippery"), never a name or code ("I-90", "US")."""
    word, _, rest = text.partition(" ")
    if len(word) > 1 and word[0].isupper() and word[1:].isalpha() and word[1:].islower():
        word = word.lower()
    return f"{word} {rest}" if rest else word



def _sentence(text):
    text = text.strip()
    text = text[:1].upper() + text[1:]
    return text if text.endswith((".", "!", "?")) else text + "."


def border_into(sections, crossing_at_end, direction, home_region):
    """"US" or "CA": the country you enter at the crossing when travelling ``direction``."""
    heading_to_crossing = (direction == "fwd") == crossing_at_end
    home_is_ca = (REGIONS.get(home_region) or {}).get("country") == "CA"
    leaving_home = heading_to_crossing
    return ("US" if home_is_ca else "CA") if leaving_home else ("CA" if home_is_ca else "US")


def _border(trip, sections, borders, direction, now, feeds):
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
        key = BORDER_FEEDS[into]
        is_fresh = minutes is not None and current(reported, key, feeds, now)
        out["waits"].append({"into": into, "minutes": minutes if is_fresh else None, "fresh": is_fresh,
                             "reported_at": reported, "last_minutes": minutes,
                             "expires_at": good_until(reported, key, feeds) if is_fresh else None,
                             "status": rec.get("status") if rec else None, "mine": into == yours})
    return out


def worst(a, b):
    return a if RANK.get(a, 0) >= RANK.get(b, 0) else b


def _shift(value, delta):
    dt = parse_iso(value) if isinstance(value, str) else value
    return None if dt is None else dt + delta


def change_times(sections, matched, feeds, borders, now, horizon=timedelta(hours=24), kinds=False):
    """Every time after ``now`` at which :func:`evaluate` can give a different answer with no new data.

    The page renders itself at each of these (``present.steps``) so a failed or paused refresh can't
    leave a verdict on screen past its data: each piece of evidence lapses on its own clock (a feed
    going stale, a scheduled event starting or ending, a station or pass reading ageing out, a border
    wait lapsing), and nothing else is touched. Over-inclusive on purpose: a time that changes
    nothing costs one re-evaluation. Both directions, every section.

    ``kinds``: ``[(time, closure)]`` instead, ``closure`` True for a time that can start or end a
    closure verdict (a closure event's start or end, any :data:`CLOSURE_SOURCES` evidence lapsing or
    arriving). The page always gets every one of those."""
    out, crit = set(), set()

    def add(t, closure=False):
        if t is not None and now < t <= now + horizon:
            out.add(t)
            if closure:
                crit.add(t)

    def reading(value, limit, closure=False):
        add(lapse(value, limit), closure)          # ages out
        add(_shift(value, -FUTURE_SLACK), closure)  # a reading from "the future" becomes usable

    live_seen = set()

    def report(value, key, closure=False):
        # Both clocks of the one freshness rule (``current``): the report's age and its feed's read.
        reading(value, REPORT_STALE[key], closure)
        if (key, closure) not in live_seen:
            live_seen.add((key, closure))
            reading(_checked(feeds, key), feed_live_limit(key), closure)

    seen_feeds = set()
    for sec in sections:
        cfg = REGIONS.get(sec["region"])
        if not cfg:
            continue
        key = cfg["events"]
        if key not in seen_feeds:
            seen_feeds.add(key)
            reading((feeds.get(key) or {}).get("checked_at"), EVENTS_STALE, closure=True)
        roads = cfg.get("roads")
        if roads and roads not in seen_feeds:
            # The winter road feed is closure evidence whether or not any report matched a section: a
            # live read with nothing here is what lets the section be Open, so its lapse is a step.
            seen_feeds.add(roads)
            reading(_checked(feeds, roads), feed_live_limit(roads), closure=True)
        m = matched["sections"][sec["idx"]] or {}
        for ev in m.get("events") or []:
            closed = bool(ev.get("closed"))
            for s, e in list(ev.get("intervals") or []) + list(ev.get("alt_intervals") or []):
                add(parse_iso(s) if s else None, closed)
                add(parse_iso(e) if e else None, closed)
        for rep in m.get("pass_reports") or []:
            # A WSDOT pass report is closure evidence (CLOSURE_SOURCES["wsdot_pass"]): its lapse and
            # its arrival can start or end a closure verdict, so they are never budgeted away.
            report(rep.get("reported_at"), "wsdot.passes", closure=True)
        for key in ("summit", "station"):
            if m.get(key):
                report(m[key].get("reported_at"), station_feed(m[key]))
        for rep in m.get("road_reports") or []:
            # A winter road report is closure evidence (CLOSURE_SOURCES["road_report"]).
            if rep.get("kind") != "no_report":
                report(rep.get("reported_at"), roads or "ab511.winterroads", closure=True)
        for h in m.get("forecasts") or []:
            report(h.get("issued_at"), "drivebc.hef")
    for into, rec in (borders or {}).items():
        if rec:
            report(rec.get("reported_at"), BORDER_FEEDS.get(into, "border.cbp"))
    if kinds:
        return [(t, t in crit) for t in sorted(out)]
    return sorted(out)
