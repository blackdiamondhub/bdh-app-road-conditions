"""Feed providers: fetch and normalise DriveBC, Open511, WSDOT, 511 Alberta, and CBP/CBSA.

Nothing in this package imports Django or bdh-sdk, so ``feedcheck`` can run
on a bare Python with ``requests``. Every parser turns the
source's JSON/CSV into small JSON-able dicts (SI units, °C, aware UTC times
as ISO strings) and raises :class:`ProviderError` when the shape is wrong.
"""
from .base import FEEDS, Feed, FetchContext, Http, ProviderError, feed  # noqa: F401
from . import ab511, border, drivebc, wsdot  # noqa: F401,E402  (registers the feeds)

# One entry per region a provider covers (the region codes are the polygons in
# data/coverage.json). Everything else that differs by region reads it from here:
# which feeds a section uses, the provider's name and site, the page's credit
# line and banner wording, and whether a key from the app vault is needed.
# A section in a region with no entry shows "No data for this section".
#
#   name       the region in words ("No Alberta road data on this hub"), shared by pages and voice
#   country    "CA" or "US": which border a crossing leads to, and road-number style
#   provider   the provider's display name; ``site`` its public site
#   credit     the page footer's credit line
#   events, cameras, stations   feed keys (required)
#   forecasts, passes, roads    feed keys (optional; ``roads``: per-stretch winter road reports)
#   needs_key  the vault secret name the feeds need, or None
#   key_word   what admins call that secret ("access code", "key"); ``key_label`` names it in full
#   native_stills  camera stills are small (≤640 px): the viewer never scales them past 2x
REGIONS = {
    "BC": {"name": "BC", "country": "CA", "provider": "DriveBC", "site": "DriveBC.ca",
           "credit": "Roads, cameras and weather: DriveBC (Open Government Licence – British Columbia)",
           "events": "drivebc.events", "cameras": "drivebc.webcams", "stations": "drivebc.stations",
           "forecasts": "drivebc.hef", "needs_key": None, "native_stills": False},
    "AB": {"name": "Alberta", "country": "CA", "provider": "511 Alberta", "site": "511.alberta.ca",
           "credit": "Roads, cameras and weather: 511 Alberta",
           "events": "ab511.events", "cameras": "ab511.cameras", "stations": "ab511.stations",
           "roads": "ab511.winterroads", "needs_key": "ab511_key", "key_word": "key",
           "key_label": "511 Alberta key", "native_stills": True},
    "WA": {"name": "Washington", "country": "US", "provider": "WSDOT", "site": "wsdot.wa.gov",
           "credit": "Roads, cameras and passes: WSDOT",
           "events": "wsdot.alerts", "cameras": "wsdot.cameras", "stations": "wsdot.weather",
           "passes": "wsdot.passes", "needs_key": "wsdot_access_code", "key_word": "access code",
           "key_label": "WSDOT access code", "native_stills": True},
}

# Named edges between two covered regions (the cut's name in a trip's sections). BC is named first
# whichever way you travel; ``spoken`` is how voice says it.
BORDERS = {frozenset({"BC", "WA"}): "BC/WA border", frozenset({"BC", "AB"}): "BC/AB border"}
BORDERS_SPOKEN = {"BC/WA border": "the BC–Washington border", "BC/AB border": "the BC–Alberta border"}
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


def key_refused(name, errors):
    """The one refusal rule, for Settings, the page and voice: the provider turned the key ``name``
    down when *any* feed needing it reported a refusal on its latest read. ``errors``: feed key →
    the latest read's error ("" or None when the read was good)."""
    from .base import KEY_REJECTED

    return bool(name) and any(errors.get(k) == KEY_REJECTED for k, f in FEEDS.items() if f.needs_key == name)


def border_name(before, after):
    """The cut where the route goes from region ``before`` into ``after`` (either may be None):
    two covered regions meet at their named border, and leaving or entering coverage altogether
    is "End of coverage"."""
    if before and after:
        return BORDERS.get(frozenset({before, after}), END_OF_COVERAGE)
    return END_OF_COVERAGE


def region_word(region):
    """A region code in words ("AB" → "Alberta"); the code itself if unknown."""
    return (REGIONS.get(region) or {}).get("name", region)


_PROVIDER_REGION = {FEEDS[cfg[kind]].provider: region
                    for region, cfg in REGIONS.items() for kind in ("events", "cameras", "stations")}
