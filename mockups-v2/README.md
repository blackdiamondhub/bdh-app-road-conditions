# Road Conditions 0.2 mockup

Design material for issue #5. This is not product code.

Open `index.html` straight from disk. Map tiles need internet access. Tap a section or a map line or marker to select it; tap it again, or tap **Whole route**, to clear the selection. The yellow **Mockup controls** panel switches the trip, state, direction, hub and theme.

## URL options

| Option | Values |
|---|---|
| `trip` | `sumas`, `pullman` |
| `state` | `open`, `caution`, `closed`, `stale` |
| `dir` | `fwd`, `rev` |
| `sel` | a section id (`s1`…`s6`, `p1`…`p6`) or `border` |
| `hub` | `sp` (metric, UTC-7), `mi` (imperial, PST) |
| `theme` | `day`, `night` |
| `one` | `1` hides the trip picker (single trip) |
| `cam` | a camera id; opens the viewer |
| `prev` | a camera id; opens its map preview (needs `sel` set to its section) |
| `shot` | `1` hides the mockup controls |

## Files

- `routes.js`: real OSRM route geometry per section, simplified.
- `data.js`: sample states. DriveBC camera positions and images are real; events, pass reports and waits are made up.
- `v2.js`, `v2.css`: the mockup itself.
- `vendor/leaflet`: Leaflet 1.9.4.
- `shoot.py`: renders `shots/` with Playwright (`mcr.microsoft.com/playwright/python:v1.49.0-noble`, mount this folder at `/m`).

The map uses the shared hub map style from Restaurants and Shuttle: OSM tiles with the dark tile filter, 48 px zoom buttons and a dark attribution bar.
