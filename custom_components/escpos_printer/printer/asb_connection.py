"""Persistent ESC/POS connection with Automatic Status Back (ASB) demuxing.

Network printers usually serve one TCP connection at a time, so a printer
that pushes status (ASB) has to share its connection with print jobs and
status queries. This module owns that one connection:

- connects with a timeout, enables ASB (``GS a n``), and reads forever;
- splits the incoming byte stream into 4-byte ASB blocks (pushed status)
  and 1-byte real-time replies (answers to ``DLE EOT`` queries), resyncing
  on anything else;
- serialises writes and real-time queries for the print path;
- checks the link with a periodic query and reconnects with capped
  exponential backoff.

Pure asyncio: no threads, no blocking calls, every wait bounded. The owner
runs :meth:`AsbConnection.run` as a config-entry background task, so Home
Assistant cancels it on unload, reload, and shutdown; cancellation always
closes the socket.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
import contextlib
from dataclasses import dataclass
import logging
import socket
import sys

_LOGGER = logging.getLogger(__name__)

DLE_EOT_PRINTER = b"\x10\x04\x01"  # real-time status n=1 (bit 2 = pin 3)

# GS a n: report drawer pin 3, online/offline, errors, and paper sensor.
ASB_ENABLE = b"\x1da\x0f"
ASB_DISABLE = b"\x1da\x00"

# First byte of a 4-byte ASB block: bits 0, 1, 7 clear, bit 4 set.
_ASB_MASK = 0b1001_0011
_ASB_FIXED = 0b0001_0000
# A 1-byte real-time reply: bits 0, 7 clear, bits 1, 4 set.
_RT_FIXED = 0b0001_0010
# Bytes 2-4 of an ASB block have bits 4 and 7 clear.
_ASB_TAIL_MASK = 0b1001_0000

_MAX_BUFFER = 64  # bytes held while waiting for the rest of a block
_READ_CHUNK = 64

DEFAULT_CONNECT_TIMEOUT = 5.0
DEFAULT_WRITE_TIMEOUT = 10.0
DEFAULT_QUERY_TIMEOUT = 1.5
DEFAULT_HEALTH_INTERVAL = 60.0
BACKOFF_INITIAL = 1.0
BACKOFF_MAX = 60.0
STABLE_SESSION = 30.0  # seconds up before a drop counts as a fresh failure
# After an unanswered query, the next one waits this long first, so a late
# reply arrives while nothing is pending and is dropped instead of being
# handed to the wrong query.
LATE_REPLY_GRACE = 2.0
_BUSY_RETRY = 1.0  # seconds before trying again when a print has the line
_CLOSE_TIMEOUT = 2.0
# A printer working through a job may not answer until it's done. For this long
# after the last print data, silence doesn't count as a dead link: closing it
# could put prints out of order.
# shortcut: a single job that prints for longer still could, raise it if so.
# A job sent right after the printer lost power in this time is still lost.
BUSY_GRACE = 30.0

# Not every Python build has socket.TCP_INFO. The number is fixed on Linux.
_LINUX_TCP_INFO = 11


def is_unanswered(sock: socket.socket) -> bool:
    """Whether the kernel is resending data the printer hasn't acknowledged.

    A printer that lost power or network never closes its side, and writes to
    it still succeed, so this is the only sign that it's gone.
    """
    if sys.platform == "linux":
        with contextlib.suppress(OSError):
            # Byte 2 of struct tcp_info is tcpi_retransmits.
            return sock.getsockopt(socket.IPPROTO_TCP, _LINUX_TCP_INFO, 8)[2] > 0
    return False


@contextlib.asynccontextmanager
async def _always_free() -> AsyncIterator[bool]:
    yield True


@dataclass(frozen=True)
class AsbStatus:
    """Decoded ASB block (only the fields the integration uses)."""

    pin3_high: bool
    online: bool
    cover_open: bool
    paper_end: bool
    raw: bytes


def parse_asb_block(block: bytes) -> AsbStatus | None:
    """Decode a 4-byte ASB block, or None if it isn't one."""
    if len(block) != 4:
        return None
    b1, b2, b3, b4 = block
    if b1 & _ASB_MASK != _ASB_FIXED:
        return None
    if (b2 | b3 | b4) & _ASB_TAIL_MASK:
        return None
    return AsbStatus(
        pin3_high=bool(b1 & 0x04),
        online=not b1 & 0x08,
        cover_open=bool(b1 & 0x20),
        paper_end=bool(b3 & 0x0C),
        raw=bytes(block),
    )


