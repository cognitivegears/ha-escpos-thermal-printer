"""Barcode operation mixin for ESC/POS printer adapters."""

from __future__ import annotations

import inspect
import logging
from typing import TYPE_CHECKING, Any

from ..const import DEFAULT_CUT
from ..security import (
    validate_barcode_data,
    validate_numeric_input,
)
from .mapping_utils import map_align

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

# Cache of ``printer.barcode`` supported kwarg names, keyed by printer
# class. ``None`` means "accepts arbitrary kwargs" (a ``**kwargs``
# parameter, or a signature we couldn't introspect), so the full kwarg set
# is passed through unfiltered. Mirrors ``image_operations._IMAGE_KWARGS_CACHE``.
_BARCODE_KWARGS_CACHE: dict[type, frozenset[str] | None] = {}


def _supported_barcode_kwargs(printer: Any) -> frozenset[str] | None:
    """Return the keyword-argument names ``printer.barcode`` accepts (cached).

    Older python-escpos releases may not accept ``force_software``.
    Probing the signature up front — instead of calling with the full kwarg
    set and retrying on ``TypeError`` — avoids a second ``printer.barcode()``
    call (and a risk of duplicate output) if the ``TypeError`` actually
    originated deeper in python-escpos after bytes were already written.
    """
    cls = type(printer)
    if cls in _BARCODE_KWARGS_CACHE:
        return _BARCODE_KWARGS_CACHE[cls]
    try:
        params = inspect.signature(printer.barcode).parameters.values()
    except TypeError, ValueError:
        supported: frozenset[str] | None = None
    else:
        if any(p.kind is p.VAR_KEYWORD for p in params):
            supported = None
        else:
            supported = frozenset(
                p.name for p in params if p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)
            )
    _BARCODE_KWARGS_CACHE[cls] = supported
    return supported


class BarcodeOperationsMixin:
    """Mixin providing print_barcode method."""

    # These attributes are expected from the base class
    _keepalive: bool
    _printer: Any
    _lock: Any
    _line_open: bool

    def _connect(self) -> Any:
        """Create and return a printer connection (abstract in base)."""
        raise NotImplementedError

    async def _acquire_printer(self, hass: Any) -> tuple[Any, bool]:
        """Return a printer instance and whether it should be closed by the caller."""
        raise NotImplementedError

    async def _acquire_printer_or_offline(self, hass: Any) -> tuple[Any, bool]:
        """``_acquire_printer``, marking the adapter offline on connect failure."""
        raise NotImplementedError

    async def _release_printer(
        self, hass: Any, printer: Any, *, owned: bool, failed: bool = False
    ) -> None:
        """Close a printer instance if owned by the caller."""
        raise NotImplementedError

    async def _apply_cut_and_feed(
        self, hass: Any, printer: Any, cut: str | None, feed: int | None
    ) -> None:
        """Apply feed and cut operations (implemented in base)."""
        raise NotImplementedError

    async def _end_open_line(self, hass: Any, printer: Any) -> None:
        """End an unfinished text line (implemented in base)."""
        raise NotImplementedError

    async def _mark_success(self, *, print_op: bool = False) -> None:
        """Mark a successful operation (implemented in base)."""
        raise NotImplementedError

    async def print_barcode(
        self,
        hass: HomeAssistant,
        *,
        code: str,
        bc: str,
        height: int = 64,
        width: int = 3,
        pos: str = "BELOW",
        font: str = "A",
        align_ct: bool = True,
        check: bool = True,
        force_software: object | None = None,
        align: str | None = None,
        cut: str | None = DEFAULT_CUT,
        feed: int | None = 0,
    ) -> None:
        """Print a barcode to the printer."""
        v_code, v_bc = validate_barcode_data(code, bc)
        height_v = validate_numeric_input(height, 1, 255, "height")
        width_v = validate_numeric_input(width, 2, 6, "width")
        pos_v = (pos or "BELOW").upper()
        if pos_v not in ("ABOVE", "BELOW", "BOTH", "OFF"):
            pos_v = "BELOW"
        font_v = (font or "A").upper()
        if font_v not in ("A", "B"):
            font_v = "A"
        align_m = map_align(align)

        def _do_print(printer: Any) -> None:
            if hasattr(printer, "set"):
                printer.set(align=align_m, normal_textsize=True, invert=False)
            kwargs: dict[str, Any] = {
                "height": height_v,
                "width": width_v,
                "pos": pos_v,
                "font": font_v,
                "align_ct": bool(align_ct),
                "check": bool(check),
            }
            if force_software is not None:
                kwargs["force_software"] = force_software
                supported = _supported_barcode_kwargs(printer)
                if supported is not None and "force_software" not in supported:
                    _LOGGER.debug(
                        "force_software unsupported by this printer's barcode() signature; omitting"
                    )
                    kwargs.pop("force_software")

            printer.barcode(
                v_code,
                v_bc,
                **kwargs,
            )

        from escpos.exceptions import (  # noqa: PLC0415
            BarcodeCodeError,
            BarcodeSizeError,
            BarcodeTypeError,
        )

        async with self._lock:
            printer, owned = await self._acquire_printer_or_offline(hass)
            failed = True
            try:
                # GS k and the software (image) fallback both need a line start.
                await self._end_open_line(hass, printer)
                await hass.async_add_executor_job(_do_print, printer)
                await self._apply_cut_and_feed(hass, printer, cut, feed)
                failed = False
            except BarcodeTypeError, BarcodeCodeError, BarcodeSizeError:
                # python-escpos validates the barcode type/payload/size
                # before writing anything to the transport -- the
                # connection is fine, only this payload is bad. Don't
                # invalidate a keepalive connection or flap the
                # connectivity sensor over a caller error.
                failed = False
                raise
            finally:
                await self._release_printer(hass, printer, owned=owned, failed=failed)
        await self._mark_success(print_op=True)
