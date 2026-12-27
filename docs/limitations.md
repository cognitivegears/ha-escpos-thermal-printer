# Known Limitations

## All connection types

- **One queued operation per printer.** Each adapter holds an `asyncio.Lock`; service calls to the same printer serialize. Concurrent prints to the same device wait their turn.
- **Images auto-fit to the printer's profile width.** By default, images wider than the printer profile's maximum pixel width are resized down (with aspect ratio preserved). When you've selected a profile that doesn't expose `media.width.pixels`, the integration falls back to **384 px** (58 mm-safe; the pre-1.0 fallback of 512 px overflowed 58 mm heads), logs a `WARNING` once per adapter (check `home-assistant.log` for `does not expose media.width.pixels`), and raises a Repairs issue. The auto/default profile (no profile chosen) also uses the 384 px fallback, but silently: it has no declared width by design; on an 80 mm printer this means images print at ~2/3 paper width until you pick a profile or set `image_width: 576`. Images are never upscaled. See [How the target width is chosen](images.md#how-the-target-width-is-chosen).
- **Image files are capped at 10 MB** (both for HTTP download and for decoded base64 data URIs).
- **Image processing caps.** Decoded images cannot exceed 20 M pixels (40 M with `auto_resize`, since the source is downscaled after decode; enforced per-decode against the image header, scoped to this integration), 8192 rows of processed height (≈ 1.02 m at 203 dpi), or 64 slices per print. These guard against decompression bombs and paper-DoS via tall ribbons. The height cap is a per-printer option (**Settings → Devices & Services → ESC/POS printer → Configure → Max image height**, 1024–65536 rows); raising it raises the slice cap in proportion. To print a tall image at full size, also set `auto_resize: false` on the services that default it to on, or the image is shrunk to fit. The 20 M pixel cap still applies: at 576 px wide it allows about 34,700 rows.
- **Buffer overruns on tall images.** Chunked transmission (`fragment_height`, `chunk_delay_ms`) mitigates this; tune both per printer if you still see freezes or character dumps. Default `chunk_delay_ms` is 0 on Network / USB and 50 on Bluetooth.
- **Output is unbuffered ESC/POS**: once a print service runs, the bytes go straight to the printer. To iterate on layout without wasting paper, use the `preview_image`, `preview_box`, and `preview_table` services, which render to a PNG/TXT file instead of printing.
- **Print quality** depends on the printer's hardware density setting and paper. Not adjustable from the integration.

## Security posture (image pipeline)

The image pipeline applies meaningful but bounded defenses; deployers
should understand what is and isn't enforced. Cross-linked from
[SECURITY.md](../SECURITY.md).

- **HTTP image fetches block private and loopback addresses by
  default.** URLs resolving to RFC1918 networks, `127.0.0.1`, `::1`,
  `169.254.169.254` (cloud metadata), or other non-public ranges are
  rejected, and only ports 80/443 are allowed. Redirects are followed
  manually and re-validated. A per-printer **"Allow local image URLs"**
  option (off by default) relaxes the private/loopback block and the
  port allowlist for that printer; cloud-metadata (incl. AWS IMDSv6
  `fd00:ec2::254`), link-local, multicast, reserved, and unspecified
  addresses stay blocked regardless. Enabling it makes that printer's
  `print_image_url` an **unauthenticated LAN-reach primitive** (see the
  Trust boundary note). See
  [images.md](images.md#allowing-local--lan-urls). There is a residual
  TOCTOU window between our DNS resolution and the actual fetch; DNS
  rebinding remains a partially-mitigated threat.
- **Embedded URL credentials are rejected.** `https://user:pass@host/`
  fails validation.
- **Local file paths must lie inside `allowlist_external_dirs`.** Paths
  outside are rejected (no warn-but-read). Symlinks are dereferenced
  during validation; the actual `open()` uses `O_NOFOLLOW`.
- **Camera / image entity reads check the caller's permissions.**
  Non-admin users without `POLICY_READ` on the named entity get
  `Unauthorized`. Admins bypass entity permissions by design.
- **Error messages from failed image loads are sanitized**:
  URL credentials, filesystem paths under HA mount points, and
  Bluetooth MACs are redacted from logs.
- **Trust boundary.** Any HA user who can call `escpos_printer.print_image`
  or `notify.<printer>` can print to your physical paper roll.
  Restrict service exposure for shared installations. If a printer has
  **"Allow local image URLs"** enabled, those same callers can also make
  it fetch arbitrary LAN hosts/ports (a port-scan / SSRF oracle), so
  enable it only on printers whose callers you trust.

## Network printers

- **No keep-alive by default.** The connection closes after 5 seconds without a print. Until then, a printer that accepts one connection at a time makes other devices wait. If the printer loses power or network, a print sent within 5 seconds of the last one can be lost without an error. You can turn off the 5 seconds with **Keep connection open briefly after printing** in the printer's options. With it off, some printers, such as the Epson TM-T20II, can print back-to-back jobs out of order. Enabling Keep Alive trades latency for fragility when the printer goes offline.
- **Paper status depends on firmware.** The paper status sensor uses the real-time `DLE EOT 4` query; printers that don't answer it show the sensor as unavailable.

## USB printers

- **No persistent USB connection.** Each operation reconnects. This avoids Linux device-pinning issues but adds ~50–200ms per print.
- **Permissions required.** On bare Linux you need a udev rule. HA OS handles this automatically.
- **Container pass-through required.** Plain Docker setups need `devices: - /dev/bus/usb:/dev/bus/usb` or a specific device bind.

## Bluetooth (RFCOMM) printers

- **Pairing from the setup dialog needs D-Bus.** Without access to the host's `/run/dbus`, [pair the printer on the host](bluetooth.md#pairing-by-hand-fallback) and enter its MAC address.
- **One client at a time.** RFCOMM is single-session. The integration auto-skips status probes during prints; aggressive `status_interval` settings hurt rather than help.
- **Plaintext over the air.** Bluetooth Classic SPP with no PIN or PIN `0000` is unencrypted. Don't route OTPs, 2FA codes, or other sensitive content to a BT printer.
- **`status_interval` floor of 60s (enforced).** Cheap BT printers beep on every connect; aggressive polling competes with in-flight prints. `0` disables polling, `1`–`59` is rejected with a form error, `60`+ is accepted.
- **Linux-only.** `AF_BLUETOOTH` is Linux-only. macOS / Windows HA installs cannot use this connection type natively.
- **Container caveats.** HA Container needs `--net=host` + `NET_ADMIN` + `NET_RAW` + `/run/dbus` mount. Or use the `socat` host-bridge fallback (see README).
- **Battery sensor only when bluez exposes it.** Most cheap thermal printers don't expose `org.bluez.Battery1`; the sensor stays unavailable for those.
- **No paper status sensor.** The Bluetooth and serial transports are write-only in this integration, and an empty status read would misreport as "plenty of paper", so those connection types don't create the sensor (network/USB only).

## Bluetooth LE pocket and label printers

- **Not ESC/POS printers.** Everything prints as a picture. Cut, beep, reset and the cash drawer are not available, and `line_height` is ignored.
- **Only listed models have a profile.** See [Bluetooth LE setup](bluetooth.md#bluetooth-low-energy-ble).
- **No paper status or cover sensor.**

## Codepage / character set

- **Not all profiles support all codepages.** The dropdown only shows codepages the selected profile advertises.
- **UTF-8 transcoding is best-effort.** `print_text_utf8` simplifies unsupported characters (curly quotes → straight, em-dash → `--`, accents stripped). Use the right codepage if you need fidelity.
