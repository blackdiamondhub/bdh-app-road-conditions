"""Rebuild the bundled data files from the committed fixtures.

    python tools/build_data.py
    python tools/build_data.py --calibrate     # re-fit data/calibration.json
Writes ``road_conditions/data/passes.json`` (HEF forecast points and WSDOT
mountain passes) and ``road_conditions/data/seed_sumas.json`` (the Sun Peaks
→ Sumas route and its hand-checked sections). Run it again only when the
fixtures are re-captured; the output is committed.
"""
from __future__ import annotations

import gzip
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from road_conditions import segments  # noqa: E402
from road_conditions.geo import Line, decode_polyline, encode_polyline  # noqa: E402

FIX = ROOT / "road_conditions" / "tests" / "fixtures"
DATA = ROOT / "road_conditions" / "data"


def load(name):
    with gzip.open(FIX / (name + ".gz"), "rt", encoding="utf-8") as fh:
        return json.load(fh)


def build_passes():
    out = []
    for h in load("drivebc_weather_hef.json"):
        lon, lat = h["location"]["coordinates"]
        out.append({"id": f"drivebc:{h['id']}", "kind": "hef", "lat": lat, "lon": lon,
                    "name": h["name"], "pass_name": h.get("hwyName") or h["name"]})
    for p in load("wsdot_passes.json"):
        name = re.sub(r"\s+(I-\d+|US \d+|SR \d+)$", "", p["MountainPassName"].strip())
        out.append({"id": f"wsdot:pass:{p['MountainPassId']}", "kind": "wsdot", "lat": p["Latitude"],
                    "lon": p["Longitude"], "name": p["MountainPassName"].strip(), "pass_name": name})
    (DATA / "passes.json").write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    segments.passes.cache_clear()
    return out


# Hand-checked cut points for Sun Peaks → Sumas (chainage from the route, metres)
# and the names a person from Sun Peaks would use.
MERRITT = (50.111, -120.786)
SEED_CUTS = [
    ("Sun Peaks Rd", "Sun Peaks", "Heffley Creek", None, "Sun Peaks Rd"),
    ("Hwy 5", "Heffley Creek", "Kamloops", None, "Hwy 5"),
    ("Hwy 5 Coquihalla", "Kamloops", "Merritt", None, "the Coquihalla"),
    ("Hwy 5 Coquihalla", "Merritt", "Hope", "Coquihalla Summit", "the Coquihalla"),
    ("Hwy 1", "Hope", "Abbotsford", None, "Hwy 1"),
    ("Hwy 11", "Abbotsford", "Sumas border", None, "Hwy 11"),
]


def build_seed():
    resp = load("osrm_sumas_via11.json")
    route = segments.route_from_osrm(resp)
    pts = decode_polyline(route["polyline"])
    # Re-encode after dropping the zero-length leg join, so the bundled line is clean.
    line = Line(pts)
    route["polyline"] = encode_polyline(line.pts)
    route["distance"] = round(resp["routes"][0]["distance"], 1)
    spans = segments.road_spans(route, line)
    runs = segments._road_runs(spans)
    starts = [r["start"] for r in runs]
    # Run starts: 0 Sun Peaks Rd, ~33.8 km Hwy 5 (Heffley Creek), ~68.9 km Coquihalla (Kamloops),
    # ~255.6 km Hwy 3/1 (Hope), ~340 km Hwy 11 (Abbotsford).
    heffley = next(s for s, r in zip(starts, runs) if "5" in r["keys"])
    kamloops = next(sp[0] for sp in spans if sp[3] == "BC 5" and sp[0] > heffley + 20_000)
    hope = next(sp[0] for sp in spans if "3" in sp[2] or ("1" in sp[2] and sp[0] > kamloops + 100_000))
    abbotsford = next(sp[0] for sp in spans if "11" in sp[2])
    merritt = line.project(*MERRITT, 3000)[0]
    cuts = [0.0, heffley, kamloops, merritt, hope, abbotsford, line.length]
    sections = []
    for i, (label, frm, to, pass_name, where) in enumerate(SEED_CUTS):
        start, end = cuts[i], cuts[i + 1]
        mine = [[round(max(start, s[0]), 1), round(min(end, s[1]), 1), s[2]] for s in spans
                if min(end, s[1]) - max(start, s[0]) >= 1]
        sec = {"idx": i, "start": round(start, 1), "end": round(end, 1), "label": label, "where": where,
               "road": next((m[2][0] for m in mine if m[2]), None), "from": frm, "to": to, "region": "BC",
               "spans": mine}
        p = segments.find_pass(sec, line)
        if pass_name and p:
            p["name"] = pass_name
        sec["pass"] = p if pass_name else None
        if p and not pass_name:
            sec["forecast_only"] = {"hef": p["hef"]}
        sections.append(sec)
    seed = {"name": "Sun Peaks ↔ Sumas border", "origin": {"name": "Sun Peaks", "lat": pts[0][0], "lon": pts[0][1]},
            "dest": {"name": "Sumas border", "lat": pts[-1][0], "lon": pts[-1][1]}, "crossing": "sumas",
            "route": route, "sections": sections}
    (DATA / "seed_sumas.json").write_text(json.dumps(seed, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    for s in sections:
        print(f"{s['idx']} {s['label']:<18} {s['from']:>14} → {s['to']:<15} {s['start']/1000:6.1f}–{s['end']/1000:6.1f} km"
              f"  roads={sorted({k for sp in s['spans'] for k in sp[2]})} pass={s['pass'] and s['pass']['name']}"
              f" {s.get('forecast_only', '')}")


def calibrate():
    """Re-fit the fast-band factor so the Sumas fixture gives its reference time; slower bands stay 1.0."""
    path = DATA / "calibration.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    route = segments.route_from_osrm(load(doc["reference"]["fixture"]))
    fast_min = next(b["min_kmh"] for b in doc["bands"] if b["name"] == "fast")
    fast = sum(s["duration"] for s in route["steps"] if s["length"] / s["duration"] * 3.6 >= fast_min)
    rest = sum(s["duration"] for s in route["steps"]) - fast
    factor = round((doc["reference"]["minutes"] * 60 - rest) / fast, 4)
    for b in doc["bands"]:
        if b["name"] == "fast":
            b["factor"] = factor
    path.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"fast band factor {factor}")


if __name__ == "__main__":
    if "--calibrate" in sys.argv:
        calibrate()
        sys.exit(0)
    build_passes()
    build_seed()
