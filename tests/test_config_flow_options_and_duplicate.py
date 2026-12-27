"""Tests for config flow options and duplicate entry handling."""

from unittest.mock import patch

from homeassistant.const import CONF_HOST, CONF_PORT
import probatio as vol
from pytest_homeassistant.common import MockConfigEntry

from custom_components.escpos_printer.const import (
    CONF_ALLOW_LOCAL_IMAGE_URLS,
    CONF_CODEPAGE,
    CONF_CONNECTION_TYPE,
    CONF_DEFAULT_ALIGN,
    CONF_DEFAULT_CUT,
    CONF_HOLD_CONNECTION,
    CONF_KEEPALIVE,
    CONF_STATUS_INTERVAL,
    CONF_TIMEOUT,
    CONNECTION_TYPE_NETWORK,
    CONNECTION_TYPE_USB,
    DOMAIN,
)


async def test_options_flow_shows_menu_first(hass):  # type: ignore[no-untyped-def]
    """Opening options shows a menu; "settings" leads to the regular form."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        title="1.2.3.4:9100",
        data={
            CONF_HOST: "1.2.3.4",
            CONF_PORT: 9100,
            CONF_TIMEOUT: 4.0,
            CONF_CONNECTION_TYPE: CONNECTION_TYPE_NETWORK,
        },
        unique_id="1.2.3.4:9100",
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == "menu"
    # Network printers also get the drawer-port page (sense input).
    assert set(result["menu_options"]) == {"settings", "calibrate", "drawer_port"}

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "settings"}
    )
    assert result2["type"] == "form"
    assert result2["step_id"] == "settings"


async def test_options_flow_update(hass):  # type: ignore[no-untyped-def]
    """Test options flow allows updating settings."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        title="1.2.3.4:9100",
        data={
            CONF_HOST: "1.2.3.4",
            CONF_PORT: 9100,
            CONF_TIMEOUT: 4.0,
            CONF_CONNECTION_TYPE: CONNECTION_TYPE_NETWORK,
        },
        unique_id="1.2.3.4:9100",
    )
    entry.add_to_hass(hass)

    # Show the options form
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "settings"}
    )
    assert result["type"] == "form"

    # Submit options. Saving schedules an automatic entry reload
    # (OptionsFlowWithReload); with keepalive enabled the real setup would
    # open a TCP connection to the printer, which the HA test harness
    # rejects — patch the setup so the reload stays hermetic.
    with patch("custom_components.escpos_printer.async_setup_entry", return_value=True):
        result2 = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_TIMEOUT: 5.5,
                CONF_CODEPAGE: "CP437",
                CONF_DEFAULT_ALIGN: "center",
                CONF_DEFAULT_CUT: "partial",
                CONF_KEEPALIVE: True,
                CONF_STATUS_INTERVAL: 30,
            },
        )
        await hass.async_block_till_done()
    assert result2["type"] == "create_entry"
    assert result2["data"][CONF_TIMEOUT] == 5.5
    assert result2["data"][CONF_DEFAULT_ALIGN] == "center"


async def test_options_flow_allow_local_image_urls_roundtrips(hass):  # type: ignore[no-untyped-def]
    """The allow-local-image-URLs toggle defaults off and persists when set."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        title="1.2.3.4:9100",
        data={
            CONF_HOST: "1.2.3.4",
            CONF_PORT: 9100,
            CONF_TIMEOUT: 4.0,
            CONF_CONNECTION_TYPE: CONNECTION_TYPE_NETWORK,
        },
        unique_id="1.2.3.4:9100",
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "settings"}
    )
    assert result["type"] == "form"
    # Default must be off (secure-by-default).
    schema_defaults = {
        str(key.schema): key.default()
        for key in result["data_schema"].schema
        if key.default and key.default is not vol.UNDEFINED
    }
    assert schema_defaults.get(CONF_ALLOW_LOCAL_IMAGE_URLS) is False

    # Saving schedules an automatic entry reload (OptionsFlowWithReload);
    # patch the setup so the reload can't leave a half-finished real setup
    # (and its delayed Store writes) lingering past the end of the test.
    with patch("custom_components.escpos_printer.async_setup_entry", return_value=True):
        result2 = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_TIMEOUT: 4.0,
                CONF_ALLOW_LOCAL_IMAGE_URLS: True,
            },
        )
        await hass.async_block_till_done()
    assert result2["type"] == "create_entry"
    assert result2["data"][CONF_ALLOW_LOCAL_IMAGE_URLS] is True


async def _settings_form(hass, connection_type):  # type: ignore[no-untyped-def]
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        title="1.2.3.4:9100",
        data={
            CONF_HOST: "1.2.3.4",
            CONF_PORT: 9100,
            CONF_CONNECTION_TYPE: connection_type,
        },
        unique_id="1.2.3.4:9100",
    )
    entry.add_to_hass(hass)
    if connection_type == CONNECTION_TYPE_NETWORK:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "settings"}
    )
    defaults = {
        str(key.schema): key.default()
        for key in result["data_schema"].schema
        if key.default is not vol.UNDEFINED
    }
    return entry, result, defaults


async def test_options_flow_hold_connection_reaches_adapter(hass):  # type: ignore[no-untyped-def]
    """On by default; turning it off reaches the reloaded adapter."""
    entry, result, defaults = await _settings_form(hass, CONNECTION_TYPE_NETWORK)
    assert defaults[CONF_HOLD_CONNECTION] is True
    assert entry.runtime_data.adapter.config.hold_connection is True

    await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_HOLD_CONNECTION: False}
    )
    await hass.async_block_till_done()
    assert entry.runtime_data.adapter.config.hold_connection is False
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_options_flow_hold_connection_is_network_only(hass):  # type: ignore[no-untyped-def]
    _entry, _result, defaults = await _settings_form(hass, CONNECTION_TYPE_USB)
    assert CONF_HOLD_CONNECTION not in defaults


async def test_duplicate_unique_id_aborts(hass):  # type: ignore[no-untyped-def]
    """Test that duplicate unique ID aborts config flow."""
    # Existing configured entry
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        title="1.2.3.4:9100",
        data={
            CONF_HOST: "1.2.3.4",
            CONF_PORT: 9100,
            CONF_CONNECTION_TYPE: CONNECTION_TYPE_NETWORK,
        },
        unique_id="1.2.3.4:9100",
    )
    entry.add_to_hass(hass)

    # Start new flow with same host/port
    with (
        patch(
            "custom_components.escpos_printer._config_flow.network_steps._can_connect",
            return_value=True,
        ),
        patch(
            "custom_components.escpos_printer._config_flow.network_steps.query_printer_id",
            return_value=None,
        ),
    ):
        # Step 1: Connection type selection
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
        assert result["type"] == "form"
        assert result["step_id"] == "user"

        # Select network connection type
        result2 = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_CONNECTION_TYPE: CONNECTION_TYPE_NETWORK},
        )
        assert result2["type"] == "form"
        assert result2["step_id"] == "network"

        # Step 2: Network configuration with same host/port
        result3 = await hass.config_entries.flow.async_configure(
            result2["flow_id"],
            {CONF_HOST: "1.2.3.4", CONF_PORT: 9100},
        )
        assert result3["type"] == "abort"
        assert result3["reason"] == "already_configured"
