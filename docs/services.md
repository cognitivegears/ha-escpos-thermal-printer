# Services

The integration registers these services. All printer services accept Home Assistant's standard `target:` block (devices, entities, areas, floors, labels — new in 1.2.0) and continue to accept the legacy `device_id` field in `data:` — existing automations need no changes. A `broadcast: true` flag explicitly prints to every configured printer (`broadcast` and any target are mutually exclusive). Omitting both also prints to all printers, but that implicit fallback is deprecated and will be removed in 2.0.0 — logging a warning when more than one printer is configured until then. `open_cash_drawer` is the exception: it always needs a target or `broadcast: true`. See [multi-printer.md](multi-printer.md).

## escpos_printer.print_text

Print raw text using the configured codepage. No transcoding.

| Parameter | Type | Description |
|-----------|------|-------------|
| text | string | Text to print (required) |
| align | string | `left`, `center`, `right` |
| bold | boolean | Bold text |
| underline | string | `none`, `single`, `double` |
| width | string\|int | `normal`, `double`, `triple`, or 1–8 |
| height | string\|int | `normal`, `double`, `triple`, or 1–8 |
| invert | boolean | White-on-black printing |
| density | int | Print density level (0–8). 5 is darkest; values above 5 step back down. The printer keeps the value until changed |
| font | string | `a` or `b`. Font B is smaller and fits more columns per line — raise the printer's configured line width to use the extra columns |
| line_height | int | Printer line spacing (ESC/POS `ESC 3`) for this text, in 1/180-inch units (0–255). About 30 is the usual default (1/6 inch); lower values print a more compact receipt. Reset to the printer default after the text, so it never carries over to the next print. End the text with a newline for it to apply to the last line. Omit for the printer default. Not the same as `print_text_image`'s `line_spacing` multiplier |
| encoding | string | Codepage override: a python-escpos codepage name such as `CP437`/`CP858` (not a Python codec name) |
| cut | string | `none`, `partial`, `full` |
| feed | int | Lines to feed (0–50) |

## escpos_printer.print_text_utf8

Same as `print_text` but auto-converts UTF-8 characters to printer-compatible encoding (curly quotes → straight, em-dash → `--`, accented letters simplified when needed). Does not accept the `encoding` parameter.

Emoji are printed too: see the [emoji guide](emoji.md). One extra parameter controls them:

| Parameter | Type | Description |
|-----------|------|-------------|
| emoji | string | `auto` (default) prints lines with emoji as small images and everything else as text, `strip` removes emoji, `off` prints each emoji as `?` |

## escpos_printer.print_message

Entity service for the notify platform. Targets a notify entity and supports all text formatting plus optional UTF-8 transcoding via `utf8: true`, plus an optional image. Same parameters as `print_text` plus:

| Parameter | Type | Description |
|-----------|------|-------------|
| message | string | Text (required) |
| title | string | Printed before the message |
| utf8 | boolean | Enable UTF-8 transcoding (also prints emoji, see the [emoji guide](emoji.md)) |
| emoji | string | `auto` (default), `strip` or `off`; used with `utf8: true` when no image is attached |
| image | string | Optional image source: same forms as `print_image`. See [Images guide](images.md). |
| image_width | int | Target image width (pixels) |
| image_align | string | `left`, `center`, `right` |
| image_dither | string | `floyd-steinberg`, `none`, `threshold` |
| image_rotation | int | `0`, `90`, `180`, `270` |
| image_impl | string | `bitImageRaster`, `graphics`, `bitImageColumn` |
| image_center | boolean | Horizontally center the image by padding the bitmap. No longer shown in the UI form: prefer `image_align: center`; still accepted in YAML |
| image_autocontrast | boolean | Stretch contrast before B&W conversion |
| image_threshold | int | 1–254 (used with `image_dither: threshold`) |
| image_fragment_height | int | Pixels per chunk |
| image_chunk_delay_ms | int | Sleep between chunks |

## escpos_printer.print_qr

| Parameter | Type | Description |
|-----------|------|-------------|
| data | string | Data to encode (required) |
| size | int | Module size 1–16 (default 3) |
| ec | string | Error correction: `L`, `M`, `Q`, `H` |
| align | string | `left`, `center`, `right` |
| native | boolean | Let the printer render the code itself (ESC/POS `GS ( k`) instead of sending it as an image (default `false`). See below |
| cut | string | `none`, `partial`, `full` |
| feed | int | Lines to feed (0–50) |

