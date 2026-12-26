"""Network (TCP/IP) printer adapter implementation."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import contextlib
import logging
import socket
import sys
import time
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from ..security import sanitize_log_message
from .base_adapter import EscposPrinterAdapterBase, _get_network_printer
from .config import NetworkPrinterConfig

_LOGGER = logging.getLogger(__name__)

# How long an idle connection is kept for the next job. Printers such as the
# TM-T20II buffer each connection separately and can print back-to-back jobs
# out of order, so a burst has to share one connection.
# shortcut: a printer still busy with its buffer after this long could shuffle,
# raise it if that is ever seen.
_HOLD_SECONDS = 5.0

# Not every Python build has socket.TCP_INFO. The number is fixed on Linux.
_LINUX_TCP_INFO = 11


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
        return not _is_unanswered(sock)
    except OSError:
        return False  # reset by the printer
    return False


def _is_unanswered(sock: socket.socket) -> bool:
    """Whether the kernel is resending data the printer hasn't acknowledged.

    A printer that lost power or network never closes its side, and writes to
    it still succeed, so this is the only sign that it's gone.
    """
    if sys.platform == "linux":
        with contextlib.suppress(OSError):
            # Byte 2 of struct tcp_info is tcpi_retransmits.
            return sock.getsockopt(socket.IPPROTO_TCP, _LINUX_TCP_INFO, 8)[2] > 0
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
            yield

    async def stop(self, hass: HomeAssistant | None = None) -> None:
        """Stop the adapter and close any held connection."""
        self._stopped = True
        await super().stop(hass)
        if self._hold_task is not None:
            self._hold_task.cancel()
            self._hold_task = None
        if hass is not None:
            await hass.async_add_executor_job(self._close_held)
        else:
            self._close_held()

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

    def get_connection_info(self) -> str:
        """Return a human-readable connection info string."""
        return f"{self._network_config.host}:{self._network_config.port}"
