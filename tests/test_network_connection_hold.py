"""Back-to-back network prints share one connection, against a real TCP server."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
import gc
import socket
from unittest.mock import MagicMock, patch

from escpos.printer import Network
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_TIMEOUT
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.escpos_printer.const import (
    CONF_CONNECTION_TYPE,
    CONNECTION_TYPE_NETWORK,
    DOMAIN,
)
from custom_components.escpos_printer.printer import asb_connection, network_adapter
from custom_components.escpos_printer.printer.config import NetworkPrinterConfig
from custom_components.escpos_printer.printer.network_adapter import NetworkPrinterAdapter


class _Server:
    """Records the bytes of each connection."""

    def __init__(self) -> None:
        self.received: list[bytearray] = []
        self.writers: list[asyncio.StreamWriter] = []
        self.open = 0

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        data = bytearray()
        self.received.append(data)
        self.writers.append(writer)
        self.open += 1
        try:
            while chunk := await reader.read(4096):
                data += chunk
        except ConnectionError:
            pass  # a reset ends the connection too
        finally:
            self.open -= 1
            writer.close()


async def _until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(3):
        while not condition():
            await asyncio.sleep(0.01)


@pytest.fixture
async def printer(
    hass, socket_enabled, monkeypatch
) -> AsyncIterator[tuple[NetworkPrinterAdapter, _Server]]:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(network_adapter, "_get_network_printer", lambda: Network)
    server = _Server()
    listener = await asyncio.start_server(server.handle, "127.0.0.1", 0)
    port = listener.sockets[0].getsockname()[1]
    adapter = NetworkPrinterAdapter(NetworkPrinterConfig(host="127.0.0.1", port=port, timeout=2))
    yield adapter, server
    await adapter.stop(hass)
    listener.close()
    await _until(lambda: server.open == 0)


async def test_back_to_back_prints_share_one_connection_in_order(hass, printer):  # type: ignore[no-untyped-def]
    adapter, server = printer
    for i in range(5):
        await adapter.print_text(hass, text=f"job{i}\n")
        gc.collect()  # a discarded printer object must not close the held socket
    await _until(lambda: bool(server.received) and b"job4" in server.received[0])

    assert len(server.received) == 1
    data = bytes(server.received[0])
    positions = [data.index(f"job{i}".encode()) for i in range(5)]
    assert positions == sorted(positions)


async def test_drawer_pulse_shares_the_connection_and_keeps_the_open_line(hass, printer):  # type: ignore[no-untyped-def]
    adapter, server = printer
    await adapter.print_text(hass, text="receipt")
    assert adapter._line_open
    await adapter.open_cash_drawer(hass)
    assert adapter._line_open  # the pulse doesn't end the line
    await adapter.print_text(hass, text="next\n")
    await _until(lambda: bool(server.received) and b"next" in server.received[0])

    assert len(server.received) == 1
    data = bytes(server.received[0])
    assert data.count(b"\x1bp\x00\x32\x32") == 1
    assert data.index(b"receipt") < data.index(b"\x1bp\x00") < data.index(b"next")


async def test_encoding_override_does_not_reach_the_next_print(hass, printer):  # type: ignore[no-untyped-def]
    adapter, server = printer
    await adapter.print_text(hass, text="é\n", encoding="CP1252")
    await _until(lambda: bool(server.received) and b"\xe9\n" in server.received[0])
    first = len(server.received[0])
    await adapter.print_text(hass, text="é\n")
    await _until(lambda: server.received[0].count(b"\n") == 2)

    assert b"\xe9\n" not in server.received[0][first:]  # back to automatic, not CP1252


async def test_idle_connection_closes(hass, printer):  # type: ignore[no-untyped-def]
    adapter, server = printer
    with patch.object(network_adapter, "_HOLD_SECONDS", 0.05):
        await adapter.print_text(hass, text="one\n")
        await _until(lambda: len(server.received) == 1 and server.open == 0)
    await adapter.print_text(hass, text="two\n")
    await _until(lambda: len(server.received) == 2 and b"two" in server.received[1])


async def test_each_print_restarts_the_hold(hass, printer):  # type: ignore[no-untyped-def]
    adapter, _server = printer
    await adapter.print_text(hass, text="one\n")
    first = adapter._hold_task
    await adapter.print_text(hass, text="two\n")
    await asyncio.sleep(0)
    assert first is not None
    assert first.cancelled()
    assert adapter._hold_task is not None
    assert not adapter._hold_task.done()


async def test_reconnects_when_the_printer_closed_the_connection(hass, printer):  # type: ignore[no-untyped-def]
    adapter, server = printer
    await adapter.print_text(hass, text="one\n")
    await _until(lambda: len(server.writers) == 1)
    server.writers[0].close()
    await _until(lambda: server.open == 0)
    await adapter.print_text(hass, text="two\n")
    await _until(lambda: len(server.received) == 2 and b"two" in server.received[1])


async def test_failed_print_is_not_held(hass, printer):  # type: ignore[no-untyped-def]
    adapter, server = printer
    with (
        patch.object(adapter, "_apply_cut_and_feed", side_effect=OSError("boom")),
        pytest.raises(OSError, match="boom"),
    ):
        await adapter.print_text(hass, text="one\n")
    assert adapter._held == []
    await _until(lambda: len(server.received) == 1 and server.open == 0)


async def test_stop_closes_the_held_connection(hass, printer):  # type: ignore[no-untyped-def]
    adapter, server = printer
    await adapter.print_text(hass, text="one\n")
    await _until(lambda: server.open == 1)
    await adapter.stop(hass)
    await _until(lambda: server.open == 0)


async def test_status_check_uses_the_held_connection(hass, printer):  # type: ignore[no-untyped-def]
    adapter, server = printer
    await adapter.print_text(hass, text="one\n")
    await _until(lambda: len(server.received) == 1)
    with patch.object(network_adapter.socket, "create_connection") as connect:
        await adapter.async_request_status_check(hass)
    connect.assert_not_called()
    assert adapter.get_status() is True


async def test_late_status_reply_is_discarded(hass, printer):  # type: ignore[no-untyped-def]
    adapter, server = printer
    await adapter.print_text(hass, text="one\n")
    await _until(lambda: len(server.writers) == 1)
    server.writers[0].write(b"\x12")
    await server.writers[0].drain()
    await asyncio.sleep(0.05)
    await adapter.print_text(hass, text="two\n")
    await _until(lambda: b"two" in server.received[0])
    assert len(server.received) == 1


async def test_print_queued_behind_stop_is_not_held(hass, printer):  # type: ignore[no-untyped-def]
    """A reload during a slow image download prints after stop()."""
    adapter, server = printer
    await adapter._lock.acquire()
    stop = asyncio.create_task(adapter.stop(hass))
    await asyncio.sleep(0)
    late = asyncio.create_task(adapter.print_text(hass, text="late\n"))
    await asyncio.sleep(0)
    adapter._lock.release()
    await asyncio.gather(stop, late)
    assert adapter._held == []
    await _until(lambda: len(server.received) == 1 and server.open == 0)
    assert b"late" in server.received[0]


async def test_cancelled_print_is_not_held(hass, printer):  # type: ignore[no-untyped-def]
    adapter, server = printer
    printing = asyncio.Event()

    async def _hang(*_args: object) -> None:
        printing.set()
        await asyncio.Event().wait()

    with patch.object(adapter, "_apply_cut_and_feed", _hang):
        task = asyncio.create_task(adapter.print_text(hass, text="one\n"))
        await printing.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert adapter._held == []
    await _until(lambda: len(server.received) == 1 and server.open == 0)


@pytest.mark.parametrize(("retransmits", "is_open"), [(0, True), (2, False)])
def test_unanswered_data_means_the_printer_is_gone(retransmits: int, is_open: bool) -> None:
    sock = MagicMock()
    sock.recv.side_effect = [b"\x12", BlockingIOError]
    sock.getsockopt.return_value = bytes([1, 0, retransmits, 0, 0, 0, 0, 0])
    with patch.object(asb_connection.sys, "platform", "linux"):
        assert network_adapter._is_open(sock) is is_open
    assert sock.recv.call_count == 2  # a reply left unread would reset the connection


async def test_connection_with_a_swallowed_send_error_is_not_held(hass, printer):  # type: ignore[no-untyped-def]
    """A cut that times out doesn't fail the print, but may leave half a command."""
    adapter, server = printer

    def _cut(self: Network, **_kwargs: object) -> None:
        with patch.object(self.device.__class__, "sendall", side_effect=TimeoutError):
            self._raw(b"\x1dV\x00")

    with patch.object(Network, "cut", _cut):
        await adapter.print_text(hass, text="one\n", cut="full")
    assert adapter._held == []
    await _until(lambda: len(server.received) == 1 and server.open == 0)


