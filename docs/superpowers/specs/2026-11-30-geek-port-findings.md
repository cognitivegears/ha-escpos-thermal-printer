# Geek port (drawer-kick connector) hardware findings

Investigation notes for ROADMAP item 2. Gathered with
`scripts/probe_drawer_port.py`; raw probe output is summarised, not pasted.

## Connector pinout (standard Epson layout, confirmed on the Rongta)

| Pin | Function | Measured vs. pin 6 |
|---|---|---|
| 1 | Frame ground | 0 V |
| 2 | Drawer kick 1 (open-drain drive output) | ~5.8 V floating idle, 0 V during pulse |
| 3 | Drawer sense input (pulled up) | ~3.8 V open, 0 V when switch closes to pin 6 |
| 4 | +24 V solenoid supply | 24.3 V |
| 5 | Drawer kick 2 (open-drain drive output) | ~6.1 V floating idle, 0 V during pulse |
| 6 | Signal ground | reference |

A load (solenoid, 24 V relay coil, LED + resistor) goes between pin 4 and
pin 2 or 5. A sense switch goes between pin 3 and pin 6. Shorting pin 4 to
ground can blow the printer fuse.

## Rongta RP850 (Ethernet, port 9100; the integration aliases RP850 to the RP820 profile)

| Capability | Command | Result |
|---|---|---|
| Pulse output, pin 2 and pin 5 | `ESC p m t1 t2` (m binary or ASCII) | Works |
| Pulse output | `DLE DC4 1 m t` | Works |
| Pulse output | python-escpos `cashdraw(2/5)` bytes | Works |
| Sense pin, polled | `DLE EOT 1`, bit 2 (`0x16` HIGH / `0x12` LOW) | Works, tracks the switch |
| Sense pin, polled | `GS r 2`, bit 0 (`01` HIGH / `00` LOW) | Works, tracks the switch |
| Other real-time status | `DLE EOT 2/3/4` | Replies |
| ASB push on cover / paper change | `GS a 0x0F` | Works; every block is sent twice ~0.2 s apart |
| ASB push on sense-pin change | `GS a 0x0F` | Not sent; pin level only rides along in other blocks |
| Immediate block on enabling ASB | `GS a n` | Sent (when the printer is healthy) |
| Model ID | `GS I 1` | `0x20` |
| Other open ports | TCP 80 (web UI, returned empty replies), TCP 4000 (silent) | Not useful |

### Wedged state

For 30+ minutes during testing the printer accepted data on 9100 but sent no
replies at all (no `DLE EOT`, `GS I`, ASB on enable) and did not execute
`ESC p`. ASB blocks for physical cover changes were still pushed. It
recovered after a job that began with `ESC @` and printed text. The trigger
was not reproduced; the first probe run being killed mid-sequence is the
leading suspect.

Integration implications:

- Considered sending `ESC @` before `ESC p`; rejected (see Design direction).
- Treat a status query with no reply as "unknown", never as a pin level.

## Epson TM-T20II (Ethernet, port 9100)

Pinout matches the table above (pin 3 idles at 3.3 V, pin 4 at 24.4 V).

| Capability | Command | Result |
|---|---|---|
| Pulse output, pin 2 and pin 5 | `ESC p` (binary and ASCII m), `DLE DC4 1`, python-escpos `cashdraw` bytes | Works on both pins; print markers before and after every run printed. Per-encoding attribution pending: dips were seen through the run but not matched to each step |
| Sense pin, polled | `DLE EOT 1`, bit 2 (`0x16` HIGH / `0x12` LOW) | Works, tracks the switch |
| Sense pin, polled | `GS r 2`, bit 0 | Replies (`01` with the switch open) |
| Other real-time status | `DLE EOT 2/3/4` | Replies |
| Immediate block on enabling ASB | `GS a 0x0F` | Sent |
| ASB push on sense-pin change | `GS a 0x0F` | **Works**: one block per change, not duplicated |

### Measuring the drive pins

With nothing attached, pins 2 and 5 float. The Rongta happened to float at a
steady ~5.8 V, so its pulses showed as clean dips, but the Epson's floating
pins wander and pick up cross-talk from the other drive pin, which made it
look as if 2 and 5 were swapped. A 10 kΩ pull-up from pin 4 to the pin under
test fixed this: idle reads ~24 V, a pulse reads ~0 V. Use a pull-up (or an
LED + resistor) for any future pulse test.

