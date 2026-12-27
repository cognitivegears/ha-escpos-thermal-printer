"""Push mode end to end: HA entry + fake printer over a real loopback socket."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import socket
import sys
from typing import Any
from unittest.mock import MagicMock, patch

from escpos.escpos import Escpos
from escpos.printer import Network
from homeassistant.const import (
    CONF_HOST,
    CONF_PORT,
    CONF_TIMEOUT,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
)
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.escpos_printer.const import (
    CONF_DRAWER_SENSE,
    CONF_KEEPALIVE,
    CONF_PROFILE,
    DOMAIN,
)
from custom_components.escpos_printer.printer import asb_connection, asb_printer, network_adapter
from custom_components.escpos_printer.printer.asb_connection import ASB_ENABLE
from custom_components.escpos_printer.printer.asb_printer import make_asb_printer
from tests.asb_fake_printer import EPSON_PIN_HIGH, EPSON_PIN_LOW, FakePrinter

# Captured before conftest swaps in a blocking stub.
_REAL_CREATE_CONNECTION = socket.create_connection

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
        await _until(lambda: entry.runtime_data.adapter._asb.connected)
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
        await _until(lambda: adapter._asb.connected)
        await fake.stop()  # printer gone; push link drops and backs off
        await _until(lambda: not adapter._asb.connected)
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
    await _until(lambda: adapter._asb.connected)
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
    printer = make_asb_printer(conn, hass.loop, profile=None)
    with pytest.raises(RuntimeError, match="event loop"):
        printer._raw(b"x")


@pytest.fixture
async def push(hass: Any, printer: FakePrinter, monkeypatch: Any) -> Any:
    """A real entry in push mode whose one-off connections are real too."""
    entry = await _setup(hass, printer.port, {CONF_DRAWER_SENSE: "push"})
    monkeypatch.setattr(socket, "create_connection", _REAL_CREATE_CONNECTION)
    monkeypatch.setattr(network_adapter, "_HOLD_SECONDS", 0.5)
    # Undo conftest's fake escpos: these tests look at the bytes sent.
    monkeypatch.setattr(network_adapter, "_get_network_printer", lambda: Network)
    monkeypatch.setattr(sys.modules["escpos.escpos"], "Escpos", Escpos)
    asb_printer._asb_printer_class.cache_clear()
    monkeypatch.setattr(asb_connection, "_BUSY_RETRY", 0.05)
    adapter = entry.runtime_data.adapter
    await _until(lambda: adapter._asb.connected and adapter._last_drawer_pin_high is not None)
    yield adapter
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_dead_link_is_replaced_before_the_job_is_sent(
    hass: Any, push: Any, printer: FakePrinter
) -> None:
    """A printer that lost power never closes the link; the job must not vanish.
    Its connection is then held, and push waits for that to close."""
    printer.reply = None
    await push.print_text(hass, text="hello\n")
    await _until(lambda: b"hello" in printer.all_bytes())
    assert printer.connections == 2
    assert push._held
    assert printer.open == 1  # never two at once
    printer.reply = 0x16
    await _until(lambda: push._asb.connected)
    assert not push._held
    assert printer.connections == 3
    assert printer.max_open == 1


async def test_setup_dialogs_get_the_printer_to_themselves(
    hass: Any, push: Any, printer: FakePrinter
) -> None:
    async with push.exclusive(hass):
        await _until(lambda: printer.open == 0)
        await asyncio.sleep(1.3)  # longer than the first reconnect delay
        assert printer.open == 0
    await _until(lambda: push._asb.connected)


async def test_each_job_starts_clean_and_turns_push_back_on(
    hass: Any, push: Any, printer: FakePrinter
) -> None:
    first = await push._push_printer(hass)
    second = await push._push_printer(hass)
    assert second is not first
    assert type(second) is type(first)  # caches keyed by class must not grow
    await push.reset(hass)
    await _until(
        lambda: printer.all_bytes().rfind(ASB_ENABLE) > printer.all_bytes().rfind(b"\x1b@") > 0
    )
    assert printer.connections == 1


async def test_failed_job_gets_a_new_connection(hass: Any, push: Any, printer: FakePrinter) -> None:
    async with push._lock:
        job, owned = await push._acquire_printer(hass)
        assert not owned
        await push._release_printer(hass, job, owned=owned, failed=True, notify_status=False)
    assert not push._asb.connected
    await _until(lambda: push._asb.connected)
    assert printer.connections == 2
    assert printer.max_open == 1


async def test_paper_and_cover_work_over_the_push_link(
    hass: Any, push: Any, printer: FakePrinter
) -> None:
    registry = er.async_get(hass)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    cover = registry.async_get_entity_id("binary_sensor", DOMAIN, f"{entry.entry_id}_cover_open")
    assert cover is not None
    assert _state(hass, cover) == STATE_OFF  # right after setup, not in 5 minutes
    push._last_status_query = None
    assert await push.get_paper_status(hass) == 2
    assert printer.connections == 1


async def test_lost_link_forgets_the_level(hass: Any, push: Any, printer: FakePrinter) -> None:
    """A manual refresh that finds the link dead must not bring it back later."""
    coordinator = hass.config_entries.async_entries(DOMAIN)[0].runtime_data.drawer_sense
    printer.reply = None
    await coordinator.async_refresh()
    assert coordinator.last_update_success is False
    push._held.append(MagicMock())  # as after a print on a normal connection
    try:
        await coordinator.async_refresh()
        assert coordinator.last_update_success is False
    finally:
        push._held.clear()


async def test_unload_during_a_stalled_print(hass: Any, printer: FakePrinter) -> None:
    entry = await _setup(hass, printer.port, {CONF_DRAWER_SENSE: "push"})
    adapter = entry.runtime_data.adapter
    await _until(lambda: adapter._asb.connected and adapter._last_drawer_pin_high is not None)
    connection = adapter._asb
    connection.write_timeout = 0.5

    async def _print() -> None:
        async with adapter._lock:
            job, owned = await adapter._acquire_printer(hass)
            printer.paused.set()
            try:
                await hass.async_add_executor_job(job._raw, b"\x00" * 20_000_000)
            finally:
                await adapter._release_printer(hass, job, owned=owned, failed=True)

    task = asyncio.create_task(_print())
    try:
        await _until(printer.paused.is_set)
        async with asyncio.timeout(8):
            assert await hass.config_entries.async_unload(entry.entry_id)
        with pytest.raises(ConnectionError):  # not reported as printed
            await task
        assert connection.link is None
        assert not adapter._lock.locked()
    finally:
        printer.paused.clear()


async def test_cancelled_print_leaves_nothing_stuck(
    hass: Any, push: Any, printer: FakePrinter
) -> None:
    printer.reply = None  # the job waits for the check before it
    job = asyncio.create_task(push.feed(hass, lines=1))
    await asyncio.sleep(0.1)
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job
    assert not push._lock.locked()
    printer.reply = 0x16
    await push.print_text(hass, text="after\n")
    await _until(lambda: b"after" in printer.all_bytes(), timeout=8)
    assert printer.max_open == 1


async def test_cancelled_job_does_not_finish_on_a_new_link(
    hass: Any, push: Any, printer: FakePrinter
) -> None:
    """Its thread can't be stopped, and may still be sending after a reconnect."""
    async with push._lock:
        job, owned = await push._acquire_printer(hass)
        await hass.async_add_executor_job(job._raw, b"first half")
        await push._release_printer(hass, job, owned=owned, failed=True, notify_status=False)
    await _until(lambda: push._asb.connected)
    with pytest.raises(ConnectionError):
        await hass.async_add_executor_job(job._raw, b"second half")
    assert b"second half" not in printer.all_bytes()


