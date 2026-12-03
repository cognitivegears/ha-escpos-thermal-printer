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
from collections import deque
from collections.abc import Awaitable, Callable
import contextlib
from dataclasses import dataclass
import logging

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
_MAX_PENDING_QUERIES = 4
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
_HEALTH_RETRY = 1.0  # seconds before retrying a health probe skipped for a print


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

    ``can_probe()`` lets the owner veto the periodic health query (for
    example while a print job holds the printer), so a real-time query is
    never interleaved with a print's data stream.
    """

    def __init__(
        self,
        host: str,
        port: int,
        *,
        on_status: Callable[[AsbStatus], None],
        on_connected: Callable[[bool], None],
        can_probe: Callable[[], bool] = lambda: True,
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
        self._can_probe = can_probe
        self._connect_timeout = connect_timeout
        self._write_timeout = write_timeout
        self._query_timeout = query_timeout
        self._health_interval = health_interval
        self._backoff_initial = backoff_initial
        self._backoff_max = backoff_max
        self._backoff_sleep = backoff_sleep
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._write_lock = asyncio.Lock()
        self._query_lock = asyncio.Lock()
        self._late_until = 0.0
        self._pending: deque[asyncio.Future[int]] = deque()
        self._parser = AsbStreamParser(self._dispatch_block, self._dispatch_reply)
        self._link_failed = asyncio.Event()

    @property
    def connected(self) -> bool:
        return self._writer is not None

    # -- public API (event loop only) ---------------------------------------

    async def run(self) -> None:
        """Connect, read, and reconnect until cancelled.

        Backoff only resets after a session that stayed up for
        ``STABLE_SESSION`` seconds, so a printer that accepts and then
        immediately drops the connection is retried at a slowing pace (up
        to ``backoff_max``), not every second. Up/down is logged once per
        transition; anything unexpected is logged and retried instead of
        killing the task.
        """
        loop = asyncio.get_running_loop()
        backoff = self._backoff_initial
        reported_up = False
        try:
            while True:
                try:
                    await self._connect()
                except (OSError, TimeoutError) as err:
                    _LOGGER.debug("ASB connect to %s failed: %s", self._host, err)
                except Exception:
                    _LOGGER.exception("Unexpected error connecting to %s", self._host)
                else:
                    started = loop.time()
                    if not reported_up:
                        _LOGGER.info("Printer %s: status push connected", self._host)
                        reported_up = True
                    self._on_connected(True)
                    try:
                        await self._session()
                    except (OSError, TimeoutError, ConnectionError) as err:
                        _LOGGER.debug("ASB session with %s ended: %s", self._host, err)
                    except Exception:
                        _LOGGER.exception("Unexpected error in status push for %s", self._host)
                    # Not in a finally: on cancellation (unload / shutdown) the
                    # owner is tearing down and must not be called back.
                    await self._disconnect()
                    self._on_connected(False)
                    if loop.time() - started >= STABLE_SESSION:
                        backoff = self._backoff_initial
                if reported_up and backoff >= self._backoff_max:
                    _LOGGER.info("Printer %s: status push disconnected, retrying", self._host)
                    reported_up = False
                await self._backoff_sleep(backoff)
                backoff = min(backoff * 2, self._backoff_max)
        finally:
            await self._disconnect()

    async def write(self, data: bytes) -> None:
        """Write bytes for a print job. Raises ConnectionError if down."""
        async with self._write_lock:
            writer = self._writer
            if writer is None:
                raise ConnectionError("printer connection is down")
            writer.write(data)
            try:
                await asyncio.wait_for(writer.drain(), self._write_timeout)
            except (OSError, TimeoutError) as err:
                self._fail_link()
                raise ConnectionError(f"write failed: {err}") from err

    async def query(self, command: bytes, *, liveness: bool = False) -> int | None:
        """Send a real-time status query and return the reply byte.

        Returns None if the link is down or the printer doesn't answer in
        time. Queries run one at a time; after an unanswered one, the next
        waits out ``LATE_REPLY_GRACE`` so a late reply can't be misread.

        Only a ``liveness`` query (the health check) treats silence as a
        dead link: some printers simply ignore particular queries, and that
        must not knock the push link over every time the paper is polled.
        """
        loop = asyncio.get_running_loop()
        async with self._query_lock:
            wait = self._late_until - loop.time()
            if wait > 0:
                await asyncio.sleep(min(wait, LATE_REPLY_GRACE))
            async with self._write_lock:
                writer = self._writer
                if writer is None or len(self._pending) >= _MAX_PENDING_QUERIES:
                    return None
                fut: asyncio.Future[int] = loop.create_future()
                self._pending.append(fut)
                try:
                    writer.write(command)
                    await asyncio.wait_for(writer.drain(), self._write_timeout)
                except OSError, TimeoutError:
                    self._discard(fut)
                    self._fail_link()
                    return None
            try:
                return await asyncio.wait_for(fut, self._query_timeout)
            except TimeoutError:
                self._discard(fut)
                self._late_until = loop.time() + LATE_REPLY_GRACE
                if liveness:
                    self._fail_link()
                return None

    # -- internals ----------------------------------------------------------

    async def _connect(self) -> None:
        self._link_failed.clear()
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(self._host, self._port), self._connect_timeout
        )
        self._reader, self._writer = reader, writer
        try:
            writer.write(ASB_ENABLE)
            await asyncio.wait_for(writer.drain(), self._write_timeout)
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
            for task in tasks:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task

    async def _read_loop(self, reader: asyncio.StreamReader) -> None:
        while True:
            data = await reader.read(_READ_CHUNK)
            if not data:
                raise ConnectionError("printer closed the connection")
            self._parser.feed(data)

    async def _health_loop(self) -> None:
        """Probe right away (not every printer sends a block on ``GS a``),
        then every ``health_interval``. A probe skipped because a print owns
        the line is retried after ``_HEALTH_RETRY`` seconds instead."""
        while True:
            performed = await self._health_probe()
            await asyncio.sleep(self._health_interval if performed else _HEALTH_RETRY)

    async def _health_probe(self) -> bool:
        """Run one liveness query; False if skipped because the line is busy."""
        if not self._can_probe():
            return False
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
        return True

    def _dispatch_block(self, status: AsbStatus) -> None:
        self._on_status(status)

    def _dispatch_reply(self, byte: int) -> None:
        while self._pending:
            fut = self._pending.popleft()
            if not fut.done():
                fut.set_result(byte)
                return
        _LOGGER.debug("Unsolicited real-time status byte %#04x dropped", byte)

    def _discard(self, fut: asyncio.Future[int]) -> None:
        with contextlib.suppress(ValueError):
            self._pending.remove(fut)
        fut.cancel()

    def _fail_link(self) -> None:
        self._link_failed.set()

    async def _disconnect(self) -> None:
        writer = self._writer
        self._reader = None
        self._writer = None
        self._late_until = 0.0  # a new connection carries no late replies
        while self._pending:
            self._pending.popleft().cancel()
        if writer is None:
            return
        with contextlib.suppress(Exception):
            writer.write(ASB_DISABLE)
        writer.close()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(writer.wait_closed(), 2.0)
