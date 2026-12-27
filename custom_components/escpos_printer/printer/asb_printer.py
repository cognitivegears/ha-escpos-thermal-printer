"""python-escpos printer that sends through a shared AsbConnection.

Print operations run unchanged in executor threads against a python-escpos
printer object; this one forwards writes and real-time queries to the
event-loop-owned :class:`AsbConnection`, so a push-mode printer keeps a
single TCP connection for status and print data.

Every hand-off to the loop is bounded, and calling from the event loop
itself is refused (it would deadlock waiting on its own loop).
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
import concurrent.futures
import functools
from typing import Any

from .asb_connection import LATE_REPLY_GRACE, AsbConnection

# Margin over the connection's own timeouts so the connection, not this
# wrapper, is what normally reports a stalled write or silent printer.
_HANDOFF_MARGIN = 2.0


@functools.cache
def _asb_printer_class() -> type[Any]:
    """Late-import ``Escpos`` and return the subclass.

    Defined once: ``image_operations`` caches by class, so one per job would
    leak. Tests that swap ``escpos.escpos`` call ``cache_clear()``.
    """
    from escpos.escpos import Escpos  # noqa: PLC0415

    class AsbStreamPrinter(Escpos):
        """Escpos whose bytes travel over the shared ASB connection."""

        def __init__(
            self, connection: AsbConnection, loop: asyncio.AbstractEventLoop, profile: Any
        ) -> None:
            super().__init__(profile=profile)
            self._connection = connection
            self._loop = loop
            self._link = connection.link  # this job ends with it

        def _call(self, coro: Coroutine[Any, Any, Any], timeout: float) -> Any:
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is self._loop:
                coro.close()
                raise RuntimeError("AsbStreamPrinter must not be used on the event loop")
            future = asyncio.run_coroutine_threadsafe(coro, self._loop)
            try:
                return future.result(timeout + _HANDOFF_MARGIN)
            except concurrent.futures.TimeoutError as err:
                future.cancel()
                raise TimeoutError("printer connection did not respond") from err

        def _raw(self, msg: bytes) -> None:
            connection = self._connection
            self._call(connection.write(bytes(msg), self._link), connection.write_timeout)

        def query_status(self, mode: bytes) -> bytes:
            connection = self._connection
            reply = self._call(
                connection.query(bytes(mode)),
                connection.write_timeout + connection.query_timeout + LATE_REPLY_GRACE,
            )
            return b"" if reply is None else bytes([reply])

        def _read(self) -> bytes:
            # Replies are demultiplexed by the connection; see query_status.
            return b""

        def open(self, *_args: Any, **_kwargs: Any) -> None:
            """The connection is owned by AsbConnection."""

        def close(self) -> None:
            """The connection is owned by AsbConnection."""

    return AsbStreamPrinter


def make_asb_printer(
    connection: AsbConnection, loop: asyncio.AbstractEventLoop, *, profile: Any
) -> Any:
    """Build a printer object for one job."""
    return _asb_printer_class()(connection, loop, profile)
