"""Drawer-kick sense input (pin 3): coordinator + setup helpers.

One coordinator per entry, created only when the sense input is enabled on
a transport that can read status. It polls on a fixed interval (HA's
appropriate-polling rule: the interval is not user-configurable). Users
who want a faster reading can call ``homeassistant.update_entity``.

Lifecycle: the coordinator is bound to the config entry, so HA calls its
``async_shutdown`` on unload; its refresh timer only runs while an entity
listens. Each refresh is one bounded query (see
``NetworkPrinterAdapter.get_drawer_pin_high``); a refresh never
overlaps another.
"""

from __future__ import annotations

from datetime import timedelta
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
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
)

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


def drawer_sense_enabled(entry: EscposConfigEntry) -> bool:
    """Whether this entry has a working sense input.

    Keepalive must stay off then: it would hold the printer's connection, and
    the pin is never read over a print's connection.
    """
    return drawer_sense_mode(entry) != DRAWER_SENSE_OFF and drawer_sense_supported(entry)


class DrawerSenseCoordinator(DataUpdateCoordinator[bool]):
    """Polls drawer-kick pin 3. Data is True when the pin reads HIGH."""

    def __init__(self, hass: HomeAssistant, entry: EscposConfigEntry, adapter: Any) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} drawer sense {entry.title}",
            update_interval=DRAWER_SENSE_POLL_INTERVAL,
            # Only write state when the level actually changes.
            always_update=False,
        )
        self._adapter = adapter
        profile = entry.options.get(CONF_PROFILE, entry.data.get(CONF_PROFILE))
        self.method = resolve_drawer_sense_method(drawer_sense_mode(entry), profile)

    async def _async_update_data(self) -> bool:
        level = await self._adapter.get_drawer_pin_high(self.hass)
        if level is None:
            # Coordinator logs the first failure and the recovery once each
            # (log-when-unavailable) and marks the entity unavailable.
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="drawer_sense_no_reply",
            )
        return bool(level)


def async_setup_drawer_sense(
    hass: HomeAssistant, entry: EscposConfigEntry, adapter: Any
) -> DrawerSenseCoordinator | None:
    """Build the coordinator if the sense input is enabled and supported.

    The first reading runs as an entry background task: bounded by the
    connect timeout, cancelled by HA on unload, and unable to delay or
    fail entry setup when the printer is off at boot.
    """
    if drawer_sense_mode(entry) == DRAWER_SENSE_OFF:
        return None
    if not drawer_sense_supported(entry):
        _LOGGER.debug(
            "Drawer sense enabled for %s but its transport cannot read status; ignoring",
            entry.entry_id,
        )
        return None
    coordinator = DrawerSenseCoordinator(hass, entry, adapter)
    entry.async_create_background_task(
        hass, coordinator.async_refresh(), f"{DOMAIN} drawer sense first refresh"
    )
    return coordinator