By default the QR code is rendered on the Home Assistant host and printed as an image, which works on every printer. `native: true` sends the data instead and lets the printer draw the code: faster, and sharper on printers that support it. `size` is then the printer's module size in dots. Not every printer implements the command, so the integration falls back to image rendering when:

- the configured printer profile says it has no native QR support (`qrCode: false`, e.g. `TM-U220`, `POS-5890`, `simple`), or
- python-escpos rejects the request before anything is sent.

Generic, auto-detected, and custom profiles are assumed to support it. If a printer accepts the command but prints garbage or nothing, leave `native` off for that printer.

## escpos_printer.print_barcode

Supported types: `EAN13`, `EAN8`, `UPC-A`, `UPC-E`, `CODE39`, `CODE93`, `CODE128`, `ITF`, `ITF14` (printed as `ITF`), `CODABAR`, `NW7` (alias of `CODABAR`), `JAN`, `JAN13`, `JAN8` (printed as `EAN13`/`EAN8`, identical symbologies), `GS1-128`, `GS1 DATABAR OMNIDIRECTIONAL`, `GS1 DATABAR TRUNCATED`, `GS1 DATABAR LIMITED`, `GS1 DATABAR EXPANDED`.

| Parameter | Type | Description |
|-----------|------|-------------|
| code | string | Barcode data (required) |
| bc | string | Barcode type (required) |
| height | int | Height in dots (1–255) |
| width | int | Width multiplier (2–6) |
| pos | string | Text position: `ABOVE`, `BELOW`, `BOTH`, `OFF` |
| font | string | Text font: `A`, `B` |
| align | string | `left` / `center` / `right`; barcodes are centered by default |
| check | boolean | Validate checksum |
| force_software | string | Rendering mode |
| cut | string | `none`, `partial`, `full` |
| feed | int | Lines to feed (0–50) |

`align_ct` (boolean, "center the barcode") is still accepted in service calls for backward compatibility, but is no longer shown in the UI form: use `align: center` instead.

## Image services

The integration ships six image-printing services. They all share the same image-processing options (rotation, mirror, threshold, dither, etc.) and route through the same backend pipeline; the only difference is the source field and which UI selector is used.

| Service | Source field | When to use |
|---------|--------------|-------------|
| `escpos_printer.print_image` | `image` (text) | Generic / power-user. Accepts any source form: URL, file path, `camera.<id>`, `image.<id>`, or base64 data URI. **Existing automations using a literal URL or path keep working unchanged**, and automations can still compute the value with a Jinja template; Home Assistant renders it before the service is called. |
| `escpos_printer.print_image_url` | `url` (text) | Print from an HTTP(S) URL. SSRF-aware: private, loopback, and link-local addresses are refused. |
| `escpos_printer.print_image_path` | `path` (text) | Print a local file. The path must lie inside `allowlist_external_dirs` (typically `/config` or `/media`). |
| `escpos_printer.print_camera_snapshot` | `camera_entity` (camera entity picker) | Print a live snapshot from a camera entity. |
| `escpos_printer.print_image_entity` | `image_entity` (image entity picker) | Print the current frame from an HA `image` entity (weather radar, ML overlay, generated chart). |
| `escpos_printer.preview_image` | `image` (text) | Run the image pipeline and write the 1-bit PNG to disk **without** printing. Returns `{path, width, height, slice_count}`. |

> See the [Images guide](images.md) for end-to-end examples, source-form security notes, and tuning recipes.

### Shared image-processing options

Every image service accepts the same option set. In the UI form, image-processing options live in a collapsed **Image Options** section and rarely-used reliability knobs in a collapsed **Advanced Options** section; YAML scripts can pass any of them any time.

