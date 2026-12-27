# Drawer port (cash drawer and sense input)

Most receipt printers have a **drawer-kick connector**: an RJ11/RJ12 jack on
the back, usually marked **DK**. It exists to pop open a cash drawer, but it
is also a small I/O port: two timed 24 V outputs and one switch input. This
integration uses both sides.

> **Safety:** the outputs switch **24 V solenoid power**. Never connect any
> pin to a microcontroller, logic input, or powered circuit, and never short
> pin 4 (+24 V) to ground: it can blow the printer's fuse. The input (pin 3)
> takes a **dry contact** only: a plain switch, reed switch, or relay contact
> between pin 3 and ground.

## Pinout

Standard Epson layout, measured on an Epson TM-T20II and a Rongta RP850.
Check with a meter before wiring anything: against pin 6, pin 4 should read
about 24 V and pin 3 a few volts.

| Pin | Function | Idle reading vs. pin 6 |
|-----|----------|------------------------|
| 1 | Frame ground | 0 V |
| 2 | Drive output 1 | floats; pulled to 0 V during a pulse |
| 3 | Sense input (pulled up) | ~3.3–3.8 V; 0 V when the switch closes |
| 4 | +24 V | ~24 V |
| 5 | Drive output 2 | floats; pulled to 0 V during a pulse |
| 6 | Signal ground | reference |

Breakout boards don't always number the pins the same way as the printer:
identify pin 4 and pin 3 with a meter, not by the label.

## Output: open the drawer (or pulse a relay)

Use the [`escpos_printer.open_cash_drawer`](services.md#escpos_printeropen_cash_drawer)
action, the **Open cash drawer** device action, or the **Open cash drawer**
button on the device page (disabled by default; enable it under the
printer's entities). A load goes between **pin 4 (+24 V)** and **pin 2** (or
pin 5): a drawer solenoid, a 24 V relay coil, a 24 V door strike, or a
buzzer. The output is a timed pulse (2–510 ms), not an on/off switch.

## Input: read a switch (sense input)

Pin 3 reads one switch between pin 3 and pin 6: the drawer's own "open"
switch, or a door / window reed contact.

**Setup:** Settings → Devices & services → ESC/POS printer → **Configure** →
**Drawer port**:

- **Sense input**: *Off* (default, no sensor), *Automatic* (best method
  known for your printer model, otherwise Poll), *Poll* (read the pin every
  5 seconds), or *Push* (the printer reports each change instantly; see
  below).
- **Show as**: how Home Assistant labels the states (door, opening, window,
  garage door, or plain on/off).
- **Invert**: flip on/off for switches wired the other way.

This adds a **Drawer port input** binary sensor. It is **on** when the
circuit between pin 3 and ground is **open**. With a normally-open reed
switch that closes when a door shuts, that means "door open". Nothing
connected also reads as on/open.

In **Poll** mode the sensor reads the pin every 5 seconds. It pauses, keeping
its last state, while the printer is busy and for about 5 seconds afterwards.
That includes prints, opening the drawer, feed, cut, beep, and the paper check
every 5 minutes, so a drawer you open from Home Assistant can take about 10
seconds to show as open. If the printer is used more often than that, the
sensor won't update until there is a gap.

The sensor turns **unavailable** when the printer doesn't answer twice in a
row, and never guesses a state. To read the pin without waiting for the next check, call
`homeassistant.update_entity` on it from an automation. It doesn't skip the
pause.

While the sense input is on, the **Keep persistent connection** setting has
no effect.

### Push mode

Some printers report status changes on their own (ESC/POS *Automatic Status
Back*). In **Push** mode the integration keeps one connection to the printer
open, the printer reports every pin change the moment it happens, and the
sensor updates instantly with no polling.

- Most network printers accept only one connection at a time, so in push
  mode **prints use that same open connection** too, and other computers or
  apps may not be able to print to the printer while Home Assistant runs.
- The connection is checked every 60 seconds and reconnects on its own after
  a printer restart or network drop, waiting longer between attempts the
  longer the printer stays unreachable. While it is down the sensor is
  unavailable and prints use a normal one-off connection, so printing never
  depends on push.
- Only some printers push pin changes. **Automatic** picks push only for
  printers known to do it; on others push mode would only update on the
  60-second check, so use Poll. Push also needs the printer to answer the
  `DLE EOT 1` status query, which is how the connection is checked.

### Example: notify when the drawer is left open

```yaml
triggers:
  - trigger: state
    entity_id: binary_sensor.receipt_printer_drawer_port_input
    to: "on"
    for: "00:02:00"
actions:
  - action: notify.notify
    data:
      message: The cash drawer has been open for 2 minutes.
```

### Supported printers

| Printer | Connection | Sense input | Notes |
|---------|-----------|-------------|-------|
| Epson TM-T20II | Network | Yes (push) | Automatic picks push |
| Rongta RP850 | Network | Yes (poll) | Pushes cover/paper changes, but not pin changes |
| Others | Network | Usually | Any printer that answers the standard `DLE EOT 1` status query |
| Any | USB | Not yet | Pending hardware testing |
| Any | Bluetooth / serial | No | These connections can't read printer status |
