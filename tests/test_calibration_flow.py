"""Tests for the calibration wizard's impl + width steps (options flow)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, unquote, urlparse

from homeassistant.components import persistent_notification as pn
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT
import probatio as vol
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.escpos_printer._config_flow.calibration import CODEPAGE_CANDIDATES
from custom_components.escpos_printer.capabilities.loader import _get_capabilities
from custom_components.escpos_printer.const import (
    CONF_BT_MAC,
    CONF_CODEPAGE,
    CONF_CONNECTION_TYPE,
    CONF_DETECTED_MANUFACTURER,
    CONF_DETECTED_MODEL,
    CONF_IMPL,
    CONF_LINE_WIDTH,
    CONF_MAC_ADDRESS,
    CONF_PRODUCT_ID,
    CONF_PROFILE,
    CONF_SERIAL_PORT,
    CONF_TIMEOUT,
    CONF_VENDOR_ID,
    CONF_WIDTH_PIXELS,
    CONNECTION_TYPE_NETWORK,
    CONNECTION_TYPE_USB,
    DOMAIN,
)


def test_read_versions_falls_back_to_manifest_json(monkeypatch):  # type: ignore[no-untyped-def]
    """A missing installed-package record must not crash the summary step --
    fall back to reading the version straight out of manifest.json."""
    from importlib.metadata import PackageNotFoundError
    import json
    from pathlib import Path

    from custom_components.escpos_printer._config_flow import calibration_steps

    def _raise_not_found(name):  # type: ignore[no-untyped-def]
        raise PackageNotFoundError(name)

    monkeypatch.setattr(calibration_steps, "pkg_version", _raise_not_found)

    integration_version, escpos_version = calibration_steps._read_versions()

    manifest_path = Path(calibration_steps.__file__).resolve().parent.parent / "manifest.json"
    expected_version = json.loads(manifest_path.read_text())["version"]
    assert integration_version == expected_version
    assert escpos_version == "?"


def test_codepage_candidates_are_real_encodings():
    """Every CODEPAGE_CANDIDATES entry must be a real, correctly-spelled encoding.

    A misspelled name (e.g. underscore vs hyphen) would still "print" --
    python-escpos swallows the charcode() failure inside print_operations'
    broad except -- so a bad spelling here is otherwise silently unverifiable.
    """
    real_encodings = set(_get_capabilities()["encodings"])
    missing = [cp for cp in CODEPAGE_CANDIDATES if cp not in real_encodings]
    assert not missing, f"CODEPAGE_CANDIDATES has unknown encoding name(s): {missing}"


def _make_entry(
    hass,
    *,
    loaded: bool = True,
    options: dict | None = None,
    data_extra: dict | None = None,
    connection_type: str = CONNECTION_TYPE_NETWORK,
    unique_id: str = "1.2.3.4:9100",
) -> tuple[MockConfigEntry, MagicMock]:
    """A MockConfigEntry with a mock adapter wired onto runtime_data.

    ``unique_id`` also becomes the entry title -- overridable so a test
    can prove a value (e.g. a USB unique_id carrying a serial number)
    never leaks via ``entry.title``, which ``build_share_url`` must never
    read from in the first place.
    """
    data: dict = {CONF_CONNECTION_TYPE: connection_type}
    if connection_type == CONNECTION_TYPE_NETWORK:
        data[CONF_HOST] = "1.2.3.4"
        data[CONF_PORT] = 9100
    if data_extra:
        data.update(data_extra)
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        title=unique_id,
        data=data,
        options=options or {},
        unique_id=unique_id,
    )
    entry.add_to_hass(hass)
    if loaded:
        entry.mock_state(hass, ConfigEntryState.LOADED)
    adapter = MagicMock()
    # Calibration prints through a single-connection batch page
    # (adapter.batch_connection). The page's mocks are aliased onto the
    # adapter so assertions read naturally as adapter.print_text/_image.
    page = MagicMock()
    page.print_text = AsyncMock()
    page.print_image = AsyncMock()
    page.cut_and_feed = AsyncMock()

    @asynccontextmanager
    async def _batch_connection(hass):  # type: ignore[no-untyped-def]
        yield page

    adapter.batch_connection = _batch_connection
    adapter.print_text = page.print_text
    adapter.print_image = page.print_image
    adapter.page_cut_and_feed = page.cut_and_feed
    entry.runtime_data = SimpleNamespace(adapter=adapter)
    return entry, adapter


async def _open_calibrate(hass, entry):  # type: ignore[no-untyped-def]
    """Hop through the init menu and the confirm screen to land on the impl step.

    If the entry isn't loaded, ``async_step_calibrate`` aborts before the
    confirm screen ever shows -- return that abort result as-is rather
    than submitting a second, now-nonexistent flow.
    """
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "calibrate"}
    )
    if result["type"] != "form" or result.get("step_id") != "calibrate_confirm":
        return result
    return await hass.config_entries.options.async_configure(result["flow_id"], {"action": "start"})


async def test_calibrate_aborts_when_entry_not_loaded(hass):  # type: ignore[no-untyped-def]
    """Calibration requires a live adapter; an unloaded entry aborts."""
    entry, _adapter = _make_entry(hass, loaded=False)

    result = await _open_calibrate(hass, entry)

    assert result["type"] == "abort"
    assert result["reason"] == "printer_not_ready"


async def test_calibrate_shows_paper_cost_confirm_screen_first(hass):  # type: ignore[no-untyped-def]
    """The wizard's very first screen is the paper-cost confirmation --
    no test page is printed until the user starts it."""
    entry, adapter = _make_entry(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "calibrate"}
    )

    assert result["type"] == "form"
    assert result["step_id"] == "calibrate_confirm"
    assert adapter.print_text.await_count == 0
    assert adapter.print_image.await_count == 0


async def test_calibrate_confirm_cancel_aborts_without_printing(hass):  # type: ignore[no-untyped-def]
    """Cancelling the confirm screen aborts calibration_discarded, nothing printed."""
    entry, adapter = _make_entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "calibrate"}
    )

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"], {"action": "cancel"}
    )

    assert result2["type"] == "abort"
    assert result2["reason"] == "calibration_discarded"
    assert adapter.print_text.await_count == 0
    assert adapter.print_image.await_count == 0


async def test_calibrate_confirm_start_advances_to_impl_step(hass):  # type: ignore[no-untyped-def]
    """Starting the confirm screen advances into the impl step (which prints)."""
    entry, adapter = _make_entry(hass)

    result = await _open_calibrate(hass, entry)

    assert result["type"] == "form"
    assert result["step_id"] == "calibrate_impl"
    # header + 3 labels (the trailing feed and cut is not text)
    assert adapter.print_text.await_count == 4
    adapter.page_cut_and_feed.assert_awaited_once_with("partial", 5)


async def test_calibration_page_is_not_cut_without_a_cutter(hass):  # type: ignore[no-untyped-def]
    """A profile without a cutter only gets the feed."""
    entry, adapter = _make_entry(hass, data_extra={CONF_PROFILE: "POS-5890"})

    await _open_calibrate(hass, entry)

    adapter.page_cut_and_feed.assert_awaited_once_with("none", 5)


async def test_calibrate_prints_impl_candidates_and_shows_form(hass):  # type: ignore[no-untyped-def]
    """Entering the impl step prints a labeled page per candidate, in order."""
    entry, adapter = _make_entry(hass)

    result = await _open_calibrate(hass, entry)

    assert result["type"] == "form"
    assert result["step_id"] == "calibrate_impl"
    assert result.get("errors") in (None, {})

    # header + 3 labels (the trailing feed and cut is not text)
    assert adapter.print_text.await_count == 4
    texts = [call.kwargs["text"] for call in adapter.print_text.await_args_list]
    # First print is the on-paper title + instruction header.
    assert texts[0].startswith("= CALIBRATE 1/4")
    # Labels must carry their own newline: they print with feed=0, and
    # ESC/POS only flushes the text line buffer on a newline or feed —
    # without it, raster printers drop the buffered label entirely and
    # column printers merge it into the pattern line (seen on RP850P).
    assert [t for t in texts if t.startswith("TEST")] == ["TEST 1\n", "TEST 2\n", "TEST 3\n"]

    assert adapter.print_image.await_count == 3
    impls = [call.kwargs["impl"] for call in adapter.print_image.await_args_list]
    assert impls == ["bitImageRaster", "bitImageColumn", "graphics"]


async def test_impl_reprint_reprints_and_reshows_same_step(hass):  # type: ignore[no-untyped-def]
    """action: reprint re-runs the prints and stays on calibrate_impl."""
    entry, adapter = _make_entry(hass)
    result = await _open_calibrate(hass, entry)

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"], {"impls_clean": [], "action": "reprint"}
    )

    assert result2["type"] == "form"
    assert result2["step_id"] == "calibrate_impl"
    # Two full passes: (header + 3 labels) x 2; trailers are not text
    assert adapter.print_text.await_count == 8
    assert adapter.print_image.await_count == 6


async def test_impl_reprint_preserves_checked_selection(hass):  # type: ignore[no-untyped-def]
    """Reprinting must not wipe the boxes the user already checked."""
    entry, _adapter = _make_entry(hass)
    result = await _open_calibrate(hass, entry)

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"], {"impls_clean": ["bitImageColumn"], "action": "reprint"}
    )

    assert result2["type"] == "form"
    assert result2["step_id"] == "calibrate_impl"
    schema = result2["data_schema"].schema
    impls_key = next(k for k in schema if k.schema == "impls_clean")
    assert impls_key.description == {"suggested_value": ["bitImageColumn"]}
    # The "reprint" action itself must NOT carry a suggested_value --
    # otherwise the frontend would pre-select "Reprint the test page"
    # again, turning a routine Continue click into an accidental
    # paper-burning reprint loop.
    action_key = next(k for k in schema if k.schema == "action")
    assert (
        action_key.description is None or action_key.description.get("suggested_value") != "reprint"
    )


async def test_impl_all_candidates_failing_shows_print_error(hass):  # type: ignore[no-untyped-def]
    """If every candidate fails to print, the form re-shows a print-failure error."""
    entry, adapter = _make_entry(hass)
    adapter.print_image.side_effect = RuntimeError("boom")

    result = await _open_calibrate(hass, entry)

    assert result["type"] == "form"
    assert result["step_id"] == "calibrate_impl"
    assert result["errors"]["base"] == "calibration_print_failed"


async def test_impl_continue_stores_choice_and_advances_to_width(hass):  # type: ignore[no-untyped-def]
    """Continuing with a selection stores the first candidate and prints width bars."""
    entry, adapter = _make_entry(hass)
    result = await _open_calibrate(hass, entry)

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"impls_clean": ["bitImageColumn"], "action": "continue"},
    )

    assert result2["type"] == "form"
    assert result2["step_id"] == "calibrate_width"

    # 3 impl-step prints already happened; width step adds 6 more (one per box).
    assert adapter.print_image.await_count == 3 + 6
    width_calls = adapter.print_image.await_args_list[3:]
    assert len(width_calls) == 6
    assert all(call.kwargs["impl"] == "bitImageColumn" for call in width_calls)
    # Each box must request its own pixel width -- otherwise process_image
    # clamps every box to the profile/opts width and they all print
    # identical length, making the step unable to measure anything wider.
    assert [call.kwargs["width"] for call in width_calls] == [384, 512, 546, 576, 640, 832]
    # ...and bypass python-escpos's profile-width refusal, or bars wider
    # than the declared profile width can never reach the printer.
    assert all(call.kwargs["ignore_profile_width"] for call in width_calls)
    # The label moved out of the box raster into a text line above it --
    # without these, the user gets six unlabeled boxes and no way to map
    # "the widest intact one" back to a pixel width.
    label_texts = [call.kwargs["text"] for call in adapter.print_text.await_args_list]
    for w in (384, 512, 546, 576, 640, 832):
        assert f"{w}:\n" in label_texts


async def test_impl_partial_candidate_failure_is_tolerated(hass):  # type: ignore[no-untyped-def]
    """One candidate (graphics) failing to send doesn't fail the whole step."""
    entry, adapter = _make_entry(hass)
    adapter.print_image.side_effect = [None, None, RuntimeError("boom")]

    result = await _open_calibrate(hass, entry)

    assert result["type"] == "form"
    assert result["step_id"] == "calibrate_impl"
    assert result.get("errors") in (None, {})

    fallback_texts = [
        call.kwargs["text"]
        for call in adapter.print_text.await_args_list
        if "FAILED" in call.kwargs["text"]
    ]
    assert fallback_texts == ["TEST 3: FAILED TO SEND\n"]


