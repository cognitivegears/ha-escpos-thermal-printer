"""Drawer-kick sense input (pin 3): adapter query, coordinator, entity, options."""

from __future__ import annotations

from datetime import timedelta
import socket
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.const import CONF_HOST, CONF_PORT, STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.escpos_printer.capabilities.drawer_sense import (
    known_drawer_sense_method,
    resolve_drawer_sense_method,
)
from custom_components.escpos_printer.const import (
    CONF_CONNECTION_TYPE,
    CONF_DEFAULT_ALIGN,
    CONF_DRAWER_SENSE,
    CONF_DRAWER_SENSE_DEVICE_CLASS,
    CONF_DRAWER_SENSE_INVERT,
    CONNECTION_TYPE_NETWORK,
    CONNECTION_TYPE_USB,
    DOMAIN,
)
from custom_components.escpos_printer.drawer_sense import DRAWER_SENSE_POLL_INTERVAL
from custom_components.escpos_printer.printer.base_adapter import (
    DRAWER_SENSE_QUERY_TIMEOUT,
    _bounded_query_status,
)
from custom_components.escpos_printer.printer.config import NetworkPrinterConfig
from custom_components.escpos_printer.printer.network_adapter import NetworkPrinterAdapter

# Captured at import, before tests/conftest.py's autouse fixture swaps in a
# blocking stub; the local-server tests below put the real one back.
_REAL_CREATE_CONNECTION = socket.create_connection

_GET = "custom_components.escpos_printer.printer.base_adapter.EscposPrinterAdapterBase.get_drawer_pin_high"


class _FakeHass:
    async def async_add_executor_job(self, fn, *args):  # type: ignore[no-untyped-def]
        return fn(*args)


def _adapter_with(printer: Any, *, keepalive: bool = False) -> NetworkPrinterAdapter:
    adapter = NetworkPrinterAdapter(NetworkPrinterConfig(host="1.2.3.4"))
    adapter._connect = lambda: printer  # type: ignore[method-assign]
    if keepalive:
        adapter._keepalive = True
        adapter._printer = printer
    return adapter


# ---------------------------------------------------------------------------
# Bounded read
# ---------------------------------------------------------------------------


def test_bounded_query_sets_and_restores_socket_timeout() -> None:
    printer = MagicMock()
    printer._device.gettimeout.return_value = 60.0
    printer.query_status.return_value = b"\x16"
    assert _bounded_query_status(printer, b"\x10\x04\x01", 1.5) == b"\x16"
    assert [c.args for c in printer._device.settimeout.call_args_list] == [(1.5,), (60.0,)]


def test_bounded_query_timeout_reads_as_empty_and_restores() -> None:
    printer = MagicMock()
    printer._device.gettimeout.return_value = 4.0
    printer.query_status.side_effect = TimeoutError
    assert _bounded_query_status(printer, b"\x10\x04\x01", 1.5) == b""
    printer._device.settimeout.assert_called_with(4.0)


def test_bounded_query_without_socket_falls_through() -> None:
    class _NoSocket:
        def query_status(self, _cmd: bytes) -> bytes:
            return b"\x12"

    assert _bounded_query_status(_NoSocket(), b"\x10\x04\x01", 1.5) == b"\x12"


def test_query_timeout_is_short() -> None:
    # Polled every few seconds under the print lock: must stay well below
    # the poll interval so a silent printer can't stack up work.
    assert DRAWER_SENSE_POLL_INTERVAL.total_seconds() / 2 > DRAWER_SENSE_QUERY_TIMEOUT


# ---------------------------------------------------------------------------
# Adapter
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (b"\x16", True),  # pin 3 HIGH (open circuit): Epson + Rongta, measured
        (b"\x12", False),  # pin 3 LOW (switch closed to ground)
        (b"", None),  # no reply
        (b"\x14", None),  # ASB-shaped byte, not a DLE EOT reply
        (b"\xff", None),  # garbage
    ],
)
@pytest.mark.parametrize("keepalive", [False, True])
async def test_get_drawer_pin_high_parses_reply(
    reply: bytes, expected: bool | None, keepalive: bool
) -> None:
    printer = MagicMock()
    printer.query_status.return_value = reply
    adapter = _adapter_with(printer, keepalive=keepalive)
    direct = MagicMock(return_value=reply)
    adapter._direct_status_query = direct  # type: ignore[method-assign]
    assert await adapter.get_drawer_pin_high(_FakeHass()) is expected  # type: ignore[arg-type]
    if keepalive:
        # Shares the open connection; no second socket.
        printer.query_status.assert_called_once_with(b"\x10\x04\x01")
        direct.assert_not_called()
    else:
        # One raw query; no python-escpos connection (no per-poll log spam).
        direct.assert_called_once_with(b"\x10\x04\x01", DRAWER_SENSE_QUERY_TIMEOUT)
        printer.query_status.assert_not_called()