| Parameter | Type | Description |
|-----------|------|-------------|
| image_width | int | Target width in pixels. Defaults to the printer profile's max width (or 384 if unknown). Never upscales. Range 16–2048. |
| rotation | int | `0`, `90`, `180`, `270` (clockwise). EXIF orientation is auto-corrected. Default `0`. |
| dither | string | `floyd-steinberg` (default), `none`, or `threshold`. |
| threshold | int | 1–254 (default 128). Only used when `dither: threshold`. 100-180 typical for line art. |
| mirror | boolean | Flip the image left-to-right before printing. Default `false`. |
| invert | boolean | Swap black/white before B&W conversion. Useful for dark-mode source images. Default `false`. |
| autocontrast | boolean | Stretch contrast before B&W conversion (helps photos). Default `false` (`true` for `print_camera_snapshot`). |
| auto_resize | boolean | Allow source images up to 40 MB and downscale before processing. Default `false` (`true` for `print_image_url`, `print_image_path`, `print_camera_snapshot`). |
| align | string | `left`, `center`, `right`. |
| center | boolean | Horizontally center the image by padding the bitmap to full paper width. Default `false`. No longer shown in the UI form: prefer `align: center`; still useful in YAML for printers that ignore alignment commands on raster images. |
| high_density | boolean | High-density printing mode. Default `true`. |
| cut | string | `none`, `partial`, `full`. Defaults to the printer's configured cut mode. |
| feed | int | Lines to feed after printing (0–50). Default depends on the service: `print_image` = `0`; `print_image_url` / `print_image_path` / `print_image_entity` = `1`; `print_camera_snapshot` = `2`; `calibration_print` = `2`. The focused services pick friendlier defaults than `print_image` because their typical use-case prints once and you want a paper buffer for tearing off cleanly. |
| impl | string | `bitImageRaster`, `graphics`, or `bitImageColumn`. Leave unset to honor the printer's Reliability profile. |
| fragment_height | int | Rows per chunk when sending the image (range 16–1024). Leave unset to honor the printer's Reliability profile. |
| chunk_delay_ms | int | Sleep between chunks in ms (range 0–5000). Leave unset to honor the printer's Reliability profile (0 ms on Network/USB, 50 ms on Bluetooth). |
| fallback_image | string | Optional URL / path / camera entity to print if the primary source fails to resolve. |

`preview_image` additionally accepts `output_path` (where to save the PNG; defaults to `/tmp/escpos_preview_<entry>.png`) and omits the printer-communication knobs (`high_density`, `impl`, `fragment_height`, `chunk_delay_ms`, `center`, `cut`, `feed`) because they have no effect on the file written to disk.

Tips: pick `dither: threshold` for crisp logos/text, `dither: floyd-steinberg` + `autocontrast: true` for photos. If your printer freezes or dumps characters on tall images, lower `fragment_height` or raise `chunk_delay_ms`.

## Text-effects services

For boxes, multi-column tables, and custom-font / rotated text, see
the [Text effects guide](text-effects.md) for the full reference,
border-style table, bundled-font notes, and worked examples. Short
summaries below.

### escpos_printer.print_box

Wrap text in a printable border (cp437 single/double, ASCII, asterisk, hash, or no border).

| Parameter | Type | Description |
|-----------|------|-------------|
| text | string | Text to wrap (required) |
| style | string | `auto` (default), `single`, `double`, `ascii`, `asterisk`, `hash`, `none` |
| padding | int | Blank rows above/below content (0–4) |
| align | string | `left`, `center`, `right` |
| total_width | int | Total printed width incl. borders (3–200); defaults to printer line width |
| cut | string | `none`, `partial`, `full` |
| feed | int | Lines to feed (0–50) |

### escpos_printer.print_table

Multi-column rows with optional borders, header, and inner separators.

| Parameter | Type | Description |
|-----------|------|-------------|
| rows | list of lists of strings | The grid (required, up to 200×12). Block style (`- ["Item", "Qty"]` per line) and inline flow style (`[["Item", "Qty"], ["Coffee", "2"]]`) are both valid YAML |
| style | string | Same options as `print_box` |
| column_widths | list of ints | Per-column widths in characters |
| column_aligns | list of strings | Per-column alignment (`left`/`center`/`right`) |
| header | boolean | Treat first row as header (rule below it) |
| row_separators | boolean | Insert a horizontal rule between every body row |
| total_width | int | Total printed width (3–200); defaults to printer line width |
| cut | string | `none`, `partial`, `full` |
| feed | int | Lines to feed (0–50) |

### escpos_printer.print_text_image

Render text to a bitmap with a TTF/OTF font, optionally rotated, then print through the image pipeline. Useful for headers, banners, sideways labels, and non-codepage glyphs.