async def test_impl_empty_selection_skips_width_step(hass):  # type: ignore[no-untyped-def]
    """Continuing with no pattern checked skips straight to the ruler step.

    None of the image implementations printed cleanly, so the width-bar
    test (which needs a working image mode) can't measure anything --
    routing through it would just silently clamp width_pixels.
    """
    entry, adapter = _make_entry(hass)
    result = await _open_calibrate(hass, entry)
    prints_before = adapter.print_image.await_count

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"], {"impls_clean": [], "action": "continue"}
    )

    assert result2["type"] == "form"
    assert result2["step_id"] == "calibrate_ruler"
    # No width-bar prints happened -- only the ruler step's own print (a
    # print_text call, not print_image).
    assert adapter.print_image.await_count == prints_before
    flow = hass.config_entries.options._progress[result2["flow_id"]]
    assert "width_pixels" not in flow._calib


async def test_width_bars_prefer_calib_impl_then_adapter_default(hass):  # type: ignore[no-untyped-def]
    """_print_width_bars: explicit user choice wins; adapter.default_impl is the fallback.

    The flow itself never reaches this fallback anymore (an unset impl
    now skips the width step entirely -- see
    test_impl_empty_selection_skips_width_step), so it's exercised
    directly against the helper.
    """
    entry, adapter = _make_entry(hass)
    adapter.default_impl = "bitImageColumn"
    result = await _open_calibrate(hass, entry)
    flow = hass.config_entries.options._progress[result["flow_id"]]

    # User choice wins over adapter.default_impl.
    flow._calib["impl"] = "graphics"
    await flow._print_width_bars(adapter)
    assert all(
        call.kwargs["impl"] == "graphics" for call in adapter.print_image.await_args_list[-6:]
    )

    # No stored impl -- falls back to adapter.default_impl, not the
    # hardcoded "bitImageRaster".
    del flow._calib["impl"]
    await flow._print_width_bars(adapter)
    assert all(
        call.kwargs["impl"] == "bitImageColumn" for call in adapter.print_image.await_args_list[-6:]
    )