async def test_get_drawer_pin_high_yields_to_a_print_in_flight() -> None:
    adapter = _adapter_with(MagicMock())
    direct = MagicMock(return_value=b"\x16")
    adapter._direct_status_query = direct  # type: ignore[method-assign]
    adapter._last_drawer_pin_high = False
    async with adapter._lock:
        assert await adapter.get_drawer_pin_high(_FakeHass()) is False  # type: ignore[arg-type]
    direct.assert_not_called()


async def test_get_drawer_pin_high_connect_failure_is_unknown() -> None:
    adapter = _adapter_with(MagicMock())
    adapter._direct_status_query = MagicMock(side_effect=OSError("refused"))  # type: ignore[method-assign]
    assert await adapter.get_drawer_pin_high(_FakeHass()) is None  # type: ignore[arg-type]


async def test_keepalive_connect_failure_is_unknown() -> None:
    adapter = NetworkPrinterAdapter(NetworkPrinterConfig(host="1.2.3.4"))
    adapter._keepalive = True

    def _boom() -> Any:
        raise OSError("connection refused")

    adapter._connect = _boom  # type: ignore[method-assign]
    assert await adapter.get_drawer_pin_high(_FakeHass()) is None  # type: ignore[arg-type]


async def test_keepalive_connection_dropped_after_missing_reply() -> None:
    """A late reply must not be read by the next query: drop the socket."""
    printer = MagicMock()
    printer.query_status.return_value = b""
    adapter = _adapter_with(printer, keepalive=True)
    assert await adapter.get_drawer_pin_high(_FakeHass()) is None  # type: ignore[arg-type]
    assert adapter._printer is None


async def test_keepalive_connection_kept_after_good_reply() -> None:
    printer = MagicMock()
    printer.query_status.return_value = b"\x12"
    adapter = _adapter_with(printer, keepalive=True)
    assert await adapter.get_drawer_pin_high(_FakeHass()) is False  # type: ignore[arg-type]
    assert adapter._printer is printer
    printer.close.assert_not_called()


async def test_silent_query_does_not_flip_printer_offline() -> None:
    adapter = _adapter_with(MagicMock())
    adapter._direct_status_query = MagicMock(return_value=b"")  # type: ignore[method-assign]
    await adapter.get_drawer_pin_high(_FakeHass())  # type: ignore[arg-type]
    assert adapter.get_status() is True  # reachable, just no status reply


class _OneShotServer:
    """Local TCP server: answers the first read with ``reply`` (or stays silent)."""

    def __init__(self, reply: bytes | None) -> None:
        import threading

        self.received = b""
        self._sock = socket.socket()
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(1)
        self.port = self._sock.getsockname()[1]
        self._reply = reply
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        conn, _ = self._sock.accept()
        with conn:
            self.received = conn.recv(16)
            if self._reply is not None:
                conn.sendall(self._reply)
            else:
                conn.recv(16)  # stay silent until the client hangs up

    def close(self) -> None:
        self._thread.join(timeout=5)
        self._sock.close()


@pytest.mark.usefixtures("socket_enabled")
@pytest.mark.parametrize(("reply", "expected"), [(b"\x12", b"\x12"), (None, b"")])
def test_direct_status_query_against_local_server(
    reply: bytes | None, expected: bytes, monkeypatch: Any
) -> None:
    monkeypatch.setattr(socket, "create_connection", _REAL_CREATE_CONNECTION)
    server = _OneShotServer(reply)
    try:
        adapter = NetworkPrinterAdapter(NetworkPrinterConfig(host="127.0.0.1", port=server.port))
        assert adapter._direct_status_query(b"\x10\x04\x01", 0.3) == expected
    finally:
        server.close()
    assert server.received == b"\x10\x04\x01"


