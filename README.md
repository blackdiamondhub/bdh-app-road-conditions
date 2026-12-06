# bdh-app-road-conditions

A [Black Diamond Hub](https://github.com/blackdiamondhub/BlackDiamondHub) app: road conditions for
the trips an admin sets up. For each trip it shows, section by section in driving order, the road
state, highway cameras, weather stations, mountain passes, Tesla Superchargers on the way and the
border wait at the crossing. A banner on top says **Open**, **Caution**, **Closed** or **Unknown**
for the chosen direction.

It ships with one trip, **Sun Peaks ↔ Sumas border** (Sun Peaks Rd, Hwy 5 Coquihalla, Hwy 1,
Hwy 11), on a bundled route, so it works before anyone opens Settings. The direction defaults from
the hub's location (towards the far end); a toggle on the page flips it.

Design and decisions: [issue #1](https://github.com/blackdiamondhub/bdh-app-road-conditions/issues/1).

## Data

| Region | Source | What | Refreshed |
|---|---|---|---|
| BC | [DriveBC](https://www.drivebc.ca/) and [Open511 BC](https://api.open511.gov.bc.ca/) | Events and closures, highway cameras, weather stations, high-elevation forecasts | ~5 min |
| Washington | [WSDOT Traveler Information API](https://wsdot.wa.gov/traffic/api/) (needs an access code) | Highway alerts, cameras, weather stations, mountain passes | ~5 min |
| Border | [CBP](https://bwt.cbp.gov/) (US-bound), [CBSA](https://www.cbsa-asfc.gc.ca/bwt-taf/) (Canada-bound) | Passenger wait at the trip's crossing | ~5 min |
| Everywhere | [supercharge.info](https://supercharge.info/) | Tesla Supercharger sites (static: stalls and power, no live stall data) | daily |

The page never says Open on stale data: each feed has a limit (events 30 min, stations 60, border
60, passes 90, high-elevation forecasts one issue interval plus an hour), measured from the
source's own "as of" time. Past it, the section and the banner say Unknown. A section with no
provider says "No data for this section". The app keeps the last good copy of each feed, so a
failed poll changes nothing on screen until that copy goes stale.

Status words are built from structured fields, in the hub's units and time zone. Agency free text
appears only in a row's expanded view, labelled "From DriveBC:" or "From WSDOT:". Camera stills
are fetched and cached by the app (only from the DriveBC and WSDOT image hosts), never hot-linked.

DriveBC's `/api/` is the site's own API, not a published contract. The daily
[feed check](.github/workflows/feed-check.yml) fails when any feed's shape drifts.

## Settings

**Settings → Road Conditions** (admins only):

- **Trips:** add, edit or remove (hold to remove; the last trip can't be removed). Pick the two
  ends from a place search, an optional border crossing, and whether it's shown first. The route
  and its sections are found when both ends are picked and previewed before saving. Up to 8 trips.
- **WSDOT access code:** needed for Washington roads. Get one free at
  <https://wsdot.wa.gov/traffic/api/>. The app checks it against WSDOT before saving it in the
  hub's vault; it is never shown again or logged.

Place search uses [Photon](https://photon.komoot.io/) and routes come from the public
[OSRM](https://project-osrm.org/) server. They see only what an admin types and the trip's end
points, only when an admin edits a trip, within their usage policies (at most 1 request a second,
cached for 30 days).

Units and time come from the hub (Settings → General), never from this app.

## Assistant

`trip_summary(trip?, direction?)`: a short spoken summary of a trip in one direction (the state,
the worst sections, the pass and the border wait), and it shows the trip's page on the screen that
asked. Offered to guests and admins.

The hub offers the tool only when Road Conditions is ticked under **Settings → General →
Assistant → Apps the assistant can use**. Tick it after installing.

## Container (hub API 2)

`lifecycle: on_demand`, `network: outbound`, `memory_mb: 96`. No broker permissions beyond its own
settings, its vault secret and the hub's location and units. Data lives in the app's SQLite at
`/data` (trips, routes, the last good copy of each feed, the camera still cache).

## Development

```sh
python -m django test road_conditions --settings=tests_settings --exclude-tag=selenium
python -m bdh_sdk.lint .
```

Tests run on recorded feed snapshots in `road_conditions/tests/fixtures/` (see its
`MANIFEST.json`) and labelled synthetic variants in `tests/variants.py`. `tools/shoot.py` takes
screenshots of the real app in the SDK runtime, live or on a fixture state.

## Attribution

- Contains information licensed under the
  [Open Government Licence – British Columbia](https://www2.gov.bc.ca/gov/content/data/policy-standards/open-data/open-government-licence-bc)
  (DriveBC, Open511 BC).
- Washington State Department of Transportation (WSDOT) Traveler Information.
- U.S. Customs and Border Protection and the Canada Border Services Agency border wait times.
- Supercharger sites from [supercharge.info](https://supercharge.info/).
- Place search by [Photon](https://photon.komoot.io/) and routes by [OSRM](https://project-osrm.org/),
  using data © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors (ODbL).
- Section boundary names from the bundled [GeoNames](https://www.geonames.org/) `cities1000` extract
  (BC, WA, ID, OR), licensed [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).

Not affiliated with any of these agencies or with Tesla. Always check official sources before you
travel.
