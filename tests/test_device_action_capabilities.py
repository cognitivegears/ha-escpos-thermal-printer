"""Tests for device_action/capabilities.py (registration + capability schemas)."""

from __future__ import annotations

from typing import Any

from homeassistant.const import CONF_DEVICE_ID, CONF_DOMAIN, CONF_TYPE
import probatio as vol
import pytest

from custom_components.escpos_printer.const import DOMAIN
from custom_components.escpos_printer.device_action.capabilities import (
    async_get_action_capabilities,
    async_get_actions,
)
from custom_components.escpos_printer.device_action.constants import (
    ACTION_BEEP,
    ACTION_CUT,
    ACTION_FEED,
    ACTION_OPEN_CASH_DRAWER,
    ACTION_PRINT_BARCODE,
    ACTION_PRINT_IMAGE,
    ACTION_PRINT_QR,
    ACTION_PRINT_TEXT,
    ACTION_PRINT_TEXT_UTF8,
    ACTION_TYPES,
)


async def _make_device(hass: Any, identifiers: set[tuple[str, str]]) -> str:
    """Register a device with the given identifiers and return its id."""
    from homeassistant.helpers import device_registry as dr
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    entry = MockConfigEntry(domain=DOMAIN, data={}, unique_id=str(identifiers))
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers=identifiers,
    )
    return device.id


async def _setup_device_with_profile(hass: Any, profile: str) -> str:
    """Set up a real config entry (with runtime_data) pinned to ``profile``."""
    from unittest.mock import patch

    from homeassistant.const import CONF_HOST, CONF_PORT
    from homeassistant.helpers import device_registry as dr
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.escpos_printer.const import CONF_PROFILE

    entry = MockConfigEntry(
        domain=DOMAIN,
        title=f"profile-{profile}",
        data={CONF_HOST: "1.2.3.4", CONF_PORT: 9100, CONF_PROFILE: profile},
        unique_id=f"1.2.3.4:9100:{profile}",
    )
    entry.add_to_hass(hass)
    with patch("escpos.printer.Network"):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    device_registry = dr.async_get(hass)
    device = next(
        iter(dr.async_entries_for_config_entry(device_registry, entry.entry_id)),
        None,
    )
    assert device is not None, "Expected a device entry for the printer"
    return device.id


async def test_async_get_actions_returns_eight_for_our_device(hass: Any) -> None:
    """A device with our DOMAIN identifier exposes exactly the 8 action types."""
    device_id = await _make_device(hass, {(DOMAIN, "1.2.3.4:9100")})

    actions = await async_get_actions(hass, device_id)

    assert len(actions) == len(ACTION_TYPES)
    assert {a[CONF_TYPE] for a in actions} == ACTION_TYPES
    for action in actions:
        assert action[CONF_DOMAIN] == DOMAIN
        assert action[CONF_DEVICE_ID] == device_id


async def test_async_get_actions_empty_for_foreign_device(hass: Any) -> None:
    """A device not owned by our domain returns no actions."""
    device_id = await _make_device(hass, {("some_other_domain", "abc")})

    actions = await async_get_actions(hass, device_id)

    assert actions == []


async def test_async_get_actions_empty_for_missing_device(hass: Any) -> None:
    """A device id with no registry entry returns no actions (no crash)."""
    actions = await async_get_actions(hass, "device_that_does_not_exist")
    assert actions == []


@pytest.mark.parametrize(
    ("action_type", "required_keys"),
    [
        (ACTION_PRINT_TEXT_UTF8, {"text"}),
        (ACTION_PRINT_TEXT, {"text"}),
        (ACTION_PRINT_QR, {"data"}),
        (ACTION_PRINT_IMAGE, {"image"}),
        (ACTION_PRINT_BARCODE, {"code", "bc"}),
        (ACTION_FEED, {"lines"}),
        (ACTION_CUT, {"mode"}),
        (ACTION_BEEP, set()),
        (ACTION_OPEN_CASH_DRAWER, set()),
    ],
)
async def test_capabilities_schema_per_action_type(
    hass: Any, action_type: str, required_keys: set[str]
) -> None:
    """Each action type returns an extra_fields schema with the right required keys."""
    caps = await async_get_action_capabilities(
        hass, {CONF_TYPE: action_type, CONF_DEVICE_ID: "x", CONF_DOMAIN: DOMAIN}
    )

    assert "extra_fields" in caps
    schema = caps["extra_fields"]
    assert isinstance(schema, vol.Schema)

    actual_required = {
        marker.schema for marker in schema.schema if isinstance(marker, vol.Required)
    }
    assert actual_required == required_keys