@pytest.mark.usefixtures("socket_enabled")
def test_direct_status_query_connect_failure_raises(monkeypatch: Any) -> None:
    monkeypatch.setattr(socket, "create_connection", _REAL_CREATE_CONNECTION)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]  # bound but not listening: refused
        adapter = NetworkPrinterAdapter(NetworkPrinterConfig(host="127.0.0.1", port=port))
        with pytest.raises(OSError):
            adapter._direct_status_query(b"\x10\x04\x01", 0.3)


# ---------------------------------------------------------------------------
# Known-printer table
# ---------------------------------------------------------------------------


def test_known_printers() -> None:
    assert known_drawer_sense_method("TM-T20II") == "push"
    assert known_drawer_sense_method("RP820") == "poll"
    # The RP850P resolves through its alias to the RP820 profile.
    assert known_drawer_sense_method("Rongta RP850P") == "poll"
    assert known_drawer_sense_method("TM-T88V") is None
    assert known_drawer_sense_method(None) is None


@pytest.mark.parametrize(
    ("mode", "profile", "method"),
    [
        ("auto", "TM-T20II", "push"),  # pushes pin-3 changes (measured)
        ("auto", "RP820", "poll"),  # answers polls, never pushes pin 3
        ("auto", "TM-T88V", "poll"),  # unknown: poll works everywhere
        ("auto", None, "poll"),
        ("poll", "TM-T20II", "poll"),  # explicit choice wins
        ("push", "RP820", "push"),
    ],
)
def test_resolve_method(mode: str, profile: str | None, method: str) -> None:
    assert resolve_drawer_sense_method(mode, profile) == method


# ---------------------------------------------------------------------------
# Setup, entity, unload
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _enable_binary_sensor_platform(monkeypatch: Any) -> None:
    import custom_components.escpos_printer.__init__ as cc_init

    monkeypatch.setattr(cc_init, "PLATFORMS", ["notify", "binary_sensor"], raising=False)


async def _setup(hass: Any, options: dict[str, Any], *, connection: str = CONNECTION_TYPE_NETWORK):  # type: ignore[no-untyped-def]
    data: dict[str, Any] = {CONF_HOST: "1.2.3.4", CONF_PORT: 9100, CONF_CONNECTION_TYPE: connection}
    if connection == CONNECTION_TYPE_USB:
        data = {CONF_CONNECTION_TYPE: connection, "vendor_id": 0x04B8, "product_id": 0x0E15}
    entry = MockConfigEntry(domain=DOMAIN, data=data, options=options, title="Printer")
    entry.add_to_hass(hass)
    with (
        patch("escpos.printer.Network", return_value=MagicMock()),
        patch("escpos.printer.Usb", return_value=MagicMock()),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


def _sense_entity_id(hass: Any, entry: MockConfigEntry) -> str | None:
    return er.async_get(hass).async_get_entity_id(
        "binary_sensor", DOMAIN, f"{entry.entry_id}_drawer_sense"
    )


async def test_off_by_default_creates_nothing(hass: Any) -> None:
    with patch(_GET, new=AsyncMock(return_value=True)) as get:
        entry = await _setup(hass, {})
    assert entry.runtime_data.drawer_sense is None
    assert _sense_entity_id(hass, entry) is None
    get.assert_not_called()


async def test_usb_ignores_enabled_option_for_now(hass: Any) -> None:
    with patch(_GET, new=AsyncMock(return_value=True)) as get:
        entry = await _setup(hass, {CONF_DRAWER_SENSE: "poll"}, connection=CONNECTION_TYPE_USB)
    assert entry.runtime_data.drawer_sense is None
    assert _sense_entity_id(hass, entry) is None
    get.assert_not_called()


@pytest.mark.parametrize(
    ("level", "invert", "state"),
    [
        (True, False, STATE_ON),
        (False, False, STATE_OFF),
        (True, True, STATE_OFF),
        (False, True, STATE_ON),
    ],
)
async def test_entity_state_and_invert(hass: Any, level: bool, invert: bool, state: str) -> None:
    with patch(_GET, new=AsyncMock(return_value=level)):
        entry = await _setup(
            hass,
            {
                CONF_DRAWER_SENSE: "poll",
                CONF_DRAWER_SENSE_INVERT: invert,
                CONF_DRAWER_SENSE_DEVICE_CLASS: "door",
            },
        )
        entity_id = _sense_entity_id(hass, entry)
        assert entity_id is not None
        await entry.runtime_data.drawer_sense.async_refresh()
        await hass.async_block_till_done()
    st = hass.states.get(entity_id)
    assert st.state == state
    assert st.attributes.get("device_class") == "door"


async def test_no_reply_makes_entity_unavailable(hass: Any) -> None:
    with patch(_GET, new=AsyncMock(return_value=None)):
        entry = await _setup(hass, {CONF_DRAWER_SENSE: "auto"})
        entity_id = _sense_entity_id(hass, entry)
        assert entity_id is not None
        await entry.runtime_data.drawer_sense.async_refresh()
        await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE


async def test_polls_on_interval_and_stops_after_unload(hass: Any) -> None:
    get = AsyncMock(return_value=True)
    with patch(_GET, new=get):
        entry = await _setup(hass, {CONF_DRAWER_SENSE: "poll"})
        calls = get.await_count
        async_fire_time_changed(
            hass, dt_util.utcnow() + DRAWER_SENSE_POLL_INTERVAL + timedelta(seconds=1)
        )
        await hass.async_block_till_done()
        assert get.await_count > calls

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        after_unload = get.await_count
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=5))
        await hass.async_block_till_done()
    assert get.await_count == after_unload


