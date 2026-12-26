"""Fixture loading shared by the tests (no Django needed)."""
from __future__ import annotations

import copy
import gzip
import json
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

from django.test import Client as _Client

FIX = Path(__file__).resolve().parent / "fixtures"
# Fixtures were captured 2026-12-05 12:37–12:55 PT (20:37–20:55 UTC).
CAPTURED = datetime(2026, 12, 5, 20, 40, tzinfo=timezone.utc)


def raw(name):
    with gzip.open(FIX / (name + ".gz"), "rb") as fh:
        return fh.read()


@lru_cache(maxsize=None)
def _json(name):
    return json.loads(raw(name).decode("utf-8"))


def load(name):
    return copy.deepcopy(_json(name))


def text(name):
    return raw(name).decode("utf-8-sig")


@lru_cache(maxsize=1)
def _feed_data():
    from road_conditions.providers import border, drivebc, wsdot

    now = CAPTURED
    data = {
        "drivebc.events": drivebc.parse_events([load("open511_events.json")["events"]], None, now),
        "drivebc.webcams": drivebc.parse_webcams(load("drivebc_webcams.json"), None),
        "drivebc.stations": drivebc.parse_stations(load("drivebc_weather_current.json"), None),
        "drivebc.hef": drivebc.parse_hef(load("drivebc_weather_hef.json")),
        "wsdot.alerts": wsdot.parse_alerts(load("wsdot_alerts.json"), None),
        "wsdot.passes": wsdot.parse_passes(load("wsdot_passes.json")),
        "wsdot.cameras": wsdot.parse_cameras(load("wsdot_cameras.json"), None),
        "wsdot.weather": wsdot.parse_weather(load("wsdot_weather.json"), None),
        "border.cbp": border.parse_cbp(load("cbp_bwtnew.json"), now),
        "border.cbsa": border.parse_cbsa(text("cbsa_bwt.csv"), now),
    }
    # 511 Alberta was recorded three weeks later: its times move onto the same clock.
    data.update(shifted(_ab_data(), CAPTURED - AB_CAPTURED))
    return data


def feed_data():
    return copy.deepcopy(_feed_data())


# The 511 Alberta fixtures were captured 2026-12-26 08:32 PT (16:32 UTC), corridor-trimmed (Golden–Airdrie).
AB_CAPTURED = datetime(2026, 12, 26, 16, 35, tzinfo=timezone.utc)


@lru_cache(maxsize=1)
def _ab_data():
    from road_conditions.providers import ab511

    return {
        "ab511.events": ab511.parse_events(load("ab511_events.json"), None),
        "ab511.winterroads": ab511.parse_winterroads(raw("ab511_winterroads.json"), None),
        "ab511.cameras": ab511.parse_cameras(load("ab511_cameras.json"), None),
        "ab511.stations": ab511.parse_stations(load("ab511_stations.json"), None),
    }


def ab_feed_data():
    return copy.deepcopy(_ab_data())


_TIME_FIELDS = ("reported_at", "updated", "image_time")


def shifted(data, delta):
    """A copy of parsed feed ``data`` with every record time moved by ``delta``."""
    def move(v):
        return None if not v else (datetime.fromisoformat(v) + delta).isoformat()

    out = copy.deepcopy(data)
    for feed in out.values():
        for r in feed["records"]:
            for f in _TIME_FIELDS:
                if r.get(f):
                    r[f] = move(r[f])
            if r.get("intervals"):
                r["intervals"] = [[move(a), move(b)] for a, b in r["intervals"]]
    return out


def airdrie(namer=None):
    """Sun Peaks → Airdrie: Hwy 5 / Hwy 1 in BC, Kicking Horse Pass, then Hwy 1 in Alberta."""
    from road_conditions import segments

    route = segments.route_from_osrm(load("osrm_airdrie.json"))
    sections = segments.build_sections(route, "Sun Peaks", "Airdrie", namer=namer)
    return {"name": "Sun Peaks – Airdrie", "origin": "Sun Peaks", "dest": "Airdrie", "crossing": None}, \
        sections, segments.line_of(route)


def feeds_meta(checked=CAPTURED, wsdot=True, **overrides):
    from road_conditions.providers import FEEDS

    meta = {}
    for key, f in FEEDS.items():
        configured = wsdot or not f.needs_key
        meta[key] = {"checked_at": checked if configured else None, "configured": configured, "error": None}
    meta.update(overrides)
    return meta


def sumas():
    from road_conditions import segments

    seed = segments.seed()
    return {"name": seed["name"], "origin": "Sun Peaks", "dest": "the US border", "crossing": "sumas",
            "crossing_at_end": True}, copy.deepcopy(seed["sections"]), segments.line_of(seed["route"])


def pullman(namer=None):
    from road_conditions import segments

    route = segments.route_from_osrm(load("osrm_pullman.json"))
    sections = segments.build_sections(route, "Mercer Island", "Pullman", namer=namer)
    return {"name": "Mercer Island – Pullman", "origin": "Mercer Island", "dest": "Pullman", "crossing": None}, \
        sections, segments.line_of(route)


def roads(sections):
    return {k for s in sections for sp in s["spans"] for k in sp[2]}


def borders(data):
    out = {}
    for key, into in (("border.cbp", "US"), ("border.cbsa", "CA")):
        for r in data[key]["records"]:
            if r["crossing"] == "sumas":
                out[into] = r
    return out


def at(minutes):
    return CAPTURED + timedelta(minutes=minutes)


def app_url(path="/"):
    """``path`` under wherever the app's URLs are mounted ("/" here, "/road_conditions/" in the hub)."""
    from django.urls import reverse

    return reverse("road_conditions_index") + path.lstrip("/")


class AppClient(_Client):
    """A test client whose paths are relative to the app's mount point, so the same
    tests run under ``tests_settings`` and inside the hub (app CI)."""

    def generic(self, method, path, *args, **kwargs):
        return super().generic(method, app_url(path), *args, **kwargs)