| Parameter | Type | Description |
|-----------|------|-------------|
| text | string | Text to render (required) |
| font | string | Bundled font: `dejavu_mono` (default), `dejavu_sans`, `dejavu_serif` |
| font_path | string | Optional `.ttf` / `.otf` path. Drop files in `/config/fonts/` (auto-trusted), or use a path under `allowlist_external_dirs`. Overrides `font`. |
| font_size | int | Point size 8–96 (default 16) |
| line_spacing | number | Line-height multiplier 1.0–3.0 (default 1.1) |
| align | string | `left`, `center`, `right` (text canvas alignment) |
| rotation | int | `0`, `90`, `180`, `270` (clockwise; applied to canvas before binarisation) |
| cut | string | `none`, `partial`, `full` |
| feed | int | Lines to feed (0–50) |
| `image_*` knobs | N/A | `image_width`, `image_dither`, `image_threshold`, `image_impl`, `image_center` (YAML-only, prefer `align: center`), `image_autocontrast`, `image_invert`, `image_mirror`, `image_high_density`, `image_fragment_height`, `image_chunk_delay_ms`; same names and defaults as `print_message`'s image-pipeline knobs |

### escpos_printer.print_separator

Print a single decorative rule by repeating one character to fill the line width.

| Parameter | Type | Description |
|-----------|------|-------------|
| char | string | Single printable ASCII character to repeat (default `-`) |
| width | int | Repeat count (1–200); defaults to the printer's line width. Clamped down to the printer's line width if it exceeds it, so the printer doesn't re-wrap (and corrupt) the rule. |
| repeat | int | Number of consecutive lines (1–10, default 1). Use `2` for a double rule. |
| cut | string | `none`, `partial`, `full` |
| feed | int | Lines to feed (0–50) |

### escpos_printer.print_kvtable

Two-column label/value table for receipt totals, sensor readings, ingredient lists.

| Parameter | Type | Description |
|-----------|------|-------------|
| items | list of `[label, value]` pairs | The grid (required, up to 200 rows). Block style (`- ["Subtotal", "$10.00"]` per line) and inline flow style (`[["Subtotal", "$10.00"], ["Tax", "$0.80"]]`) are both valid YAML |
| style | string | Same options as `print_table`; default `none` (borderless) |
| total_width | int | Total printed width (3–200); defaults to printer line width |
| label_width | int | Characters reserved for the label column; auto-sized from the longest label up to ~60% of `total_width` |
| value_align | string | `left`, `center`, `right` (default `right`) |
| cut | string | `none`, `partial`, `full` |
| feed | int | Lines to feed (0–50) |

### escpos_printer.preview_box

Render a `print_box` layout to a `.txt` file *without* printing. Returns the output path and rendered size so automations can chain a notification or inspect the layout. Has `supports_response: only`: call with `return_response: true`.

| Parameter | Type | Description |
|-----------|------|-------------|
| text, style, padding, align, total_width | N/A | Same fields as `print_box`. `cut` and `feed` are deliberately omitted: a text file has no paper. |
| output_path | string | Where to save the rendered text. **Must be inside the system temp directory (typically `/tmp`)**: non-admin HA users could otherwise overwrite arbitrary files in `allowlist_external_dirs`. Defaults to `/tmp/escpos_preview_box_<entry>.txt`. To persist the preview elsewhere, copy the returned `path` in a follow-up automation step. |

Response shape: `{path, width, line_count, codepage}`.

### escpos_printer.preview_table

Render a `print_table` layout to a `.txt` file *without* printing. Same contract as `preview_box`.

| Parameter | Type | Description |
|-----------|------|-------------|
| rows, style, column_widths, column_aligns, header, row_separators, total_width | N/A | Same fields as `print_table`. `cut` and `feed` are deliberately omitted: a text file has no paper. |
| output_path | string | Where to save the rendered text. **Must be inside the system temp directory (typically `/tmp`)**: non-admin HA users could otherwise overwrite arbitrary files in `allowlist_external_dirs`. Defaults to `/tmp/escpos_preview_table_<entry>.txt`. To persist the preview elsewhere, copy the returned `path` in a follow-up automation step. |

Response shape: `{path, width, line_count, codepage}`.

## escpos_printer.feed

| Parameter | Type | Description |
|-----------|------|-------------|
| lines | int | Lines to feed 1–50 (required) |

