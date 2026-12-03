"""Network (TCP/IP) printer adapter implementation."""

from __future__ import annotations

import logging
import socket
import time
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from ..security import sanitize_log_message
from .asb_connection import DEFAULT_QUERY_TIMEOUT, DEFAULT_WRITE_TIMEOUT, AsbConnection
from .asb_printer import make_asb_printer
from .base_adapter import EscposPrinterAdapterBase, _get_network_printer
from .config import NetworkPrinterConfig

_LOGGER = logging.getLogger(__name__)


class NetworkPrinterAdapter(EscposPrinterAdapterBase):
    """Adapter for network (TCP/IP) ESC/POS printers."""

    def __init__(self, config: NetworkPrinterConfig) -> None:
        super().__init__(config)
        self._network_config = config
        # Push mode: a shared connection carrying status and print data.
        self._asb: AsbConnection | None = None
        self._asb_printer: Any = None

    @property
    def config(self) -> NetworkPrinterConfig:
        """Return the network printer configuration."""
        return self._network_config

    def _connect(self) -> Any:
        """Create and return a network printer connection."""
        network_class = _get_network_printer()
        return network_class(
            self._network_config.host,
            port=self._network_config.port,
            timeout=self._network_config.timeout,
            profile=self._profile_for_constructor(),
        )

    def attach_asb(self, connection: AsbConnection, hass: HomeAssistant) -> None:
        """Route prints and queries through a push-mode connection."""
        self._asb = connection
        self._asb_printer = make_asb_printer(
            connection,
            hass.loop,
            profile=self._profile_for_constructor(),
            write_timeout=DEFAULT_WRITE_TIMEOUT,
            query_timeout=DEFAULT_QUERY_TIMEOUT,
        )

    def detach_asb(self) -> None:
        self._asb = None
        self._asb_printer = None

    def _push_active(self) -> bool:
        return self._asb is not None and self._asb.connected

    async def _acquire_printer(self, hass: HomeAssistant) -> tuple[Any, bool]:
        """Use the push connection while it is up.

        The printer serves one connection at a time, so opening another
        would block behind it. While the push link is down (reconnect
        backoff), the port is free and the normal per-operation
        connection is used, so printing never depends on push health.
        """
        if self._push_active():
            return self._asb_printer, False
        return await super()._acquire_printer(hass)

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

        if self._push_active():
            # A probe connection would queue behind the push connection on
            # a single-connection printer; the live link is proof enough.
            self._last_check = dt_util.utcnow()
            self._last_ok = self._last_check
            self._notify_status_change(True)
            return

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

    def _direct_status_query(self, command: bytes, timeout: float) -> bytes:
        """One real-time status query over a short-lived raw socket.

        Used by the frequent drawer-sense poll instead of a full
        python-escpos connection: no library setup per poll, and none of
        python-escpos's root-logger INFO lines on every open/close (which
        at a 5 s cadence would flood an INFO-level HA log). Connect is
        capped like the reachability probe; the read at ``timeout``. A
        silent printer reads as ``b""`` (unknown); connect failures raise.
        """
        with socket.create_connection(
            (self._network_config.host, self._network_config.port),
            timeout=min(self._network_config.timeout, 3.0),
        ) as sock:
            sock.settimeout(timeout)
            sock.sendall(command)
            try:
                return sock.recv(16)
            except TimeoutError:
                return b""

    def get_connection_info(self) -> str:
        """Return a human-readable connection info string."""
        return f"{self._network_config.host}:{self._network_config.port}"
