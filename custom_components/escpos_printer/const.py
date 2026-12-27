from __future__ import annotations

from typing import Any

DOMAIN = "escpos_printer"

# HA target-picker keys (populated by a service's `target:` block in
# services.yaml, merged into call.data by HA core before the schema/handler
# runs). Shared by services/schemas.py (accept + broadcast-mutex) and
# services/target_resolution.py (dispatch to async_extract_config_entry_ids)
# so the four keys are defined in exactly one place.
TARGET_PICKER_KEYS = ("entity_id", "area_id", "floor_id", "label_id")

# Configuration keys
CONF_HOST = "host"
CONF_PORT = "port"
CONF_TIMEOUT = "timeout"
CONF_CODEPAGE = "codepage"
CONF_DEFAULT_ALIGN = "default_align"
CONF_DEFAULT_CUT = "default_cut"
CONF_KEEPALIVE = "keepalive"
CONF_HOLD_CONNECTION = "hold_connection"
CONF_STATUS_INTERVAL = "status_interval"

# Drawer-kick connector sense input (pin 3), configured on its own
# options-flow page. Mode: off (no entity), auto (known-printer table),
# poll, push (the printer reports changes itself).
CONF_DRAWER_SENSE = "drawer_sense"
CONF_DRAWER_SENSE_DEVICE_CLASS = "drawer_sense_device_class"
CONF_DRAWER_SENSE_INVERT = "drawer_sense_invert"
DRAWER_SENSE_OFF = "off"
DRAWER_SENSE_AUTO = "auto"
DRAWER_SENSE_POLL = "poll"
DRAWER_SENSE_PUSH = "push"
DRAWER_SENSE_MODES = [DRAWER_SENSE_OFF, DRAWER_SENSE_AUTO, DRAWER_SENSE_POLL, DRAWER_SENSE_PUSH]
DRAWER_SENSE_DEVICE_CLASSES = ["none", "door", "opening", "window", "garage_door"]
DRAWER_SENSE_OPTION_KEYS = (
    CONF_DRAWER_SENSE,
    CONF_DRAWER_SENSE_DEVICE_CLASS,
    CONF_DRAWER_SENSE_INVERT,
)
CONF_PROFILE = "profile"
CONF_LINE_WIDTH = "line_width"
CONF_WIDTH_PIXELS = "width_pixels"  # per-entry image width override (overrides profile)
# Opt-in: allow image URLs that resolve to private/LAN/loopback addresses.
# Off by default so an upgrade never silently turns the integration into an
# SSRF proxy; cloud-metadata / link-local ranges stay blocked even when on.
CONF_ALLOW_LOCAL_IMAGE_URLS = "allow_local_image_urls"
# Per-printer cap on processed image height (rows); bounds and default
# live in ``security.py`` with the other ``MAX_*`` limits.
CONF_MAX_IMAGE_HEIGHT = "max_image_height"

# Best-effort GS I identification captured during config flow (network
# printers only). Absent when the printer didn't answer.
CONF_DETECTED_MANUFACTURER = "detected_manufacturer"
CONF_DETECTED_MODEL = "detected_model"

# DHCP-discovery MAC address (normalized via format_mac), captured only when
# a discovery-created entry's host/port still match the probed target.
# Network printers only; manual entries never carry this key.
CONF_MAC_ADDRESS = "mac_address"

# Connection type configuration
CONF_CONNECTION_TYPE = "connection_type"
CONNECTION_TYPE_NETWORK = "network"
CONNECTION_TYPE_USB = "usb"
CONNECTION_TYPE_BLUETOOTH = "bluetooth"
CONNECTION_TYPE_SERIAL = "serial"

# USB configuration keys
CONF_VENDOR_ID = "vendor_id"
CONF_PRODUCT_ID = "product_id"
CONF_IN_EP = "in_ep"
CONF_OUT_EP = "out_ep"

# Bluetooth configuration keys
CONF_BLE_PROFILE = "ble_profile"
CONF_BT_MAC = "bt_mac"
CONF_BT_DEVICE = "bt_device"
CONF_RFCOMM_CHANNEL = "rfcomm_channel"

