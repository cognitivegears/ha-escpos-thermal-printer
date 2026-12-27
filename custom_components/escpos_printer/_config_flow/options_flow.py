"""Options flow handler for ESC/POS Thermal Printer integration."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
import probatio as vol

from ..capabilities import (
    OPTION_CUSTOM,
    PROFILE_AUTO,
    PROFILE_CUSTOM,
    get_profile_choices_dict,
    get_profile_codepages,
    get_profile_cut_modes,
    get_profile_line_widths,
    is_valid_codepage_for_profile,
    resolve_profile_name,
)
from ..const import (
    CONF_ALLOW_LOCAL_IMAGE_URLS,
    CONF_BLE_PROFILE,
    CONF_CODEPAGE,
    CONF_CONNECTION_TYPE,
    CONF_DEFAULT_ALIGN,
    CONF_DEFAULT_CUT,
    CONF_DRAWER_SENSE,
    CONF_DRAWER_SENSE_DEVICE_CLASS,
    CONF_DRAWER_SENSE_INVERT,
    CONF_HOLD_CONNECTION,
    CONF_IMPL,
    CONF_KEEPALIVE,
    CONF_LINE_WIDTH,
    CONF_MAX_IMAGE_HEIGHT,
    CONF_PROFILE,
    CONF_RELIABILITY_PROFILE,
    CONF_SERIAL_WRITE_CHUNK_DELAY_MS,
    CONF_SERIAL_WRITE_CHUNK_SIZE,
    CONF_STATUS_INTERVAL,
    CONF_TIMEOUT,
    CONF_WIDTH_PIXELS,
    CONNECTION_TYPE_BLUETOOTH,
    CONNECTION_TYPE_NETWORK,
    CONNECTION_TYPE_SERIAL,
    CONNECTION_TYPE_USB,
    DEFAULT_ALIGN,
    DEFAULT_ALLOW_LOCAL_IMAGE_URLS,
    DEFAULT_CUT,
    DEFAULT_LINE_WIDTH,
    DEFAULT_SERIAL_WRITE_CHUNK_DELAY_MS,
    DEFAULT_SERIAL_WRITE_CHUNK_SIZE,
    DEFAULT_STATUS_INTERVAL_SERIAL,
    DEFAULT_TIMEOUT,
    DRAWER_SENSE_DEVICE_CLASSES,
    DRAWER_SENSE_MODES,
    DRAWER_SENSE_OFF,
    DRAWER_SENSE_OPTION_KEYS,
    IMPL_AUTO,
    IMPL_CHOICE_LABELS,
    RELIABILITY_PROFILE_AUTO,
    RELIABILITY_PROFILE_BALANCED,
    RELIABILITY_PROFILE_BLUETOOTH,
    RELIABILITY_PROFILE_CONSERVATIVE,
    RELIABILITY_PROFILE_FAST_LAN,
)
from ..drawer_sense import drawer_sense_supported
from ..security import (
    DEFAULT_MAX_PROCESSED_HEIGHT,
    MAX_PROCESSED_HEIGHT_LIMIT,
    MAX_PROCESSED_HEIGHT_MIN,
)
from .calibration_steps import CalibrationFlowMixin
from .network_helpers import validate_custom_line_width

_RELIABILITY_LABELS: dict[str, str] = {
    RELIABILITY_PROFILE_AUTO: "Auto (recommended)",
    RELIABILITY_PROFILE_FAST_LAN: "Fast LAN (Epson TM-T20/T88, 0 ms delay)",
    RELIABILITY_PROFILE_BALANCED: "Balanced (most USB / Star TSP)",
    RELIABILITY_PROFILE_CONSERVATIVE: "Conservative (cheap POS-58/80)",
    RELIABILITY_PROFILE_BLUETOOTH: "Bluetooth-safe (slow SPP printers)",
}

# Cheap BT printers beep / drain battery on every poll -- see docs/bluetooth.md
# and docs/limitations.md, which already document this floor as enforced.
_MIN_BT_STATUS_INTERVAL = 60

_LOGGER = logging.getLogger(__name__)


class EscposOptionsFlowHandler(CalibrationFlowMixin, config_entries.OptionsFlowWithReload):
    """Options flow handler for ESC/POS Thermal Printer.

    Extends ``OptionsFlowWithReload`` so HA reloads the entry automatically
    when the options actually change (the integration reads its options
    only in ``async_setup_entry``). This is the modern replacement for a
    manual ``add_update_listener`` and, unlike that listener, does NOT
    reload on a no-op save.

    Modern HA (>= 2024.11; this project pins >= 2026.3) injects
    ``config_entry`` via the base class. B-M1: the 2024.8-2024.10
    compatibility shim that previously stored a parallel
    ``_config_entry_compat`` via ``object.__setattr__`` has been removed
    now that the supported HA floor moved past the breaking point.
    """

    def __init__(self) -> None:
        """Initialize the options flow handler.

        Takes no arguments — modern HA framework injects ``config_entry``
        onto the instance via the ``OptionsFlow`` base class.
        """
        self._pending_data: dict[str, Any] = {}
        self._calib: dict[str, Any] = {}
        self._calib_extra: dict[str, Any] = {}
        super().__init__()

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Entry menu: regular settings, the calibration wizard, drawer port."""
        if CONF_BLE_PROFILE in self.config_entry.data:
            return await self.async_step_ble_settings(user_input)
        menu = ["settings", "calibrate"]
        if drawer_sense_supported(self.config_entry):
            menu.append("drawer_port")
        return self.async_show_menu(step_id="init", menu_options=menu)

    async def async_step_drawer_port(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Drawer-kick connector sense input (pin 3).

        Saved by merging into the existing options: this page owns only
        the drawer keys, and must not drop anything the settings page or
        the calibration wizard stored.
        """
        opts = self.config_entry.options
        if user_input is not None:
            return self.async_create_entry(title="Options", data={**opts, **user_input})

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_DRAWER_SENSE, default=opts.get(CONF_DRAWER_SENSE, DRAWER_SENSE_OFF)
                ): SelectSelector(
                    SelectSelectorConfig(
                        options=DRAWER_SENSE_MODES,
                        translation_key=CONF_DRAWER_SENSE,
                        mode=SelectSelectorMode.LIST,
                    )
                ),
                vol.Required(
                    CONF_DRAWER_SENSE_DEVICE_CLASS,
                    default=opts.get(CONF_DRAWER_SENSE_DEVICE_CLASS, "none"),
                ): SelectSelector(
                    SelectSelectorConfig(
                        options=DRAWER_SENSE_DEVICE_CLASSES,
                        translation_key=CONF_DRAWER_SENSE_DEVICE_CLASS,
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Required(
                    CONF_DRAWER_SENSE_INVERT,
                    default=bool(opts.get(CONF_DRAWER_SENSE_INVERT, False)),
                ): bool,
            }
        )
        return self.async_show_form(step_id="drawer_port", data_schema=schema)

    async def async_step_ble_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show options supported by a raster printer."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if 0 < user_input[CONF_STATUS_INTERVAL] < _MIN_BT_STATUS_INTERVAL:
                errors["base"] = "bt_status_interval_too_low"
            else:
                return self.async_create_entry(title="Options", data=user_input)
        data = self.config_entry.data
        opts = self.config_entry.options
        return self.async_show_form(
            step_id="ble_settings",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required(CONF_TIMEOUT, default=data[CONF_TIMEOUT]): vol.All(
                            vol.Coerce(float), vol.Range(min=1, max=300)
                        ),
                        vol.Required(CONF_DEFAULT_ALIGN, default=DEFAULT_ALIGN): vol.In(
                            ["left", "center", "right"]
                        ),
                        vol.Required(CONF_STATUS_INTERVAL, default=0): vol.All(
                            int, vol.Range(min=0)
                        ),
                        vol.Required(
                            CONF_ALLOW_LOCAL_IMAGE_URLS, default=DEFAULT_ALLOW_LOCAL_IMAGE_URLS
                        ): bool,
                    }
                ),
                user_input or opts,
            ),
            errors=errors,
        )

    async def async_step_settings(  # noqa: PLR0912, PLR0915
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the options flow initialization.

        Args:
            user_input: User provided options data

        Returns:
            FlowResult containing the next step or final result
        """
        errors: dict[str, str] = {}

        if user_input is not None:
            # CONF_WIDTH_PIXELS has no schema default, so clearing it in the
            # UI simply omits the key from user_input. Without this, the
            # options dict created below would lack the key entirely, and
            # _shared_print_config's opt.get(K, data.get(K)) would fall
            # back to the setup-time value in entry.data -- making a
            # width override impossible to clear once set. Storing an
            # explicit None makes the options dict "win" with a falsy
            # value, which _shared_print_config already treats as "use
            # the profile". Set before every async_create_entry exit
            # (including the custom_profile/codepage/line_width chain,
            # which all build their data from _pending_data == this
            # user_input) by setting it here, first.
            user_input.setdefault(CONF_WIDTH_PIXELS, None)
            # The settings page saves its own fields as the whole options
            # dict; carry the drawer-port page's keys over so saving
            # settings doesn't silently switch the sense input off.
            for key in DRAWER_SENSE_OPTION_KEYS:
                if key in self.config_entry.options:
                    user_input.setdefault(key, self.config_entry.options[key])

            _LOGGER.debug(
                "Options flow update for entry %s: %s",
                self.config_entry.entry_id,
                user_input,
            )

            # Cheap BT printers beep / drain battery on every poll -- see
            # docs/bluetooth.md and docs/limitations.md, which already
            # document this floor as enforced.
            connection_type = self.config_entry.data.get(
                CONF_CONNECTION_TYPE, CONNECTION_TYPE_NETWORK
            )
            status_interval = user_input.get(CONF_STATUS_INTERVAL, 0)
            if (
                connection_type == CONNECTION_TYPE_BLUETOOTH
                and 0 < status_interval < _MIN_BT_STATUS_INTERVAL
            ):
                errors["base"] = "bt_status_interval_too_low"

            # The width field is a combobox (custom_value=True), so the
            # submitted value may be a typed number, not just a preset.
            # OPTION_CUSTOM is kept as a routed fallback for the legacy
            # two-step entry path.
            line_width = user_input.get(CONF_LINE_WIDTH)
            if not errors and line_width not in (None, OPTION_CUSTOM):
                width_int, width_err = validate_custom_line_width(line_width)
                if width_err:
                    errors["base"] = width_err
                else:
                    user_input[CONF_LINE_WIDTH] = width_int

            if not errors:
                # Check for custom options
                profile = user_input.get(CONF_PROFILE)
                codepage = user_input.get(CONF_CODEPAGE)

                # Handle profile change - reset dependent options
                old_profile = self.config_entry.options.get(
                    CONF_PROFILE
                ) or self.config_entry.data.get(CONF_PROFILE, PROFILE_AUTO)

                if profile not in (old_profile, PROFILE_CUSTOM):
                    _LOGGER.info(
                        "Profile changed from %s to %s, resetting dependent options",
                        old_profile,
                        profile,
                    )
                    user_input[CONF_CODEPAGE] = ""
                    codepage = ""
                    # Encoding options are reset to profile defaults.

                # Handle custom profile
                if profile == PROFILE_CUSTOM:
                    self._pending_data = dict(user_input)
                    return await self.async_step_custom_profile()

                # Handle custom codepage
                if codepage == OPTION_CUSTOM:
                    self._pending_data = dict(user_input)
                    return await self.async_step_custom_codepage()

                # Handle custom line width
                if line_width == OPTION_CUSTOM:
                    self._pending_data = dict(user_input)
                    return await self.async_step_custom_line_width()

                return self.async_create_entry(title="Options", data=user_input)

        # Get current values
        current_profile = self.config_entry.options.get(CONF_PROFILE) or self.config_entry.data.get(
            CONF_PROFILE, PROFILE_AUTO
        )
        current_codepage = self.config_entry.options.get(
            CONF_CODEPAGE
        ) or self.config_entry.data.get(CONF_CODEPAGE, "")
        current_line_width = self.config_entry.options.get(
            CONF_LINE_WIDTH
        ) or self.config_entry.data.get(CONF_LINE_WIDTH, DEFAULT_LINE_WIDTH)

        # Get profile choices
        profile_choices = await self.hass.async_add_executor_job(get_profile_choices_dict)

        # Ensure current profile is in choices (backward compatibility)
        if current_profile and current_profile not in profile_choices:
            profile_choices[current_profile] = f"{current_profile} (current)"

        # Get codepages for current profile
        codepage_list = await self.hass.async_add_executor_job(
            get_profile_codepages, current_profile
        )
        codepage_choices: dict[str, str] = {"": "(Default - Auto)"}
        codepage_choices.update({cp: cp for cp in codepage_list})
        codepage_choices[OPTION_CUSTOM] = "Custom (enter codepage)..."

        # Ensure current codepage is in choices (backward compatibility)
        if current_codepage and current_codepage not in codepage_choices:
            codepage_choices[current_codepage] = f"{current_codepage} (current)"

        # Get line widths for current profile. String keys are required because
        # the HA frontend submits all dropdown values as strings; integer keys
        # cause vol.In to fail ("42" not in {42, 56, ...}).
        width_list = await self.hass.async_add_executor_job(
            get_profile_line_widths, current_profile
        )
        width_choices: dict[str, str] = {}
        for w in width_list:
            width_choices[str(w)] = f"{w} columns"

        # Ensure current line width is in choices (backward compatibility).
        # Normalise to str so the lookup works regardless of stored type.
        current_line_width_str = str(current_line_width)
        if current_line_width_str not in width_choices:
            width_choices[current_line_width_str] = f"{current_line_width} columns (current)"

        # Get cut modes for current profile
        cut_modes = await self.hass.async_add_executor_job(get_profile_cut_modes, current_profile)
        cut_choices = {m: m.title() for m in cut_modes}

        # Ensure current cut mode is in choices
        current_cut = self.config_entry.options.get(CONF_DEFAULT_CUT) or self.config_entry.data.get(
            CONF_DEFAULT_CUT, DEFAULT_CUT
        )
        if current_cut not in cut_choices:
            cut_choices[current_cut] = f"{current_cut.title()} (current)"

        # Check connection type to show appropriate options
        connection_type = self.config_entry.data.get(CONF_CONNECTION_TYPE, CONNECTION_TYPE_NETWORK)

        # Reliability profile: the runtime (__init__.py) always falls back
        # to "auto" when nothing is stored in options, regardless of
        # connection type -- so the form must display that same default,
        # not "bluetooth_safe", or opening options and pressing Submit
        # with no changes would silently switch a Bluetooth entry's
        # runtime behaviour.
        current_reliability = self.config_entry.options.get(
            CONF_RELIABILITY_PROFILE, RELIABILITY_PROFILE_AUTO
        )
        reliability_choices = dict(_RELIABILITY_LABELS)
        current_impl = self.config_entry.options.get(CONF_IMPL, IMPL_AUTO)

        data_schema = self._build_options_schema(
            connection_type=connection_type,
            current_profile=current_profile,
            current_codepage=current_codepage,
            current_line_width_str=current_line_width_str,
            current_cut=current_cut,
            current_reliability=current_reliability,
            current_impl=current_impl,
            profile_choices=profile_choices,
            codepage_choices=codepage_choices,
            width_choices=width_choices,
            cut_choices=cut_choices,
            reliability_choices=reliability_choices,
        )

        if errors:
            # Re-render with what the user just submitted (not the stored
            # options) so a validation error doesn't discard their edits.
            data_schema = self.add_suggested_values_to_schema(data_schema, user_input)

        _LOGGER.debug("Showing options form for entry %s", self.config_entry.entry_id)
        return self.async_show_form(step_id="settings", data_schema=data_schema, errors=errors)

    def _build_options_schema(
        self,
        *,
        connection_type: str,
        current_profile: str,
        current_codepage: str,
        current_line_width_str: str,
        current_cut: str,
        current_reliability: str,
        current_impl: str,
        profile_choices: dict[str, str],
        codepage_choices: dict[str, str],
        width_choices: dict[str, str],
        cut_choices: dict[str, str],
        reliability_choices: dict[str, str],
    ) -> vol.Schema:
        """Build the options schema for the given connection type."""
        opts = self.config_entry.options
        data = self.config_entry.data
        schema_fields: dict[Any, Any] = {
            vol.Optional(
                CONF_TIMEOUT,
                default=opts.get(CONF_TIMEOUT, data.get(CONF_TIMEOUT, DEFAULT_TIMEOUT)),
            ): vol.Coerce(float),
            vol.Optional(CONF_PROFILE, default=current_profile): vol.In(profile_choices),
            vol.Optional(CONF_CODEPAGE, default=current_codepage): vol.In(codepage_choices),
            # Combobox rather than vol.In: custom_value lets the user type
            # a width directly instead of hunting for a "Custom..." choice
            # that only opens an entry box on the next screen.
            vol.Optional(CONF_LINE_WIDTH, default=current_line_width_str): SelectSelector(
                SelectSelectorConfig(
                    options=[
                        SelectOptionDict(value=v, label=label) for v, label in width_choices.items()
                    ],
                    custom_value=True,
                    mode=SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Optional(
                CONF_WIDTH_PIXELS,
                description={
                    "suggested_value": opts.get(CONF_WIDTH_PIXELS, data.get(CONF_WIDTH_PIXELS))
                },
            ): vol.All(vol.Coerce(int), vol.Range(min=16, max=2048)),
            vol.Optional(
                CONF_DEFAULT_ALIGN,
                default=opts.get(CONF_DEFAULT_ALIGN, data.get(CONF_DEFAULT_ALIGN, DEFAULT_ALIGN)),
            ): vol.In(["left", "center", "right"]),
            vol.Optional(CONF_DEFAULT_CUT, default=current_cut): vol.In(cut_choices),
            vol.Optional(CONF_RELIABILITY_PROFILE, default=current_reliability): vol.In(
                reliability_choices
            ),
            vol.Optional(CONF_IMPL, default=current_impl): vol.In(IMPL_CHOICE_LABELS),
            vol.Optional(
                CONF_STATUS_INTERVAL,
                default=opts.get(
                    CONF_STATUS_INTERVAL,
                    DEFAULT_STATUS_INTERVAL_SERIAL
                    if connection_type == CONNECTION_TYPE_SERIAL
                    else 0,
                ),
            ): int,
            vol.Optional(
                CONF_ALLOW_LOCAL_IMAGE_URLS,
                default=opts.get(CONF_ALLOW_LOCAL_IMAGE_URLS, DEFAULT_ALLOW_LOCAL_IMAGE_URLS),
            ): bool,
            # Paper-waste guard for image prints. Default keeps the
            # historical 8192-row cap; bounds live in security.py.
            vol.Optional(
                CONF_MAX_IMAGE_HEIGHT,
                default=opts.get(CONF_MAX_IMAGE_HEIGHT, DEFAULT_MAX_PROCESSED_HEIGHT),
            ): vol.All(
                vol.Coerce(int),
                vol.Range(min=MAX_PROCESSED_HEIGHT_MIN, max=MAX_PROCESSED_HEIGHT_LIMIT),
            ),
        }
        if connection_type not in (CONNECTION_TYPE_USB, CONNECTION_TYPE_SERIAL):
            schema_fields[vol.Optional(CONF_KEEPALIVE, default=opts.get(CONF_KEEPALIVE, False))] = (
                bool
            )
        if connection_type == CONNECTION_TYPE_NETWORK:
            schema_fields[
                vol.Optional(CONF_HOLD_CONNECTION, default=opts.get(CONF_HOLD_CONNECTION, True))
            ] = bool
        if connection_type == CONNECTION_TYPE_SERIAL:
            schema_fields[
                vol.Optional(
                    CONF_SERIAL_WRITE_CHUNK_SIZE,
                    default=opts.get(CONF_SERIAL_WRITE_CHUNK_SIZE, DEFAULT_SERIAL_WRITE_CHUNK_SIZE),
                )
            ] = vol.All(vol.Coerce(int), vol.Range(min=0, max=4096))
            schema_fields[
                vol.Optional(
                    CONF_SERIAL_WRITE_CHUNK_DELAY_MS,
                    default=opts.get(
                        CONF_SERIAL_WRITE_CHUNK_DELAY_MS, DEFAULT_SERIAL_WRITE_CHUNK_DELAY_MS
                    ),
                )
            ] = vol.All(vol.Coerce(int), vol.Range(min=0, max=1000))
        return vol.Schema(schema_fields)

    async def async_step_custom_profile(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle custom profile name entry in options flow.

        Args:
            user_input: User provided profile name

        Returns:
            FlowResult for next step or entry creation
        """
        errors: dict[str, str] = {}

        if user_input is not None:
            custom_profile = user_input.get("custom_profile", "").strip()
            _LOGGER.debug("Options: Custom profile entered: %s", custom_profile)

            resolved = await self.hass.async_add_executor_job(resolve_profile_name, custom_profile)
            if not resolved:
                _LOGGER.warning("Invalid profile name: %s", custom_profile)
                errors["base"] = "invalid_profile"
            else:
                data = dict(self._pending_data)
                data[CONF_PROFILE] = resolved

                # Check if codepage or line width also need custom entry
                if data.get(CONF_CODEPAGE) == OPTION_CUSTOM:
                    self._pending_data = data
                    return await self.async_step_custom_codepage()

                if data.get(CONF_LINE_WIDTH) == OPTION_CUSTOM:
                    self._pending_data = data
                    return await self.async_step_custom_line_width()

                return self.async_create_entry(title="Options", data=data)

        data_schema = vol.Schema(
            {
                vol.Required("custom_profile"): str,
            }
        )

        return self.async_show_form(
            step_id="custom_profile",
            data_schema=data_schema,
            errors=errors,
        )

    async def async_step_custom_codepage(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle custom codepage entry in options flow.

        Args:
            user_input: User provided codepage

        Returns:
            FlowResult for next step or entry creation
        """
        errors: dict[str, str] = {}

        if user_input is not None:
            custom_codepage = user_input.get("custom_codepage", "").strip()
            _LOGGER.debug("Options: Custom codepage entered: %s", custom_codepage)

            # Validate the codepage
            profile = self._pending_data.get(CONF_PROFILE)
            is_valid = await self.hass.async_add_executor_job(
                is_valid_codepage_for_profile, custom_codepage, profile
            )
            if not custom_codepage or not is_valid:
                _LOGGER.warning("Invalid codepage: %s", custom_codepage)
                errors["base"] = "invalid_codepage"
            else:
                data = dict(self._pending_data)
                data[CONF_CODEPAGE] = custom_codepage

                # Check if line width also needs custom entry
                if data.get(CONF_LINE_WIDTH) == OPTION_CUSTOM:
                    self._pending_data = data
                    return await self.async_step_custom_line_width()

                return self.async_create_entry(title="Options", data=data)

        data_schema = vol.Schema(
            {
                vol.Required("custom_codepage"): str,
            }
        )

        return self.async_show_form(
            step_id="custom_codepage",
            data_schema=data_schema,
            errors=errors,
        )

    async def async_step_custom_line_width(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle custom line width entry in options flow.

        Args:
            user_input: User provided line width

        Returns:
            FlowResult for entry creation
        """
        errors: dict[str, str] = {}

        if user_input is not None:
            custom_width = user_input.get("custom_line_width")
            _LOGGER.debug("Options: Custom line width entered: %s", custom_width)

            width_int, err_code = validate_custom_line_width(custom_width)
            if err_code:
                errors["base"] = err_code

            if not errors and width_int is not None:
                data = dict(self._pending_data)
                data[CONF_LINE_WIDTH] = width_int

                return self.async_create_entry(title="Options", data=data)

        data_schema = vol.Schema(
            {
                vol.Required("custom_line_width", default=DEFAULT_LINE_WIDTH): int,
            }
        )

        return self.async_show_form(
            step_id="custom_line_width",
            data_schema=data_schema,
            errors=errors,
        )