async def test_width_partial_box_failure_is_tolerated(hass):  # type: ignore[no-untyped-def]
    """Boxes wider than the profile's declared width failing doesn't fail the step.

    python-escpos raises ImageWidthError for any image wider than the
    profile's media.width.pixels, so on a printer with a declared width
    (e.g. TM-T20II @ 576) the 640/832 boxes can never be sent. The boxes
    that did print are still a valid measurement (seen on TM-T20II:
    4 boxes on paper + a spurious "print failed" banner).
    """
    entry, adapter = _make_entry(hass)
    # 3 impl-step prints succeed; width boxes 384/512/546/576 succeed,
    # 640/832 exceed the profile width and raise.
    adapter.print_image.side_effect = [None] * 3 + [
        None,
        None,
        None,
        None,
        RuntimeError("640 > 576"),
        RuntimeError("832 > 576"),
    ]
    result = await _open_calibrate(hass, entry)

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"], {"impls_clean": ["bitImageRaster"], "action": "continue"}
    )

    assert result2["type"] == "form"
    assert result2["step_id"] == "calibrate_width"
    assert result2.get("errors") in (None, {})
    # All six candidates were attempted -- a failing one must not abort the rest.
    assert adapter.print_image.await_count == 3 + 6


async def test_width_all_boxes_failing_shows_print_error(hass):  # type: ignore[no-untyped-def]
    """If every box fails to print, the form re-shows a print-failure error."""
    entry, adapter = _make_entry(hass)
    adapter.print_image.side_effect = [None] * 3 + [RuntimeError("boom")] * 6
    result = await _open_calibrate(hass, entry)

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"], {"impls_clean": ["bitImageRaster"], "action": "continue"}
    )

    assert result2["type"] == "form"
    assert result2["step_id"] == "calibrate_width"
    assert result2["errors"]["base"] == "calibration_print_failed"


async def test_width_continue_with_bar_stores_pixels_then_advances_to_ruler(hass):  # type: ignore[no-untyped-def]
    """Picking a matching bar stores width_pixels and routes to the ruler step."""
    entry, _adapter = _make_entry(hass)
    result = await _open_calibrate(hass, entry)
    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"], {"impls_clean": ["bitImageRaster"], "action": "continue"}
    )
    flow = hass.config_entries.options._progress[result2["flow_id"]]

    result3 = await hass.config_entries.options.async_configure(
        result2["flow_id"], {"first_equal": "576", "action": "continue"}
    )

    assert result3["type"] == "form"
    assert result3["step_id"] == "calibrate_ruler"
    assert flow._calib["width_pixels"] == 576