# Serial configuration keys
CONF_SERIAL_PORT = "serial_port"
CONF_BAUDRATE = "baudrate"

# Sentinel value for the manual-MAC-entry choice in the BT picker dropdown.
BT_MANUAL_ENTRY_KEY = "__manual__"

# Sentinel for "show all paired devices, not just imaging-class" in the picker.
BT_SHOW_ALL_KEY = "__show_all__"

# Sentinel for "scan for nearby devices" in the picker.
BT_SCAN_KEY = "__scan__"

# Form field holding the PIN the user types when the default PINs were refused.
CONF_BT_PIN = "bt_pin"

# Default values
DEFAULT_PORT = 9100
DEFAULT_TIMEOUT = 4.0
DEFAULT_ALIGN = "left"
DEFAULT_CUT = "none"
# Serial printers get no implicit health check from the paper-status poll
# (network/USB only -- see sensor.py), so an unplugged printer would
# otherwise stay "Online" forever. The serial probe is a silent os.stat, so
# it's safe to default on. Network/USB keep the 0 (disabled) default.
#
# Bluetooth deliberately does NOT get this default: a status check opens a
# real RFCOMM connection, and many cheap BT printers audibly beep on every
# connect -- default-on polling would beep every 5 minutes (see
# _config_flow/options_flow.py). Bluetooth stays opt-in at 0.
DEFAULT_STATUS_INTERVAL_SERIAL = 300
DEFAULT_LINE_WIDTH = 48
DEFAULT_CODEPAGE = "CP437"
DEFAULT_ALLOW_LOCAL_IMAGE_URLS = False

# USB defaults
DEFAULT_IN_EP = 0x82
DEFAULT_OUT_EP = 0x01

# Bluetooth defaults
DEFAULT_RFCOMM_CHANNEL = 1

# Serial defaults
DEFAULT_BAUDRATE = 9600
CONF_SERIAL_WRITE_CHUNK_SIZE = "serial_write_chunk_size"
CONF_SERIAL_WRITE_CHUNK_DELAY_MS = "serial_write_chunk_delay_ms"
DEFAULT_SERIAL_WRITE_CHUNK_SIZE = 0  # 0 = no chunking (send all at once)
DEFAULT_SERIAL_WRITE_CHUNK_DELAY_MS = 0

# Known thermal printer vendor IDs for auto-discovery.
# Source: http://www.linux-usb.org/usb.ids
# `manifest.json`'s `usb` block is generated from this set by
# `scripts/sync_manifest_requirements.py` — keep this list authoritative.
THERMAL_PRINTER_VIDS: frozenset[int] = frozenset(
    {
        0x0404,  # NCR Corp (7167/7197 Receipt Printers)
        0x04B8,  # Seiko Epson Corp (TM-T88, TM-T20, TM-T70, TM-L100)
        0x04C5,  # Fujitsu, Ltd (KD02906 Line Thermal Printer)
        0x0519,  # Star Micronics Co., Ltd (TSP100, TSP600, TSP700)
        0x06BC,  # Oki Data Corp (OKIPOS 411/412 POS Printer)
        0x0828,  # Sato Corp (WS408 Label Printer)
        0x08BD,  # Citizen Watch Co., Ltd (CLP-521 Label Printer)
        0x0922,  # Dymo-CoStar Corp (LabelWriter series)
        0x0A5F,  # Zebra Technologies (GK420d, ZD410, ZD500, ZM400)
        0x0AA7,  # Wincor Nixdorf (TH210, TH220, TH320, TH420 POS Printers)
        0x0B0B,  # Datamax-O'Neil (E-4304 Label Printer)
        0x0DD4,  # Custom Engineering SPA (K80 80mm Thermal Printer)
        0x0FE6,  # Generic POS Printers (USB Receipt Printer)
        0x1203,  # TSC Auto ID Technology (TTP-245C)
        0x1504,  # Bixolon CO LTD (SRP series)
        0x154F,  # SNBC CO., Ltd (BTP series)
        0x1D90,  # Citizen (CT-E351, PPU-700, CL-S631)
        0x2730,  # Citizen (CT-S2000/4000/310, CLP-521/621/631, CL-S700)
        0x2D84,  # Zhuhai Poskey Technology (DT-108B Thermal Label Printer)
        0x0416,  # Winbond Electronics (some generic Chinese POS-58/80 printers)
    }
)

