"""Rebuild road_conditions/data/stations.json, the roster of known weather stations.

A section whose roster station is missing from the live feed is Unknown, not
Open: a feed that silently drops a station must not turn its section green.
Run from the repo root against fresh captures (the test fixtures by default):

    python tools/make_roster.py [drivebc_weather_current.json[.gz] wsdot_weather.json[.gz]]

The daily feed check reports roster stations the live feeds no longer carry.
"""
import gzip
import json
import os
import sys

sys.path.insert(0, os.getcwd())
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "tests_settings")

import django  # noqa: E402

django.setup()

from road_conditions.providers import drivebc, wsdot  # noqa: E402

FIX = "road_conditions/tests/fixtures/"


def load(path):
    opener = gzip.open if path.endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8") as fh:
        return json.load(fh)


def main(argv):
    bc = argv[0] if argv else FIX + "drivebc_weather_current.json.gz"
    wa = argv[1] if len(argv) > 1 else FIX + "wsdot_weather.json.gz"
    recs = drivebc.parse_stations(load(bc), None)["records"] + wsdot.parse_weather(load(wa), None)["records"]
    roster = sorted(({"id": r["id"], "provider": r["provider"], "name": r["name"],
                      "lat": round(r["lat"], 5), "lon": round(r["lon"], 5), "elevation": r.get("elevation")}
                     for r in recs), key=lambda r: r["id"])
    with open("road_conditions/data/stations.json", "w", encoding="utf-8", newline="\n") as fh:
        json.dump({"source": "DriveBC weather/current and WSDOT WeatherInformation", "stations": roster},
                  fh, indent=0, ensure_ascii=False)
        fh.write("\n")
    print(f"{len(roster)} stations")


if __name__ == "__main__":
    main(sys.argv[1:])