## escpos_printer.cut

| Parameter | Type | Description |
|-----------|------|-------------|
| mode | string | `full` or `partial` (required) |
| feed_before_cut | boolean | Force-feed a few lines before cutting (default `true`, the printer's own behavior). Set `false` if you've already fed enough paper and want the cut right where it currently sits; `mode` is still honored (a full cut stays a full cut) when the feed is skipped. |

## escpos_printer.beep

If the printer supports it.

| Parameter | Type | Description |
|-----------|------|-------------|
| times | int | Number of beeps (default 2) |
| duration | int | Beep duration (default 4) |

## escpos_printer.reset

Re-initialise the printer (ESC/POS `ESC @`, python-escpos `hw("INIT")`). Clears the printer's input buffer and resets text formatting (alignment, size, bold, invert), line spacing, and codepage selection to the power-on defaults. Use it as a recovery step when a printer is stuck in a wrong mode after an interrupted job (everything prints double-size or inverted, for example). It doesn't feed or cut paper, and it can't clear hardware faults such as an open cover or a paper jam. Also available as a **Reset printer** device action.

Takes no parameters beyond the target.

```yaml
action: escpos_printer.reset
target:
  entity_id: notify.esc_pos_printer_192_168_1_100_9100
```

## escpos_printer.open_cash_drawer

Pulses the printer's drawer-kick connector (the RJ11/RJ12 jack marked
**DK**) to open a cash drawer.

| Parameter | Type | Description |
|-----------|------|-------------|
| pin | int | `2` (default, the standard cash drawer pin) or `5` (the second drive output) |
| pulse_ms | int | On-time in milliseconds, 2–510 in 2 ms steps (default 100) |

```yaml
action: escpos_printer.open_cash_drawer
target:
  entity_id: notify.receipt_printer
data:
  pin: 2
```

Unlike the other actions, this one never falls back to every printer: select a
target or set `broadcast: true`, otherwise the call is rejected. Bluetooth LE
printers have no drawer port and don't support it: if a call includes one (with
`broadcast: true`, say), the other printers still pulse, but the call ends with
an error. Select the printers with a drawer instead.

The device page also has an **Open cash drawer** button (pin 2, 100 ms). It
is disabled by default; enable it under the printer's entities if a drawer
is connected.

See [drawer-port.md](drawer-port.md) for wiring, safety, and the drawer
port's sense input.

**Other uses.** The connector pulls pin 2 or pin 5 to ground for the pulse
length, with +24 V available on pin 4. A 24 V relay coil, door strike, or
buzzer wired between pin 4 and pin 2 (or 5) is switched exactly like a
drawer solenoid, so the action works as a timed trigger for those too.

| Pin | Function |
|-----|----------|
| 1 | Frame ground |
| 2 | Drive output 1 (pulse pulls it to ground) |
| 3 | Drawer-open sense input |
| 4 | +24 V |
| 5 | Drive output 2 |
| 6 | Signal ground |

> **Warning:** these pins carry 24 V solenoid power, not logic-level
> signals. Never connect them directly to a microcontroller or other logic
> input, and never short pin 4 to ground (it can blow the printer's fuse).
> The output is pulse-only: there is no way to hold a pin on.

> **Don't rely on this to secure a door.** A successful call means the command
> was sent, not that anything opened. If a network printer drops off just as the
> pulse is sent, the pulse can arrive late, once the connection comes back. A
> printer that is out of paper or has its cover open may also hold the pulse
> back until that is fixed.
> Don't retry automatically after an error either: with several printers, the
> ones that worked would pulse again.

## escpos_printer.calibration_print

Prints a test sheet of dither/threshold swatches so you can pick the
image settings that look best on your paper. Use it after setup to
choose a `dither` mode and `threshold` for `print_image`.

| Parameter | Type | Description |
|-----------|------|-------------|
| device_id | string\|list | Legacy target field; the standard target picker (device/entity/area/floor/label) also works. Omit to print to all (deprecated fallback, warns with several printers) |
| broadcast | boolean | Explicitly print to all printers (mutually exclusive with any target: device/entity/area/floor/label) |
| cut | string | `none`, `partial`, `full` (default `full`) |
| feed | int | Lines to feed after printing (default 2) |

The test sheet width is taken from the printer profile (falling back to 384 px); it is not configurable.