# Profile selection constants (also defined in capabilities.py, imported here for convenience)
PROFILE_AUTO = ""  # Auto-detect (default) profile
PROFILE_CUSTOM = "__custom__"  # Custom profile option
OPTION_CUSTOM = "__custom__"  # Custom option for codepage/line_width dropdowns

SERVICE_PRINT_TEXT = "print_text"
SERVICE_PRINT_TEXT_UTF8 = "print_text_utf8"
SERVICE_PRINT_QR = "print_qr"
SERVICE_PRINT_IMAGE = "print_image"
SERVICE_PRINT_CAMERA_SNAPSHOT = "print_camera_snapshot"
SERVICE_PRINT_IMAGE_ENTITY = "print_image_entity"
SERVICE_PRINT_IMAGE_URL = "print_image_url"
SERVICE_PRINT_IMAGE_PATH = "print_image_path"
SERVICE_PREVIEW_IMAGE = "preview_image"
SERVICE_CALIBRATION_PRINT = "calibration_print"
SERVICE_FEED = "feed"
SERVICE_CUT = "cut"
SERVICE_PRINT_BARCODE = "print_barcode"
SERVICE_BEEP = "beep"
SERVICE_RESET = "reset"
SERVICE_OPEN_CASH_DRAWER = "open_cash_drawer"
SERVICE_PRINT_BOX = "print_box"
SERVICE_PRINT_TABLE = "print_table"
SERVICE_PRINT_TEXT_IMAGE = "print_text_image"
SERVICE_PRINT_SEPARATOR = "print_separator"
SERVICE_PRINT_KVTABLE = "print_kvtable"
SERVICE_PREVIEW_BOX = "preview_box"
SERVICE_PREVIEW_TABLE = "preview_table"

ATTR_TEXT = "text"
ATTR_ALIGN = "align"
ATTR_BOLD = "bold"
ATTR_UNDERLINE = "underline"
ATTR_WIDTH = "width"
ATTR_HEIGHT = "height"
ATTR_ENCODING = "encoding"
ATTR_CUT = "cut"
ATTR_FEED = "feed"
ATTR_DATA = "data"
ATTR_SIZE = "size"
ATTR_EC = "ec"
ATTR_NATIVE = "native"
ATTR_IMAGE = "image"
ATTR_HIGH_DENSITY = "high_density"
ATTR_LINES = "lines"
ATTR_MODE = "mode"
ATTR_FEED_BEFORE_CUT = "feed_before_cut"

# Barcode-related
ATTR_CODE = "code"
ATTR_BC = "bc"
ATTR_BARCODE_HEIGHT = "height"
ATTR_BARCODE_WIDTH = "width"
ATTR_POS = "pos"
ATTR_FONT = "font"
ATTR_ALIGN_CT = "align_ct"
ATTR_CHECK = "check"
ATTR_FORCE_SOFTWARE = "force_software"

# Beep-related
ATTR_TIMES = "times"
ATTR_DURATION = "duration"

# Drawer-kick connector
ATTR_PIN = "pin"
ATTR_PULSE_MS = "pulse_ms"

# Image-related (v2)
ATTR_IMAGE_WIDTH = "image_width"
ATTR_ROTATION = "rotation"
ATTR_DITHER = "dither"
ATTR_THRESHOLD = "threshold"
ATTR_IMPL = "impl"
ATTR_CENTER = "center"
ATTR_AUTOCONTRAST = "autocontrast"
ATTR_FRAGMENT_HEIGHT = "fragment_height"
ATTR_CHUNK_DELAY_MS = "chunk_delay_ms"
ATTR_INVERT = "invert"
ATTR_DENSITY = "density"
# ESC/POS line spacing (ESC 3 n) for the text services. Distinct from
# ATTR_LINE_SPACING, which is print_text_image's PIL line-height multiplier.
ATTR_LINE_HEIGHT = "line_height"
ATTR_MIRROR = "mirror"
ATTR_AUTO_RESIZE = "auto_resize"
ATTR_FALLBACK_IMAGE = "fallback_image"