async def test_capabilities_unknown_action_returns_empty(hass: Any) -> None:
    """Unknown action types fall back to an empty dict rather than KeyError."""
    caps = await async_get_action_capabilities(
        hass, {CONF_TYPE: "not_a_real_action", CONF_DEVICE_ID: "x", CONF_DOMAIN: DOMAIN}
    )
    assert caps == {}


async def test_capabilities_print_barcode_rejects_unknown_bc_value(hass: Any) -> None:
    """The print_barcode bc field validates against the allowed set (regression guard)."""
    caps = await async_get_action_capabilities(
        hass, {CONF_TYPE: ACTION_PRINT_BARCODE, CONF_DEVICE_ID: "x", CONF_DOMAIN: DOMAIN}
    )
    schema = caps["extra_fields"]
    with pytest.raises(vol.Invalid):
        schema({"code": "12345", "bc": "NOT_A_BARCODE_TYPE"})
    # And a valid one passes.
    schema({"code": "12345", "bc": "CODE128"})


async def test_capabilities_cut_action_mode_gated_by_profile(hass: Any) -> None:
    """A profile without paperFullCut must not offer "full" as a cut mode."""
    device_id = await _setup_device_with_profile(hass, "TM-U220B")  # partial only, no full

    caps = await async_get_action_capabilities(
        hass, {CONF_TYPE: ACTION_CUT, CONF_DEVICE_ID: device_id, CONF_DOMAIN: DOMAIN}
    )
    schema = caps["extra_fields"]

    schema({"mode": "partial"})
    with pytest.raises(vol.Invalid):
        schema({"mode": "full"})


async def test_capabilities_cut_action_falls_back_when_profile_has_no_cutter(
    hass: Any,
) -> None:
    """A profile with neither paperPartCut nor paperFullCut still offers a usable schema."""
    device_id = await _setup_device_with_profile(hass, "TM-U220")  # no cutter at all

    caps = await async_get_action_capabilities(
        hass, {CONF_TYPE: ACTION_CUT, CONF_DEVICE_ID: device_id, CONF_DOMAIN: DOMAIN}
    )
    schema = caps["extra_fields"]

    # Falls back to "partial" rather than an empty (unsatisfiable) choice set.
    schema({"mode": "partial"})
    with pytest.raises(vol.Invalid):
        schema({"mode": "full"})


async def test_capabilities_print_text_cut_field_gated_by_profile(hass: Any) -> None:
    """The optional ``cut`` field on print actions is capped by the profile too."""
    device_id = await _setup_device_with_profile(hass, "TM-U220B")  # partial only, no full

    caps = await async_get_action_capabilities(
        hass, {CONF_TYPE: ACTION_PRINT_TEXT, CONF_DEVICE_ID: device_id, CONF_DOMAIN: DOMAIN}
    )
    schema = caps["extra_fields"]

    schema({"text": "hi", "cut": "none"})
    schema({"text": "hi", "cut": "partial"})
    with pytest.raises(vol.Invalid):
        schema({"text": "hi", "cut": "full"})


async def test_capabilities_cut_mode_unrestricted_when_entry_has_no_runtime_data(
    hass: Any,
) -> None:
    """A device whose entry was added but never set up (no runtime_data) falls
    back to the unrestricted default instead of raising.
    """
    device_id = await _make_device(hass, {(DOMAIN, "1.2.3.4:9100")})

    caps = await async_get_action_capabilities(
        hass, {CONF_TYPE: ACTION_CUT, CONF_DEVICE_ID: device_id, CONF_DOMAIN: DOMAIN}
    )
    schema = caps["extra_fields"]

    schema({"mode": "partial"})
    schema({"mode": "full"})


async def test_capabilities_cut_mode_unrestricted_for_unknown_device(hass: Any) -> None:
    """An unresolvable device_id falls back to the unrestricted default (no crash)."""
    caps = await async_get_action_capabilities(
        hass, {CONF_TYPE: ACTION_CUT, CONF_DEVICE_ID: "does_not_exist", CONF_DOMAIN: DOMAIN}
    )
    schema = caps["extra_fields"]

    schema({"mode": "partial"})
    schema({"mode": "full"})
