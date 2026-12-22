# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Home Assistant custom integration for ESC/POS thermal receipt printers. Supports **network (TCP/IP)**, **USB**, **Bluetooth**, and **serial (UART/RS-232)** connected printers. Enables printing text, QR codes, barcodes, images, and control commands (feed, cut, beep) through HA services and automations.

## Common Commands

```bash
# Install dependencies (use uv). Dev/test deps live in
# [project.optional-dependencies], so --all-extras pulls them in;
# there is no PEP 735 [dependency-groups] table (see pyproject.toml).
uv sync --all-extras

# Run tests (excludes integration tests by default)
uv run pytest -q

# Run a single test file
uv run pytest tests/test_services_text.py -v

# Run integration tests specifically
uv run pytest -m integration

# Linting and type checking (mypy needs an explicit target, as CI uses)
uv run ruff check .
uv run mypy custom_components/

# Pre-commit (runs automatically on commit)
pre-commit run --all-files

# Check requirements sync between pyproject.toml and manifest.json
python scripts/check_requirements_sync.py

# Auto-fix manifest.json from pyproject.toml
python scripts/sync_manifest_requirements.py

# Regenerate strings.json/translations/en.json 'services' key from services.yaml (add --check to only detect drift)
python scripts/sync_service_translations.py

# Run local Home Assistant with integration mounted (http://localhost:8123)
docker compose up -d
docker compose down  # to stop
```

## Architecture

### Testing (`tests/`)

- Unit tests use `pytest-homeassistant` (published by Home Assistant, one release per HA version) with async mode auto-enabled.
- Integration tests in `tests/integration_tests/` include a virtual printer emulator, mock data generators, and scenario tests.
- Tests marked `@pytest.mark.integration` require HA runtime and are excluded by default.
- `ESC_POS_DISABLE_PLATFORMS=1` is honored by `async_setup_entry`, but an autouse fixture in `tests/conftest.py` pins it to `0` for non-integration tests, so unit tests always run with full platform forwarding.

### Dependency Management

- **pyproject.toml** is source of truth for dependencies.
- **manifest.json** must mirror runtime deps (synced via `scripts/sync_manifest_requirements.py`).
- Dependabot auto-updates pyproject.toml (see `.github/dependabot.yml`); a post-upgrade task syncs manifest.json.
- Pre-commit hooks block commits if files drift.
- **Always use pinned versions** (`==`) for all dependencies, not ranges (`>=`). This ensures reproducible builds and better security.
- **`pytest`, `mypy`, `dbus-fast`, `Pillow`, `respx`, and `serialx` are constrained by HA core or the test harness** — before bumping any of them, upgrading `pytest-homeassistant`, or triaging Dependabot security alerts, load the `dependency-pins` skill (`.claude/skills/dependency-pins/SKILL.md`) for the per-package rules.

## Key Patterns

- **Minimum Home Assistant is 2026.9.0** (`hacs.json`). Schemas use HA's `probatio` validation library via `import probatio as vol`, never `import voluptuous` (see the `dependency-pins` skill).
- All printer I/O runs on executor threads via `hass.async_add_executor_job()`.
- Printer adapters use an `asyncio.Lock` to serialize print operations.
- Late import of `escpos.printer.Network` and `escpos.printer.Usb` avoids import errors during HA startup.
- Security validation happens before any printer operation (see `security.py` — single source of truth for `MAX_*` bounds, log sanitisation, and `O_NOFOLLOW` file primitives).
- `image_sources.py` builds a per-request `aiohttp` session pinned via `_StaticResolver` so DNS rebinding cannot swap public → private between validation and fetch.
- **Network printers:** Status checking uses non-blocking TCP probes.
- **USB printers:** Status checking uses USB device enumeration via `usb.core.find()`. Keepalive is always disabled (reconnect-per-operation model).
- USB printers are auto-discovered by matching vendor IDs in `THERMAL_PRINTER_VIDS`.
- Factory pattern (`create_printer_adapter()`) instantiates the correct adapter based on connection type.
- Unique IDs: Network uses `host:port`, USB uses `usb:VID:PID[:serial]`.