# Emoji handling for ``print_text_utf8``.
ATTR_EMOJI = "emoji"
EMOJI_MODE_AUTO = "auto"
EMOJI_MODE_STRIP = "strip"
EMOJI_MODE_OFF = "off"
EMOJI_MODES = (EMOJI_MODE_AUTO, EMOJI_MODE_STRIP, EMOJI_MODE_OFF)

# Text-effects (box / table / text-image).
ATTR_STYLE = "style"
ATTR_PADDING = "padding"
ATTR_ROWS = "rows"
ATTR_COLUMN_WIDTHS = "column_widths"
ATTR_COLUMN_ALIGNS = "column_aligns"
ATTR_HEADER = "header"
ATTR_ROW_SEPARATORS = "row_separators"
# Total printed width (in columns) including borders. Shared between
# print_box, print_table, and print_kvtable so all three services use one
# consistent name for "the outer width of the rendered block."
ATTR_TOTAL_WIDTH = "total_width"
# ``ATTR_FONT`` already exists for the barcode "A"/"B" font selector;
# the text-image service uses ``ATTR_FONT_NAME`` to avoid clashing.
ATTR_FONT_NAME = "font"
ATTR_FONT_PATH = "font_path"
ATTR_FONT_SIZE = "font_size"
ATTR_LINE_SPACING = "line_spacing"

# print_separator
ATTR_CHAR = "char"
ATTR_REPEAT = "repeat"

# print_kvtable
ATTR_ITEMS = "items"
ATTR_LABEL_WIDTH = "label_width"
ATTR_VALUE_ALIGN = "value_align"

# preview_box / preview_table
ATTR_OUTPUT_PATH = "output_path"

# Border-style choices for print_box / print_table. Mirrored in
# ``services.yaml`` selectors and the voluptuous schemas. ``auto``
# adapts to the printer codepage; ``none`` disables borders entirely.
BORDER_STYLES: frozenset[str] = frozenset(
    {"auto", "single", "double", "ascii", "asterisk", "hash", "none"}
)
DEFAULT_BORDER_STYLE = "auto"

# Bundled font names exposed via the ``font`` selector of
# ``print_text_image``. A-M3: kept literal here (importing
# ``text_effects.font_render`` would create a circular import through
# ``security``); parity with the renderer's ``_BUILTIN_FONT_FILES`` is
# enforced by ``tests/text_effects/test_font_render.py``
# (``test_builtin_font_choices_match_renderer``). The renderer now
# *raises* on an unknown name (A-M3 — silent fallback removed) so any
# drift fails loudly instead of silently swapping to the default mono.
#
# B-M3 (deferred): the string-choice sets (CONNECTION_TYPE_*,
# BORDER_STYLES, DITHER_MODES, IMPL_MODES, BUILTIN_FONT_CHOICES) could
# be `enum.StrEnum` for typed iteration + voluptuous-direct use. Defer
# the multi-file refactor until a third drift incident makes the
# payoff clear; the parity tests above + the schema-level `vol.In(...)`
# already catch the typical "I added a value to one place but not the
# other" mistake.
BUILTIN_FONT_CHOICES: tuple[str, ...] = ("dejavu_mono", "dejavu_sans", "dejavu_serif")
DEFAULT_FONT_NAME = "dejavu_mono"
DEFAULT_FONT_SIZE = 16
DEFAULT_LINE_SPACING = 1.1

