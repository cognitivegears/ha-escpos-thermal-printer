"""Print text that contains emoji: plain lines natively, emoji lines as images.

ESC/POS codepages have no emoji, so a line with one is rendered to a small
bitmap (see :func:`..text_effects.render_text_image`, which falls back to the
bundled Noto Emoji font) while every other line is still sent as fast native
text. All parts travel over a single connection so they print in order and
nothing can interleave.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from functools import partial
from io import BytesIO
from typing import TYPE_CHECKING, Any

from ..const import EMOJI_MODE_AUTO, EMOJI_MODE_OFF, EMOJI_MODE_STRIP
from ..printer.image_processor import FALLBACK_PROFILE_WIDTH
from ..printer.mapping_utils import map_multiplier
from ..security import MAX_RENDER_PIXELS, validate_text_input
from ..text_effects import render_text_image
from ..text_utils import contains_emoji, strip_emoji, transcode_to_codepage

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

# Pixel size at which the bundled monospace font matches the printer's native
# Font A (12 px wide cells) and Font B (9 px wide cells).
_FONT_SIZE_A = 20
_FONT_SIZE_B = 15
_MAX_FONT_SIZE = 160
# Dithering or a 128 cut breaks up thin antialiased emoji outlines.
_EMOJI_THRESHOLD = 170


@dataclass(frozen=True, slots=True)
class TextPart:
    """Consecutive lines that are printed the same way."""

    text: str
    emoji: bool


def split_into_parts(text: str) -> list[TextPart]:
    """Group the lines of ``text`` into runs with and without emoji.

    Line breaks stay attached to the text parts, so printing the parts in
    order reproduces the original layout; image parts end their own line.
    """
    parts: list[TextPart] = []
    lines = text.split("\n")
    for index, line in enumerate(lines):
        has_emoji = contains_emoji(line)
        last = index == len(lines) - 1
        if has_emoji:
            if parts and parts[-1].emoji:
                parts[-1] = TextPart(f"{parts[-1].text}\n{line}", emoji=True)
            else:
                parts.append(TextPart(line, emoji=True))
            continue
        chunk = line if last else f"{line}\n"
        if parts and not parts[-1].emoji:
            parts[-1] = TextPart(parts[-1].text + chunk, emoji=False)
        elif chunk:
            parts.append(TextPart(chunk, emoji=False))
    return parts


def plan_parts(
    text: str, mode: str, *, no_images: bool = False
) -> tuple[str, list[TextPart] | None]:
    """Decide how to print ``text`` under the given emoji ``mode``.

    Returns ``(text, parts)``. ``parts`` is ``None`` when the ordinary
    single-call text path is enough (no emoji, or ``off``); ``text`` is the
    possibly emoji-stripped text for that path. A printer without image
    support (``no_images``) treats ``auto`` as ``off``.

    Before splitting, the whole text is validated (length, control
    characters), so the parts can't add up to more than the limit.
    """
    if mode == EMOJI_MODE_OFF:
        return text, None
    if mode == EMOJI_MODE_STRIP:
        return strip_emoji(text), None
    if mode == EMOJI_MODE_AUTO and not no_images and contains_emoji(text):
        text = validate_text_input(text)
        return text, split_into_parts(text)
    return text, None


def _render_emoji_png(
    text: str,
    *,
    font_size: int,
    max_width_px: int,
    align: str,
    font_name: str,
    x_scale: float = 1.0,
) -> bytes:
    """Render one emoji part to PNG bytes. Blocking — call on the executor."""
    image = render_text_image(
        text,
        font_name=font_name,
        font_size=font_size,
        max_width_px=max(1, int(max_width_px / x_scale)),
        align=align,
    )
    from PIL import ImageOps  # noqa: PLC0415

    # Alignment is applied by the printer over its real paper width: the canvas
    # is only as wide as the profile claims, which is a guess on the default
    # profile. Keep the lines aligned among themselves, then drop the empty sides.
    # Left-aligned keeps its left side: that is the text's indent.
    box = ImageOps.invert(image).getbbox()
    if box is not None:
        image = image.crop((0 if align == "left" else box[0], 0, box[2], image.height))
    if x_scale != 1.0:
        width = max(1, round(image.width * x_scale))
        if width * image.height > MAX_RENDER_PIXELS:
            raise ValueError(
                f"rendered text canvas {width}x{image.height} exceeds maximum "
                f"{MAX_RENDER_PIXELS} pixels"
            )
        image = image.resize((width, image.height))
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _render_emoji_part(text: str, **render_kwargs: Any) -> list[bytes]:
    """Render one emoji part to one or more PNGs. Blocking — call on the executor.

    A long run of emoji lines can exceed the renderer's canvas limits
    (large size multipliers reach them after a few dozen lines), so a part
    that is too big is halved by lines until every piece fits. A single
    line that still doesn't fit raises the renderer's ``ValueError``.
    """
    try:
        return [_render_emoji_png(text, **render_kwargs)]
    except ValueError:
        lines = text.split("\n")
        if len(lines) < 2:
            raise
        middle = len(lines) // 2
        return [
            *_render_emoji_part("\n".join(lines[:middle]), **render_kwargs),
            *_render_emoji_part("\n".join(lines[middle:]), **render_kwargs),
        ]


def _render_emoji_parts(parts: list[TextPart], **render_kwargs: Any) -> list[list[bytes]]:
    """Render every emoji part of ``parts`` (empty list for text parts)."""
    # Tabs would draw as boxes in the image.
    return [
        _render_emoji_part(part.text.expandtabs(8), **render_kwargs) if part.emoji else []
        for part in parts
    ]


def _emoji_font_size(text_kwargs: dict[str, Any]) -> tuple[int, float]:
    """Pixel size and horizontal stretch matching the native font and size.

    The size follows the height multiplier; the stretch then makes the width
    follow its own multiplier.
    """
    base = _FONT_SIZE_B if text_kwargs.get("font") == "b" else _FONT_SIZE_A
    height = map_multiplier(text_kwargs.get("height"))
    size = min(base * height, _MAX_FONT_SIZE)
    return size, map_multiplier(text_kwargs.get("width")) / height


def _native_text(text: str, codepage: str) -> str:
    """Transcode and validate one native part. Blocking, so call on the executor."""
    return validate_text_input(transcode_to_codepage(text, codepage))


async def print_parts(
    hass: HomeAssistant,
    adapter: Any,
    parts: list[TextPart],
    *,
    codepage: str,
    text_kwargs: dict[str, Any],
    cut: str | None,
    feed: int | None,
) -> None:
    """Print ``parts`` in order over one connection, then feed and cut.

    Text parts are transcoded to ``codepage`` and printed natively with
    ``text_kwargs`` (alignment, bold, size, ...). Emoji parts honour the
    alignment, the font (A/B) and the size multiplier; bold, underline and
    invert don't apply to the rendered bitmaps.

    Every part is rendered or transcoded and validated before the connection
    opens, so text that can't be printed fails the call with nothing on paper
    instead of stopping halfway through the receipt and marking the printer
    offline.
    """
    align = text_kwargs.get("align") or "left"
    max_width_px = int(adapter.get_profile_pixel_width(hass) or FALLBACK_PROFILE_WIDTH)
    font_size, x_scale = _emoji_font_size(text_kwargs)
    native = [
        "" if part.emoji else await hass.async_add_executor_job(_native_text, part.text, codepage)
        for part in parts
    ]

    rendered = await hass.async_add_executor_job(
        partial(
            _render_emoji_parts,
            parts,
            font_size=font_size,
            x_scale=x_scale,
            max_width_px=max_width_px,
            align=align,
            font_name="dejavu_mono",
        )
    )

    async with adapter.batch_connection(hass) as page:
        for part, text, pngs in zip(parts, native, rendered, strict=True):
            if not part.emoji:
                await page.print_text(**{**text_kwargs, "text": text, "encoding": None})
                continue
            for png in pngs:
                data_uri = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
                await page.print_image(
                    image=data_uri,
                    align=align,
                    dither="threshold",
                    threshold=_EMOJI_THRESHOLD,
                )
        await page.cut_and_feed(cut, feed)


__all__ = [
    "EMOJI_MODE_AUTO",
    "TextPart",
    "plan_parts",
    "print_parts",
    "split_into_parts",
]