async def test_exclusive_closes_the_held_connection_and_blocks_prints(hass, printer):  # type: ignore[no-untyped-def]
    adapter, server = printer
    await adapter.print_text(hass, text="one\n")
    await _until(lambda: server.open == 1)
    async with adapter.exclusive(hass):
        await _until(lambda: server.open == 0)
        late = asyncio.create_task(adapter.print_text(hass, text="two\n"))
        await asyncio.sleep(0.05)
        assert len(server.received) == 1
    await late
    await _until(lambda: len(server.received) == 2 and b"two" in server.received[1])


async def test_reconfigure_probes_with_the_printer_to_itself(hass, socket_enabled):  # type: ignore[no-untyped-def]
    """A one-connection printer refuses the probe while we hold its connection."""
    adapter = NetworkPrinterAdapter(NetworkPrinterConfig(host="1.2.3.4"))
    held, peer = socket.socketpair()
    adapter._held.append(held)
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        data={
            CONF_HOST: "1.2.3.4",
            CONF_PORT: 9100,
            CONF_TIMEOUT: 4.0,
            CONF_CONNECTION_TYPE: CONNECTION_TYPE_NETWORK,
        },
        unique_id="1.2.3.4:9100",
    )
    entry.add_to_hass(hass)
    entry.runtime_data = MagicMock(adapter=adapter)
    seen: list[tuple[int, bool]] = []

    def _probe(*_args: object) -> bool:
        seen.append((len(adapter._held), adapter._lock.locked()))
        return False

    steps = "custom_components.escpos_printer._config_flow.network_steps"
    with patch(f"{steps}._can_connect", _probe):
        result = await entry.start_reconfigure_flow(hass)
        await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "1.2.3.4", CONF_PORT: 9100, CONF_TIMEOUT: 4.0}
        )
    peer.close()
    assert seen == [(0, True)]
    assert not adapter._lock.locked()


async def test_hold_turned_off_closes_after_each_print(hass, printer):  # type: ignore[no-untyped-def]
    adapter, server = printer
    adapter.config.hold_connection = False
    for count, text in enumerate(("one", "two"), start=1):
        await adapter.print_text(hass, text=f"{text}\n")
        assert adapter._held == []
        assert adapter._hold_task is None
        await _until(lambda n=count: len(server.received) == n and server.open == 0)
    assert b"two" in server.received[1]


async def test_drawer_poll_leaves_the_held_connection_alone(hass, printer):  # type: ignore[no-untyped-def]
    adapter, server = printer
    await adapter.print_text(hass, text="one\n")
    assert await adapter.get_drawer_pin_high(hass) is None  # nothing read yet
    await adapter.print_text(hass, text="two\n")
    await _until(lambda: b"two" in server.received[0])
    assert len(server.received) == 1
    assert b"\x10\x04\x01" not in server.received[0]
