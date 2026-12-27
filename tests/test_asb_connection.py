"""AsbConnection: ASB demuxing, reconnects, and clean shutdown against a fake printer."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
import contextlib
from typing import Any
from unittest.mock import patch

import pytest

from custom_components.escpos_printer.printer import asb_connection
from custom_components.escpos_printer.printer.asb_connection import (
    ASB_DISABLE,
    ASB_ENABLE,
    DLE_EOT_PRINTER,
    AsbConnection,
    AsbStatus,
    AsbStreamParser,
    parse_asb_block,
)
from tests.asb_fake_printer import (
    EPSON_PIN_HIGH,
    EPSON_PIN_LOW,
    RONGTA_COVER_OPEN,
    FakePrinter,
)

# Real loopback sockets: the fake printer is an asyncio TCP server.
pytestmark = pytest.mark.usefixtures("socket_enabled")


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
        await h.conn.write(b"hello\n", h.conn.link)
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
        await conn.write(b"x", conn.link)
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
        port = s.getsockname()[1]
    # Closed again: refused (macOS times out on a bound port that isn't listening).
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


async def test_unanswered_query_keeps_link_and_drops_late_reply(printer: FakePrinter) -> None:
    """A printer that ignores one query must not knock the push link over,
    and its late reply must not be read as the next query's answer."""
    h = Harness(printer.port).start()
    try:
        await h.wait_for(lambda: bool(h.statuses))
        printer.reply = None
        assert await h.conn.query(b"\x10\x04\x04") is None
        assert h.conn.connected  # not a liveness query: link stays up
        await printer.push(b"\x12")  # the late reply finally shows up
        printer.reply = 0x16
        assert await h.conn.query(DLE_EOT_PRINTER) == 0x16
        assert printer.connections == 1
    finally:
        await h.stop()


async def test_stays_off_the_line_while_a_print_has_it(printer: FakePrinter) -> None:
    """No second connection next to a print's, and no query inside its data."""
    free = False

    @contextlib.asynccontextmanager
    async def _line() -> AsyncIterator[bool]:
        yield free

    h = Harness(printer.port, line_free=_line).start()
    try:
        await asyncio.sleep(0.1)
        assert printer.connections == 0
        free = True
        await h.wait_for(lambda: h.conn.connected, timeout=5)
    finally:
        await h.stop()


async def test_busy_printer_keeps_its_link(printer: FakePrinter) -> None:
    """Closing it mid-job could shuffle prints, and a late reply isn't an answer."""
    h = Harness(printer.port).start()
    try:
        await h.wait_for(lambda: bool(h.statuses))
        await h.conn.write(b"long image", h.conn.link)
        printer.reply = None
        assert await h.conn.probe() is True
        assert await h.conn.query(b"\x10\x04\x04") is None  # not sent: a reply is owed
        assert b"\x10\x04\x04" not in printer.all_bytes()
        readings = len(h.statuses)
        await printer.push(b"\x12")  # the owed reply, dropped
        await asyncio.sleep(0.05)
        assert len(h.statuses) == readings
        printer.reply = 0x16
        assert await h.conn.query(DLE_EOT_PRINTER) == 0x16
        assert printer.connections == 1
    finally:
        await h.stop()


async def test_link_loss_during_a_query_is_no_answer(printer: FakePrinter) -> None:
    """Not a CancelledError, which would look like the print was cancelled."""
    h = Harness(printer.port, query_timeout=3).start()
    try:
        await h.wait_for(lambda: bool(h.statuses))
        printer.reply = None
        query = asyncio.create_task(h.conn.query(DLE_EOT_PRINTER))
        await asyncio.sleep(0.05)
        printer.writers[-1].close()
        assert await query is None
    finally:
        await h.stop()


async def test_cancelled_query_does_not_shift_later_answers(printer: FakePrinter) -> None:
    h = Harness(printer.port).start()
    try:
        await h.wait_for(lambda: bool(h.statuses))
        printer.reply = None
        with patch.object(asb_connection, "LATE_REPLY_GRACE", 0.2):
            query = asyncio.create_task(h.conn.query(DLE_EOT_PRINTER))
            await asyncio.sleep(0.05)
            query.cancel()
            with pytest.raises(asyncio.CancelledError):
                await query
            query = asyncio.create_task(h.conn.query(DLE_EOT_PRINTER))
            await asyncio.sleep(0.05)
            await printer.push(b"\x16")  # the cancelled query's answer
            await asyncio.sleep(0.25)
            await printer.push(b"\x12")
            assert await query == 0x12
    finally:
        await h.stop()


async def test_cancelled_queries_do_not_hide_a_dead_link(printer: FakePrinter) -> None:
    h = Harness(printer.port).start()
    try:
        await h.wait_for(lambda: bool(h.statuses))
        printer.reply = None
        with patch.object(asb_connection, "LATE_REPLY_GRACE", 0.05):
            for _ in range(5):
                query = asyncio.create_task(h.conn.query(DLE_EOT_PRINTER))
                await asyncio.sleep(0.1)
                query.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await query
            assert await h.conn.probe() is False
    finally:
        await h.stop()


async def test_write_cut_short_by_a_closing_link_fails(printer: FakePrinter) -> None:
    """The job must not be reported as printed."""
    h = Harness(printer.port).start()
    try:
        await h.wait_for(lambda: bool(h.statuses))
        printer.paused.set()
        job = asyncio.create_task(h.conn.write(b"x" * 20_000_000, h.conn.link))
        await asyncio.sleep(0.1)
        assert not job.done()
        await h.conn.drop()
        with pytest.raises(ConnectionError):
            await job
    finally:
        printer.paused.clear()
        await h.stop()


