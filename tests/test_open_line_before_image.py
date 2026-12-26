"""An image (or barcode) must not be sent while a text line is still open.

``GS v 0`` is only accepted at the start of a line; mid-line the raster bytes
print as garbage characters.
"""

import base64
from contextlib import contextmanager
import io
from unittest.mock import MagicMock, patch

from homeassistant.const import CONF_HOST, CONF_PORT
from PIL import Image
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.escpos_printer.capabilities.ble_profiles import BlePrinterProfile
from custom_components.escpos_printer.const import DOMAIN
from custom_components.escpos_printer.printer.ble_adapter import BlePrinterAdapter
from custom_components.escpos_printer.printer.config import BluetoothPrinterConfig


def _png() -> str:
    buf = io.BytesIO()
    Image.new("1", (8, 8)).save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


async def _adapter(hass):  # type: ignore[no-untyped-def]
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_HOST: "1.2.3.4", CONF_PORT: 9100})
    entry.add_to_hass(hass)
    with patch("escpos.printer.Network", return_value=MagicMock()):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry.runtime_data.adapter


@contextmanager
def _wire(adapter):  # type: ignore[no-untyped-def]
    """Record what reaches the printer, in order, across all connections."""
    fake = MagicMock()
    with patch.object(adapter, "_connect", return_value=fake):
        yield fake


def _sent(fake):  # type: ignore[no-untyped-def]
    out = []
    for name, args, _ in fake.method_calls:
        if name in ("text", "ln", "_raw"):
            out.append((name, args[0]))
        elif name in ("image", "barcode", "qr", "cut"):
            out.append((name, None))
    return out


async def _text(adapter, hass, text, **kwargs):  # type: ignore[no-untyped-def]
    await adapter.print_text(hass, text=text, cut="none", **kwargs)


async def _image(adapter, hass):  # type: ignore[no-untyped-def]
    await adapter.print_image(hass, image=_png(), cut="none")


async def test_open_line_is_ended_once_before_image_across_connections(hass):  # type: ignore[no-untyped-def]
    adapter = await _adapter(hass)
    with _wire(adapter) as fake:
        await _text(adapter, hass, "total")
        await _image(adapter, hass)
        await _image(adapter, hass)

    assert fake.close.call_count == 3
    # alignment is ignored mid-line, so the newline has to come before set()
    calls = [(name, args) for name, args, _ in fake.method_calls]
    newlines = [i for i, c in enumerate(calls) if c == ("text", ("\n",))]
    assert len(newlines) == 1
    second_print = [name for name, _ in calls].index("close") + 1
    assert "set" not in [name for name, _ in calls[second_print : newlines[0]]]


@pytest.mark.parametrize(
    ("text", "kwargs", "expected"),
    [
        ("done\n", {}, [("text", "done\n")]),
        ("done", {"feed": 1}, [("text", "done"), ("ln", 1)]),
    ],
)
async def test_finished_line_gets_no_extra_newline(hass, text, kwargs, expected):  # type: ignore[no-untyped-def]
    adapter = await _adapter(hass)
    with _wire(adapter) as fake:
        await _text(adapter, hass, text, **kwargs)
        await _image(adapter, hass)

    assert _sent(fake) == [*expected, ("image", None)]


async def test_texts_still_join_and_empty_text_keeps_the_line_open(hass):  # type: ignore[no-untyped-def]
    adapter = await _adapter(hass)
    with _wire(adapter) as fake:
        await _text(adapter, hass, "a")
        await _text(adapter, hass, "b")
        await _text(adapter, hass, "")
        await _image(adapter, hass)

    assert _sent(fake) == [
        ("text", "a"),
        ("text", "b"),
        ("text", ""),
        ("text", "\n"),
        ("image", None),
    ]


@pytest.mark.parametrize("line_height", [None, 30])
@pytest.mark.parametrize(("before", "text"), [("", "item\ntotal 5\n"), ("a", "b\n")])
async def test_failed_text_write_leaves_the_line_open(hass, before, text, line_height):  # type: ignore[no-untyped-def]
    adapter = await _adapter(hass)
    with _wire(adapter) as fake:
        await _text(adapter, hass, before)
        fake.text.side_effect = OSError("timed out")
        with pytest.raises(OSError, match="timed out"):
            await _text(adapter, hass, text, line_height=line_height)
        fake.text.side_effect = None
        fake.reset_mock()
        await _image(adapter, hass)

    assert _sent(fake) == [("text", "\n"), ("image", None)]


@pytest.mark.parametrize("operation", ["feed", "cut", "reset", "qr"])
async def test_operations_that_end_the_line(hass, operation):  # type: ignore[no-untyped-def]
    adapter = await _adapter(hass)
    with _wire(adapter) as fake:
        await _text(adapter, hass, "a")
        if operation == "feed":
            await adapter.feed(hass, lines=1)
        elif operation == "cut":
            await adapter.cut(hass, mode="full")
        elif operation == "reset":
            await adapter.reset(hass)
        else:
            await adapter.print_qr(hass, data="x", cut="none")
        await _image(adapter, hass)

    assert ("text", "\n") not in _sent(fake)


async def test_cut_without_feed_ends_the_line_first(hass):  # type: ignore[no-untyped-def]
    adapter = await _adapter(hass)
    with _wire(adapter) as fake:
        await _text(adapter, hass, "a")
        await adapter.cut(hass, mode="full", feed_before_cut=False)

    assert _sent(fake) == [("text", "a"), ("text", "\n"), ("_raw", b"\x1dVA\x00")]


async def test_barcode_starts_on_a_new_line(hass):  # type: ignore[no-untyped-def]
    adapter = await _adapter(hass)
    with _wire(adapter) as fake:
        await _text(adapter, hass, "a")
        await adapter.print_barcode(hass, code="4006381333931", bc="EAN13", cut="none")
        await _image(adapter, hass)

    assert _sent(fake) == [("text", "a"), ("text", "\n"), ("barcode", None), ("image", None)]


async def test_batch_page_and_text_with_image(hass):  # type: ignore[no-untyped-def]
    adapter = await _adapter(hass)
    with _wire(adapter) as fake:
        async with adapter.batch_connection(hass) as page:
            await page.print_text(text="a")
            await page.print_image(image=_png())
        await adapter.print_text_with_image(
            hass,
            text_kwargs={
                "text": "b",
                "align": None,
                "bold": None,
                "underline": None,
                "width": None,
                "height": None,
                "encoding": None,
            },
            image_kwargs={"image": _png()},
            cut="none",
            feed=0,
        )

    assert _sent(fake) == [
        ("text", "a"),
        ("text", "\n"),
        ("image", None),
        ("text", "b"),
        ("text", "\n"),
        ("image", None),
    ]


async def test_ble_adds_no_blank_line(hass):  # type: ignore[no-untyped-def]
    """BLE rasterizes each text as whole lines, so there is nothing to end."""
    profile = BlePrinterProfile(name="Pocket", width=96, dialect="aiyin")
    config = BluetoothPrinterConfig(mac="AA:BB:CC:DD:EE:FF", ble_profile=profile)
    adapter = BlePrinterAdapter(config, profile)
    adapter._line_open = True
    job = MagicMock()

    await adapter._end_open_line(hass, job)

    assert not job.method_calls