# Image v2 defaults.
#
# - ``DEFAULT_FRAGMENT_HEIGHT = 256`` is a tuning constant carried over from
#   issue #45 (python-escpos buffer overruns on very tall images). 256-px
#   slices keep the per-write payload under most printers' buffer.
# - ``DEFAULT_CHUNK_DELAY_MS_BLUETOOTH = 50`` is the per-slice wait from
#   issue #43 (slow Bluetooth-SPP printers needed time to drain the buffer
#   between writes). The schema leaves the field unset by default so the
#   adapter substitutes its per-transport default (Network/USB: ``0``;
#   Bluetooth: ``50``).
# - ``DEFAULT_DITHER = "floyd-steinberg"`` is dithered *in this integration*
#   (see ``image_processor.process_image``) — not delegated to
#   ``python-escpos``.
# - Bounds (``IMAGE_WIDTH_MIN``/``IMAGE_THRESHOLD_MIN``/...) live in
#   ``security.py`` so the schema and the validators share one source of
#   truth. ``services.yaml`` selectors must mirror those bounds.
DEFAULT_FRAGMENT_HEIGHT = 256
# ``DEFAULT_CHUNK_DELAY_MS = None`` is the schema-level "no explicit value"
# sentinel; the adapter substitutes its per-transport default by setting its
# ``default_chunk_delay_ms`` class attribute to one of these: Network/USB/
# Serial import ``DEFAULT_CHUNK_DELAY_MS_NETWORK``, Bluetooth imports
# ``DEFAULT_CHUNK_DELAY_MS_BLUETOOTH`` (see ``printer/bluetooth_adapter.py``,
# ``printer/serial_adapter.py``, ``printer/base_adapter.py``).
DEFAULT_CHUNK_DELAY_MS_NETWORK = 0
DEFAULT_CHUNK_DELAY_MS_BLUETOOTH = 50
DEFAULT_DITHER = "floyd-steinberg"
DEFAULT_IMPL = "bitImageRaster"
DEFAULT_THRESHOLD = 128

DITHER_MODES: frozenset[str] = frozenset({"floyd-steinberg", "none", "threshold"})
IMPL_MODES: frozenset[str] = frozenset({"bitImageRaster", "graphics", "bitImageColumn"})
ROTATION_VALUES: frozenset[int] = frozenset({0, 90, 180, 270})

CONF_IMPL = "impl"  # per-entry default image implementation
IMPL_AUTO = "auto"  # follow the printer profile (pick_impl)
IMPL_CHOICE_LABELS: dict[str, str] = {
    IMPL_AUTO: "Auto (recommended) — follow the printer profile",
    "bitImageRaster": "Raster — works on most printers",
    "bitImageColumn": "Column — older/impact printers; try this if images print as garbled text",
    "graphics": "Graphics — modern Epson printers",
}

# Reliability profile presets used by the options flow.
# A preset picks transport pacing (fragment_height + chunk_delay_ms) only;
# image implementation is a printer property resolved from the printer
# profile / CONF_IMPL. The user can still override per service call.
RELIABILITY_PROFILE_AUTO = "auto"
RELIABILITY_PROFILE_FAST_LAN = "fast_lan"
RELIABILITY_PROFILE_BALANCED = "balanced"
RELIABILITY_PROFILE_CONSERVATIVE = "conservative"
RELIABILITY_PROFILE_BLUETOOTH = "bluetooth_safe"
CONF_RELIABILITY_PROFILE = "reliability_profile"

RELIABILITY_PROFILE_PRESETS: dict[str, dict[str, Any]] = {
    RELIABILITY_PROFILE_AUTO: {},
    RELIABILITY_PROFILE_FAST_LAN: {
        "fragment_height": 512,
        "chunk_delay_ms": 0,
    },
    RELIABILITY_PROFILE_BALANCED: {
        "fragment_height": 256,
        "chunk_delay_ms": 20,
    },
    RELIABILITY_PROFILE_CONSERVATIVE: {
        "fragment_height": 128,
        "chunk_delay_ms": 100,
    },
    RELIABILITY_PROFILE_BLUETOOTH: {
        "fragment_height": 128,
        "chunk_delay_ms": 150,
    },
}