async def test_stop_closes_the_link(hass: Any, push: Any, printer: FakePrinter) -> None:
    """The reloaded entry needs the printer, and may start before the task is cancelled."""
    await push.stop(hass)
    await _until(lambda: printer.open == 0)
    await asyncio.sleep(1.2)  # longer than the first reconnect delay
    assert printer.open == 0


async def test_link_down_forgets_the_level_even_if_already_unavailable(
    hass: Any, push: Any
) -> None:
    coordinator = hass.config_entries.async_entries(DOMAIN)[0].runtime_data.drawer_sense
    coordinator.last_update_success = False
    push._last_drawer_pin_high = True
    coordinator.async_link_down(False)
    assert push._last_drawer_pin_high is None


async def test_online_follows_the_push_link(hass: Any, push: Any, printer: FakePrinter) -> None:
    push._notify_status_change(False)  # as after a failed print
    await printer.push(EPSON_PIN_LOW)
    await _until(lambda: push.get_status() is True)
    await printer.stop()  # nothing listens any more
    await push.async_request_status_check(hass)
    assert push.get_status() is False


async def test_status_check_asks_the_printer(hass: Any, push: Any, printer: FakePrinter) -> None:
    """An open link proves nothing: a printer without power never closes it."""
    printer.reply = None
    await push.async_request_status_check(hass)
    assert not push._asb.connected


async def test_busy_printer_keeps_paper_and_cover(
    hass: Any, push: Any, printer: FakePrinter
) -> None:
    push._last_status_query = None
    assert await push.get_paper_status(hass) == 2
    await push.feed(hass, lines=1)
    printer.reply = None  # still printing
    push._last_status_query = None
    assert await push.get_paper_status(hass) == 2
    assert push._last_cover_status is False
    assert push._asb.connected


async def test_push_uses_the_printers_timeout(hass: Any, printer: FakePrinter) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: "127.0.0.1", CONF_PORT: printer.port, CONF_TIMEOUT: 42},
        options={CONF_DRAWER_SENSE: "push"},
    )
    entry.add_to_hass(hass)
    with patch("escpos.printer.Network", return_value=MagicMock()):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.runtime_data.adapter._asb.write_timeout == 42
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_print_waiting_during_a_paper_check(
    hass: Any, push: Any, printer: FakePrinter
) -> None:
    """The check must not run after that print, when the printer can't answer."""
    push._last_status_query = None
    assert await push.get_paper_status(hass) == 2
    printer.reply = None
    printer.silent_from = b"long receipt"
    push._last_status_query = None
    paper = asyncio.create_task(push.get_paper_status(hass))
    await asyncio.sleep(0.1)
    job = asyncio.create_task(push.print_text(hass, text="long receipt\n"))
    await asyncio.sleep(0.1)
    printer.reply = 0x16
    await printer.push(b"\x16")  # answers the check's first query
    assert await paper == 2
    await job
    assert push._last_cover_status is False
