from bdh_sdk import PluginSpec, Tile
from bdh_sdk.plugins import LIFECYCLE_ON_DEMAND, NETWORK_OUTBOUND, SettingsPage

spec = PluginSpec(
    id="road_conditions",
    app="road_conditions",
    urls="road_conditions.urls",
    tiles=(
        Tile(
            title="Road Conditions",
            url_name="road_conditions_index",
            icon="road_conditions/hub/icon.svg",
            section="more",
            subtitle="Roads, passes & border waits",
            order=20,
        ),
    ),
    # No homepage stat in v1: a sleeping on-demand app can't keep it fresh,
    # and the design never shows "Open" on old data.
    tools="road_conditions.assistant.tools",
    run_tool="road_conditions.assistant.run_tool",
    settings_pages=(
        SettingsPage("Road Conditions", "road_conditions_settings",
                     subtitle="Trips and the WSDOT access code", icon="fas fa-road"),
    ),
    api_version=2,
    # Reads only the hub's location and units (open to every app) and its own vault.
    permissions=(),
    # DriveBC, Open511, WSDOT, CBP, CBSA, supercharge.info, OSRM and Photon.
    network=NETWORK_OUTBOUND,
    lifecycle=LIFECYCLE_ON_DEMAND,
    memory_mb=96,
)
