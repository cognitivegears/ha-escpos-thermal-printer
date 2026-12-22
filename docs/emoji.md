# Emoji

ESC/POS printers know a few hundred characters per codepage and no emoji at all, so a `😀` normally comes out as `?`. The integration draws emoji itself instead.

## How it works

Lines that contain an emoji are rendered to a small black-and-white bitmap with the bundled monochrome *Noto Emoji* font and printed as an image. Every other line is still sent as fast, native text. Both go over one connection, so the receipt prints in order.

```yaml
action: escpos_printer.print_text_utf8
data:
  text: |
    Garage
    🚪 Door is open
    Close it before you leave 👋
  align: center
  cut: partial
```

Alignment, font (A or B) and the size multipliers (`width` / `height`) apply to emoji lines as well. Bold, underline and invert do not, because the line is a picture. Tabs in emoji lines become spaces (tab stops every 8 characters).

## The `emoji` option

`print_text_utf8` takes an `emoji` option:

| Value | Behavior |
|-------|----------|
| `auto` (default) | Emoji lines are printed as images. Text without emoji is not affected at all. |
| `strip` | Emoji are removed, together with the space they leave behind. |
| `off` | Emoji print as `?`, like in earlier versions. |

If the printer profile reports no image support, `auto` behaves like `off`.

The notify entity's `print_message` action takes the same `emoji` option. It applies whenever `utf8: true` is set and no image is attached.

The whole text is checked (including the 10,000 character limit) and emoji lines are rendered before anything is sent to the printer. A long run of emoji lines is split into several images, so it prints at any size; if a line can't be rendered at all, the call fails with nothing printed. That mostly happens with one very long line at a large size, for example more than about 97 characters at width 8 and height 8 on a 384-dot printer. Add line breaks, use a smaller size, or set `emoji: off`.

`line_height` applies to the normal text lines, not to the emoji images.

## Which emoji work

Anything the bundled font covers, roughly 1,400 symbols: faces, people, animals, food, travel, objects, symbols and flags. Sequences are understood:

| Sequence | Printed as |
|----------|-----------|
| Skin tones (`👍🏽`) | the neutral `👍` |
| Joined emoji (`👩‍💻`) | the parts side by side, `👩💻` |
| Flags (`🇩🇪`) | the two regional-indicator letters in a box |
| Keycaps (`1️⃣`) | the digit in a keycap |
| Text symbols with the emoji selector (`❤️`) | the emoji form |

The font is monochrome, so colors are gone: the printer only prints black anyway. Symbols such as `♥`, `©` or `✓` stay plain text unless they carry the emoji selector (`♥️`).

## `print_text_image`

The [`print_text_image`](text-effects.md) service draws emoji the same way. Pick any font for the text. With your own `font_path` font, its emoji glyphs are used, and the bundled font only fills in the ones it lacks. With the built-in fonts, emoji always come from the bundled font.

## Credits

The emoji font is [Noto Emoji](https://github.com/google/fonts/tree/main/ofl/notoemoji) by Google, licensed under the SIL Open Font License 1.1. See [NOTICE](../NOTICE).
