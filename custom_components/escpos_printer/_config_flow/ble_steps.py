"""Configure BLE printers through Home Assistant's shared scanner."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigFlowResult
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
import probatio as vol

from ..capabilities.ble_profiles import (
    CRAFTSCO_4777_DIALECT,
    BlePrinterProfile,
    craftsco_4777_variant,
    get_ble_profiles,
    is_craftsco_4777_name,
    is_unknown_name,
)
from ..const import (
    CONF_BLE_PROFILE,
    CONF_BT_MAC,
    CONF_CODEPAGE,
    CONF_CONNECTION_TYPE,
    CONF_DEFAULT_CUT,
    CONF_DETECTED_MODEL,
    CONF_LINE_WIDTH,
    CONF_TIMEOUT,
    CONNECTION_TYPE_BLUETOOTH,
)
from .bluetooth_helpers import _generate_bt_unique_id, _normalize_bt_mac

# Also the translation keys under selector.ble_device in strings.json.
_REFRESH = "refresh"
_SHOW_ALL = "show_all"
_BLE_TIMEOUT = 12.0


def _merge_siblings(
    named: list[tuple[str, Any]], profiles: dict[str, BlePrinterProfile]
) -> list[tuple[str, Any]]:
    """Fold a nameless sighting into the named sighting of the same printer.

    Some printers show up under two addresses that differ only in the first
    byte, and only one of them carries the name. The nameless one is the one
    that connects over BLE, so it keeps its address and takes over the name.
    """
    groups: dict[str, list[tuple[str, Any]]] = {}
    for item in named:
        groups.setdefault(item[1].address.upper()[3:], []).append(item)
    merged: list[tuple[str, Any]] = []
    for group in groups.values():
        unnamed = [item for item in group if is_unknown_name(item[0])]
        known = [
            item
            for item in group
            if any(profile.matches_advertisement(item[0]) for profile in profiles.values())
        ]
        if len(group) == 2 and len(unnamed) == 1 and len(known) == 1:
            merged.append((known[0][0], unnamed[0][1]))
        else:
            merged.extend(group)
    return merged


def _looks_like_printer(name: str, info: Any, profiles: dict[str, BlePrinterProfile]) -> bool:
    """Whether the name or the advertised services point to a known BLE printer."""
    from ..printer import ble_transport  # noqa: PLC0415

    return any(profile.matches_advertisement(name) for profile in profiles.values()) or (
        not ble_transport.BLE_PRINTER_SERVICES.isdisjoint(
            uuid.lower() for uuid in info.service_uuids
        )
    )


class BleFlowMixin:
    """Discover nearby BLE printers and verify the selected model."""

    hass: Any

    async def async_step_reconfigure_bluetooth_le(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Select a new BLE profile for the current address."""
        return await self.async_step_bluetooth_le(user_input)

    async def async_step_bluetooth_le(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer discovered devices or a manually entered Bluetooth address."""
        from ..printer import ble_transport  # noqa: PLC0415

        profiles = await self.hass.async_add_executor_job(get_ble_profiles)
        errors: dict[str, str] = {}
        if user_input is not None and user_input[CONF_BT_MAC] == _SHOW_ALL:
            self._ble_show_all = True
        if user_input is not None and user_input[CONF_BT_MAC] not in (_REFRESH, _SHOW_ALL):
            result = await self._save_ble_printer(user_input, profiles, errors)
            if result is not None:
                return result

        reconfigure = self.source == "reconfigure"  # type: ignore[attr-defined]
        defaults = self._get_reconfigure_entry().data if reconfigure else {}  # type: ignore[attr-defined]
        current = dict(user_input or defaults)
        if (
            user_input is None
            and reconfigure
            and (bluetooth := ble_transport.bluetooth_api(self.hass))
        ):
            info = bluetooth.async_last_service_info(
                self.hass, current[CONF_BT_MAC], connectable=True
            )
            if (
                info
                and is_craftsco_4777_name(ble_transport.advertised_name(info))
                and CRAFTSCO_4777_DIALECT in profiles
            ):
                current[CONF_BLE_PROFILE] = CRAFTSCO_4777_DIALECT
        if current.get(CONF_BT_MAC) in (_REFRESH, _SHOW_ALL):
            # "Refresh list" is not an address: show the entry's own one again when
            # reconfiguring, and leave the field empty for a new printer.
            current.pop(CONF_BT_MAC)
            if CONF_BT_MAC in defaults:
                current[CONF_BT_MAC] = defaults[CONF_BT_MAC]
        return self.async_show_form(  # type: ignore[attr-defined,no-any-return]
            step_id="reconfigure_bluetooth_le" if reconfigure else "bluetooth_le",
            data_schema=self.add_suggested_values_to_schema(  # type: ignore[attr-defined]
                vol.Schema(
                    {
                        vol.Required(CONF_BLE_PROFILE): SelectSelector(
                            SelectSelectorConfig(
                                options=[
                                    SelectOptionDict(value=key, label=profile.name)
                                    for key, profile in profiles.items()
                                ],
                                mode=SelectSelectorMode.DROPDOWN,
                            )
                        ),
                        vol.Required(CONF_BT_MAC): SelectSelector(
                            SelectSelectorConfig(
                                options=self._ble_choices(profiles),
                                mode=SelectSelectorMode.DROPDOWN,
                                translation_key="ble_device",
                                custom_value=True,
                                sort=False,
                            )
                        ),
                    }
                ),
                current,
            ),
            errors=errors,
        )

    def _ble_choices(self, profiles: dict[str, BlePrinterProfile]) -> list[SelectOptionDict]:
        """Show likely printers first while keeping unnamed devices selectable."""
        from ..printer import ble_transport  # noqa: PLC0415

        choices: list[SelectOptionDict] = []
        if bluetooth := ble_transport.bluetooth_api(self.hass):
            named = _merge_siblings(
                [
                    (ble_transport.advertised_name(info), info)
                    for info in bluetooth.async_discovered_service_info(self.hass, connectable=True)
                ],
                profiles,
            )
            # After merging, which relies on one sighting having no name.
            named = [
                (ble_transport.name_from_scanners(self.hass, bluetooth, name, info.address), info)
                for name, info in named
            ]
            # Only likely printers by default; with none in sight, or on request, show all.
            show_all = getattr(self, "_ble_show_all", False)
            likely = [item for item in named if _looks_like_printer(item[0], item[1], profiles)]
            if likely and not show_all:
                hidden = len(named) - len(likely)
                named = likely
            else:
                hidden = 0
            named.sort(
                key=lambda item: (
                    not any(p.matches_advertisement(item[0]) for p in profiles.values()),
                    ble_transport.BLE_PRINTER_SERVICES.isdisjoint(
                        uuid.lower() for uuid in item[1].service_uuids
                    ),
                    item[0].casefold(),
                    item[1].address,
                )
            )
            choices.extend(
                SelectOptionDict(value=info.address, label=f"{name} ({info.address})")
                for name, info in named
            )
            if hidden:
                choices.append(SelectOptionDict(value=_SHOW_ALL, label="Show all devices"))
        choices.append(SelectOptionDict(value=_REFRESH, label="Refresh list"))
        return choices

    async def _save_ble_printer(
        self,
        user_input: dict[str, Any],
        profiles: dict[str, BlePrinterProfile],
        errors: dict[str, str],
    ) -> ConfigFlowResult | None:
        mac = _normalize_bt_mac(user_input.get(CONF_BT_MAC))
        if mac is None:
            errors[CONF_BT_MAC] = "invalid_bt_mac"
            return None
        profile_key = user_input[CONF_BLE_PROFILE]
        profile = profiles[profile_key]
        reconfigure = self.source == "reconfigure"  # type: ignore[attr-defined]
        entry = self._get_reconfigure_entry() if reconfigure else None  # type: ignore[attr-defined]
        unique_id = _generate_bt_unique_id(mac)
        await self.async_set_unique_id(unique_id)  # type: ignore[attr-defined]
        if reconfigure:
            self._abort_if_unique_id_mismatch()  # type: ignore[attr-defined]
        else:
            self._abort_if_unique_id_configured()  # type: ignore[attr-defined]

        timeout = float(entry.options.get(CONF_TIMEOUT, _BLE_TIMEOUT)) if entry else _BLE_TIMEOUT
        if error := await self._probe_ble_model(mac, timeout, profile):
            errors["base"] = error
            return None

        data = {
            CONF_CONNECTION_TYPE: CONNECTION_TYPE_BLUETOOTH,
            CONF_BLE_PROFILE: profile_key,
            CONF_BT_MAC: mac,
            CONF_TIMEOUT: _BLE_TIMEOUT,
            CONF_CODEPAGE: "UTF-8",
            CONF_DEFAULT_CUT: "none",
            CONF_DETECTED_MODEL: profile.name,
            CONF_LINE_WIDTH: profile.columns,
        }
        if entry is not None:
            previous = profiles.get(entry.data.get(CONF_BLE_PROFILE, ""))
            title = profile.name if previous and entry.title == previous.name else entry.title
            return self.async_update_reload_and_abort(  # type: ignore[attr-defined,no-any-return]
                entry, data_updates=data, title=title
            )
        return self.async_create_entry(title=profile.name, data=data)  # type: ignore[attr-defined,no-any-return]

    async def _probe_ble_model(
        self, mac: str, timeout: float, profile: BlePrinterProfile
    ) -> str | None:
        """Confirm GATT connectivity and the firmware's printer model."""
        from ..printer import ble_transport  # noqa: PLC0415

        if (bluetooth := ble_transport.bluetooth_api(self.hass)) is None:
            return "ble_not_available"
        if bluetooth.async_ble_device_from_address(self.hass, mac, connectable=True) is None:
            return "ble_not_found"
        try:
            async with ble_transport.open_ble_printer(self.hass, mac, timeout, profile) as link:
                model = await link.read_model()
                name = link.advertised_name
        except ble_transport.BlePrinterMismatchError:
            return "ble_model_mismatch"
        except ble_transport.BLE_ERRORS:
            return "ble_cannot_connect"
        if profile.dialect == CRAFTSCO_4777_DIALECT:
            matches = craftsco_4777_variant(name, model) is not None
        elif is_craftsco_4777_name(name) or is_craftsco_4777_name(model):
            return "ble_use_4777_profile"
        else:
            matches = profile.matches_model(model)
        return None if matches else "ble_model_mismatch"
