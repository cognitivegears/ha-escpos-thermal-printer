"""Tests for the per-printer ``max_image_height`` option.

Covers the options flow (default, round-trip, bounds), the processor cap
at configured and default values, slice-cap scaling for tall prints, and
the renderer <= processor invariant for non-default caps.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.data_entry_flow import InvalidData
from PIL import Image
import probatio as vol
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.escpos_printer.const import (
    CONF_CONNECTION_TYPE,
    CONF_MAX_IMAGE_HEIGHT,
    CONF_TIMEOUT,
    CONNECTION_TYPE_NETWORK,
    DOMAIN,
)
from custom_components.escpos_printer.printer.image_processor import (
    ImageProcessOptions,
    process_image,
)
from custom_components.escpos_printer.security import (
    DEFAULT_MAX_PROCESSED_HEIGHT,
    MAX_PROCESSED_HEIGHT,
    MAX_PROCESSED_HEIGHT_LIMIT,
    MAX_PROCESSED_HEIGHT_MIN,
    MAX_RENDER_HEIGHT_PX,
    MAX_SLICES,
    max_slices_for_height,
    render_height_cap,
)
from custom_components.escpos_printer.text_effects import render_text_image


def _entry(options: dict | None = None) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        version=3,
        title="1.2.3.4:9100",
        data={
            CONF_HOST: "1.2.3.4",
            CONF_PORT: 9100,
            CONF_TIMEOUT: 4.0,
            CONF_CONNECTION_TYPE: CONNECTION_TYPE_NETWORK,
        },
        options=options or {},
        unique_id="1.2.3.4:9100",
    )


async def _open_settings(hass, entry):  # type: ignore[no-untyped-def]
    result = await hass.config_entries.options.async_init(entry.entry_id)
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "settings"}
    )


async def _setup(hass, options: dict | None = None):  # type: ignore[no-untyped-def]
    entry = _entry(options)
    entry.add_to_hass(hass)
    with patch("escpos.printer.Network"):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    hass.config.is_allowed_path = lambda _p: True  # type: ignore[assignment]
    return entry


# ---------------------------------------------------------------------------
# Options flow
# ---------------------------------------------------------------------------


async def test_options_flow_defaults_to_8192_and_roundtrips(hass):  # type: ignore[no-untyped-def]
    entry = _entry()
    entry.add_to_hass(hass)

    result = await _open_settings(hass, entry)
    assert result["type"] == "form"
    schema_defaults = {
        str(key.schema): key.default()
        for key in result["data_schema"].schema
        if key.default and key.default is not vol.UNDEFINED
    }
    assert schema_defaults[CONF_MAX_IMAGE_HEIGHT] == 8192

    with patch("custom_components.escpos_printer.async_setup_entry", return_value=True):
        result2 = await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_TIMEOUT: 4.0, CONF_MAX_IMAGE_HEIGHT: 16384}
        )
        await hass.async_block_till_done()
    assert result2["type"] == "create_entry"
    assert result2["data"][CONF_MAX_IMAGE_HEIGHT] == 16384


@pytest.mark.parametrize("value", [MAX_PROCESSED_HEIGHT_MIN, MAX_PROCESSED_HEIGHT_LIMIT])
async def test_options_flow_accepts_bounds(hass, value):  # type: ignore[no-untyped-def]
    entry = _entry()
    entry.add_to_hass(hass)
    result = await _open_settings(hass, entry)
    with patch("custom_components.escpos_printer.async_setup_entry", return_value=True):
        result2 = await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_TIMEOUT: 4.0, CONF_MAX_IMAGE_HEIGHT: value}
        )
        await hass.async_block_till_done()
    assert result2["data"][CONF_MAX_IMAGE_HEIGHT] == value


@pytest.mark.parametrize(
    "value", [MAX_PROCESSED_HEIGHT_MIN - 1, MAX_PROCESSED_HEIGHT_LIMIT + 1, 0, -8192]
)
async def test_options_flow_rejects_out_of_bounds(hass, value):  # type: ignore[no-untyped-def]
    entry = _entry()
    entry.add_to_hass(hass)
    result = await _open_settings(hass, entry)
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_TIMEOUT: 4.0, CONF_MAX_IMAGE_HEIGHT: value}
        )


async def test_setup_propagates_option_to_adapter(hass):  # type: ignore[no-untyped-def]
    entry = await _setup(hass, {CONF_MAX_IMAGE_HEIGHT: 16384})
    assert entry.runtime_data.adapter.max_image_height == 16384


async def test_setup_defaults_adapter_cap(hass):  # type: ignore[no-untyped-def]
    entry = await _setup(hass)
    assert entry.runtime_data.adapter.max_image_height == DEFAULT_MAX_PROCESSED_HEIGHT


# ---------------------------------------------------------------------------
# Processor cap
# ---------------------------------------------------------------------------


def test_default_constants_unchanged() -> None:
    """Regression: the default caps and the legacy alias stay put."""
    assert DEFAULT_MAX_PROCESSED_HEIGHT == 8192
    assert MAX_PROCESSED_HEIGHT == DEFAULT_MAX_PROCESSED_HEIGHT
    assert MAX_SLICES == 64
    assert ImageProcessOptions().max_height == 8192


def test_process_image_default_rejects_above_8192() -> None:
    process_image(Image.new("L", (10, 8192), 128), ImageProcessOptions(width=10))
    with pytest.raises(ValueError, match=r"exceeds max 8192px.*Max image height"):
        process_image(Image.new("L", (10, 8193), 128), ImageProcessOptions(width=10))


@pytest.mark.parametrize("cap", [512, 1000, 16384])
def test_process_image_honours_configured_cap(cap: int) -> None:
    out = process_image(
        Image.new("L", (10, cap), 128), ImageProcessOptions(width=10, max_height=cap)
    )
    assert out.height == cap
    with pytest.raises(ValueError, match=f"exceeds max {cap}px"):
        process_image(
            Image.new("L", (10, cap + 1), 128), ImageProcessOptions(width=10, max_height=cap)
        )


# ---------------------------------------------------------------------------
# Slice cap
# ---------------------------------------------------------------------------


def test_max_slices_for_height_scaling() -> None:
    assert max_slices_for_height(DEFAULT_MAX_PROCESSED_HEIGHT) == MAX_SLICES
    assert max_slices_for_height(16384) == 128
    assert max_slices_for_height(65536) == 512
    assert max_slices_for_height(9000) == 71  # ceil(64 * 9000 / 8192)
    # Lowering the height cap never tightens the slice cap.
    assert max_slices_for_height(512) == MAX_SLICES


async def test_tall_receipt_prints_in_slices_with_raised_cap(hass, tmp_path):  # type: ignore[no-untyped-def]
    """9662 rows at fragment 128 = 76 slices: over 64, under the scaled 128."""
    await _setup(hass, {CONF_MAX_IMAGE_HEIGHT: 16384})
    img_path = tmp_path / "receipt.png"
    Image.new("L", (16, 9662), color=200).save(img_path)

    fake = MagicMock()
    with patch("escpos.printer.Network", return_value=fake):
        await hass.services.async_call(
            DOMAIN,
            "print_image",
            {"image": str(img_path), "fragment_height": 128, "chunk_delay_ms": 0},
            blocking=True,
        )
    assert fake.image.call_count == 76


async def test_tall_receipt_rejected_with_default_cap(hass, tmp_path):  # type: ignore[no-untyped-def]
    await _setup(hass)
    img_path = tmp_path / "receipt.png"
    Image.new("L", (16, 9662), color=200).save(img_path)

    fake = MagicMock()
    with patch("escpos.printer.Network", return_value=fake):
        with pytest.raises(Exception, match=r"exceeds max 8192px"):
            await hass.services.async_call(
                DOMAIN,
                "print_image",
                {"image": str(img_path), "fragment_height": 256, "chunk_delay_ms": 0},
                blocking=True,
            )
    assert not fake.image.called


async def test_calibration_sheet_fits_lowest_cap(hass):  # type: ignore[no-untyped-def]
    await _setup(hass, {CONF_MAX_IMAGE_HEIGHT: MAX_PROCESSED_HEIGHT_MIN})
    fake = MagicMock()
    with patch("escpos.printer.Network", return_value=fake):
        await hass.services.async_call(DOMAIN, "calibration_print", {}, blocking=True)
    assert fake.image.called


async def test_print_text_image_uses_printer_cap(hass):  # type: ignore[no-untyped-def]
    await _setup(hass, {CONF_MAX_IMAGE_HEIGHT: 1024})
    text = "\n".join(f"line {i}" for i in range(80))
    fake = MagicMock()
    with patch("escpos.printer.Network", return_value=fake):
        with pytest.raises(Exception, match="exceeds maximum 1024px"):
            await hass.services.async_call(
                DOMAIN, "print_text_image", {"text": text}, blocking=True
            )
    assert not fake.image.called


# ---------------------------------------------------------------------------
# Renderer <= processor invariant
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("cap", [512, 1024, 4096, 8192, 9662, 16384, 65536])
def test_render_cap_never_exceeds_processor_cap(cap: int) -> None:
    render_cap = render_height_cap(cap)
    assert render_cap <= cap
    assert render_cap <= MAX_RENDER_HEIGHT_PX


def test_render_text_image_respects_lowered_cap() -> None:
    text = "\n".join(f"line {i}" for i in range(60))
    # Fits at the default renderer cap ...
    img = render_text_image(text, font_size=16, max_width_px=384)
    assert img.height > 512
    # ... but a printer capped at 512 rows refuses it at render time.
    with pytest.raises(ValueError, match="exceeds maximum 512px"):
        render_text_image(text, font_size=16, max_width_px=384, max_feed_px=render_height_cap(512))


def test_render_text_image_cap_is_clamped_to_render_max() -> None:
    """A raised printer cap doesn't lift print_text_image's own bound."""
    text = "\n".join("x" for _ in range(1000))  # ~19k px tall at 16 pt
    with pytest.raises(ValueError, match=f"exceeds maximum {MAX_RENDER_HEIGHT_PX}px"):
        render_text_image(text, font_size=16, max_width_px=384, max_feed_px=65536)