async def test_width_continue_with_none_stores_nothing_then_advances_to_ruler(hass):  # type: ignore[no-untyped-def]
    """ "Not sure / bars unclear" leaves width_pixels unset but still advances."""
    entry, _adapter = _make_entry(hass)
    result = await _open_calibrate(hass, entry)
    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"], {"impls_clean": ["bitImageRaster"], "action": "continue"}
    )
    flow = hass.config_entries.options._progress[result2["flow_id"]]

    result3 = await hass.config_entries.options.async_configure(
        result2["flow_id"], {"first_equal": "none", "action": "continue"}
    )

    assert result3["type"] == "form"
    assert result3["step_id"] == "calibrate_ruler"
    assert "width_pixels" not in flow._calib


async def test_width_step_aborts_if_entry_unloads_mid_wizard(hass):  # type: ignore[no-untyped-def]
    """The entry can unload between showing a step's form and the user
    submitting it (HA restart, a reload triggered from another browser
    tab) -- the step must abort cleanly instead of crashing with
    AttributeError on a stale ``runtime_data.adapter`` reference.
    """
    entry, _adapter = _make_entry(hass)
    result = await _open_calibrate(hass, entry)
    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"], {"impls_clean": ["bitImageRaster"], "action": "continue"}
    )
    assert result2["step_id"] == "calibrate_width"

    entry.mock_state(hass, ConfigEntryState.NOT_LOADED)

    result3 = await hass.config_entries.options.async_configure(
        result2["flow_id"], {"first_equal": "none", "action": "reprint"}
    )

    assert result3["type"] == "abort"
    assert result3["reason"] == "printer_not_ready"


async def _advance_to_ruler(hass, entry):  # type: ignore[no-untyped-def]
    """Hop through impl + width to land on the ruler step."""
    result = await _open_calibrate(hass, entry)
    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"], {"impls_clean": ["bitImageRaster"], "action": "continue"}
    )
    return await hass.config_entries.options.async_configure(
        result2["flow_id"], {"first_equal": "none", "action": "continue"}
    )


async def _advance_to_codepage(hass, entry, *, last_marker: int | None = None):  # type: ignore[no-untyped-def]
    """Hop through impl + width + ruler to land on the codepage step."""
    result = await _advance_to_ruler(hass, entry)
    payload = (
        {"action": "skip"}
        if last_marker is None
        else {"last_marker": last_marker, "action": "continue"}
    )
    return await hass.config_entries.options.async_configure(result["flow_id"], payload)


async def test_ruler_step_prints_once_and_shows_form(hass):  # type: ignore[no-untyped-def]
    """Entering the ruler step prints the column ruler once, plain ASCII."""
    entry, adapter = _make_entry(hass)

    result = await _advance_to_ruler(hass, entry)

    assert result["type"] == "form"
    assert result["step_id"] == "calibrate_ruler"
    assert result.get("errors") in (None, {})
    ruler_calls = [
        call for call in adapter.print_text.await_args_list if "." in call.kwargs["text"]
    ]
    assert len(ruler_calls) == 1
    assert ruler_calls[0].kwargs.get("encoding") is None
    # wrap=False + 96 cols: the ruler measures the true printable width
    # instead of always breaking at the previously configured line_width.
    assert ruler_calls[0].kwargs.get("wrap") is False
    # The image mode, width and ruler pages are each fed and cut.
    assert [c.args for c in adapter.page_cut_and_feed.await_args_list] == [
        ("partial", 5),
        ("partial", 4),
        ("partial", 5),
    ]
    assert len(ruler_calls[0].kwargs["text"]) == 96


async def test_ruler_reprint_reprints_and_reshows_same_step(hass):  # type: ignore[no-untyped-def]
    """action: reprint re-prints the ruler and stays on calibrate_ruler."""
    entry, adapter = _make_entry(hass)
    result = await _advance_to_ruler(hass, entry)
    before = adapter.print_text.await_count

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"], {"action": "reprint"}
    )

    assert result2["type"] == "form"
    assert result2["step_id"] == "calibrate_ruler"
    # Reprint sends the on-paper instruction line + the ruler itself.
    assert adapter.print_text.await_count == before + 2


async def test_ruler_reprint_preserves_entered_marker(hass):  # type: ignore[no-untyped-def]
    """Reprinting must not wipe the marker value the user already entered."""
    entry, _adapter = _make_entry(hass)
    result = await _advance_to_ruler(hass, entry)

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"], {"last_marker": 48, "action": "reprint"}
    )

    assert result2["type"] == "form"
    assert result2["step_id"] == "calibrate_ruler"
    schema = result2["data_schema"].schema
    marker_key = next(k for k in schema if k.schema == "last_marker")
    assert marker_key.description == {"suggested_value": 48}


async def test_ruler_marker_stores_line_width_and_advances_to_codepage(hass):  # type: ignore[no-untyped-def]
    """A 16-96 marker value stores line_width and routes to the codepage step."""
    entry, _adapter = _make_entry(hass)
    result = await _advance_to_ruler(hass, entry)
    flow = hass.config_entries.options._progress[result["flow_id"]]

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"], {"last_marker": 48, "action": "continue"}
    )

    assert result2["type"] == "form"
    assert result2["step_id"] == "calibrate_codepage"
    assert flow._calib["line_width"] == 48


async def test_ruler_skip_action_skips_storing_and_advances(hass):  # type: ignore[no-untyped-def]
    """The explicit skip action leaves line_width unset but still advances."""
    entry, _adapter = _make_entry(hass)
    result = await _advance_to_ruler(hass, entry)
    flow = hass.config_entries.options._progress[result["flow_id"]]

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"], {"action": "skip"}
    )

    assert result2["type"] == "form"
    assert result2["step_id"] == "calibrate_codepage"
    assert "line_width" not in flow._calib


