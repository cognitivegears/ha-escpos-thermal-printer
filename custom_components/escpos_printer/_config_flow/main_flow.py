"""Main config flow for ESC/POS Thermal Printer integration."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
import probatio as vol

from ..bluez_pairing import PairingResult
from ..const import (
    CONF_BLE_PROFILE,
    CONF_CONNECTION_TYPE,
    CONNECTION_TYPE_BLUETOOTH,
    CONNECTION_TYPE_NETWORK,
    CONNECTION_TYPE_SERIAL,
    CONNECTION_TYPE_USB,
    DOMAIN,
)
from .ble_steps import BleFlowMixin
from .bluetooth_steps import BluetoothFlowMixin
from .discovery_steps import DiscoveryFlowMixin
from .import_steps import ImportFlowMixin
from .network_steps import NetworkFlowMixin
from .serial_steps import SerialFlowMixin
from .settings_steps import SettingsFlowMixin
from .usb_steps import UsbFlowMixin

_LOGGER = logging.getLogger(__name__)
_BLE_CHOICE = "bluetooth_le"


class EscposConfigFlow(
    NetworkFlowMixin,
    DiscoveryFlowMixin,
    UsbFlowMixin,
    BluetoothFlowMixin,
    BleFlowMixin,
    SerialFlowMixin,
    SettingsFlowMixin,
    ImportFlowMixin,
    config_entries.ConfigFlow,
    domain=DOMAIN,
):
    """Config flow for ESC/POS Thermal Printer."""

    VERSION = 3
    MINOR_VERSION = 1

    def __init__(self) -> None:
        """Initialize config flow."""
        self._user_data: dict[str, Any] = {}
        self._detected: dict[str, str] = {}
        self._discovery_host: str | None = None
        self._discovery_port: int | None = None
        self._discovery_mac: str | None = None
        self._discovered_printers: list[dict[str, Any]] = []
        self._all_usb_devices: list[dict[str, Any]] = []
        self._paired_bt_devices: list[dict[str, Any]] = []
        self._show_all_bt_devices: bool = False
        self._pending_bt: dict[str, Any] = {}
        self._pending_bt_errors: dict[str, str] = {}
        self._bt_task: asyncio.Task[Any] | None = None
        self._bt_pair_result: PairingResult | None = None

    @callback
    def async_remove(self) -> None:
        """Stop a Bluetooth scan or pairing still running when the dialog is closed."""
        if self._bt_task is not None and not self._bt_task.done():
            self._bt_task.cancel()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Handle step 1: Connection type selection.

        Args:
            user_input: User provided configuration data

        Returns:
            FlowResult containing the next step or final result
        """
        if user_input is not None:
            connection_type = user_input.get(CONF_CONNECTION_TYPE, CONNECTION_TYPE_NETWORK)
            self._user_data[CONF_CONNECTION_TYPE] = connection_type

            if connection_type == CONNECTION_TYPE_USB:
                return await self.async_step_usb_select()
            if connection_type == _BLE_CHOICE:
                return await self.async_step_bluetooth_le()
            if connection_type == CONNECTION_TYPE_BLUETOOTH:
                return await self.async_step_bluetooth_select()
            if connection_type == CONNECTION_TYPE_SERIAL:
                return await self.async_step_serial()
            return await self.async_step_network()

        data_schema = vol.Schema(
            {
                vol.Required(CONF_CONNECTION_TYPE, default=CONNECTION_TYPE_NETWORK): SelectSelector(
                    SelectSelectorConfig(
                        options=[
                            CONNECTION_TYPE_NETWORK,
                            CONNECTION_TYPE_USB,
                            CONNECTION_TYPE_BLUETOOTH,
                            _BLE_CHOICE,
                            CONNECTION_TYPE_SERIAL,
                        ],
                        mode=SelectSelectorMode.DROPDOWN,
                        translation_key="connection_type",
                    )
                ),
            }
        )

        return self.async_show_form(step_id="user", data_schema=data_schema)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Route a reconfigure flow to the entry's transport-specific step.

        HA calls this when the user picks "Reconfigure" on an existing
        entry. The per-transport steps (``async_step_reconfigure_network``
        etc., one per mixin) do the actual work; this just dispatches on
        the entry's stored connection type, mirroring how ``async_step_user``
        routes new entries.
        """
        entry = self._get_reconfigure_entry()
        connection_type = entry.data.get(CONF_CONNECTION_TYPE, CONNECTION_TYPE_NETWORK)
        if connection_type == CONNECTION_TYPE_USB:
            return await self.async_step_reconfigure_usb()
        if connection_type == CONNECTION_TYPE_BLUETOOTH:
            if CONF_BLE_PROFILE in entry.data:
                return await self.async_step_reconfigure_bluetooth_le(user_input)
            return await self.async_step_reconfigure_bluetooth()
        if connection_type == CONNECTION_TYPE_SERIAL:
            return await self.async_step_reconfigure_serial()
        return await self.async_step_reconfigure_network()

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        """Create options flow handler.

        Args:
            config_entry: Config entry to be configured (HA framework
                injects this onto the returned handler via the base
                ``OptionsFlow`` class; not passed explicitly since the
                B-M1 cleanup removed the legacy HA 2024.x shim).

        Returns:
            Options flow handler instance
        """
        # Import here to avoid circular imports
        from .options_flow import EscposOptionsFlowHandler  # noqa: PLC0415

        _ = config_entry  # framework binds it on the returned handler
        return EscposOptionsFlowHandler()