async def test_job_does_not_continue_on_a_new_link(printer: FakePrinter) -> None:
    h = Harness(printer.port).start()
    try:
        await h.wait_for(lambda: bool(h.statuses))
        link = h.conn.link
        await h.conn.write(b"first half", link)
        await h.conn.drop()
        await h.wait_for(lambda: h.conn.connected)
        with pytest.raises(ConnectionError):
            await h.conn.write(b"second half", link)
        assert b"second half" not in printer.all_bytes()
    finally:
        await h.stop()


async def test_new_link_starts_clean(printer: FakePrinter) -> None:
    """Half a block, or recent print data, from the old link means nothing."""
    h = Harness(printer.port).start()
    try:
        await h.wait_for(lambda: bool(h.statuses))
        await h.conn.write(b"job", h.conn.link)
        await printer.push(b"\x14")
        await asyncio.sleep(0.05)
        printer.reply = 0x12
        h.statuses.clear()
        await h.conn.drop()
        await h.wait_for(lambda: bool(h.statuses))
        assert [s.pin3_high for s in h.statuses] == [False]
        assert not h.conn._is_busy()
        assert printer.connections == 2  # the first new link worked
    finally:
        await h.stop()


async def test_unanswered_data_is_not_a_busy_printer(printer: FakePrinter) -> None:
    """Power lost right after a job: the system is resending, so it's gone."""
    h = Harness(printer.port).start()
    try:
        await h.wait_for(lambda: bool(h.statuses))
        await h.conn.write(b"job", h.conn.link)
        printer.reply = None
        with patch.object(asb_connection, "is_unanswered", return_value=True):
            assert await h.conn.probe() is False
    finally:
        await h.stop()


async def test_power_loss_is_noticed_while_a_late_reply_is_owed(printer: FakePrinter) -> None:
    h = Harness(printer.port).start()
    try:
        await h.wait_for(lambda: bool(h.statuses))
        await h.conn.write(b"long job", h.conn.link)
        printer.reply = None
        assert await h.conn.probe() is True  # busy, so silence is fine
        assert await h.conn.probe() is True
        with patch.object(asb_connection, "is_unanswered", return_value=True):
            assert await h.conn.probe() is False
    finally:
        await h.stop()


async def test_reports_connected_once_stable(printer: FakePrinter, caplog: Any) -> None:
    caplog.set_level("INFO")
    with patch.object(asb_connection, "STABLE_SESSION", 0.1):
        h = Harness(printer.port).start()
        try:
            await h.wait_for(lambda: "status push connected" in caplog.text)
        finally:
            await h.stop()


async def test_cancel_wins_while_the_link_is_closing() -> None:
    for ticks in range(15):
        fake = await FakePrinter().start()
        h = Harness(fake.port).start()
        await h.wait_for(lambda h=h: bool(h.statuses))
        h.conn._fail_link()
        for _ in range(ticks):
            await asyncio.sleep(0)
        assert h.task is not None
        h.task.cancel()
        done, _ = await asyncio.wait([h.task], timeout=1)
        assert done, ticks
        await fake.stop()


async def test_flapping_printer_does_not_fill_the_log(caplog: Any) -> None:
    caplog.set_level("INFO")
    fake = await FakePrinter(close_on_connect=True).start()
    h = Harness(fake.port).start()
    try:
        await h.wait_for(lambda: fake.connections >= 12, timeout=5)
    finally:
        await h.stop()
        await fake.stop()
    assert len([r for r in caplog.records if "status push" in r.message]) == 1


async def test_ignored_query_never_costs_the_link(printer: FakePrinter) -> None:
    """The wait for its reply ends with the busy time, then the link is asked."""
    h = Harness(printer.port).start()
    try:
        await h.wait_for(lambda: bool(h.statuses))
        with (
            patch.object(asb_connection, "BUSY_GRACE", 0.6),
            patch.object(asb_connection, "LATE_REPLY_GRACE", 0.1),
        ):
            await h.conn.write(b"job", h.conn.link)
            await asyncio.sleep(0.2)
            printer.reply = None
            assert await h.conn.query(b"\x10\x04\x04") is None
            printer.reply = 0x16
            await asyncio.sleep(0.15)  # just past the busy time
            assert await h.conn.probe() is True
        assert printer.connections == 1
    finally:
        await h.stop()


async def test_new_job_keeps_an_owed_reply_owed(printer: FakePrinter) -> None:
    """Its data delays the late reply further, which must not answer a new query."""
    h = Harness(printer.port, query_timeout=0.1).start()
    try:
        await h.wait_for(lambda: bool(h.statuses))
        with (
            patch.object(asb_connection, "BUSY_GRACE", 0.5),
            patch.object(asb_connection, "LATE_REPLY_GRACE", 0.1),
        ):
            await h.conn.write(b"job 1", h.conn.link)
            printer.reply = None
            await asyncio.sleep(0.3)
            assert await h.conn.probe() is True  # owed from here on
            await h.conn.write(b"job 2", h.conn.link)
            await asyncio.sleep(0.25)  # past job 1's busy time, not job 2's
            paper = asyncio.create_task(h.conn.query(b"\x10\x04\x04"))
            await asyncio.sleep(0.05)
            await printer.push(b"\x16")
            assert await paper is None
    finally:
        await h.stop()