async def test_setup_does_not_wait_for_a_slow_printer(hass: Any) -> None:
    """The first reading runs in the background; a hung query can't block setup."""
    import asyncio

    started = asyncio.Event()

    async def _hang(*_a: Any, **_k: Any) -> bool:
        started.set()
        await asyncio.sleep(3600)
        return True

    with patch(_GET, new=_hang):
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={CONF_HOST: "1.2.3.4", CONF_PORT: 9100},
            options={CONF_DRAWER_SENSE: "poll"},
            title="Printer",
        )
        entry.add_to_hass(hass)
        with patch("escpos.printer.Network", return_value=MagicMock()):
            assert await asyncio.wait_for(hass.config_entries.async_setup(entry.entry_id), 5)
        # Unload cancels the hung background refresh instead of leaking it.
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


# ---------------------------------------------------------------------------
# Options flow
# ---------------------------------------------------------------------------


async def test_menu_offers_drawer_port_only_on_network(hass: Any) -> None:
    net = MockConfigEntry(domain=DOMAIN, data={CONF_HOST: "1.2.3.4", CONF_PORT: 9100}, title="n")
    usb = MockConfigEntry(
        domain=DOMAIN, data={CONF_CONNECTION_TYPE: CONNECTION_TYPE_USB}, title="u"
    )
    net.add_to_hass(hass)
    usb.add_to_hass(hass)
    r_net = await hass.config_entries.options.async_init(net.entry_id)
    r_usb = await hass.config_entries.options.async_init(usb.entry_id)
    assert "drawer_port" in r_net["menu_options"]
    assert "drawer_port" not in r_usb["menu_options"]


async def test_drawer_port_page_merges_into_existing_options(hass: Any) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: "1.2.3.4", CONF_PORT: 9100},
        options={CONF_DEFAULT_ALIGN: "center"},
        title="Printer",
    )
    entry.add_to_hass(hass)
    with (
        patch("escpos.printer.Network", return_value=MagicMock()),
        patch(_GET, new=AsyncMock(return_value=True)),
    ):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"next_step_id": "drawer_port"}
        )
        assert result["step_id"] == "drawer_port"
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_DRAWER_SENSE: "poll",
                CONF_DRAWER_SENSE_DEVICE_CLASS: "window",
                CONF_DRAWER_SENSE_INVERT: True,
            },
        )
        await hass.async_block_till_done()
    assert result["type"] == "create_entry"
    assert entry.options[CONF_DEFAULT_ALIGN] == "center"
    assert entry.options[CONF_DRAWER_SENSE] == "poll"
    assert entry.options[CONF_DRAWER_SENSE_DEVICE_CLASS] == "window"
    assert entry.options[CONF_DRAWER_SENSE_INVERT] is True


async def test_saving_settings_keeps_drawer_options(hass: Any) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: "1.2.3.4", CONF_PORT: 9100},
        options={CONF_DRAWER_SENSE: "poll", CONF_DRAWER_SENSE_INVERT: True},
        title="Printer",
    )
    entry.add_to_hass(hass)
    with (
        patch("escpos.printer.Network", return_value=MagicMock()),
        patch(_GET, new=AsyncMock(return_value=True)),
    ):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"next_step_id": "settings"}
        )
        result = await hass.config_entries.options.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()
    assert result["type"] == "create_entry"
    assert entry.options[CONF_DRAWER_SENSE] == "poll"
    assert entry.options[CONF_DRAWER_SENSE_INVERT] is True
