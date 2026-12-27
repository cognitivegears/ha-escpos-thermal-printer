"""Network (TCP/IP) printer adapter implementation."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import contextlib
import functools
import logging
import socket
import time
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from ..security import sanitize_log_message
from .asb_connection import (
    AsbConnection,
    is_unanswered,
)
from .asb_printer import make_asb_printer
from .base_adapter import (
    EscposPrinterAdapterBase,
    _conformant_status_byte,
    _get_network_printer,
)
from .config import NetworkPrinterConfig

_LOGGER = logging.getLogger(__name__)

# How long an idle connection is kept for the next job. Printers such as the
# TM-T20II buffer each connection separately and can print back-to-back jobs
# out of order, so a burst has to share one connection.
# shortcut: a printer still busy with its buffer after this long could shuffle,
# raise it if that is ever seen.
_HOLD_SECONDS = 5.0

# Well below the poll interval, so a silent printer can't tie up the print lock.
DRAWER_SENSE_QUERY_TIMEOUT = 1.5


def _close_socket(sock: socket.socket) -> None:
    with contextlib.suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)
    sock.close()


def _is_open(sock: socket.socket) -> bool:
    """Whether the printer is still there. Discards late status replies."""
    timeout = sock.gettimeout()
    try:
        sock.setblocking(False)
        for _ in range(16):
            if not sock.recv(256):
                return False
    except BlockingIOError:
        sock.settimeout(timeout)
        return not is_unanswered(sock)
    except OSError:
        return False  # reset by the printer
    return False


class NetworkPrinterAdapter(EscposPrinterAdapterBase):
    """Adapter for network (TCP/IP) ESC/POS printers."""

    def __init__(self, config: NetworkPrinterConfig) -> None:
        super().__init__(config)
        self._network_config = config
        # Connection left open by the last job (at most one). A list because
        # its pop() is atomic: _connect runs on executor threads.
        self._held: list[socket.socket] = []
        self._hold_task: asyncio.Task[None] | None = None
        self._stopped = False
        self._drawer_missed = False  # the last drawer pin query got no answer
        # Push mode: a shared connection carrying status and print data.
        self._asb: AsbConnection | None = None

    @property
    def config(self) -> NetworkPrinterConfig:
        """Return the network printer configuration."""
        return self._network_config

    def _connect(self) -> Any:
        """Create a network printer, reusing the held connection if it's still open."""
        network_class = _get_network_printer()
        printer = network_class(
            self._network_config.host,
            port=self._network_config.port,
            timeout=self._network_config.timeout,
            profile=self._profile_for_constructor(),
        )
        try:
            sock = self._held.pop()
        except IndexError:
            return printer
        if _is_open(sock):
            printer.device = sock
        else:
            _close_socket(sock)
        return printer

    async def _acquire_printer(self, hass: HomeAssistant) -> tuple[Any, bool]:
        """Acquire a printer that remembers if sending to it ever failed.

        Some callers carry on after a failed send (an unsupported cut, a
        calibration pattern), but the printer may be left mid-command, so the
        next job needs a fresh connection.
        """
        if push_printer := await self._push_printer(hass):
            return push_printer, False
        printer, owned = await super()._acquire_printer(hass)
        if owned and isinstance(printer.device, socket.socket):
            send = printer._raw

            def _raw(msg: bytes) -> None:
                try:
                    send(msg)
                except OSError:
                    printer.send_failed = True
                    raise

            printer.send_failed = False
            printer._raw = _raw
        return printer, owned

    async def _release_printer(
        self,
        hass: HomeAssistant,
        printer: Any,
        *,
        owned: bool,
        failed: bool = False,
        notify_status: bool = True,
    ) -> None:
        """Hold a healthy connection for the next job instead of closing it."""
        if self._asb is not None and not owned:
            # After a failure the printer may be left mid-command.
            await (self._asb.drop() if failed else self._asb.rearm())
        # A print still queued when the entry unloads must not hold: the
        # reloaded entry's adapter needs the printer.
        hold = (
            self._network_config.hold_connection
            and owned
            and not failed
            and not self._stopped
            and not getattr(printer, "send_failed", True)
        )
        sock = printer.device if hold else None
        if not isinstance(sock, socket.socket):
            await super()._release_printer(
                hass, printer, owned=owned, failed=failed, notify_status=notify_status
            )
            return
        # Hold only the socket: a reused printer object would carry this job's
        # codepage into the next one. Detach it, or python-escpos closes it
        # when the object is garbage collected.
        printer.device = False
        self._held.append(sock)
        if self._hold_task is not None:
            self._hold_task.cancel()
        self._hold_task = hass.async_create_background_task(
            self._expire_held(hass), "escpos_printer held connection"
        )

    async def _expire_held(self, hass: HomeAssistant) -> None:
        """Close the held connection once no job has used it for a while."""
        await asyncio.sleep(_HOLD_SECONDS)
        async with self._lock:
            await hass.async_add_executor_job(self._close_held)

    def _close_held(self) -> None:
        with contextlib.suppress(IndexError):
            _close_socket(self._held.pop())

    @contextlib.asynccontextmanager
    async def exclusive(self, hass: HomeAssistant) -> AsyncIterator[None]:
        """Keep this adapter off the printer while a config flow connects to it."""
        async with self._lock:
            await hass.async_add_executor_job(self._close_held)
            if self._asb is not None:
                await self._asb.drop()  # reconnects once the lock is free
            yield

    async def stop(self, hass: HomeAssistant | None = None) -> None:
        """Stop the adapter and close any held connection."""
        self._stopped = True
        await super().stop(hass)
        if self._asb is not None:
            async with self._lock:
                await self._asb.drop()
        if self._hold_task is not None:
            self._hold_task.cancel()
            self._hold_task = None
        if hass is not None:
            await hass.async_add_executor_job(self._close_held)
        else:
            self._close_held()

    def attach_asb(self, connection: AsbConnection) -> None:
        """Route prints and queries through a push-mode connection."""
        self._asb = connection

    def detach_asb(self) -> None:
        self._asb = None

    def push_answered(self, pin_high: bool) -> None:
        """The printer sent its status over the push link, so it's online."""
        self._last_drawer_pin_high = pin_high
        self._last_ok = self._last_check = dt_util.utcnow()
        self._notify_status_change(True)

    async def _too_busy_to_answer(self) -> bool:
        return self._asb is not None and await self._asb.probe() and self._asb.owes_reply

    @contextlib.asynccontextmanager
    async def push_line_free(self) -> AsyncIterator[bool]:
        """Keep jobs waiting while the push link connects or checks itself.

        Yields False if a print has the printer, or its connection is held for
        the next one. The poll lock makes a paper check wait, not skip.
        """
        async with self._status_poll_lock, self._probe_lock_or_skip() as acquired:
            yield acquired and not self._held and not self._stopped

    async def _push_printer(self, hass: HomeAssistant) -> Any | None:
        """A printer that sends over the push link, or None if that is down.

        The link is checked first: a printer that lost power never closes it,
        and the job would vanish. While it's down, jobs use a normal
        connection, so printing never depends on push.
        """
        if self._asb is None:
            return None
        if not await self._asb.probe():
            # Closed first: most printers take one connection at a time.
            await self._asb.drop()
            return None
        # A new object per job: a reused one would carry this job's codepage
        # into the next. In a thread, since it loads the printer profile.
        return await hass.async_add_executor_job(
            functools.partial(
                make_asb_printer,
                self._asb,
                hass.loop,
                profile=self._profile_for_constructor(),
            )
        )

    async def _status_check(self, hass: HomeAssistant) -> None:
        """Non-invasive TCP reachability check for network printers.

        P-M2: skip the probe entirely if a print is in flight. Opening a
        second TCP connection to the same printer mid-print can flap
        bandwidth-constrained transports (Bluetooth/USB-IP via TCP
        gateway). The status sensor stays at its last-known value
        until the print completes — strictly better than corrupting an
        active job.
        """

        def _probe() -> tuple[bool, str | None, int | None]:
            # A printer that takes one connection would refuse a second one.
            if self._held and _is_open(self._held[0]):
                return True, None, self._last_latency_ms
            start = time.perf_counter()
            try:
                with socket.create_connection(
                    (self._network_config.host, self._network_config.port),
                    timeout=min(self._network_config.timeout, 3.0),
                ):
                    latency_ms = int((time.perf_counter() - start) * 1000)
                    return True, None, latency_ms
            except OSError as e:
                latency_ms = int((time.perf_counter() - start) * 1000)
                return False, str(e), latency_ms

        async with self._probe_lock_or_skip() as acquired:
            if not acquired:
                _LOGGER.debug("Skipping network status probe; print in flight")
                return
            if self._asb is not None and await self._asb.probe():
                ok, err, latency_ms = True, None, self._last_latency_ms
            else:
                if self._asb is not None:
                    await self._asb.drop()  # closed before the check connects
                ok, err, latency_ms = await hass.async_add_executor_job(_probe)
        now = dt_util.utcnow()
        self._last_check = now
        self._last_latency_ms = latency_ms
        if ok:
            self._last_ok = now
            self._last_error_reason = None
        else:
            self._last_error = now
            self._last_error_reason = sanitize_log_message(err or "unreachable")
        if not ok and self._status != ok:
            _LOGGER.warning(
                "Printer %s:%s not reachable",
                self._network_config.host,
                self._network_config.port,
            )
        self._notify_status_change(ok)

    async def get_drawer_pin_high(self, hass: HomeAssistant) -> bool | None:
        """Read drawer-kick pin 3 (DLE EOT 1, bit 2). True = HIGH.

        HIGH means the pin's pull-up wins: nothing connected, or the switch
        between pin 3 and ground is open. ``None`` means unknown (unreachable,
        no reply, or an invalid one); a level is never guessed.

        Never uses a print's connection. A busy printer may answer late, and
        that reply could be misread, or closing the connection to avoid it
        could put prints out of order. So while a print runs, or its connection
        is held for the next one, this returns the last known level. The same
        goes for one missed answer, since a busy printer may refuse or ignore
        the query. Two in a row mean unknown, and offline if it can't be reached.
        """
        # The poll lock makes a paper check wait for this one: finding the
        # operation lock taken, it would skip and stay unknown for 5 minutes.
        async with self._status_poll_lock, self._probe_lock_or_skip() as acquired:
            if not acquired or self._held:
                return self._last_drawer_pin_high
            if self._asb is not None:
                if not await self._asb.probe():
                    self._last_drawer_pin_high = None
                return self._last_drawer_pin_high
            query = asyncio.ensure_future(hass.async_add_executor_job(self._query_pin_3))
            try:
                await asyncio.wait([query])
                raw = query.result()
            except asyncio.CancelledError:
                # The thread can't be stopped. Keep prints waiting until its
                # connection is closed (a few seconds at most).
                await asyncio.wait([query])
                query.exception()  # retrieved, so asyncio doesn't log it
                raise
            except OSError as err:
                _LOGGER.debug("Drawer sense query failed: %s", sanitize_log_message(str(err)))
                raw = b""
                if self._drawer_missed:
                    self._last_check = self._last_error = dt_util.utcnow()
                    self._last_error_reason = sanitize_log_message(str(err))
                    self._notify_status_change(False)
            else:
                await self._mark_success()
            byte = _conformant_status_byte(raw)
            if byte is not None:
                self._last_drawer_pin_high = bool(byte & 0x04)
            elif self._drawer_missed:
                self._last_drawer_pin_high = None
            self._drawer_missed = byte is None
            return self._last_drawer_pin_high

    def _query_pin_3(self) -> bytes:
        """Ask for the printer status over a short-lived raw socket.

        Not python-escpos: it logs two INFO lines per connection, which would
        flood the log every 5 seconds. Raises only if it can't connect; no
        answer after that reads as ``b""``.
        """
        with socket.create_connection(
            (self._network_config.host, self._network_config.port),
            timeout=min(self._network_config.timeout, 3.0),
        ) as sock:
            sock.settimeout(DRAWER_SENSE_QUERY_TIMEOUT)
            try:
                sock.sendall(b"\x10\x04\x01")
                return sock.recv(16)
            except OSError:
                return b""

    def get_connection_info(self) -> str:
        """Return a human-readable connection info string."""
        return f"{self._network_config.host}:{self._network_config.port}"
