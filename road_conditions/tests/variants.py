"""Labelled synthetic variants of the recorded fixtures (tests and screenshots).

The recorded 2026-12-05 data is the *open* case. Each variant changes the
fewest fields needed to reach one state, so the rest of the page stays real.
"""
from __future__ import annotations

from datetime import timedelta

from . import helpers as H

VARIANTS = ("open", "caution", "closed", "unknown", "no_wsdot", "stale_border", "pass_chains")


def _event(data, rid):
    return next(e for e in data["drivebc.events"]["records"] if e["id"] == rid)


def _summit(data):
    return next(s for s in data["drivebc.stations"]["records"] if s["name"] == "Coquihalla Summit")


def _fresh_border(data, now):
    for r in data["border.cbp"]["records"]:
        if r["crossing"] == "sumas":
            r.update(minutes=10, status="10 minutes", reported_at=(now - timedelta(minutes=12)).isoformat())


def build(name, now=H.CAPTURED):
    """(data, feeds_meta, wsdot_configured) for variant ``name``."""
    data = H.feed_data()
    meta = H.feeds_meta(now)
    wsdot = True
    if name == "open":
        _fresh_border(data, now)
    elif name == "caution":
        s = _summit(data)
        s.update(air_c=-3.0, road_c=-2.0, surface="Snow")
        _fresh_border(data, now)
    elif name == "closed":
        ev = _event(data, "drivebc:RIDE-109453")
        ev.update(closed=True, severity="MAJOR", cause="Vehicle incident", direction="B",
                  next_update=(now + timedelta(minutes=80)).isoformat())
        _fresh_border(data, now)
    elif name == "unknown":
        meta["drivebc.events"]["checked_at"] = now - timedelta(minutes=45)
    elif name == "no_wsdot":
        meta = H.feeds_meta(now, wsdot=False)
        wsdot = False
    elif name == "stale_border":
        pass  # CBP's Sumas entry in the recording says "At 8:00 am PST": 4 h 40 min old.
    elif name == "pass_chains":
        p = next(x for x in data["wsdot.passes"]["records"] if "Snoqualmie" in x["name"])
        p["restrictions"][0].update(text="Traction tires advised.", level="advised")
        p.update(air_c=0.5, weather="Light rain and snow")
    else:
        raise KeyError(name)
    return data, meta, wsdot
