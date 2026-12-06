"""Feed providers: fetch and normalise DriveBC, Open511, WSDOT, CBP/CBSA and supercharge.info.

Nothing in this package imports Django or bdh-sdk, so ``feedcheck`` can run
on a bare Python with ``requests`` and ``ijson``. Every parser turns the
source's JSON/CSV into small JSON-able dicts (SI units, °C, aware UTC times
as ISO strings) and raises :class:`ProviderError` when the shape is wrong.
"""
from .base import FEEDS, Feed, FetchContext, Http, ProviderError, feed  # noqa: F401
from . import border, drivebc, superchargers, wsdot  # noqa: F401,E402  (registers the feeds)

# Which feeds cover which region. A section in a region with no configured
# feed shows "No data for this section".
REGIONS = {
    "BC": {"events": "drivebc.events", "cameras": "drivebc.webcams", "stations": "drivebc.stations",
           "forecasts": "drivebc.hef", "provider": "DriveBC", "needs_key": None},
    "WA": {"events": "wsdot.alerts", "cameras": "wsdot.cameras", "stations": "wsdot.weather",
           "passes": "wsdot.passes", "provider": "WSDOT", "needs_key": "wsdot_access_code"},
}