async def test_ruler_continue_without_marker_shows_missing_error(hass):  # type: ignore[no-untyped-def]
    """Continue with an empty count is ambiguous -- demand a value or an explicit skip."""
    entry, _adapter = _make_entry(hass)
    result = await _advance_to_ruler(hass, entry)

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"], {"action": "continue"}
    )

    assert result2["type"] == "form"
    assert result2["step_id"] == "calibrate_ruler"
    assert result2["errors"]["base"] == "line_width_missing"


async def test_ruler_marker_exceeding_calibrated_width_rejected(hass):  # type: ignore[no-untyped-def]
    """576 px caps Font A at 48 columns (576 // 12) -- a report of 49
    (issues #174, #176, #179) is a physically impossible ruler miscount and
    must be rejected instead of stored; 48 is still accepted."""
    entry, _adapter = _make_entry(hass)
    result = await _open_calibrate(hass, entry)
    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"], {"impls_clean": ["bitImageRaster"], "action": "continue"}
    )
    result3 = await hass.config_entries.options.async_configure(
        result2["flow_id"], {"first_equal": "576", "action": "continue"}
    )
    assert result3["step_id"] == "calibrate_ruler"

    result4 = await hass.config_entries.options.async_configure(
        result3["flow_id"], {"last_marker": 49, "action": "continue"}
    )

    assert result4["type"] == "form"
    assert result4["step_id"] == "calibrate_ruler"
    assert result4["errors"]["base"] == "line_width_exceeds_width"

    result5 = await hass.config_entries.options.async_configure(
        result4["flow_id"], {"last_marker": 48, "action": "continue"}
    )

    assert result5["step_id"] == "calibrate_codepage"


async def test_ruler_low_value_rejected_by_schema(hass):  # type: ignore[no-untyped-def]
    """1-15 is below the narrowest plausible printer width -- the
    NumberSelector's min=16 rejects it at schema level."""
    entry, _adapter = _make_entry(hass)
    result = await _advance_to_ruler(hass, entry)

    with pytest.raises(vol.Invalid):
        await hass.config_entries.options.async_configure(
            result["flow_id"], {"last_marker": 8, "action": "continue"}
        )


# With no profile configured (or an unresolvable name), the printer object
# runs escpos's *default* profile, so calibration filters candidates against
# it. ISO_8859-1 is in COMMON_CODEPAGES but NOT in the default profile: it
# must not print, or it renders under the previous line's codepage and
# verifies falsely (then silently fails on every later print once stored).
DEFAULT_PROFILE_CANDIDATES = ("CP858", "CP1252", "CP850", "CP437")


async def test_codepage_step_prints_one_line_per_candidate_with_encoding(hass, monkeypatch):  # type: ignore[no-untyped-def]
    """The codepage step prints one line per candidate, tagged with its encoding."""
    entry, adapter = _make_entry(hass)

    result = await _advance_to_codepage(hass, entry)

    assert result["type"] == "form"
    assert result["step_id"] == "calibrate_codepage"
    assert result.get("errors") in (None, {})

    encodings = [
        call.kwargs["encoding"]
        for call in adapter.print_text.await_args_list
        if call.kwargs.get("encoding") is not None
    ]
    assert encodings == list(DEFAULT_PROFILE_CANDIDATES)
    texts = [
        call.kwargs["text"]
        for call in adapter.print_text.await_args_list
        if call.kwargs.get("encoding") is not None
    ]
    # Line number AND codepage name (ASCII, safe in every encoding) so the
    # paper correlates with the checkbox labels without screen-hopping.
    assert texts[0].startswith("1 CP858: ")
    # Every feed=0 sample line needs its own newline, or unflushed lines
    # merge/drop on real hardware (same class as the impl-label bug).
    assert all(text.endswith("\n") for text in texts)


async def test_codepage_unresolvable_profile_filters_against_default(hass, monkeypatch):  # type: ignore[no-untyped-def]
    """An unknown profile name degrades to escpos's default profile at connect
    time, so candidates must be filtered against the default profile too --
    same false-verification hole as the no-profile case."""
    entry, adapter = _make_entry(hass, data_extra={CONF_PROFILE: "NoSuchModel9000"})

    result = await _advance_to_codepage(hass, entry)

    assert result["step_id"] == "calibrate_codepage"
    encodings = [
        call.kwargs["encoding"]
        for call in adapter.print_text.await_args_list
        if call.kwargs.get("encoding") is not None
    ]
    assert encodings == list(DEFAULT_PROFILE_CANDIDATES)


async def test_codepage_reprint_reprints(hass, monkeypatch):  # type: ignore[no-untyped-def]
    """action: reprint re-prints the codepage lines and stays on calibrate_codepage."""
    entry, adapter = _make_entry(hass)
    result = await _advance_to_codepage(hass, entry)
    before = adapter.print_text.await_count

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"], {"codepages_match": [], "action": "reprint"}
    )

    assert result2["type"] == "form"
    assert result2["step_id"] == "calibrate_codepage"
    # header + one line per candidate (the trailing feed and cut is not text)
    assert adapter.print_text.await_count == before + len(DEFAULT_PROFILE_CANDIDATES) + 1


async def test_codepage_continue_stores_first_in_candidate_order(hass, monkeypatch):  # type: ignore[no-untyped-def]
    """Multi-select ["CP850", "CP858"] stores "CP858" (capability order)."""
    entry, _adapter = _make_entry(hass)
    result = await _advance_to_codepage(hass, entry)
    flow = hass.config_entries.options._progress[result["flow_id"]]

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"], {"codepages_match": ["CP850", "CP858"], "action": "continue"}
    )

    assert result2["type"] == "form"
    assert result2["step_id"] == "calibrate_summary"
    assert flow._calib["codepage"] == "CP858"
    assert flow._calib_extra["codepages_match"] == ["CP850", "CP858"]