class AsbStreamParser:
    """Incremental splitter for the printer -> host byte stream.

    Feeds ASB blocks to ``on_block`` and real-time reply bytes to
    ``on_reply``. Anything that is neither is dropped one byte at a time
    so the parser resyncs on the next valid frame. The internal buffer
    never exceeds ``_MAX_BUFFER`` bytes.
    """

    def __init__(
        self,
        on_block: Callable[[AsbStatus], None],
        on_reply: Callable[[int], None],
    ) -> None:
        self._buf = bytearray()
        self._on_block = on_block
        self._on_reply = on_reply

    def feed(self, data: bytes) -> None:
        self._buf.extend(data)
        if len(self._buf) > _MAX_BUFFER:
            # Can't happen with well-formed input (frames are <= 4 bytes);
            # keep only the tail so garbage can never grow memory.
            del self._buf[:-4]
        while self._buf:
            first = self._buf[0]
            if first & _ASB_MASK == _RT_FIXED:
                del self._buf[0]
                self._on_reply(first)
                continue
            if first & _ASB_MASK == _ASB_FIXED:
                if len(self._buf) < 4:
                    return  # wait for the rest of the block
                status = parse_asb_block(bytes(self._buf[:4]))
                if status is None:
                    del self._buf[0]  # resync
                    continue
                del self._buf[:4]
                self._on_block(status)
                continue
            del self._buf[0]  # not a frame start: drop and resync


