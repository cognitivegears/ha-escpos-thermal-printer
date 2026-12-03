"""Push mode end to end: HA entry + fake printer over a real loopback socket."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock, patch

from homeassistant.const import CONF_HOST, CONF_PORT, STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.escpos_printer.const import (
    CONF_DRAWER_SENSE,
    CONF_KEEPALIVE,
    CONF_PROFILE,
    DOMAIN,
)
from custom_components.escpos_printer.printer.asb_printer import make_asb_printer
from tests.asb_fake_printer import EPSON_PIN_HIGH, EPSON_PIN_LOW, FakePrinter

pytestmark = pytest.mark.usefixtures("socket_enabled")


@pytest.fixture
async def printer() -> Any:
    fake = await FakePrinter().start()
    yield fake
    await fake.stop()


async def _until(predicate: Callable[[], bool], timeout: float = 3.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.02)


async def _setup(hass: Any, port: int, options: dict[str, Any]) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: "127.0.0.1", CONF_PORT: port},
        options=options,
        title="Printer",
    )
    entry.add_to_hass(hass)
    with patch("escpos.printer.Network", return_value=MagicMock()):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


def _entity_id(hass: Any, entry: MockConfigEntry) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(
        "binary_sensor", DOMAIN, f"{entry.entry_id}_drawer_sense"
    )
    assert entity_id is not None
    return entity_id


def _state(hass: Any, entity_id: str) -> str | None:
    st = hass.states.get(entity_id)
    return None if st is None else st.state


async def test_auto_on_tm_t20ii_uses_push_and_updates_instantly(
    hass: Any, printer: FakePrinter
) -> None:
    entry = await _setup(hass, printer.port, {CONF_DRAWER_SENSE: "auto", CONF_PROFILE: "TM-T20II"})
    try:
        assert entry.runtime_data.drawer_sense.method == "push"
        assert entry.runtime_data.drawer_sense.update_interval is None  # no polling
        entity_id = _entity_id(hass, entry)
        await _until(lambda: _state(hass, entity_id) == STATE_ON)  # 0x16 health reply

        await printer.push(EPSON_PIN_LOW)
        await _until(lambda: _state(hass, entity_id) == STATE_OFF)
        await printer.push(EPSON_PIN_HIGH)
        await _until(lambda: _state(hass, entity_id) == STATE_ON)
        assert printer.connections == 1, printer.received
    finally:
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_duplicate_blocks_write_state_once(hass: Any, printer: FakePrinter) -> None:
    entry = await _setup(hass, printer.port, {CONF_DRAWER_SENSE: "push"})
    try:
        entity_id = _entity_id(hass, entry)
        await _until(lambda: _state(hass, entity_id) == STATE_ON)
        changes: list[Any] = []
        unsub = hass.bus.async_listen("state_changed", changes.append)
        await printer.push(EPSON_PIN_LOW + EPSON_PIN_LOW)  # Rongta-style double
        await _until(lambda: _state(hass, entity_id) == STATE_OFF)
        await asyncio.sleep(0.1)
        await hass.async_block_till_done()
        unsub()
        assert len([c for c in changes if c.data["entity_id"] == entity_id]) == 1
    finally:
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_print_uses_the_push_connection(hass: Any, printer: FakePrinter) -> None:
    entry = await _setup(hass, printer.port, {CONF_DRAWER_SENSE: "push"})
    try:
        await _until(entry.runtime_data.adapter._push_active)
        await hass.services.async_call(
            DOMAIN, "open_cash_drawer", {"broadcast": True}, blocking=True
        )
        await _until(lambda: b"\x1bp\x00\x32\x32" in printer.all_bytes())
        assert printer.connections == 1  # no second connection opened
    finally:
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_print_falls_back_when_push_link_is_down(hass: Any) -> None:
    fake = await FakePrinter().start()
    entry = await _setup(hass, fake.port, {CONF_DRAWER_SENSE: "push"})
    try:
        adapter = entry.runtime_data.adapter
        await _until(adapter._push_active)
        await fake.stop()  # printer gone; push link drops and backs off
        await _until(lambda: not adapter._push_active())
        network = MagicMock()
        with patch("escpos.printer.Network", return_value=network):
            await hass.services.async_call(
                DOMAIN, "open_cash_drawer", {"broadcast": True}, blocking=True
            )
        network._raw.assert_called_once_with(b"\x1bp\x00\x32\x32")
    finally:
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_link_loss_makes_entity_unavailable_then_recovers(
    hass: Any, printer: FakePrinter
) -> None:
    entry = await _setup(hass, printer.port, {CONF_DRAWER_SENSE: "push"})
    try:
        entity_id = _entity_id(hass, entry)
        await _until(lambda: _state(hass, entity_id) == STATE_ON)
        printer.writers[-1].close()  # printer drops the connection
        await _until(lambda: _state(hass, entity_id) == STATE_UNAVAILABLE)
        await _until(lambda: _state(hass, entity_id) == STATE_ON, timeout=5)
        assert printer.connections == 2
    finally:
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_unload_closes_push_connection(hass: Any, printer: FakePrinter) -> None:
    entry = await _setup(hass, printer.port, {CONF_DRAWER_SENSE: "push"})
    adapter = entry.runtime_data.adapter
    await _until(adapter._push_active)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    await asyncio.wait_for(printer.closed.wait(), 3)
    assert adapter._asb is None


async def test_push_forces_keepalive_off(hass: Any, printer: FakePrinter) -> None:
    entry = await _setup(hass, printer.port, {CONF_DRAWER_SENSE: "push", CONF_KEEPALIVE: True})
    try:
        # A python-escpos keepalive socket would be a second connection.
        assert entry.runtime_data.adapter._keepalive is False
    finally:
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_poll_mode_never_opens_a_push_connection(hass: Any, printer: FakePrinter) -> None:
    entry = await _setup(hass, printer.port, {CONF_DRAWER_SENSE: "auto", CONF_PROFILE: "RP820"})
    try:
        assert entry.runtime_data.drawer_sense.method == "poll"
        assert entry.runtime_data.adapter._asb is None
    finally:
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_stream_printer_refuses_event_loop_use(hass: Any) -> None:
    conn = MagicMock()
    printer = make_asb_printer(conn, hass.loop, profile=None, write_timeout=1, query_timeout=1)
    with pytest.raises(RuntimeError, match="event loop"):
        printer._raw(b"x")