async def test_codepage_skip_stores_nothing(hass, monkeypatch):  # type: ignore[no-untyped-def]
    """Skip stores neither codepages_match nor codepage."""
    entry, _adapter = _make_entry(hass)
    result = await _advance_to_codepage(hass, entry)
    flow = hass.config_entries.options._progress[result["flow_id"]]

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"], {"codepages_match": ["CP850"], "action": "skip"}
    )

    assert result2["type"] == "form"
    assert result2["step_id"] == "calibrate_summary"
    assert "codepage" not in flow._calib
    assert "codepages_match" not in flow._calib_extra


async def test_codepage_choice_labels_carry_own_expected_rendering(hass, monkeypatch):  # type: ignore[no-untyped-def]
    """Each choice label shows what THAT candidate is expected to print.

    A CP437-class printer can't render the sample's '€' -- its own label
    must show the '?' substitution, or the accept criterion (exact match
    against a single shared reference) is impossible to satisfy on a
    correctly-working printer.
    """
    entry, _adapter = _make_entry(hass)

    result = await _advance_to_codepage(hass, entry)

    assert result["type"] == "form"
    labels = result["data_schema"].schema["codepages_match"].options
    assert labels["CP437"] == "Line 4: CP437 — café ñ ü é ß ° ?"
    assert labels["CP858"] == "Line 1: CP858 — café ñ ü é ß ° €"


async def test_codepage_all_candidates_failing_shows_print_error(hass, monkeypatch):  # type: ignore[no-untyped-def]
    """If every candidate fails to print, the form re-shows a print-failure error."""
    entry, adapter = _make_entry(hass)
    adapter.print_text.side_effect = RuntimeError("boom")

    result = await _advance_to_codepage(hass, entry)

    assert result["type"] == "form"
    assert result["step_id"] == "calibrate_codepage"
    assert result["errors"]["base"] == "calibration_print_failed"


async def test_codepage_candidates_narrowed_to_profile_using_real_capabilities_db(hass):  # type: ignore[no-untyped-def]
    """No monkeypatching: a real bundled profile (TM-T88II) narrows to its own codepages.

    TM-T88II's real codePages list omits CP858 and ISO_8859-1 -- this
    guards the narrowing logic against the real capabilities DB, not a
    fake stand-in.
    """
    entry, adapter = _make_entry(hass, options={CONF_PROFILE: "TM-T88II"})

    result = await _advance_to_codepage(hass, entry)

    assert result["type"] == "form"
    encodings = [
        call.kwargs["encoding"]
        for call in adapter.print_text.await_args_list
        if call.kwargs.get("encoding") is not None
    ]
    # Capability order (CODEPAGE_CANDIDATES), restricted to TM-T88II's real list.
    assert encodings == ["CP1252", "CP850", "CP437"]


async def test_codepage_step_skipped_when_profile_supports_none_of_the_candidates(hass):  # type: ignore[no-untyped-def]
    """AF-240's real codepage list (OXHOO-EUROPEAN) excludes every candidate.

    No fallback to the full candidate list here -- that fallback IS the
    false-verification bug (printing a line under a codepage the printer
    can't actually switch to). With nothing left to test, the step is
    skipped entirely instead of showing a form with no working choices.
    """
    entry, adapter = _make_entry(hass, options={CONF_PROFILE: "AF-240"})
    result = await _advance_to_ruler(hass, entry)
    prints_before = adapter.print_text.await_count

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"], {"action": "skip"}
    )

    assert result2["type"] == "form"
    assert result2["step_id"] == "calibrate_summary"
    assert adapter.print_text.await_count == prints_before


async def test_codepage_profile_aware_narrowing(hass, monkeypatch):  # type: ignore[no-untyped-def]
    """A profile with a restricted codepage list narrows the printed candidates."""
    monkeypatch.setattr(
        "custom_components.escpos_printer._config_flow.calibration_steps.get_profile_codepages",
        lambda profile: ["CP850", "CP437"],
    )
    entry, adapter = _make_entry(hass)

    result = await _advance_to_codepage(hass, entry)

    assert result["type"] == "form"
    encodings = [
        call.kwargs["encoding"]
        for call in adapter.print_text.await_args_list
        if call.kwargs.get("encoding") is not None
    ]
    # Capability order (CODEPAGE_CANDIDATES), restricted to the profile's list.
    assert encodings == ["CP850", "CP437"]


async def _advance_to_summary(  # type: ignore[no-untyped-def]
    hass, entry, *, codepage_action: str = "continue"
):
    """Hop through the full wizard chain to land on the summary step.

    Picks impl "bitImageColumn", width bar 576, ruler marker 48, and (unless
    ``codepage_action`` is "skip") codepage match "CP858".
    """
    result = await _open_calibrate(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"impls_clean": ["bitImageColumn"], "action": "continue"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"first_equal": "576", "action": "continue"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"last_marker": 48, "action": "continue"}
    )
    codepages_match = [] if codepage_action == "skip" else ["CP858"]
    return await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"codepages_match": codepages_match, "action": codepage_action},
    )


async def _submit_save(hass, flow_id, user_input):  # type: ignore[no-untyped-def]
    """Submit the summary step's save and drain the scheduled reload.

    Saving schedules a real config-entry reload; without stubbing setup
    and draining the loop, the reload task races test teardown and
    intermittently errors ("task still running after final writes
    shutdown stage"). Same pattern as test_options_flow_custom.py.
    """
    with patch("custom_components.escpos_printer.async_setup_entry", return_value=True):
        result = await hass.config_entries.options.async_configure(flow_id, user_input)
        await hass.async_block_till_done()
    return result


