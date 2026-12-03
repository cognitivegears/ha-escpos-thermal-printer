"""Drawer-kick sense input (pin 3): coordinator + setup helpers.

One coordinator per entry, created only when the sense input is enabled on
a transport that can read status. It polls on a fixed interval (HA's
appropriate-polling rule: the interval is not user-configurable). Users
who want a faster reading can call ``homeassistant.update_entity``.

Lifecycle: the coordinator is bound to the config entry, so HA calls its
``async_shutdown`` on unload; its refresh timer only runs while an entity
listens. Each refresh is one bounded query (see
``EscposPrinterAdapterBase.get_drawer_pin_high``); a refresh never
overlaps another.
"""

from __future__ import annotations

from datetime import timedelta
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .capabilities.drawer_sense import resolve_drawer_sense_method
from .const import (
    CONF_CONNECTION_TYPE,
    CONF_DRAWER_SENSE,
    CONF_PROFILE,
    CONNECTION_TYPE_NETWORK,
    DOMAIN,
    DRAWER_SENSE_MODES,
    DRAWER_SENSE_OFF,
    DRAWER_SENSE_PUSH,
)
from .printer.asb_connection import AsbConnection, AsbStatus

if TYPE_CHECKING:
    from . import EscposConfigEntry

_LOGGER = logging.getLogger(__name__)

# Fast enough for a door contact, slow enough to be a negligible load: one
# short connection + one 3-byte query. Not user-configurable (see above).
DRAWER_SENSE_POLL_INTERVAL = timedelta(seconds=5)

# Transports where the sense input is offered. Network only until the USB
# probe test passes (see the geek-port findings doc checklist); Bluetooth /
# serial transports here are write-only.
DRAWER_SENSE_TRANSPORTS = frozenset({CONNECTION_TYPE_NETWORK})


def drawer_sense_mode(entry: EscposConfigEntry) -> str:
    """The user's sense-input mode, ``off`` if unset/unknown."""
    mode = entry.options.get(CONF_DRAWER_SENSE, DRAWER_SENSE_OFF)
    return mode if mode in DRAWER_SENSE_MODES else DRAWER_SENSE_OFF


def drawer_sense_supported(entry: EscposConfigEntry) -> bool:
    """Whether this entry's transport can read the sense pin."""
    return entry.data.get(CONF_CONNECTION_TYPE, CONNECTION_TYPE_NETWORK) in DRAWER_SENSE_TRANSPORTS


def drawer_sense_method(entry: EscposConfigEntry) -> str | None:
    """Resolved method (poll / push) for an enabled, supported sense input."""
    mode = drawer_sense_mode(entry)
    if mode == DRAWER_SENSE_OFF or not drawer_sense_supported(entry):
        return None
    profile = entry.options.get(CONF_PROFILE, entry.data.get(CONF_PROFILE))
    return resolve_drawer_sense_method(mode, profile)


def drawer_sense_uses_push(entry: EscposConfigEntry) -> bool:
    """Push mode owns the printer connection; keepalive must stay off."""
    return drawer_sense_method(entry) == DRAWER_SENSE_PUSH


class DrawerSenseCoordinator(DataUpdateCoordinator[bool]):
    """Drawer-kick pin 3. Data is True when the pin reads HIGH.

    Poll mode refreshes on a fixed interval. Push mode never schedules a
    refresh: the ASB connection feeds readings in through
    :meth:`async_push_status` and link loss through :meth:`async_link_down`.
    A manual refresh (``homeassistant.update_entity``) queries over the
    push link while it is up.
    """

    def __init__(
        self, hass: HomeAssistant, entry: EscposConfigEntry, adapter: Any, method: str
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} drawer sense {entry.title}",
            update_interval=None if method == DRAWER_SENSE_PUSH else DRAWER_SENSE_POLL_INTERVAL,
            # Only write state when the level actually changes.
            always_update=False,
        )
        self._adapter = adapter
        self.method = method

    async def _async_update_data(self) -> bool:
        if self.method == DRAWER_SENSE_PUSH and not self._adapter._push_active():
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="drawer_sense_no_reply",
            )
        level = await self._adapter.get_drawer_pin_high(self.hass)
        if level is None:
            # Coordinator logs the first failure and the recovery once each
            # (log-when-unavailable) and marks the entity unavailable.
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="drawer_sense_no_reply",
            )
        return bool(level)

    @callback
    def async_push_status(self, status: AsbStatus) -> None:
        """A pushed ASB block or health reply arrived (event loop)."""
        self._adapter._last_drawer_pin_high = status.pin3_high
        if self.last_update_success and self.data == status.pin3_high:
            return  # duplicate (the Rongta sends every block twice)
        self.async_set_updated_data(status.pin3_high)

    @callback
    def async_link_down(self, up: bool) -> None:
        """Link state changed; down makes the entity unavailable.

        Not ``async_set_update_error``: that logs every drop at ERROR,
        while AsbConnection already logs up/down once per sustained
        transition at INFO (log-when-unavailable).
        """
        if up or not self.last_update_success:
            return
        self._adapter._last_drawer_pin_high = None
        self.last_update_success = False
        self.async_update_listeners()


def async_setup_drawer_sense(
    hass: HomeAssistant, entry: EscposConfigEntry, adapter: Any
) -> DrawerSenseCoordinator | None:
    """Build the coordinator (and, for push, the ASB connection) if enabled.

    Everything long-running is an entry background task, so HA cancels it
    on unload / reload / shutdown, and none of it can delay or fail entry
    setup when the printer is off at boot.
    """
    method = drawer_sense_method(entry)
    if method is None:
        if drawer_sense_mode(entry) != DRAWER_SENSE_OFF:
            _LOGGER.debug(
                "Drawer sense enabled for %s but its transport cannot read status; ignoring",
                entry.entry_id,
            )
        return None
    coordinator = DrawerSenseCoordinator(hass, entry, adapter, method)
    if method == DRAWER_SENSE_PUSH and hasattr(adapter, "attach_asb"):
        config = adapter.config
        connection = AsbConnection(
            config.host,
            config.port,
            on_status=coordinator.async_push_status,
            on_connected=coordinator.async_link_down,
            # Never interleave a health query with a print's data stream.
            can_probe=lambda: not adapter._lock.locked(),
            connect_timeout=min(float(config.timeout), 5.0),
        )
        adapter.attach_asb(connection, hass)
        entry.async_on_unload(adapter.detach_asb)
        entry.async_create_background_task(
            hass, connection.run(), f"{DOMAIN} status push {entry.title}"
        )
        return coordinator
    entry.async_create_background_task(
        hass, coordinator.async_refresh(), f"{DOMAIN} drawer sense first refresh"
    )
    return coordinator
