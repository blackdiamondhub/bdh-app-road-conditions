# bdh-app-road-conditions

A [Black Diamond Hub](https://github.com/blackdiamondhub/BlackDiamondHub) app: road conditions for
the trips an admin sets up. For each trip it shows, section by section in driving order, the road
state, highway cameras, weather stations, mountain passes and the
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
| Alberta | [511 Alberta API](https://511.alberta.ca/developers/) (needs a free developer key) | Road events and closures, winter road conditions, cameras, weather stations | events ~5 min, conditions and stations ~10 min, cameras 1 h |
| Washington | [WSDOT Traveler Information API](https://wsdot.wa.gov/traffic/api/) (needs an access code) | Highway alerts, cameras, weather stations, mountain passes | ~5 min |
| Border | [CBP](https://bwt.cbp.gov/) (US-bound), [CBSA](https://www.cbsa-asfc.gc.ca/bwt-taf/) (Canada-bound) | Passenger wait at the trip's crossing | ~5 min |

The page never says Open on stale data. A section with no provider says "No data for this
section". A section whose provider needs a key the hub doesn't have says "No data for this
section" too. Where two regions meet the section ends at "BC/AB border" or "BC/WA border". The app keeps the last good copy of each feed, so a failed poll changes nothing on
screen until that copy goes stale.

### Freshness limits

Every reading that sets a status is judged on two clocks, and both must be current:

1. **Feed liveness.** Our last good read of the feed is under 30 minutes old (never less than two
   poll intervals). This catches an outage.
2. **Report age.** The source's own "as of" time is within the limit below. Agencies update some
   reports only when something changes, so each limit is a normal quiet gap, measured from the
   live feeds, plus margin.

Past either clock the section and the banner say Unknown and the trip has no drive time.
Road events and closures keep their own rule: 30 minutes from the last read.

| Reading | Normal update pattern (measured Dec 2026) | Limit |
|---|---|---|
| DriveBC weather stations | Issued on the hour, visible ~14 min later (typical age 74 min) | 2 h |
| WSDOT weather stations | Every 15 min (age under 30 min) | 1 h |
| WSDOT mountain passes | Changed by hand when the road changes; main passes sat up to 4 h 34 min on a dry evening | 6 h |
| CBP (US-bound) | Entered by hand every 1-2 h (age up to 2 h 15 min) | 3 h |
| CBSA (Canada-bound) | Every 20 min (age under 35 min) | 1 h |
| DriveBC high-elevation forecasts | About 04:00, 10:00 and 15:00; longest gap 13 h overnight | 14 h |
| 511 Alberta weather stations | Every 10-20 min (median age 13 min, max 33 min) | 1 h |
| 511 Alberta winter road conditions | Updated by hand per stretch; median age 4.9 h, 95th percentile 7.8 h (a few stretches sit for days) | 24 h |

A 511 Alberta winter road report is closure evidence like an events read: "Closed" closes the
section, "Travel Not Recommended" leads the row and hides the drive time, and a report past 24 h
makes its section Unknown. "No Report" says nothing either way and never counts as Open.

Status words are built from structured fields, in the hub's units and time zone. Agency free text
appears only in a row's expanded view, labelled with its provider ("From DriveBC:", "Details from 511 Alberta:"). Camera stills
are fetched and cached by the app (only from the DriveBC, WSDOT and 511 Alberta image hosts), never
hot-linked. Without a 511 Alberta key there are no Alberta cameras.

DriveBC's `/api/` is the site's own API, not a published contract. The daily
[feed check](.github/workflows/feed-check.yml) fails when any feed's shape drifts.

## Settings

**Settings → Road Conditions** (admins only):

- **Trips:** add, edit or remove (hold to remove; the last trip can't be removed). Pick the two
  ends from a place search, an optional border crossing, and whether it's shown first. The route
  and its sections are found when both ends are picked and previewed before saving. Up to 8 trips.
- **Data sources:** one row per provider with its status ("Working · last read 9:25 AM", "Not
  answering", "doesn't accept the saved key"). Two need a key, which the app checks with the
  provider before saving it in the hub's vault; it is never shown again or logged:
  - **511 Alberta key:** needed for Alberta roads and cameras. Sign in at
    <https://511.alberta.ca/>, then open Developers to get a free developer key. The API allows 10
    calls a minute; the app makes about 4 every 10 minutes.
  - **WSDOT access code:** needed for Washington roads. Get one free at
    <https://wsdot.wa.gov/traffic/api/>.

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

`lifecycle: on_demand`, `network: outbound`, `memory_mb: 128`. No broker permissions beyond its own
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
- Alberta road, camera and weather data from 511 Alberta (Alberta Transportation and Economic Corridors).
- U.S. Customs and Border Protection and the Canada Border Services Agency border wait times.
- Place search by [Photon](https://photon.komoot.io/) and routes by [OSRM](https://project-osrm.org/),
  using data © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors (ODbL).
- Section boundary names from the bundled [GeoNames](https://www.geonames.org/) `cities1000` extract
  (BC, AB, WA, ID, OR), licensed [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).

Not affiliated with any of these agencies or with Tesla. Always check official sources before you
travel.