## Rongta RP850 (USB)

Not yet tested. **Required before the geek-port work is called done**: run
the probe over USB (`--usb VID:PID`: status queries, `--no-asb` polling with
the pin 3 jumper, listen, `--variants` pulse with the pull-up), record the
results here, and enable the sense input for USB if polling works.

## Completion checklist

- [x] Output: `open_cash_drawer` action, device action, button (PR 1)
- [x] Sense input, poll mode, network printers (PR 2)
- [x] Push mode on a shared network connection (PR 3)
- [ ] **Rongta RP850 USB test** (probe script), then USB support for the sense
      input if it passes
- [ ] Hardware check in Home Assistant on both test printers (pulse with the
      pull-up, sense with the jumper) before release
- [ ] Pulse with the cover open and with no paper: is it refused, dropped, or
      held until the printer is ready again? If it is held, consider the
      real-time pulse (`DLE DC4 1`) or refusing while the printer is offline

## Design direction

### Output

`open_cash_drawer` service + device action + button, and a general pulse
service (pin, on-time) for relays / strikes / buzzers. Shipped as one
`open_cash_drawer` action (pin, pulse_ms) sending only `ESC p`: no `ESC @`
first, because it resets print modes behind python-escpos's back (its
codepage tracking goes stale on keepalive connections) and the wedge it was
meant to guard against was never reproduced. Safety copy: pins 2/5 switch a 24 V solenoid
supply, not logic-level GPIO.

### Input (sense pin): decided 2026-12-02

Support **both** delivery methods, selectable per printer:

| Mode | How | Latency | Cost |
|---|---|---|---|
| `off` | Sense entity not created | n/a | none |
| `poll` | `DLE EOT 1` bit 2 on a short interval, one short connection per poll | poll interval | a connection every few seconds |
| `push` | Persistent connection with `GS a` enabled; ASB byte 1 bit 2 | immediate | holds the printer's connection open |

- **Configurable**, with the default chosen from a **known-printer table**
  keyed by canonical profile (seeded from this doc: TM-T20II -> `push`,
  RP850 / RP820 -> `poll`). Unknown printers default to `poll`, which both tested
  printers support.
- **Later, not initially:** a way for users to report support for other
  printers (the calibration-report flow is a natural model), and possibly an
  options-flow "detect" step that asks the user to close the switch and
  watches for a push.

### Constraints the implementation has to handle

- The existing paper / cover poll runs every 5 minutes (`SCAN_INTERVAL`) with
  a 60 s query cache, far too slow for a door contact. Sense polling needs its
  own interval (a few seconds) and must yield to print jobs the way
  `_probe_lock_or_skip` already does.
- `push` needs a long-lived socket. Many network printers serve one
  connection at a time, so prints must go over that same socket (the
  existing keepalive path) with a reader that separates ASB blocks from query
  replies. Not viable on USB / Bluetooth / serial today (reconnect per
  operation), so `push` starts as network-only.
- ASB must be re-enabled after every reconnect (and after a printer power
  cycle). Whether `ESC @` clears ASB needs checking per model.
- Duplicate blocks (Rongta sends each twice) must be de-duplicated.
- A query with no reply (the wedged state) means "unknown", never a level.
- Needs an invert option: an open switch reads HIGH.
- (Implemented) Network polls use a raw one-shot socket query instead of a
  python-escpos connection: python-escpos logs two INFO lines on the root
  logger per open/close, which at a 5 s cadence would flood an INFO-level HA
  log. Polls never use a print's connection: a busy printer can answer late,
  the late byte could be misread, and closing the connection to avoid that
  could put prints out of order. Polls pause while a connection is held after
  a print, and the sense input turns keepalive off.

### Stability requirements (non-negotiable)

The sense / push work adds long-lived background activity inside Home
Assistant. It must not leak, crash, or destabilise HA:

- **Every I/O has a timeout**; no blocking call on the event loop (executor
  jobs or asyncio streams only).
- **Bounded everything**: fixed-size read buffers, ASB parser that resyncs on
  garbage instead of accumulating, capped reconnect backoff (no tight retry
  loops), rate-limited logging (log state changes, not every failure).
