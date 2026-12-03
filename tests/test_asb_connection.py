"""AsbConnection: ASB demuxing, reconnects, and clean shutdown against a fake printer."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import contextlib
from typing import Any

import pytest

from custom_components.escpos_printer.printer.asb_connection import (
    ASB_DISABLE,
    ASB_ENABLE,
    DLE_EOT_PRINTER,
    AsbConnection,
    AsbStatus,
    AsbStreamParser,
    parse_asb_block,
)

# Real loopback sockets: the fake printer is an asyncio TCP server.
pytestmark = pytest.mark.usefixtures("socket_enabled")

# Captured from real hardware (geek-port findings doc).
EPSON_PIN_HIGH = bytes.fromhex("14 00 00 0f")
EPSON_PIN_LOW = bytes.fromhex("10 00 00 0f")
RONGTA_COVER_OPEN = bytes.fromhex("34 00 0c 0f")


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def test_parse_real_blocks() -> None:
    high = parse_asb_block(EPSON_PIN_HIGH)
    low = parse_asb_block(EPSON_PIN_LOW)
    cover = parse_asb_block(RONGTA_COVER_OPEN)
    assert high is not None
    assert high.pin3_high
    assert high.online
    assert not high.cover_open
    assert low is not None
    assert not low.pin3_high
    assert cover is not None
    assert cover.cover_open
    assert cover.paper_end


@pytest.mark.parametrize("block", [b"\x12\x00\x00\x0f", b"\x14\x80\x00\x0f", b"\x14\x00", b""])
def test_parse_rejects_non_blocks(block: bytes) -> None:
    assert parse_asb_block(block) is None


def _collect() -> tuple[AsbStreamParser, list[AsbStatus], list[int]]:
    blocks: list[AsbStatus] = []
    replies: list[int] = []
    return AsbStreamParser(blocks.append, replies.append), blocks, replies


def test_parser_reassembles_split_blocks() -> None:
    parser, blocks, replies = _collect()
    parser.feed(EPSON_PIN_LOW[:1])
    parser.feed(EPSON_PIN_LOW[1:3])
    assert blocks == []
    parser.feed(EPSON_PIN_LOW[3:])
    assert [b.pin3_high for b in blocks] == [False]
    assert replies == []


def test_parser_separates_replies_from_blocks() -> None:
    parser, blocks, replies = _collect()
    parser.feed(b"\x16" + EPSON_PIN_HIGH + b"\x12" + RONGTA_COVER_OPEN + RONGTA_COVER_OPEN)
    assert replies == [0x16, 0x12]
    # Rongta sends each block twice; the parser reports both, consumers dedupe.
    assert [b.raw for b in blocks] == [EPSON_PIN_HIGH, RONGTA_COVER_OPEN, RONGTA_COVER_OPEN]


def test_parser_resyncs_after_garbage() -> None:
    parser, blocks, replies = _collect()
    parser.feed(b"\xff\x00\x41" + b"\x14\x80\x00\x0f" + EPSON_PIN_LOW)
    assert [b.raw for b in blocks] == [EPSON_PIN_LOW]
    assert replies == []


def test_parser_buffer_stays_bounded() -> None:
    parser, _blocks, _replies = _collect()
    for _ in range(1000):
        parser.feed(b"\x10")  # forever "waiting for the rest of a block"
        assert len(parser._buf) <= 64


# ---------------------------------------------------------------------------
# Fake printer
# ---------------------------------------------------------------------------


class FakePrinter:
    """asyncio TCP server standing in for a network printer.

    ``reply``: byte sent for each DLE EOT 1 query (None = stay silent).
    ``close_on_connect``: accept then drop immediately (flapping printer).
    """

    def __init__(self, reply: int | None = 0x16, close_on_connect: bool = False) -> None:
        self.reply = reply
        self.close_on_connect = close_on_connect
        self.connections = 0
        self.received: list[bytes] = []
        self.writers: list[asyncio.StreamWriter] = []
        self.closed = asyncio.Event()
        self._server: asyncio.base_events.Server | None = None
        self.port = 0

    async def start(self) -> FakePrinter:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        if self.close_on_connect:
            writer.close()
            return
        self.writers.append(writer)
        buf = bytearray()
        try:
            while data := await reader.read(256):
                buf.extend(data)
                self.received.append(data)
                while (i := buf.find(DLE_EOT_PRINTER)) != -1:
                    del buf[: i + len(DLE_EOT_PRINTER)]
                    if self.reply is not None:
                        writer.write(bytes([self.reply]))
                        await writer.drain()
        except ConnectionError:
            pass
        finally:
            self.closed.set()
            writer.close()

    async def push(self, data: bytes) -> None:
        writer = self.writers[-1]
        writer.write(data)
        await writer.drain()

    def all_bytes(self) -> bytes:
        return b"".join(self.received)

    async def stop(self) -> None:
        for writer in self.writers:
            writer.close()
        assert self._server is not None
        self._server.close()
        await self._server.wait_closed()


@pytest.fixture
async def printer() -> Any:
    fake = await FakePrinter().start()
    yield fake
    await fake.stop()


class Harness:
    def __init__(self, port: int, **kwargs: Any) -> None:
        self.statuses: list[AsbStatus] = []
        self.links: list[bool] = []
        self.changed = asyncio.Event()
        kwargs.setdefault("health_interval", 3600)
        kwargs.setdefault("backoff_initial", 0.01)
        kwargs.setdefault("backoff_max", 0.05)
        kwargs.setdefault("query_timeout", 0.3)
        self.conn = AsbConnection(
            "127.0.0.1", port, on_status=self._status, on_connected=self._link, **kwargs
        )
        self.task: asyncio.Task[None] | None = None

    def _status(self, status: AsbStatus) -> None:
        self.statuses.append(status)
        self.changed.set()

    def _link(self, up: bool) -> None:
        self.links.append(up)
        self.changed.set()

    def start(self) -> Harness:
        self.task = asyncio.create_task(self.conn.run())
        return self

    async def wait_for(self, predicate: Callable[[], bool], timeout: float = 3.0) -> None:
        async with asyncio.timeout(timeout):
            while not predicate():
                self.changed.clear()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self.changed.wait(), 0.05)

    async def stop(self) -> None:
        assert self.task is not None
        self.task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self.task


# ---------------------------------------------------------------------------
# Connection behaviour
# ---------------------------------------------------------------------------


async def test_enables_asb_and_reads_initial_state(printer: FakePrinter) -> None:
    h = Harness(printer.port).start()
    try:
        await h.wait_for(lambda: bool(h.statuses))
        assert printer.all_bytes().startswith(ASB_ENABLE)
        assert h.links == [True]
        assert h.statuses[0].pin3_high is True  # from the 0x16 health reply
    finally:
        await h.stop()


async def test_pushed_blocks_reach_callback(printer: FakePrinter) -> None:
    h = Harness(printer.port).start()
    try:
        await h.wait_for(lambda: bool(h.statuses))
        await printer.push(EPSON_PIN_LOW)
        await h.wait_for(lambda: h.statuses[-1].raw == EPSON_PIN_LOW)
        assert h.statuses[-1].pin3_high is False
    finally:
        await h.stop()


async def test_write_and_query_share_the_connection(printer: FakePrinter) -> None:
    h = Harness(printer.port).start()
    try:
        await h.wait_for(lambda: h.conn.connected and bool(h.statuses))
        await h.conn.write(b"hello\n")
        printer.reply = 0x12
        assert await h.conn.query(DLE_EOT_PRINTER) == 0x12
        await h.wait_for(lambda: b"hello\n" in printer.all_bytes())
        assert printer.connections == 1
    finally:
        await h.stop()


async def test_query_reply_not_confused_by_interleaved_block(printer: FakePrinter) -> None:
    h = Harness(printer.port).start()
    try:
        await h.wait_for(lambda: bool(h.statuses))
        printer.reply = None  # answer manually, with a block in front
        query = asyncio.create_task(h.conn.query(DLE_EOT_PRINTER))
        await asyncio.sleep(0.05)
        await printer.push(EPSON_PIN_LOW + b"\x12")
        assert await query == 0x12
        assert any(s.raw == EPSON_PIN_LOW for s in h.statuses)
    finally:
        await h.stop()


async def test_silent_printer_drops_link_and_reconnects() -> None:
    fake = await FakePrinter(reply=None).start()
    h = Harness(fake.port).start()
    try:
        # Initial health query times out -> link dropped -> reconnect.
        await h.wait_for(lambda: fake.connections >= 2)
        assert False in h.links
        assert h.statuses == []  # never invents a reading
    finally:
        await h.stop()
        await fake.stop()


async def test_reconnects_after_printer_closes(printer: FakePrinter) -> None:
    h = Harness(printer.port).start()
    try:
        await h.wait_for(lambda: h.links == [True] and bool(h.statuses))
        printer.writers[-1].close()  # printer power-cycled / dropped us
        await h.wait_for(lambda: h.links[-2:] == [False, True] and printer.connections == 2)
        # ASB is re-enabled on the new connection.
        await h.wait_for(lambda: printer.all_bytes().count(ASB_ENABLE) == 2)
    finally:
        await h.stop()


async def test_write_when_down_raises() -> None:
    conn = AsbConnection("127.0.0.1", 9, on_status=lambda _s: None, on_connected=lambda _u: None)
    with pytest.raises(ConnectionError):
        await conn.write(b"x")
    assert await conn.query(DLE_EOT_PRINTER) is None


async def test_cancel_closes_socket_and_disables_asb(printer: FakePrinter) -> None:
    before = asyncio.all_tasks()
    h = Harness(printer.port).start()
    await h.wait_for(lambda: bool(h.statuses))
    await h.stop()
    await asyncio.wait_for(printer.closed.wait(), 2)
    assert printer.all_bytes().endswith(ASB_DISABLE)
    assert not h.conn.connected
    await asyncio.sleep(0)
    leftover = {t for t in asyncio.all_tasks() - before if not t.done()}
    assert leftover == set(), leftover


async def test_refused_connection_backs_off_and_cancels_cleanly() -> None:
    sleeps: list[float] = []

    async def _record(delay: float) -> None:
        sleeps.append(delay)
        await asyncio.sleep(0)

    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]  # bound, not listening: refused
        h = Harness(port, backoff_initial=0.1, backoff_max=0.8, backoff_sleep=_record).start()
        try:
            await h.wait_for(lambda: len(sleeps) >= 6)
        finally:
            await h.stop()
    assert sleeps[:6] == [0.1, 0.2, 0.4, 0.8, 0.8, 0.8]
    assert h.links == []


async def test_flapping_printer_does_not_reset_backoff() -> None:
    sleeps: list[float] = []

    async def _record(delay: float) -> None:
        sleeps.append(delay)
        await asyncio.sleep(0)

    fake = await FakePrinter(close_on_connect=True).start()
    h = Harness(fake.port, backoff_initial=0.1, backoff_max=0.8, backoff_sleep=_record).start()
    try:
        await h.wait_for(lambda: len(sleeps) >= 5)
    finally:
        await h.stop()
        await fake.stop()
    # Accept-then-drop is not a stable session: the delay keeps growing.
    assert sleeps[:5] == [0.1, 0.2, 0.4, 0.8, 0.8]