class AsbConnection:
    """One persistent connection to a network printer with ASB enabled.

    Callbacks run on the event loop:

    - ``on_status(status)`` for every ASB block and every successful
      health query (as a pin-3 reading);
    - ``on_connected(bool)`` when the link comes up or goes down.

    ``line_free()`` is held while connecting and during a health query. It
    yields False while prints need the printer, and keeps new ones waiting
    otherwise. So there is never a second connection next to a print's, a job
    never continues on a new link, and no query lands inside a job's data.
    """

    def __init__(
        self,
        host: str,
        port: int,
        *,
        on_status: Callable[[AsbStatus], None],
        on_connected: Callable[[bool], None],
        line_free: Callable[[], contextlib.AbstractAsyncContextManager[bool]] = _always_free,
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
        write_timeout: float = DEFAULT_WRITE_TIMEOUT,
        query_timeout: float = DEFAULT_QUERY_TIMEOUT,
        health_interval: float = DEFAULT_HEALTH_INTERVAL,
        backoff_initial: float = BACKOFF_INITIAL,
        backoff_max: float = BACKOFF_MAX,
        backoff_sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._host = host
        self._port = port
        self._on_status = on_status
        self._on_connected = on_connected
        self._line_free = line_free
        self._connect_timeout = connect_timeout
        self.write_timeout = write_timeout
        self.query_timeout = query_timeout
        self._health_interval = health_interval
        self._backoff_initial = backoff_initial
        self._backoff_max = backoff_max
        self._backoff_sleep = backoff_sleep
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._write_lock = asyncio.Lock()
        self._query_lock = asyncio.Lock()
        self._late_until = 0.0
        self._last_write = float("-inf")
        self._reply: asyncio.Future[int | None] | None = None
        self._reported_up: bool | None = None
        self._parser = AsbStreamParser(self._dispatch_block, self._dispatch_reply)
        self._link_failed = asyncio.Event()
        self._closed = asyncio.Event()
        self._closed.set()

    @property
    def connected(self) -> bool:
        return self._writer is not None and not self._link_failed.is_set()

    @property
    def link(self) -> object | None:
        """The current link. A job passes it back so it can't outlive it."""
        return self._writer

    # -- public API (event loop only) ---------------------------------------

    async def run(self) -> None:
        """Connect, read, and reconnect until cancelled.

        Backoff only resets after a session that stayed up for
        ``STABLE_SESSION`` seconds, so a printer that accepts and then
        immediately drops the connection is retried at a slowing pace (up
        to ``backoff_max``), not every second. For the same reason "connected"
        is logged only once a session is stable. Anything unexpected is logged
        and retried instead of killing the task.
        """
        loop = asyncio.get_running_loop()
        backoff = self._backoff_initial
        try:
            while True:
                try:
                    async with self._line_free() as free:
                        if free:
                            await self._connect()
                    if not free:
                        await asyncio.sleep(_BUSY_RETRY)
                        continue
                except (OSError, TimeoutError) as err:
                    _LOGGER.debug("ASB connect to %s failed: %s", self._host, err)
                except Exception:
                    _LOGGER.exception("Unexpected error connecting to %s", self._host)
                else:
                    started = loop.time()
                    stable = loop.call_later(STABLE_SESSION, self._report, True)
                    try:
                        self._notify_connected(True)
                        await self._session()
                    except (OSError, TimeoutError, ConnectionError) as err:
                        _LOGGER.debug("ASB session with %s ended: %s", self._host, err)
                    except Exception:
                        _LOGGER.exception("Unexpected error in status push for %s", self._host)
                    finally:
                        stable.cancel()
                    # Not in a finally: on cancellation (unload / shutdown) the
                    # owner is tearing down and must not be called back.
                    await self._disconnect()
                    self._notify_connected(False)
                    if loop.time() - started >= STABLE_SESSION:
                        backoff = self._backoff_initial
                if backoff >= self._backoff_max:
                    self._report(False)
                await self._backoff_sleep(backoff)
                backoff = min(backoff * 2, self._backoff_max)
        finally:
            await self._disconnect()

    def _notify_connected(self, up: bool) -> None:
        try:
            self._on_connected(up)
        except Exception:  # a failing listener must not end status push
            _LOGGER.exception("Unexpected error in status push for %s", self._host)

    def _report(self, up: bool) -> None:
        if self._reported_up is not up:
            self._reported_up = up
            state = "connected" if up else "disconnected, retrying"
            _LOGGER.info("Printer %s: status push %s", self._host, state)

    async def write(self, data: bytes, link: object | None) -> None:
        """Write bytes for a print job that started on ``link``.

        Raises ConnectionError if that link is gone, so the rest of a job
        never ends up on a new one.
        """
        if link is None or link is not self._writer:
            raise ConnectionError("printer connection was lost")
        self._mark_busy()
        await self._send(data, link)
        self._mark_busy()

    def _mark_busy(self) -> None:
        owed = self.owes_reply
        self._last_write = asyncio.get_running_loop().time()
        if owed:  # this data delays that reply too
            self._late_until = self._last_write + BUSY_GRACE + LATE_REPLY_GRACE

    async def rearm(self) -> None:
        """Turn status push back on after a job: ESC @ (reset) turns it off."""
        with contextlib.suppress(ConnectionError):
            await self._send(ASB_ENABLE, self._writer)

    async def drop(self) -> None:
        """Close the link and wait until it is closed; ``run`` reconnects.

        Call it with the line held, or the reconnect may come right away.
        """
        self._link_failed.set()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._closed.wait(), 2 * _CLOSE_TIMEOUT)

    async def _send(self, data: bytes, link: object | None) -> None:
        async with self._write_lock:
            writer = self._writer
            if writer is None or writer is not link or not self.connected:
                raise ConnectionError("printer connection is down")
            writer.write(data)
            try:
                await asyncio.wait_for(writer.drain(), self.write_timeout)
            except (OSError, TimeoutError) as err:
                self._fail_link()
                raise ConnectionError(f"write failed: {err}") from err
            if self._writer is not writer or not self.connected:
                # Closing the link also ends drain(), without an error.
                raise ConnectionError("printer connection was lost")

    async def query(self, command: bytes, *, liveness: bool = False) -> int | None:
        """Send a real-time status query and return the reply byte.

        Returns None if the link is down or the printer doesn't answer in
        time. Queries run one at a time; after an unanswered one, the next
        waits out ``LATE_REPLY_GRACE`` so a late reply can't be misread. If the
        printer was busy, its reply can take much longer, so until it arrives
        or ``BUSY_GRACE`` is over, further queries return None unsent.

        Only a ``liveness`` query treats silence as a dead link, and only if
        the printer isn't busy: some printers simply ignore particular queries,
        and that must not knock the push link over at every paper poll.
        """
        loop = asyncio.get_running_loop()
        async with self._query_lock:
            wait = self._late_until - loop.time()
            if wait > LATE_REPLY_GRACE:
                if liveness and not self._is_busy():
                    self._fail_link()  # unacknowledged data: it's gone
                return None
            if wait > 0:
                await asyncio.sleep(wait)
            fut: asyncio.Future[int | None] = loop.create_future()
            sent = False
            try:
                async with self._write_lock:
                    writer = self._writer
                    if writer is None or not self.connected:
                        return None
                    self._reply = fut
                    sent = True
                    writer.write(command)
                    try:
                        await asyncio.wait_for(writer.drain(), self.write_timeout)
                    except OSError, TimeoutError:
                        self._fail_link()
                        return None
                with contextlib.suppress(TimeoutError):
                    return await asyncio.wait_for(fut, self.query_timeout)
                if liveness and not self._is_busy():
                    self._fail_link()
                return None
            finally:
                # Also when cancelled: the printer may still answer.
                self._reply = None
                if sent and (fut.cancelled() or not fut.done()):
                    start = loop.time()
                    if self._is_busy():
                        start = self._last_write + BUSY_GRACE
                    self._late_until = start + LATE_REPLY_GRACE

    @property
    def owes_reply(self) -> bool:
        """Whether the last query is still unanswered, so new ones may be too."""
        return self._late_until > asyncio.get_running_loop().time()

    def _is_busy(self) -> bool:
        """Whether the printer may still be working through print data."""
        if self._writer is None:
            return False
        if asyncio.get_running_loop().time() - self._last_write >= BUSY_GRACE:
            return False
        return not is_unanswered(self._writer.get_extra_info("socket"))

    async def probe(self) -> bool:
        """Check the link, reporting pin 3 if the printer answers.

        False if the link is down or turned out to be dead.
        """
        reply = await self.query(DLE_EOT_PRINTER, liveness=True)
        if reply is not None:
            self._on_status(
                AsbStatus(
                    pin3_high=bool(reply & 0x04),
                    online=not reply & 0x08,
                    cover_open=False,  # not reported by DLE EOT n=1
                    paper_end=False,
                    raw=bytes([reply]),
                )
            )
        return self.connected

    # -- internals ----------------------------------------------------------

    async def _connect(self) -> None:
        self._link_failed.clear()
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(self._host, self._port), self._connect_timeout
        )
        self._reader, self._writer = reader, writer
        # Nothing from the old link counts on this one.
        self._parser = AsbStreamParser(self._dispatch_block, self._dispatch_reply)
        self._last_write = float("-inf")
        self._late_until = 0.0
        self._closed.clear()
        # drain() then waits until the system has all the data, so closing the
        # link right after a job can't cut the job short.
        writer.transport.set_write_buffer_limits(0)
        try:
            writer.write(ASB_ENABLE)
            await asyncio.wait_for(writer.drain(), self.write_timeout)
        except BaseException:
            await self._disconnect()
            raise

    async def _session(self) -> None:
        """Read until EOF, error, or a failed health check."""
        reader = self._reader
        assert reader is not None
        read_task = asyncio.ensure_future(self._read_loop(reader))
        fail_task = asyncio.ensure_future(self._link_failed.wait())
        health_task = asyncio.ensure_future(self._health_loop())
        tasks = {read_task, fail_task, health_task}
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                if task is not fail_task and not task.cancelled():
                    task.result()  # re-raise read/health errors
        finally:
            for task in tasks:
                task.cancel()
            # Not suppress(CancelledError): it would also swallow an unload.
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _read_loop(self, reader: asyncio.StreamReader) -> None:
        while True:
            data = await reader.read(_READ_CHUNK)
            if not data:
                raise ConnectionError("printer closed the connection")
            self._parser.feed(data)

    async def _health_loop(self) -> None:
        """Probe right away (not every printer sends a block on ``GS a``),
        then every ``health_interval``. A probe skipped because a print has
        the line is retried after ``_BUSY_RETRY`` seconds instead."""
        while True:
            async with self._line_free() as free:
                if free:
                    await self.probe()
            await asyncio.sleep(self._health_interval if free else _BUSY_RETRY)

    def _dispatch_block(self, status: AsbStatus) -> None:
        self._on_status(status)

    def _dispatch_reply(self, byte: int) -> None:
        if self._reply is not None and not self._reply.done():
            self._reply.set_result(byte)
            return
        self._late_until = 0.0  # the late reply is in, nothing else is owed
        _LOGGER.debug("Unsolicited real-time status byte %#04x dropped", byte)

    def _fail_link(self) -> None:
        self._link_failed.set()

    async def _disconnect(self) -> None:
        writer = self._writer
        self._reader = None
        self._writer = None
        if self._reply is not None and not self._reply.done():
            # Not cancel(): that would look like the waiting job was cancelled.
            self._reply.set_result(None)
        if writer is None:
            return
        try:
            with contextlib.suppress(Exception):
                writer.write(ASB_DISABLE)
            writer.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(writer.wait_closed(), _CLOSE_TIMEOUT)
        finally:
            writer.transport.abort()  # no-op once closed
            self._closed.set()
