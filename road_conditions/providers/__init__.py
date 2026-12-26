"""Feed providers: fetch and normalise DriveBC, Open511, WSDOT, and CBP/CBSA.

Nothing in this package imports Django or bdh-sdk, so ``feedcheck`` can run
on a bare Python with ``requests``. Every parser turns the
source's JSON/CSV into small JSON-able dicts (SI units, °C, aware UTC times
as ISO strings) and raises :class:`ProviderError` when the shape is wrong.
"""
from .base import FEEDS, Feed, FetchContext, Http, ProviderError, feed  # noqa: F401
from . import border, drivebc, wsdot  # noqa: F401,E402  (registers the feeds)

# One entry per region a provider covers (the region codes are the polygons in
# data/coverage.json). Everything else that differs by region reads it from here:
# which feeds a section uses, the provider's name and site, the page's credit
# line and banner wording, and whether a key from the app vault is needed.
# A section in a region with no entry shows "No data for this section".
#
#   name       the region in words ("No road data for Washington")
#   country    "CA" or "US": which border a crossing leads to, and road-number style
#   provider   the provider's display name; ``site`` its public site
#   credit     the page footer's credit line
#   reports    the banner's subject when this region's road reports are down or stale
#   events, cameras, stations   feed keys (required)
#   forecasts, passes           feed keys (optional)
#   needs_key  the vault secret name the feeds need, or None; ``key_label`` names it for admins
REGIONS = {
    "BC": {"name": "British Columbia", "country": "CA", "provider": "DriveBC", "site": "DriveBC.ca",
           "credit": "Roads, cameras and weather: DriveBC (Open Government Licence – British Columbia)",
           "reports": "Road reports",
           "events": "drivebc.events", "cameras": "drivebc.webcams", "stations": "drivebc.stations",
           "forecasts": "drivebc.hef", "needs_key": None},
    "WA": {"name": "Washington", "country": "US", "provider": "WSDOT", "site": "wsdot.com",
           "credit": "Roads, cameras and passes: WSDOT",
           "reports": "Washington road reports",
           "events": "wsdot.alerts", "cameras": "wsdot.cameras", "stations": "wsdot.weather",
           "passes": "wsdot.passes", "needs_key": "wsdot_access_code", "key_label": "WSDOT access code"},
}

# Named edges between two covered regions (the cut's name in a trip's sections).
BORDERS = {frozenset({"BC", "WA"}): "BC/WA border"}
END_OF_COVERAGE = "End of coverage"


def region_of_provider(provider):
    """The region whose feeds carry records with this ``provider`` id ("drivebc" → "BC"), else None."""
    return _PROVIDER_REGION.get(provider)


def provider_name(provider):
    """A record's ``provider`` id in words ("wsdot" → "WSDOT")."""
    region = _PROVIDER_REGION.get(provider)
    return REGIONS[region]["provider"] if region else provider


def station_feed_of(provider):
    """The stations feed for a station record's ``provider`` id; BC's for an unknown one."""
    region = _PROVIDER_REGION.get(provider)
    return REGIONS[region or "BC"]["stations"]


def key_names():
    """Every vault secret some feed needs."""
    return sorted({f.needs_key for f in FEEDS.values() if f.needs_key})


def border_name(before, after):
    """The cut where the route goes from region ``before`` into ``after`` (either may be None)."""
    if before and after:
        return BORDERS.get(frozenset({before, after}), END_OF_COVERAGE)
    if after is None:
        return END_OF_COVERAGE
    # Into a covered region from outside: the name this cut has always had.
    return next((n for pair, n in BORDERS.items() if after in pair), END_OF_COVERAGE)


_PROVIDER_REGION = {FEEDS[cfg[kind]].provider: region
                    for region, cfg in REGIONS.items() for kind in ("events", "cameras", "stations")}