- **Owned lifecycle**: each background task / socket is created in one place,
  registered with `entry.async_on_unload`, and cancelled + closed on unload,
  reload, and HA stop. No orphaned threads.
- **Fail soft**: a misbehaving or wedged printer turns the sensor
  `unavailable` / `unknown`; it never raises into HA or blocks prints.
- **Prints win**: sense polling yields to print jobs (`_probe_lock_or_skip`
  pattern); push mode shares the keepalive socket under the existing lock.
- **Tests for the failure paths**: unload/reload with the loop running,
  printer offline, printer silent (wedged), garbage bytes, duplicate blocks,
  reconnect after power cycle; assert no tasks or sockets survive unload.

## Home Assistant best practices that apply (researched 2026-12-02)

Sources: contributors.home-assistant.io (the developers.home-assistant.io
pages now redirect there): fetching-data, entity pages (button,
binary-sensor, switch, entity-class), config-entries, asyncio,
thread-safety, and the quality-scale rules appropriate-polling,
parallel-updates, entity-event-setup, action-setup, action-exceptions,
entity-unavailable, log-when-unavailable, runtime-data.

### Entity choices

- **Pulse output -> button entity.** A button "triggers one action ... It has
  no on or off state of its own"; a switch is for things that stay on/off.
  Pulses are momentary, so button, not switch.
- **Sense input -> binary_sensor**, user-selectable device class from the
  set that fits a contact (`door`, `opening`, `window`, `garage_door`,
  generic). `is_on = None` means unknown. A binary_sensor may not use
  entity_category `config`.
- Both entities only exist when the geek-port option is enabled (no clutter
  for everyone else); `has_entity_name` + `translation_key` as the
  integration already does.

### Polling vs push

- HA guidance: "Use push when the API supports it." Matches the decision.
- **Do not make the poll interval user-configurable.** The appropriate-polling
  rule says the interval "is not a field in the config flow", and pylint
  flags it. Pick a fixed, sensible interval for the sense poll; users who
  need faster can call `homeassistant.update_entity` from an automation.
  The user-facing choice is the **mode** (off / poll / push), not a number.
- Implementation shape: a DataUpdateCoordinator per entry for the sense
  state. Poll mode sets `update_interval`; push mode leaves it `None` and
  the listener calls `coordinator.async_set_updated_data()` from a
  `@callback`. Same entity code in both modes. Raising `UpdateFailed` makes
  the entity unavailable and the coordinator handles log-once-on-unavailable
  and log-on-recovery for us (log-when-unavailable rule).
- `PARALLEL_UPDATES` must be set explicitly per platform (0 for read-only
  coordinator platforms; 1 for the button, matching the printer lock).
- `iot_class` in manifest.json stays `local_polling` (one value per
  integration; push is an optional per-printer upgrade).

### Lifecycle (the stability requirements map onto these)

- Push listener runs as `entry.async_create_background_task(hass, coro, name)`:
  HA cancels it on entry unload **and** on shutdown, and it does not delay
  startup. Other cleanup registered with `entry.async_on_unload(...)`.
- Entities subscribe in `async_added_to_hass` via `self.async_on_remove`,
  never in `__init__` (entity-event-setup rule); `CoordinatorEntity` does
  this for us.
- Prefer asyncio streams (`asyncio.open_connection` + `asyncio.timeout`) for
  the push socket over a blocking socket in an executor thread: cancellable,
  no thread to leak, no thread-safety hops. Only `@callback` code touches HA
  state. python-escpos is sync, so push mode can render jobs into an
  in-memory `escpos.printer.Dummy` and write the bytes over the same async
  stream, which keeps single-connection printers working (to prototype in
  PR 3).
- Runtime objects stay on `entry.runtime_data` (rule already done here).

### Actions

- New actions raise `ServiceValidationError` for user mistakes and
  `HomeAssistantError` for device failures, with translation keys (the
  integration already does this; exception-translations is done). Don't
  log-and-raise.
- Use a required target (device / entity) with an entity filter in
  services.yaml; no default target. Names and descriptions in strings.json
  (plus de.json).
- Rule `action-setup` (register in `async_setup`) is still `todo` for this
  integration: new drawer actions follow the existing registration path for
  consistency; fixing the rule is a separate change.
