"""Fake network printer (asyncio TCP server) for ASB / push-mode tests."""

from __future__ import annotations

import asyncio

# Captured from real hardware (geek-port findings doc).
EPSON_PIN_HIGH = bytes.fromhex("14 00 00 0f")
EPSON_PIN_LOW = bytes.fromhex("10 00 00 0f")
RONGTA_COVER_OPEN = bytes.fromhex("34 00 0c 0f")


class FakePrinter:
    """asyncio TCP server standing in for a network printer.

    ``reply``: byte sent for each DLE EOT 1 query (None = stay silent).
    ``close_on_connect``: accept then drop immediately (flapping printer).
    """

    def __init__(self, reply: int | None = 0x16, close_on_connect: bool = False) -> None:
        self.reply = reply
        self.close_on_connect = close_on_connect
        self.silent_from: bytes | None = None  # busy once this arrives
        self.connections = 0
        self.open = 0
        self.max_open = 0
        self.received: list[bytes] = []
        self.writers: list[asyncio.StreamWriter] = []
        self.closed = asyncio.Event()
        self.paused = asyncio.Event()  # set: stop reading, like a stuck printer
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
        self.open += 1
        self.max_open = max(self.max_open, self.open)
        buf = bytearray()
        try:
            while data := await reader.read(256):
                buf.extend(data)
                self.received.append(data)
                if self.silent_from and self.silent_from in data:
                    self.reply = None
                while self.paused.is_set():
                    await asyncio.sleep(0.01)
                # Answer every DLE EOT n, like a real printer; n=1 gets
                # ``reply``, the others a neutral "no error" status byte.
                while (i := buf.find(b"\x10\x04")) != -1 and len(buf) >= i + 3:
                    n = buf[i + 2]
                    del buf[: i + 3]
                    if self.reply is None:
                        continue
                    writer.write(bytes([self.reply if n == 1 else 0x12]))
                    await writer.drain()
        except ConnectionError:
            pass
        finally:
            self.open -= 1
            self.closed.set()
            writer.close()

    async def push(self, data: bytes) -> None:
        writer = self.writers[-1]
        writer.write(data)
        await writer.drain()

    def all_bytes(self) -> bytes:
        return b"".join(self.received)

    async def stop(self) -> None:
        self.paused.clear()
        for writer in self.writers:
            writer.close()
        assert self._server is not None
        self._server.close()
        await self._server.wait_closed()
        async with asyncio.timeout(3):
            while self.open:
                await asyncio.sleep(0.01)
        await asyncio.sleep(0)  # let the last handler return