async def test_full_wizard_save_merges_and_preserves_unrelated_option(hass, monkeypatch):  # type: ignore[no-untyped-def]
    """Save merges measured keys into options without dropping an unrelated one."""
    entry, _adapter = _make_entry(hass, options={CONF_TIMEOUT: 7.0})
    result = await _advance_to_summary(hass, entry)
    assert result["step_id"] == "calibrate_summary"

    result2 = await _submit_save(hass, result["flow_id"], {"model": "", "action": "save"})

    assert result2["type"] == "abort"
    assert result2["reason"] == "calibration_saved"
    data = entry.options
    assert data[CONF_TIMEOUT] == 7.0
    assert data[CONF_IMPL] == "bitImageColumn"
    assert data[CONF_WIDTH_PIXELS] == 576
    assert data[CONF_LINE_WIDTH] == 48
    assert data[CONF_CODEPAGE] == "CP858"


async def test_skip_codepage_then_save_omits_codepage_key(hass, monkeypatch):  # type: ignore[no-untyped-def]
    """Skipping the codepage step leaves CONF_CODEPAGE out of the saved options."""
    entry, _adapter = _make_entry(hass)
    result = await _advance_to_summary(hass, entry, codepage_action="skip")

    result2 = await _submit_save(hass, result["flow_id"], {"model": "", "action": "save"})

    assert result2["type"] == "abort"
    assert result2["reason"] == "calibration_saved"
    assert CONF_CODEPAGE not in entry.options
    assert entry.options[CONF_WIDTH_PIXELS] == 576


async def test_save_creates_persistent_notification_with_share_link(hass, monkeypatch):  # type: ignore[no-untyped-def]
    """Saving posts a persistent notification carrying the share link.

    The post-save abort screen shows the link once; the notification is
    the only place to find it again after the dialog closes.
    """
    entry, _adapter = _make_entry(hass)
    result = await _advance_to_summary(hass, entry)

    result2 = await _submit_save(
        hass, result["flow_id"], {"model": "Rongta RP850P", "action": "save"}
    )

    assert result2["type"] == "abort"
    assert result2["reason"] == "calibration_saved"
    notifications = hass.data[pn.DOMAIN]
    notification_id = f"escpos_calibration_{entry.entry_id}"
    assert notification_id in notifications
    assert "Rongta%20RP850P" in notifications[notification_id][pn.ATTR_MESSAGE]


async def test_save_with_nothing_measured_creates_no_notification(hass):  # type: ignore[no-untyped-def]
    """A run where every step was skipped shouldn't advertise "(unchanged)" results."""
    entry, _adapter = _make_entry(hass)
    result = await _open_calibrate(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"impls_clean": [], "action": "continue"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"action": "skip"}
    )
    assert result["step_id"] == "calibrate_codepage"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"codepages_match": [], "action": "skip"}
    )
    assert result["step_id"] == "calibrate_summary"

    result2 = await _submit_save(hass, result["flow_id"], {"model": "", "action": "save"})

    assert result2["type"] == "abort"
    assert result2["reason"] == "calibration_saved_no_changes"
    assert not hass.data.get(pn.DOMAIN)


async def test_discard_creates_no_persistent_notification(hass, monkeypatch):  # type: ignore[no-untyped-def]
    """Discard doesn't post a notification -- nothing was saved to share."""
    entry, _adapter = _make_entry(hass)
    result = await _advance_to_summary(hass, entry)

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"], {"model": "", "action": "discard"}
    )

    assert result2["type"] == "abort"
    assert not hass.data.get(pn.DOMAIN)


async def test_discard_aborts_without_touching_options(hass, monkeypatch):  # type: ignore[no-untyped-def]
    """Discard aborts the flow and leaves the entry's options untouched."""
    entry, _adapter = _make_entry(hass, options={CONF_TIMEOUT: 7.0})
    result = await _advance_to_summary(hass, entry)

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"], {"model": "", "action": "discard"}
    )

    assert result2["type"] == "abort"
    assert result2["reason"] == "calibration_discarded"
    assert entry.options == {CONF_TIMEOUT: 7.0}


async def test_save_abort_screen_carries_personalized_share_url(hass, monkeypatch):  # type: ignore[no-untyped-def]
    """The post-save abort screen's share_url has the model and width baked in."""
    entry, _adapter = _make_entry(hass)
    result = await _advance_to_summary(hass, entry)

    result2 = await _submit_save(
        hass, result["flow_id"], {"model": "Rongta RP850P", "action": "save"}
    )

    assert result2["type"] == "abort"
    assert result2["reason"] == "calibration_saved"
    share_url = result2["description_placeholders"]["share_url"]
    assert "Rongta%20RP850P" in share_url
    assert "576" in share_url


async def test_calibrate_summary_prefills_detected_model(hass):  # type: ignore[no-untyped-def]
    """The share-link model field defaults to entry.data's detected model."""
    entry, _adapter = _make_entry(hass, data_extra={CONF_DETECTED_MODEL: "TM-T20II"})
    result = await _advance_to_summary(hass, entry)

    schema = result["data_schema"].schema
    model_key = next(k for k in schema if k.schema == "model")
    assert model_key.default() == "TM-T20II"


def _share_url_body(result: dict) -> str:
    """URL-decode the ``body`` query param off a ``calibration_saved`` abort result."""
    share_url = result["description_placeholders"]["share_url"]
    return unquote(parse_qs(urlparse(share_url).query)["body"][0])