### Image services: field-set parity invariant

All six image-printing services (`print_image`, `print_image_url`, `print_image_path`, `print_camera_snapshot`, `print_image_entity`, `preview_image`) share a single probatio option-set mixin (`_image_option_fragment()` in `services/schemas.py`) and a single backend dispatcher (`_dispatch_print_image()` in `services/print_handlers.py`). Their `services.yaml` field definitions are therefore duplicated metadata — when adding/renaming/removing an option, update all six blocks in lockstep.

`tests/test_services_yaml_schema.py::test_image_services_share_common_field_metadata` enforces the invariant: every common field's `name`, `description`, and `selector` must match `print_image`'s. The `default:` *may* legitimately differ on `auto_resize`, `autocontrast`, and `feed` (each focused service picks its own friendly default) — those keys are listed in `_DEFAULT_MAY_VARY` in the test. Any drift outside that allowlist is a test failure.

`test_image_services_no_truncated_descriptions` is the regression guard for the YAML `#` comment-truncation class of bug (an unquoted plain-scalar description containing `#` silently terminated mid-sentence in the rendered HA tooltip). Quote any single-line description that contains `#`, or use a `>` folded scalar.

`preview_image` deliberately omits the printer-communication knobs (`high_density`, `impl`, `fragment_height`, `chunk_delay_ms`, `cut`, `feed`) because they have no effect on the PNG written to disk. It also omits `broadcast`, since a preview writes to a single file and has no multi-printer target to broadcast to. The schema still accepts all of these so programmatic callers don't break; `handle_preview_image()` logs a debug line when they're passed.

### Per-service source-type validators

`PRINT_IMAGE_URL_SCHEMA` and `PRINT_IMAGE_PATH_SCHEMA` use `_url_only` / `_local_path_only` prefix validators (in `services/schemas.py`) so the schema enforces what the service description advertises. Without these guards, the underlying `_classify()` would happily route a wrong-shape value through a different resolver — downstream defenses (SSRF, allowlist, O_NOFOLLOW, entity ACL) still apply, but the schema-level guard makes the per-service contract explicit and means error messages line up with the service the user invoked.

### Text-effects layout helpers

`handle_print_box` / `handle_preview_box` and `handle_print_table` / `handle_preview_table` share `_render_box_layout()` / `_render_table_layout()` (in `services/print_handlers.py`) for the sanitise → render → resolve-codepage steps. The `print_*` handlers transcode + dispatch through `adapter.print_text`; the `preview_*` handlers transcode + write to a `.txt` file. Mirrors the `_dispatch_print_image()` pattern for the image services — change a layout step in one place, both consumers stay in sync.

### Font path trust

`print_text_image.font_path` accepts files under `<config>/fonts/` (auto-created on integration setup) *or* anywhere in HA's `allowlist_external_dirs`. The integration narrowly trusts that one directory to remove the "I dropped a TTF in /config/fonts/ and got an allowlist error" friction. Single entrypoint: `security.validate_font_path_with_fonts_dir(raw_path, hass)` runs the extension / size / symlink / regular-file checks via `validate_font_path()`, then accepts the resolved path if it lives in `allowlist_external_dirs` or under `<config>/fonts/`. Centralising the trust decision in `security.py` keeps the path-validation policy in one auditable place.

### Blueprints

The `blueprints/` directory ships HA scripts and automations. Validated by `scripts/validate_blueprints.py` (YAML structural check tolerant of the `!input` tag); enforced by `tests/test_blueprints_yaml.py` and the `validate-blueprints` pre-commit hook. Each file lives under a directory matching its `blueprint.domain` (`script` or `automation`) — the validator catches drift.
