# Road Conditions: design mockups

Static HTML/CSS mockups for issue #1. This is design material, not product code. The engineer implements the app with the BDH SDK; nothing here ships.

## Files

| File | What |
|---|---|
| `index.html` + `mock.css` + `mock.js` + `data.js` | The guest page (wall display, desktop, phone) |
| `settings.html` | Admin page: trips list, add/edit trip, data sources (WSDOT access code) |
| `icon.svg` | Tile icon concept (64x64, teal gradient, white 2.6-stroke glyph) |
| `cams/` | Real DriveBC and WSDOT camera images, fetched once |
| `shoot.py` | Playwright script that renders `shots/` (it also flags overflow and touch targets under 48 px) |
| `shots/` | PNG screenshots |

## Parameters

`index.html?hub=sp|mi&trip=sumas|pullman&trips=1|2&state=clear|caution|closed|stale&dir=fwd|rev&theme=night&cam=<id>&open=<segment>&nocode=1`

- `hub`: `sp` is Sun Peaks (metric, UTC-7); `mi` is Mercer Island (imperial, PST).
- `trips=2` shows the trip picker. With one trip the toolbar shows only the trip name.
- `nocode=1` shows the Pullman trip with no WSDOT access code.

`settings.html?view=edit|new&code=missing|set|bad`

## Rendering

Run on builder.mi in `mcr.microsoft.com/playwright/python:v1.49.0-noble`. Serve this folder with `python3 -m http.server 8765`, then run `python3 shoot.py [names...]`.

## Data provenance

**Real data**, fetched 2026-12-05 around 12:05–12:15 PT:
- DriveBC: webcams and images, Open511 events (the caution state is the real one), weather stations, and the Coquihalla high-elevation forecast.
- CBP Sumas: wait reported "At 8:00 am PST", so about 4 hours stale. That is why the border shows "Not updating".
- WSDOT Snoqualmie Pass: 37°F, "Bare and dry", no restrictions. This is the Pullman clear state.
- WSDOT alerts and cameras.
- supercharge.info: sites, stall counts and kW.

**Invented data**:
- The closed state (Coquihalla incident).
- The Pullman caution state (traction tires eastbound, 33°F).
- One "temporarily closed" Supercharger per trip (Merritt De Wolf Way, Cle Elum W Davis St).
- Section boundaries.
- The camera image times shown in the viewer.

Camera images: DriveBC, Open Government Licence – British Columbia; WSDOT.
