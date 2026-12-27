"""Cash drawer / drawer-kick pulse: adapter bytes, service, button, device action."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.const import CONF_DEVICE_ID, CONF_HOST, CONF_PORT, CONF_TYPE
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
import probatio as vol
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.escpos_printer.const import DOMAIN
from custom_components.escpos_printer.device_action import async_call_action_from_config
from custom_components.escpos_printer.printer.config import NetworkPrinterConfig
from custom_components.escpos_printer.printer.factory import create_printer_adapter
from custom_components.escpos_printer.services.schemas import OPEN_CASH_DRAWER_SCHEMA


def _make_adapter() -> Any:
    return create_printer_adapter(NetworkPrinterConfig(host="1.2.3.4", port=9100))


async def _setup_entry(hass: Any) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="1.2.3.4:9100",
        data={CONF_HOST: "1.2.3.4", CONF_PORT: 9100},
        unique_id="1.2.3.4:9100",
    )
    entry.add_to_hass(hass)
    with patch("escpos.printer.Network", return_value=MagicMock()):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


# ---------------------------------------------------------------------------
# Adapter: exact bytes on the wire
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        # python-escpos cashdraw(2) default: 100 ms
        ({}, b"\x1bp\x00\x32\x32"),
        ({"pin": 5}, b"\x1bp\x01\x32\x32"),
        ({"pin": 2, "pulse_ms": 500}, b"\x1bp\x00\xfa\xfa"),
        ({"pin": 5, "pulse_ms": 510}, b"\x1bp\x01\xff\xff"),
        # 2 ms resolution: odd values round down, never to zero
        ({"pin": 2, "pulse_ms": 3}, b"\x1bp\x00\x01\x01"),
        ({"pin": 2, "pulse_ms": 2}, b"\x1bp\x00\x01\x01"),
    ],
)
async def test_open_cash_drawer_sends_esc_p(hass: Any, kwargs: dict, expected: bytes) -> None:
    await _setup_entry(hass)
    fake = MagicMock()
    with patch("escpos.printer.Network", return_value=fake):
        await _make_adapter().open_cash_drawer(hass, **kwargs)
    fake._raw.assert_called_once_with(expected)


async def test_open_cash_drawer_sends_nothing_else(hass: Any) -> None:
    """No ESC @ or other mode changes: only the pulse command is written."""
    await _setup_entry(hass)
    fake = MagicMock()
    with patch("escpos.printer.Network", return_value=fake):
        await _make_adapter().open_cash_drawer(hass)
    assert fake._raw.call_count == 1
    fake.hw.assert_not_called()
    fake.text.assert_not_called()


@pytest.mark.parametrize("pin", [0, 1, 3, 4, 6, "x", None])
async def test_open_cash_drawer_rejects_bad_pin(hass: Any, pin: Any) -> None:
    await _setup_entry(hass)
    fake = MagicMock()
    with patch("escpos.printer.Network", return_value=fake):
        with pytest.raises(ServiceValidationError):
            await _make_adapter().open_cash_drawer(hass, pin=pin)
    fake._raw.assert_not_called()


@pytest.mark.parametrize("pulse_ms", [0, 1, 511, 10_000, -5])
async def test_open_cash_drawer_rejects_bad_pulse(hass: Any, pulse_ms: int) -> None:
    await _setup_entry(hass)
    fake = MagicMock()
    with patch("escpos.printer.Network", return_value=fake):
        with pytest.raises(ServiceValidationError):
            await _make_adapter().open_cash_drawer(hass, pulse_ms=pulse_ms)
    fake._raw.assert_not_called()


async def test_open_cash_drawer_marks_online_without_stamping_last_print(hass: Any) -> None:
    await _setup_entry(hass)
    with patch("escpos.printer.Network", return_value=MagicMock()):
        adapter = _make_adapter()
        await adapter.open_cash_drawer(hass)
    assert adapter.get_status() is True
    assert adapter._last_print is None


async def test_open_cash_drawer_transport_error_marks_offline(hass: Any) -> None:
    await _setup_entry(hass)
    fake = MagicMock()
    fake._raw = MagicMock(side_effect=OSError("socket closed"))
    with patch("escpos.printer.Network", return_value=fake):
        adapter = _make_adapter()
        with pytest.raises(OSError, match="socket closed"):
            await adapter.open_cash_drawer(hass)
    assert adapter.get_status() is False


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


def test_schema_defaults_pin_to_2() -> None:
    assert OPEN_CASH_DRAWER_SCHEMA({"broadcast": True})["pin"] == 2


def test_schema_coerces_string_pin_from_select_selector() -> None:
    # services.yaml offers "2" / "5" as select options (strings).
    assert OPEN_CASH_DRAWER_SCHEMA({"broadcast": True, "pin": "5"})["pin"] == 5


@pytest.mark.parametrize("data", [{"pin": 3}, {"pulse_ms": 1}, {"pulse_ms": 511}])
def test_schema_rejects_out_of_range(data: dict) -> None:
    with pytest.raises(vol.Invalid):
        OPEN_CASH_DRAWER_SCHEMA({"broadcast": True, **data})


@pytest.mark.parametrize("data", [{}, {"broadcast": False}, {"entity_id": []}, {"pin": 5}])
async def test_service_without_a_target_pulses_nothing(hass: Any, data: dict) -> None:
    """The "no target means every printer" fallback must not open a door."""
    entry = await _setup_entry(hass)
    adapter = entry.runtime_data.adapter
    with patch.object(adapter, "open_cash_drawer", new=AsyncMock()) as spy:
        with pytest.raises(vol.Invalid, match="select a target"):
            await hass.services.async_call(DOMAIN, "open_cash_drawer", data, blocking=True)
    spy.assert_not_awaited()


async def test_service_accepts_a_device_target(hass: Any) -> None:
    entry = await _setup_entry(hass)
    device = next(iter(dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)))
    adapter = entry.runtime_data.adapter
    with patch.object(adapter, "open_cash_drawer", new=AsyncMock()) as spy:
        await hass.services.async_call(
            DOMAIN, "open_cash_drawer", {"device_id": device.id}, blocking=True
        )
    spy.assert_awaited_once_with(hass, pin=2, pulse_ms=100)


async def test_service_reaches_adapter_with_defaults(hass: Any) -> None:
    entry = await _setup_entry(hass)
    adapter = entry.runtime_data.adapter
    with patch.object(adapter, "open_cash_drawer", new=AsyncMock()) as spy:
        await hass.services.async_call(
            DOMAIN, "open_cash_drawer", {"broadcast": True}, blocking=True
        )
    spy.assert_awaited_once_with(hass, pin=2, pulse_ms=100)


async def test_service_passes_pin_and_pulse(hass: Any) -> None:
    entry = await _setup_entry(hass)
    adapter = entry.runtime_data.adapter
    with patch.object(adapter, "open_cash_drawer", new=AsyncMock()) as spy:
        await hass.services.async_call(
            DOMAIN,
            "open_cash_drawer",
            {"broadcast": True, "pin": 5, "pulse_ms": 250},
            blocking=True,
        )
    spy.assert_awaited_once_with(hass, pin=5, pulse_ms=250)


# ---------------------------------------------------------------------------
# Button
# ---------------------------------------------------------------------------


@pytest.fixture
def _enable_button_platform(monkeypatch: Any) -> None:
    import custom_components.escpos_printer.__init__ as cc_init

    monkeypatch.setattr(cc_init, "PLATFORMS", ["notify", "button"], raising=False)


@pytest.mark.usefixtures("_enable_button_platform")
async def test_button_is_disabled_by_default(hass: Any) -> None:
    entry = await _setup_entry(hass)
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("button", DOMAIN, f"{entry.entry_id}_open_cash_drawer")
    assert entity_id is not None
    reg_entry = registry.async_get(entity_id)
    assert reg_entry is not None
    assert reg_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION


@pytest.mark.usefixtures("_enable_button_platform")
async def test_enabled_button_pulses_pin_2(hass: Any) -> None:
    entry = await _setup_entry(hass)
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("button", DOMAIN, f"{entry.entry_id}_open_cash_drawer")
    assert entity_id is not None
    registry.async_update_entity(entity_id, disabled_by=None)
    with patch("escpos.printer.Network", return_value=MagicMock()):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    entry.runtime_data.adapter.open_cash_drawer = AsyncMock()
    await hass.services.async_call("button", "press", {"entity_id": entity_id}, blocking=True)
    entry.runtime_data.adapter.open_cash_drawer.assert_awaited_once_with(hass)


# ---------------------------------------------------------------------------
# Device action
# ---------------------------------------------------------------------------


async def test_device_action_defaults(hass: Any) -> None:
    entry = await _setup_entry(hass)
    device = next(iter(dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)))
    adapter = entry.runtime_data.adapter
    with patch.object(adapter, "open_cash_drawer", new=AsyncMock()) as spy:
        await async_call_action_from_config(
            hass, {CONF_DEVICE_ID: device.id, CONF_TYPE: "open_cash_drawer"}, {}, None
        )
    spy.assert_awaited_once_with(hass, pin=2, pulse_ms=100)


async def test_device_action_pin_5(hass: Any) -> None:
    entry = await _setup_entry(hass)
    device = next(iter(dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)))
    adapter = entry.runtime_data.adapter
    with patch.object(adapter, "open_cash_drawer", new=AsyncMock()) as spy:
        await async_call_action_from_config(
            hass,
            {CONF_DEVICE_ID: device.id, CONF_TYPE: "open_cash_drawer", "pin": 5, "pulse_ms": 200},
            {},
            None,
        )
    spy.assert_awaited_once_with(hass, pin=5, pulse_ms=200)