async def test_summary_share_url_includes_network_identity_and_firmware(hass):  # type: ignore[no-untyped-def]
    """Detected identity: connection type, autodetect suggestion, GS I strings, firmware."""
    entry, _adapter = _make_entry(
        hass,
        data_extra={
            CONF_DETECTED_MANUFACTURER: "EPSON",
            CONF_DETECTED_MODEL: "TM-T20II",
        },
    )
    result = await _advance_to_summary(hass, entry)

    with patch(
        "custom_components.escpos_printer._config_flow.calibration_steps.query_printer_firmware",
        return_value="1.05",
    ):
        result2 = await _submit_save(
            hass, result["flow_id"], {"model": "TM-T20II", "action": "save"}
        )

    assert result2["reason"] == "calibration_saved"
    body = _share_url_body(result2)
    assert "Connection type: network" in body
    assert "Autodetect suggestion: TM-T20II" in body
    assert "Detected manufacturer: `EPSON`" in body
    assert "Detected model: `TM-T20II`" in body
    assert "Firmware version: `1.05`" in body


async def test_summary_share_url_includes_usb_identity_and_suggestion(hass):  # type: ignore[no-untyped-def]
    """USB entries report hex VID:PID, detected descriptor strings, and an
    autodetect suggestion that mirrors what setup itself suggested.

    Epson (0x04B8) is deliberately absent from the curated VID:PID table
    (see capabilities/suggestions.py) -- the suggestion here can only come
    from the stored product descriptor matching by name, same as setup's
    own suggestion. Recomputing from VID:PID alone (the pre-fix behavior)
    would report "none" for this exact case.
    """
    entry, _adapter = _make_entry(
        hass,
        connection_type=CONNECTION_TYPE_USB,
        data_extra={
            CONF_VENDOR_ID: 0x04B8,
            CONF_PRODUCT_ID: 0x0202,
            CONF_DETECTED_MANUFACTURER: "EPSON",
            CONF_DETECTED_MODEL: "TM-T20II",
        },
    )
    result = await _advance_to_summary(hass, entry)

    result2 = await _submit_save(hass, result["flow_id"], {"model": "TM-T20II", "action": "save"})

    assert result2["reason"] == "calibration_saved"
    body = _share_url_body(result2)
    assert "Connection type: usb" in body
    assert "Autodetect suggestion: TM-T20II" in body
    assert "Detected manufacturer: `EPSON`" in body
    assert "Detected model: `TM-T20II`" in body
    assert "USB VID:PID: 04B8:0202" in body
    assert "Firmware version: (not queried)" in body


async def test_summary_share_url_usb_without_stored_descriptor_suggests_none(hass):  # type: ignore[no-untyped-def]
    """A USB entry added before descriptor persistence (or with no real
    descriptor) has no CONF_DETECTED_* data -- suggestion falls back to the
    VID:PID table (Epson isn't in it), and the descriptor lines read
    "(unknown)" rather than silently reusing the user-typed model field.
    """
    entry, _adapter = _make_entry(
        hass,
        connection_type=CONNECTION_TYPE_USB,
        data_extra={CONF_VENDOR_ID: 0x04B8, CONF_PRODUCT_ID: 0x0202},
    )
    result = await _advance_to_summary(hass, entry)

    result2 = await _submit_save(hass, result["flow_id"], {"model": "TM-T20II", "action": "save"})

    assert result2["reason"] == "calibration_saved"
    body = _share_url_body(result2)
    assert "Autodetect suggestion: none" in body
    assert "Detected manufacturer: (unknown)" in body
    assert "Detected model: (unknown)" in body


async def test_summary_share_url_never_leaks_addresses_or_serials(hass):  # type: ignore[no-untyped-def]
    """Privacy regression: host/port/MACs/serial number/serial port never reach the body.

    Even though the entry carries all of these (a network entry's host/
    port are legitimately used to open the firmware-query socket), none
    of them are allowlisted fields, so none may appear in the rendered,
    URL-decoded report body.
    """
    private_host = "10.42.6.9"
    private_port = 19100
    private_mac = "AA:BB:CC:DD:EE:FF"
    private_bt_mac = "11:22:33:44:55:66"
    private_serial_number = "SN-SECRET-0007"
    private_serial_port = "/dev/ttyUSB7"
    entry, _adapter = _make_entry(
        hass,
        data_extra={
            CONF_HOST: private_host,
            CONF_PORT: private_port,
            CONF_MAC_ADDRESS: private_mac,
            CONF_BT_MAC: private_bt_mac,
            "serial_number": private_serial_number,
            CONF_SERIAL_PORT: private_serial_port,
        },
    )
    result = await _advance_to_summary(hass, entry)

    with patch(
        "custom_components.escpos_printer._config_flow.calibration_steps.query_printer_firmware",
        return_value=None,
    ):
        result2 = await _submit_save(hass, result["flow_id"], {"model": "", "action": "save"})

    assert result2["reason"] == "calibration_saved"
    body = _share_url_body(result2)
    for secret in (
        private_host,
        str(private_port),
        private_mac,
        private_bt_mac,
        private_serial_number,
        private_serial_port,
        "1.2.3.4",  # the entry title/unique_id's host -- never read either
    ):
        assert secret not in body


async def test_summary_share_url_never_leaks_usb_unique_id_serial(hass):  # type: ignore[no-untyped-def]
    """Privacy regression: a USB unique_id carrying a serial number
    (``usb:VID:PID:serial``) never reaches the report body either."""
    private_usb_serial = "SN-SECRET-USB-0009"
    entry, _adapter = _make_entry(
        hass,
        connection_type=CONNECTION_TYPE_USB,
        data_extra={CONF_VENDOR_ID: 0x04B8, CONF_PRODUCT_ID: 0x0202},
        unique_id=f"usb:04B8:0202:{private_usb_serial}",
    )
    result = await _advance_to_summary(hass, entry)

    result2 = await _submit_save(hass, result["flow_id"], {"model": "", "action": "save"})

    assert result2["reason"] == "calibration_saved"
    body = _share_url_body(result2)
    assert private_usb_serial not in body
