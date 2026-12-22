"""Bluetooth Classic / RFCOMM configuration steps mixin.

Flow overview (the pairing steps are new; the rest predates them)::

    bluetooth_select ──► bluetooth_scan ──► bluetooth_select   (discovery)
          │
          ├─ paired device ────────────────► connection probe ─► codepage
          └─ unpaired device ─► bluetooth_pair ─► bluetooth_pair_finish
                                   ▲                  │ PIN refused
                                   └─ bluetooth_pin ◄─┘
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from homeassistant.config_entries import ConfigFlowResult
from homeassistant.data_entry_flow import section
from homeassistant.exceptions import HomeAssistantError
import probatio as vol

from ..bluez_pairing import PAIR_ERROR_AUTH_FAILED, PairingResult, is_valid_pin
from ..capabilities import (
    PROFILE_AUTO,
    PROFILE_CUSTOM,
    get_profile_choices_dict,
    suggest_profile,
)
from ..const import (
    BT_MANUAL_ENTRY_KEY,
    BT_SCAN_KEY,
    BT_SHOW_ALL_KEY,
    CONF_BT_DEVICE,
    CONF_BT_MAC,
    CONF_BT_PIN,
    CONF_CONNECTION_TYPE,
    CONF_PROFILE,
    CONF_RFCOMM_CHANNEL,
    CONF_TIMEOUT,
    CONNECTION_TYPE_BLUETOOTH,
    DEFAULT_RFCOMM_CHANNEL,
    DEFAULT_TIMEOUT,
)
from ..security import sanitize_log_message, validate_rfcomm_channel
from .bluetooth_helpers import (
    _bt_error_to_key,
    _build_bt_device_choices,
    _can_connect_bluetooth,
    _generate_bt_unique_id,
    _is_printer_candidate,
    _list_paired_bluetooth_devices,
    _normalize_bt_mac,
    _pair_bluetooth_device,
    _pair_error_to_key,
    _scan_bluetooth_devices,
    markdown_safe_name,
)

_LOGGER = logging.getLogger(__name__)

# Schema key of the collapsed section holding the RFCOMM channel on the
# bluetooth_select form. Mirrored in strings.json / translations under
# config.step.bluetooth_select.sections.
SECTION_BT_ADVANCED = "advanced_options"


async def _suggest_bt_default_profile(
    hass: Any,
    devices: list[dict[str, Any]],
    default_key: str,
    profile_choices: dict[str, str],
) -> str:
    """Suggest a profile from the default device's advertised BT name.

    Same preselect-only pattern as the USB flow's descriptor matching:
    portable BT printers often advertise their model ("PT-210",
    "NT-1809DD"); generic names yield no suggestion and the dropdown
    default stays on auto.
    """
    device = next((d for d in devices if d.get("_choice_key") == default_key), None)
    if device and device.get("name"):
        suggestion = await hass.async_add_executor_job(suggest_profile, device["name"], None, None)
        if suggestion and suggestion in profile_choices:
            return str(suggestion)
    return PROFILE_AUTO


class BluetoothFlowMixin:
    """Mixin providing Bluetooth Classic / RFCOMM configuration steps.

    This mixin expects to be used with a class that has the following attributes
    and methods (typically provided by ConfigFlow and other mixins):
    - hass: HomeAssistant instance
    - _user_data: dict for storing flow data
    - _paired_bt_devices: devices offered in the picker — the paired ones, plus
      unpaired ones (``paired: False``) after a discovery scan
    - _show_all_bt_devices: bool — when True, drop the imaging-only filter
    - _pending_bt: in-progress BT config awaiting channel-retry or pairing
    - _pending_bt_errors: form errors to show on the next picker render
    - _bt_task / _bt_pair_result: background scan/pair task and its outcome
    - async_set_unique_id(): Set unique ID for the config entry
    - _abort_if_unique_id_configured(): Abort if ID already exists
    - async_show_form(): Show a form to the user
    - async_step_codepage(): Handle codepage configuration step
    - async_step_custom_profile(): Handle custom profile step
    """

    hass: Any
    _user_data: dict[str, Any]
    _paired_bt_devices: list[dict[str, Any]]
    _show_all_bt_devices: bool
    _pending_bt: dict[str, Any]
    _pending_bt_errors: dict[str, str]
    _bt_task: asyncio.Task[Any] | None
    _bt_pair_result: PairingResult | None

    async def _handle_bt_shortcut(self, selected: str) -> ConfigFlowResult:
        """Route the picker's non-device entries (manual entry, show all, scan)."""
        if selected == BT_MANUAL_ENTRY_KEY:
            return await self.async_step_bluetooth_manual()
        if selected == BT_SCAN_KEY:
            return await self.async_step_bluetooth_scan()
        self._show_all_bt_devices = True
        return await self.async_step_bluetooth_select()

    async def _handle_bt_selection(
        self, user_input: dict[str, Any], errors: dict[str, str]
    ) -> ConfigFlowResult | None:
        """Act on a submitted picker form.

        Returns the next flow result, or ``None`` after adding to ``errors`` so
        the caller re-renders the picker.
        """
        _LOGGER.debug(
            "Config flow Bluetooth select input keys: %s",
            sorted(user_input.keys()),
        )
        selected = user_input.get(CONF_BT_DEVICE)
        if selected in (BT_MANUAL_ENTRY_KEY, BT_SHOW_ALL_KEY, BT_SCAN_KEY):
            return await self._handle_bt_shortcut(selected)

        chosen = next(
            (d for d in self._paired_bt_devices if d.get("_choice_key") == selected),
            None,
        )
        if chosen is None:
            errors["base"] = "invalid_bt_mac"
            return None
        # The channel arrives nested under the collapsed advanced section;
        # tolerate a flat key for programmatic callers that bypass the schema.
        advanced = user_input.get(SECTION_BT_ADVANCED) or {}
        try:
            channel = validate_rfcomm_channel(
                advanced.get(
                    CONF_RFCOMM_CHANNEL,
                    user_input.get(CONF_RFCOMM_CHANNEL, DEFAULT_RFCOMM_CHANNEL),
                )
            )
        except HomeAssistantError:
            errors["base"] = "invalid_rfcomm_channel"
            return None

        mac = chosen["mac"]
        settings = {
            "mac": mac,
            "channel": channel,
            "timeout": float(user_input.get(CONF_TIMEOUT, DEFAULT_TIMEOUT)),
            "profile": user_input.get(CONF_PROFILE, PROFILE_AUTO),
            "printer_name": chosen.get("name") or f"Bluetooth Printer {mac}",
        }
        if not chosen.get("paired", True):
            # Found by a scan but not paired yet: pair first, then carry on
            # with the connection probe.
            self._pending_bt = settings
            return await self.async_step_bluetooth_pair()
        return await self._finalize_bt_step(
            **settings, errors=errors, return_step="bluetooth_select"
        )

    async def async_step_bluetooth_select(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle Bluetooth printer selection (paired devices, plus scan results)."""
        errors: dict[str, str] = dict(self._pending_bt_errors)
        self._pending_bt_errors = {}

        if user_input is not None:
            result = await self._handle_bt_selection(user_input, errors)
            if result is not None:
                return result

        # Discover paired devices via bluez D-Bus, but only on the first render.
        # Re-renders after a validation/connection error reuse the cached list -
        # the bluez tree walk is 50-200KB on dense BT hosts, no need to redo it
        # while the user retries.
        if not self._paired_bt_devices:
            self._paired_bt_devices = await _list_paired_bluetooth_devices()
        if not self._paired_bt_devices:
            return await self.async_step_bluetooth_no_devices()

        # Filter to printer-like devices (imaging class or SPP SDP record)
        # unless the user explicitly opted to see everything. If the filter
        # would yield zero entries we transparently disable it — handles
        # printers that advertise neither signal.
        printers_only = not self._show_all_bt_devices
        if printers_only and not any(_is_printer_candidate(d) for d in self._paired_bt_devices):
            printers_only = False
        device_choices = _build_bt_device_choices(
            self._paired_bt_devices, printers_only=printers_only
        )
        profile_choices = await self.hass.async_add_executor_job(get_profile_choices_dict)
        default_device = next(iter(device_choices.keys()))
        # Suggested_value rather than schema default so clearing the field
        # sticks (the frontend omits cleared optional fields; a schema
        # default would reinstate the suggestion). An error redisplay keeps
        # the user's submitted choice instead.
        suggested_profile = (
            user_input.get(CONF_PROFILE, PROFILE_AUTO)
            if user_input is not None
            else await _suggest_bt_default_profile(
                self.hass, self._paired_bt_devices, default_device, profile_choices
            )
        )

        # Channel lives in a collapsed "Advanced options" section — almost
        # every ESC/POS printer uses 1, and a refused default channel routes
        # to bluetooth_channel_retry, which asks for the channel directly.
        # (A section replaces the former `show_advanced_options` gating: HA
        # deprecated that flag and hard-wires it to True until its removal
        # in 2027.6, which would have surfaced the field for everyone.)
        schema_dict: dict[Any, Any] = {
            vol.Required(CONF_BT_DEVICE, default=default_device): vol.In(device_choices),
            vol.Optional(CONF_TIMEOUT, default=DEFAULT_TIMEOUT): vol.Coerce(float),
            vol.Optional(CONF_PROFILE, default=PROFILE_AUTO): vol.In(profile_choices),
            vol.Required(SECTION_BT_ADVANCED): section(
                vol.Schema(
                    {
                        vol.Optional(CONF_RFCOMM_CHANNEL, default=DEFAULT_RFCOMM_CHANNEL): int,
                    }
                ),
                {"collapsed": True},
            ),
        }
        data_schema = self.add_suggested_values_to_schema(  # type: ignore[attr-defined]
            vol.Schema(schema_dict), {CONF_PROFILE: suggested_profile}
        )
        return self.async_show_form(  # type: ignore[attr-defined,no-any-return]
            step_id="bluetooth_select", data_schema=data_schema, errors=errors
        )

    async def async_step_bluetooth_no_devices(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer a scan or manual entry when no paired Bluetooth devices are visible.

        Shown when the host has no paired BT devices at all, or when bluez
        D-Bus is unreachable (rootless Docker, missing ``/run/dbus`` mount,
        non-Linux) — in which case a scan comes back empty and this menu is
        shown again, now pointing at the manual / bridge fallbacks.
        """
        return self.async_show_menu(  # type: ignore[attr-defined,no-any-return]
            step_id="bluetooth_no_devices",
            menu_options=["bluetooth_scan", "bluetooth_manual"],
            description_placeholders={
                "docs_url": (
                    "https://github.com/cognitivegears/ha-escpos-thermal-printer"
                    "#bluetooth-rfcomm-printers"
                )
            },
        )

    async def async_step_bluetooth_scan(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Search for nearby Bluetooth devices while showing a progress dialog."""
        if self._bt_task is None:
            self._bt_task = self.hass.async_create_task(_scan_bluetooth_devices(self.hass))
        if not self._bt_task.done():
            return self.async_show_progress(  # type: ignore[attr-defined,no-any-return]
                step_id="bluetooth_scan",
                progress_action="bluetooth_scan",
                progress_task=self._bt_task,
            )
        task, self._bt_task = self._bt_task, None
        try:
            devices = task.result()
        except Exception:
            _LOGGER.exception("Bluetooth discovery scan crashed")
            devices = []
        # Nothing new to pair: say so, or the unchanged picker looks like a no-op.
        if self._paired_bt_devices and all(d.get("paired", True) for d in devices):
            self._pending_bt_errors = {"base": "bt_scan_empty"}
        if devices:
            self._paired_bt_devices = devices
            self._show_all_bt_devices = False
            next_step = "bluetooth_select"
        else:
            # A failed scan (adapter off, rfkill) must not hide printers that are
            # already paired: go back to the picker if it has anything to show.
            next_step = "bluetooth_select" if self._paired_bt_devices else "bluetooth_no_devices"
        return self.async_show_progress_done(next_step_id=next_step)  # type: ignore[attr-defined,no-any-return]

    async def async_step_bluetooth_pair(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pair and trust the selected printer while showing a progress dialog."""
        pending = self._pending_bt
        if self._bt_task is None:
            self._bt_task = self.hass.async_create_task(
                _pair_bluetooth_device(pending["mac"], pending.get("pin"))
            )
        if not self._bt_task.done():
            return self.async_show_progress(  # type: ignore[attr-defined,no-any-return]
                step_id="bluetooth_pair",
                progress_action="bluetooth_pair",
                progress_task=self._bt_task,
                description_placeholders={"name": markdown_safe_name(pending["printer_name"])},
            )
        task, self._bt_task = self._bt_task, None
        try:
            self._bt_pair_result = task.result()
        except Exception:
            _LOGGER.exception("Bluetooth pairing crashed")
            self._bt_pair_result = PairingResult(False)
        return self.async_show_progress_done(next_step_id="bluetooth_pair_finish")  # type: ignore[attr-defined,no-any-return]

    async def async_step_bluetooth_pair_finish(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Continue with the connection probe once pairing worked, else explain why not."""
        result = self._bt_pair_result or PairingResult(False)
        self._bt_pair_result = None
        pending = self._pending_bt

        if not result.success:
            _LOGGER.warning(
                "Bluetooth pairing with %s failed: %s",
                sanitize_log_message(pending.get("mac", "")),
                result.error,
            )
            if result.error == PAIR_ERROR_AUTH_FAILED:
                return await self.async_step_bluetooth_pin()
            self._pending_bt_errors = {"base": _pair_error_to_key(result.error)}
            return await self.async_step_bluetooth_select()

        for device in self._paired_bt_devices:
            if device.get("mac") == pending["mac"]:
                device["paired"] = True
        errors: dict[str, str] = {}
        probed = await self._finalize_bt_step(
            mac=pending["mac"],
            channel=pending["channel"],
            timeout=pending["timeout"],
            profile=pending["profile"],
            printer_name=pending["printer_name"],
            errors=errors,
            return_step="bluetooth_select",
        )
        if probed is not None:
            return probed
        self._pending_bt_errors = errors
        return await self.async_step_bluetooth_select()

    async def async_step_bluetooth_pin(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the printer's PIN after the common default PINs were refused."""
        errors: dict[str, str] = {}
        if user_input is not None:
            pin = str(user_input.get(CONF_BT_PIN, "")).strip()
            if is_valid_pin(pin):
                self._pending_bt["pin"] = pin
                return await self.async_step_bluetooth_pair()
            errors["base"] = "bt_pin_invalid"
        elif "pin" in self._pending_bt:
            # A PIN was already submitted and refused again.
            errors["base"] = "bt_pair_auth_failed"

        return self.async_show_form(  # type: ignore[attr-defined,no-any-return]
            step_id="bluetooth_pin",
            data_schema=vol.Schema({vol.Required(CONF_BT_PIN): str}),
            errors=errors,
            description_placeholders={
                "name": markdown_safe_name(self._pending_bt.get("printer_name", ""))
            },
        )

    async def async_step_bluetooth_channel_retry(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a non-default RFCOMM channel after a 'channel refused' failure.

        Reached when the initial connect attempt returned ``bt_channel_refused``.
        The user has already picked a device; we just need a different channel
        than 1 (rare for ESC/POS, but some imaging printers use 2 or 3).
        """
        errors: dict[str, str] = {}
        pending = getattr(self, "_pending_bt", None) or {}

        if user_input is not None:
            try:
                channel = validate_rfcomm_channel(
                    user_input.get(CONF_RFCOMM_CHANNEL, DEFAULT_RFCOMM_CHANNEL)
                )
            except HomeAssistantError:
                errors["base"] = "invalid_rfcomm_channel"
                channel = DEFAULT_RFCOMM_CHANNEL

            if not errors:
                result = await self._finalize_bt_step(
                    mac=pending["mac"],
                    channel=channel,
                    timeout=pending["timeout"],
                    profile=pending["profile"],
                    printer_name=pending["printer_name"],
                    errors=errors,
                    return_step="bluetooth_channel_retry",
                )
                if result is not None:
                    return result

        return self.async_show_form(  # type: ignore[attr-defined,no-any-return]
            step_id="bluetooth_channel_retry",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_RFCOMM_CHANNEL, default=pending.get("channel", 2)): int,
                }
            ),
            errors=errors,
            description_placeholders={
                "mac": sanitize_log_message(pending.get("mac", "")),
            },
        )

    async def async_step_bluetooth_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle manual Bluetooth MAC entry."""
        errors: dict[str, str] = {}

        if user_input is not None:
            _LOGGER.debug(
                "Config flow Bluetooth manual input keys: %s",
                sorted(user_input.keys()),
            )
            raw_mac = str(user_input.get(CONF_BT_MAC, "")).strip()
            mac = _normalize_bt_mac(raw_mac)
            if mac is None:
                errors["base"] = "invalid_bt_mac"

            try:
                channel = validate_rfcomm_channel(
                    user_input.get(CONF_RFCOMM_CHANNEL, DEFAULT_RFCOMM_CHANNEL)
                )
            except HomeAssistantError:
                errors["base"] = "invalid_rfcomm_channel"
                channel = DEFAULT_RFCOMM_CHANNEL

            if not errors:
                assert mac is not None  # narrowed by errors check
                timeout = float(user_input.get(CONF_TIMEOUT, DEFAULT_TIMEOUT))
                profile = user_input.get(CONF_PROFILE, PROFILE_AUTO)
                result = await self._finalize_bt_step(
                    mac=mac,
                    channel=channel,
                    timeout=timeout,
                    profile=profile,
                    printer_name=f"Bluetooth Printer {mac}",
                    errors=errors,
                    return_step="bluetooth_manual",
                )
                if result is not None:
                    return result

        profile_choices = await self.hass.async_add_executor_job(get_profile_choices_dict)
        # Manual entry keeps the channel field visible — power users typing in
        # a MAC are likely the ones who'd also tweak the channel — but defaults
        # remain at 1.
        data_schema = vol.Schema(
            {
                vol.Required(CONF_BT_MAC): str,
                vol.Optional(CONF_RFCOMM_CHANNEL, default=DEFAULT_RFCOMM_CHANNEL): int,
                vol.Optional(CONF_TIMEOUT, default=DEFAULT_TIMEOUT): vol.Coerce(float),
                vol.Optional(CONF_PROFILE, default=PROFILE_AUTO): vol.In(profile_choices),
            }
        )
        return self.async_show_form(  # type: ignore[attr-defined,no-any-return]
            step_id="bluetooth_manual", data_schema=data_schema, errors=errors
        )

    async def async_step_reconfigure_bluetooth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration of an existing Bluetooth printer entry.

        Unlike a network host or serial port path, a MAC address is the
        printer's actual hardware identity rather than a lookup address
        that can legitimately drift on its own. Re-pointing this entry at
        a *different* MAC is treated as configuring a different physical
        printer and aborts via the standard reconfigure unique-ID
        mismatch guard.
        """
        reconfigure_entry = self._get_reconfigure_entry()  # type: ignore[attr-defined]
        errors: dict[str, str] = {}

        if user_input is not None:
            raw_mac = str(user_input.get(CONF_BT_MAC, "")).strip()
            mac = _normalize_bt_mac(raw_mac)
            if mac is None:
                errors["base"] = "invalid_bt_mac"

            try:
                channel = validate_rfcomm_channel(
                    user_input.get(CONF_RFCOMM_CHANNEL, DEFAULT_RFCOMM_CHANNEL)
                )
            except HomeAssistantError:
                errors["base"] = "invalid_rfcomm_channel"
                channel = DEFAULT_RFCOMM_CHANNEL

            if not errors:
                assert mac is not None  # narrowed by errors check above
                timeout = float(user_input.get(CONF_TIMEOUT, DEFAULT_TIMEOUT))

                unique_id = _generate_bt_unique_id(mac)
                await self.async_set_unique_id(unique_id)  # type: ignore[attr-defined]
                self._abort_if_unique_id_mismatch()  # type: ignore[attr-defined]

                ok, error_code, _err_no = await self.hass.async_add_executor_job(
                    _can_connect_bluetooth, mac, channel, timeout
                )
                if ok:
                    return self.async_update_reload_and_abort(  # type: ignore[attr-defined,no-any-return]
                        reconfigure_entry,
                        unique_id=unique_id,
                        data_updates={
                            CONF_BT_MAC: mac,
                            CONF_RFCOMM_CHANNEL: channel,
                            CONF_TIMEOUT: timeout,
                        },
                    )
                errors["base"] = _bt_error_to_key(error_code)

        data_schema = vol.Schema(
            {
                vol.Required(CONF_BT_MAC): str,
                vol.Optional(CONF_RFCOMM_CHANNEL, default=DEFAULT_RFCOMM_CHANNEL): int,
                vol.Optional(CONF_TIMEOUT, default=DEFAULT_TIMEOUT): vol.Coerce(float),
            }
        )
        return self.async_show_form(  # type: ignore[attr-defined,no-any-return]
            step_id="reconfigure_bluetooth",
            data_schema=self.add_suggested_values_to_schema(  # type: ignore[attr-defined]
                data_schema, user_input or reconfigure_entry.data
            ),
            errors=errors,
        )

    async def _finalize_bt_step(
        self,
        *,
        mac: str,
        channel: int,
        timeout: float,
        profile: str,
        printer_name: str,
        errors: dict[str, str],
        return_step: str,
    ) -> ConfigFlowResult | None:
        """Set unique ID, run the connect probe, branch to next step.

        Returns a ConfigFlowResult on success (caller returns it directly).
        On failure, mutates ``errors["base"]`` and returns ``None`` so the
        caller can re-render its own form with the error. Special-cases
        ``bt_channel_refused`` by routing to the channel-retry step instead
        of merely blaming the form.
        """
        await self.async_set_unique_id(_generate_bt_unique_id(mac))  # type: ignore[attr-defined]
        self._abort_if_unique_id_configured()  # type: ignore[attr-defined]

        _LOGGER.debug(
            "Attempting Bluetooth connection test to %s ch=%s",
            sanitize_log_message(mac),
            channel,
        )
        ok, error_code, err_no = await self.hass.async_add_executor_job(
            _can_connect_bluetooth, mac, channel, timeout
        )
        if ok:
            self._user_data = {
                CONF_CONNECTION_TYPE: CONNECTION_TYPE_BLUETOOTH,
                CONF_BT_MAC: mac,
                CONF_RFCOMM_CHANNEL: channel,
                CONF_TIMEOUT: timeout,
                CONF_PROFILE: profile,
                "_printer_name": printer_name,
            }
            if profile == PROFILE_CUSTOM:
                return await self.async_step_custom_profile()  # type: ignore[attr-defined,no-any-return]
            return await self.async_step_codepage()  # type: ignore[attr-defined,no-any-return]

        _LOGGER.warning(
            "Bluetooth connection test failed for %s ch=%s (errno=%s): %s",
            sanitize_log_message(mac),
            channel,
            err_no,
            error_code,
        )
        # Special-case: channel was refused by the printer. Don't make the user
        # re-pick the device — route to a focused step that asks for the
        # channel and re-runs the probe.
        if error_code == "channel_refused" and return_step != "bluetooth_channel_retry":
            self._pending_bt = {
                "mac": mac,
                "channel": channel,
                "timeout": timeout,
                "profile": profile,
                "printer_name": printer_name,
            }
            return await self.async_step_bluetooth_channel_retry()
        errors["base"] = _bt_error_to_key(error_code)
        return None
