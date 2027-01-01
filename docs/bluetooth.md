# Bluetooth printers

## Bluetooth Low Energy (BLE)

These pocket and label printers are a bonus: they aren't ESC/POS printers. The
integration draws each print as a picture and sends it with the printer's own
commands.

The Crafts&Co 4777 (firmware V3.20) and Luck Jingle L2 (firmware V1.04) are
confirmed on hardware. The Fichero D11s and Fichero 3561 profiles are not yet
confirmed. If you try one, please report the result in [issue #233](https://github.com/cognitivegears/ha-escpos-thermal-printer/issues/233).

1. Set up Home Assistant's [Bluetooth integration](https://www.home-assistant.io/integrations/bluetooth/)
   with a local adapter or a proxy that supports active connections.
2. Switch on the printer and disconnect it from its mobile app.
3. Add **ESC/POS Thermal Printer** and choose **Bluetooth Low Energy (BLE)**.
4. Select your printer profile and the device from the list. Choose **Refresh
   list** if it has just been switched on, or enter its Bluetooth address.
   If the list only shows known printers, choose **Show all devices** to see other nearby devices.
5. Submit the form. Home Assistant checks the printer's model over GATT.
   Open the device page and press **Sample test print**.

### Fichero Label Printer (D11s)

Choose **Fichero Label Printer (D11s)** for Action article 3212141. The
profile uses the AiYin print commands and advances to the next label
after each job.
Use gap labels and fit the content within 96 dots
across by 240 dots along the feed for 30 mm labels. For text that should
run along the long side of the label, use `print_text_image` with
`rotation: 90`. A standalone feed advances by one label.
The D11s (item 5836) can advertise as both `FICHERO_5836` and
`FICHERO_5836_BLE`. Select the BLE address.

The D11s profile prefers service `18F0` (write `2AF1`, notify `2AF0`) for
setup and printing. On item 5836, `FF00` accepted data but sometimes lost
rows or failed to acknowledge the end of a job. If the preferred pair
is missing or unusable, discovery falls back to the other complete pairs.
A timeout does not retry the print. Check the label before resending.
This profile is not yet confirmed on hardware. Please report results in [issue #233](https://github.com/cognitivegears/ha-escpos-thermal-printer/issues/233).

[Action product page](https://www.action.com/de-de/p/3212141/fichero-etikettendrucker/)
· [D11s protocol reference](https://github.com/0xMH/fichero-printer/blob/main/docs/PROTOCOL.md)

### Fichero A4 Printer (6181)

Choose **Fichero A4 Printer (6181)** for Action article 3216789, a
thermal printer for A4 roll paper. Choose the `FICHERO_6181_BLE` entry;
`FICHERO_6181` is the Classic Bluetooth one. The printhead is 1648 dots
(206 mm) wide at 203 dpi, and the print density has five levels.

A page is sent as one raster, followed by a feed of at least 20 mm so
that it can be torn off at the bar. The printer has to receive data as
fast as it prints, about 80 rows (10 mm) per second. The raster therefore
goes out without pauses through a local adapter, and with a pause of only
8 ms per 200 bytes through a Bluetooth proxy. In tests with slower
transfers, pages had faint dotted copies of rows from about 12 mm earlier,
or broke off. After a page breaks off, switch the printer off and on.

Like the label printer, it accepts only one Bluetooth connection at a
time. Another Bluetooth connection held open on the same adapter can slow
the transfer down.

This profile printed a 40 cm page (3200 rows) as one raster on hardware,
through a local Bluetooth adapter. Printing through a Bluetooth proxy
still needs confirmation on hardware.

### Continuous-paper profiles

The **LuckPrinter (384 dots, continuous paper)** profile is for continuous-paper
devices using the Lujiang command set. BLE print jobs use raster graphics for
text, images, QR codes, and software barcodes. Image size must fit the printhead.
BLE printing does not require a system PIN or pairing in the phone's settings.
Cut, beep, reset and the cash drawer are not available. `line_height` is ignored, and QR codes
always print as images, even with `native: true`.

### Crafts&Co Fichero Mini Pocket Printer (4777)

Choose **Crafts&Co Fichero Mini Pocket Printer (4777)** if the Bluetooth
name begins with `CRAFTS&CO|4777` or `CRAFTS&CO_4777`. The profile uses
the firmware-specific commands for a 384-dot continuous-paper raster.
Test printing with the compressed raster format and standalone paper
feed were confirmed on a `CRAFTS&CO|4777` device with firmware V3.20.
A garbled name is recovered from raw advertising data when available.
If the printer has no name, verify its address before selecting the 4777
profile manually. It defaults to the legacy compressed format.
If you previously added the device with the generic LuckPrinter profile,
open the integration entry's menu, choose **Reconfigure**, and select
the 4777 profile. The address and existing entities carry over.
[Fichero Printer app](https://play.google.com/store/apps/details?id=com.lj.fichero)

### Luck Jingle L2

Choose **Luck Jingle L2** if the Bluetooth name begins with `LuckP_L2`.
Double-press the power button to print a page that shows the name. The profile
prints 576 dots across at 304 dpi. Text, inverted text and QR codes were
confirmed on an L2 with firmware V1.04.

The L2 supports both Bluetooth Classic and BLE. With a local adapter, the
integration asks BlueZ 5.80 or later to connect it over BLE. If setup still says
that the printer did not respond, run `bluetoothctl bearer <address> le` on the
host and try again.

BlueZ remembers this setting. To use the same printer over Bluetooth Classic
later, run `bluetoothctl bearer <address> last-used` first.

### Fichero Mini Pocket Printer (3561)

Choose **Fichero Mini Pocket Printer (3561)** for the 203 dpi model. This
preset uses the 384-dot Lujiang raster mode for continuous paper. This
profile is not yet confirmed on hardware. Please report results in
[issue #233](https://github.com/cognitivegears/ha-escpos-thermal-printer/issues/233). Check
the model number on the printer or packaging before selecting the preset,
since the 300 dpi Fichero pocket printer uses a different printhead.
[Action's 3561 manual](https://asset.action.com/image/upload/v1730448470/Final/Documents/Quality%20Product%20Documents/handleiding_fichero_thermal_pocket_printer_set_1.pdf)
· [Lujiang protocol reference](https://github.com/ChiaraCannolee/thermal-pocket-printer-basic/blob/main/PROTOCOL.md)

## Bluetooth Classic (RFCOMM)

For portable, battery-powered ESC/POS printers (Netum, MUNBYN, POS-58 generics, Phomemo Classic line).

> **Pairing happens in the setup dialog.** Home Assistant's built-in Bluetooth integration scans for devices but does not pair Classic Bluetooth devices like thermal printers. This integration closes that gap: it can scan for your printer, pair it and mark it as trusted while you add it. If bluez isn't reachable from Home Assistant (see [Requirements](#requirements)), pair the printer on the host first, as described [below](#pairing-by-hand-fallback).

## Requirements

- A Linux host with the kernel `AF_BLUETOOTH` socket family. Any HA OS, Supervised, Core, or Container with `--net=host` works.
- A working Bluetooth adapter on the host.
- Access to the system D-Bus (`/run/dbus`) so the setup dialog can scan for printers and pair them. Without it, pair the printer on the host and enter its MAC address manually.

## Adding a printer (scan and pair)

1. Switch the printer on and put it into pairing mode. Most printers do this when you hold the power button until the LED blinks. Keep it within a few metres of the Home Assistant host.
2. Go to **Settings → Devices & Services**, click **Add Integration** and search for **ESC/POS Thermal Printer**.
3. Choose **Bluetooth (RFCOMM)** as the connection type.
4. Pick your printer from the list. Paired printers show up right away; for a new one choose **Scan for nearby devices** and wait about 12 seconds. Devices that are not paired yet are marked *not paired yet*.
5. Submit the form. Home Assistant pairs the printer (this takes a few seconds), marks it trusted so it reconnects after a reboot, and tests the connection.
6. Accept the defaults and finish.

The scan only lists Classic Bluetooth devices. By default the list shows likely printers: devices that report the imaging class, advertise the Serial Port Profile or carry a model name the integration knows. Pick **Show all Bluetooth devices** if yours is missing.

### PIN codes

Most printers pair without a PIN or with `0000` or `1234`. The setup dialog tries both automatically. If the printer refuses them, it asks for the PIN; look in the printer's manual or on its label.

### What the integration changes on the host

Pairing registers a short-lived bluez pairing agent over D-Bus, pairs the one device you picked and sets its *trusted* flag, exactly like `bluetoothctl pair` followed by `bluetoothctl trust`. The agent is removed again as soon as pairing ends. Nothing else on the host is touched.

## Pairing by hand (fallback)

Use this when the setup dialog can't reach bluez (for example HA Container without the `/run/dbus` mount) or the scan doesn't find your printer.

### Before you start: install a terminal add-on

If you don't already have a way to run shell commands on the HA host, install the **Advanced SSH & Web Terminal** add-on:

1. Go to **Settings → Add-ons → Add-on Store**
2. Search for **Advanced SSH & Web Terminal** (by Frenck)
3. Install, configure a password or SSH key, then **Start** it
4. Open the terminal from the add-on's web UI, or SSH in from your computer

> The official **Terminal & SSH** add-on also works. The "Advanced" version is recommended because it runs in the host context where `bluetoothctl` is available.

Power on your printer and put it within ~10 metres of the HA host. Some printers need to be put into pairing mode first, usually by holding the power button until an LED blinks rapidly. Check your printer's manual.

### Step 1: Check whether the printer is already visible

HA's Bluetooth integration usually scans in the background, so your printer may already be known to BlueZ. In the terminal, run:

```bash
bluetoothctl devices
```

You'll see a list like:

```text
Device DC:0D:51:5F:43:3E MPT-II
Device 4C:24:98:1A:2B:3C PeriPage_A1
```

If your printer is in the list, **skip to Step 3**. If the list is long, filter it by part of the name:

```bash
bluetoothctl devices | grep -i mpt
```

### Step 2: Scan manually (only if the printer wasn't listed)

```bash
bluetoothctl scan on
```

Wait 10–15 seconds, then stop the scan and re-list:

```bash
bluetoothctl scan off
bluetoothctl devices
```

The printer should now appear. Note the MAC address (the `XX:XX:XX:XX:XX:XX` value).

### Step 3: Pair and trust

Replace `XX:XX:XX:XX:XX:XX` with your printer's MAC address:

```bash
bluetoothctl pair XX:XX:XX:XX:XX:XX
bluetoothctl trust XX:XX:XX:XX:XX:XX
```

You should see `Pairing successful` and `Trusted: yes`. **`trust` is what tells BlueZ to auto-reconnect after a reboot; don't skip it.**

If you're prompted for a PIN, try `0000` or `1234`; these are the most common defaults for cheap thermal printers.

### Step 4: Verify

```bash
bluetoothctl devices Paired
```

The printer should be in this list. You can also check `bluetoothctl devices Trusted` and `bluetoothctl devices Connected`.

### Step 5: Add the integration in HA

1. Go to **Settings → Devices & Services**
2. Click **Add Integration** and search for **ESC/POS Thermal Printer**
3. Choose **Bluetooth (RFCOMM)** as the connection type
4. Pick your printer from the list (or use **Manual MAC entry** if it doesn't show up)
5. Accept the defaults and finish

> If HA shows "No Bluetooth printers found" right after pairing, restart Home Assistant (**Settings → System → Restart**) and try again.

The dropdown filters to imaging-class Bluetooth devices by default so your phone and headset don't clutter the list. If your printer doesn't advertise the Class-of-Device correctly (some cheap models don't), pick **Show all Bluetooth devices** from the dropdown. Or use **Manual MAC entry** if you already know the address.

The **RFCOMM channel** is hidden by default; almost every ESC/POS printer uses channel 1. If the connection test fails with `bt_channel_refused` you'll be prompted for a different one. Power users can also enable HA's *Advanced Mode* in their profile to surface the field up-front.

### No paired devices found

If the setup dialog shows **No Bluetooth printers found**:

- The host has no paired Bluetooth devices, *or*
- bluez D-Bus isn't reachable from the HA process (most likely on HA Container without `/run/dbus` mounted, or rootless Docker).

Choose **Scan for nearby printers** to find and pair your printer. If the scan finds nothing, pair the printer using the steps above, or, if you already know the MAC, choose **Enter the MAC address manually**. The data plane works without bluez D-Bus as long as `AF_BLUETOOTH` is reachable.

## Profile preselection

When the config flow recognizes the paired device's advertised Bluetooth
name (portable printers often advertise their model, e.g. "PT-210" or
"NT-1809DD"), it preselects a matching profile in the **Printer Profile**
dropdown. This is only a suggested starting point — it's always
changeable before you finish setup, and picking a different profile never
breaks anything.

## Connection settings

| Setting | Description | Default |
|---------|-------------|---------|
| Bluetooth device | Picked from paired devices, or **Manual MAC entry** | Required |
| MAC address | `AA:BB:CC:DD:EE:FF` (manual entry only) | Required |
| RFCOMM channel | Service channel: 1 for almost every ESC/POS printer | 1 |
| Timeout | Connect timeout (seconds) | 4.0 |
| Printer Profile | Your printer model | Generic (no profile), or a suggested match from the paired device's advertised name |

## Confirming the RFCOMM channel

Almost every ESC/POS printer exposes SPP on **channel 1**. If you get `bt_channel_refused`, look up the printer's SDP records:

```bash
bluetoothctl info AA:BB:CC:DD:EE:FF
# Look for the SerialPort service-record entry; its "Channel:" line is
# the value to use.
```

## Container deployments

HA Container needs the host's Bluetooth stack exposed for the BT printer flow:

```yaml
# docker-compose.yml
services:
  homeassistant:
    image: ghcr.io/home-assistant/home-assistant:stable
    network_mode: host          # required for AF_BLUETOOTH
    cap_add:
      - NET_ADMIN
      - NET_RAW
    volumes:
      - /run/dbus:/run/dbus:ro  # only needed for paired-device discovery
      - ./config:/config
    restart: unless-stopped
```

These settings substantially weaken Docker's isolation; see [Security considerations](#security-considerations) before adopting them. **If you care about container isolation, use the [`socat` host bridge](#host-bridge-fallback-socat) instead.**

**Rootless Docker / Podman** is not supported because of a known D-Bus EXTERNAL-auth limitation; use the host bridge.

## Host bridge fallback (`socat`)

If exposing bluez D-Bus to your container isn't workable, run `socat` on the host as a one-line bridge and use the integration's existing **Network (TCP/IP)** flow instead: zero new code path, no privilege grants.

```bash
# Install socat once: apt install socat
socat TCP-LISTEN:9100,reuseaddr,fork BLUETOOTH-RFCOMM:AA:BB:CC:DD:EE:FF:1 &
```

Add the printer in HA as a network printer at `127.0.0.1:9100`.

## Battery sensor

For BT printers that expose `org.bluez.Battery1`, a `sensor.<printer>_battery` entity is created reporting % charge. Most cheap thermal printers don't expose this and the sensor stays unavailable; portable models (Phomemo M02, newer Netum firmware, some Cashino models) do. The entity is **disabled by default** (diagnostic-style, since most printers won't populate it); enable it from the entity's settings in the entity registry if your printer supports it.

## Security considerations

Bluetooth Classic / RFCOMM has security properties you should understand before routing sensitive notifications to a paired printer:

- **The radio link is not encrypted by default.** Most ESC/POS thermal printers pair with no PIN or with `0000`, both of which negotiate a "Just Works" link key. ESC/POS bytes are recoverable over the air with consumer-grade SDR / Ubertooth equipment within ~10 metres. **Avoid routing OTPs, 2FA codes, door-access logs, alarm-disarm codes, or other sensitive content to a Bluetooth printer.**
- **Pairing is not authentication.** An attacker who can spoof your printer's MAC (`bdaddr -i hci0 AA:BB:CC:DD:EE:FF`) and listen on RFCOMM channel 1 will receive every print HA sends while the real printer is off or out of range. If integrity matters, prefer wired (USB) or a network printer on a trusted VLAN. Re-pair after any factory reset, theft, or extended absence.
- **Container exposure trade-off.** The docker-compose settings in [Container deployments](#container-deployments) remove Docker's network-namespace isolation, grant raw-socket / iptables / route-table powers, and expose the system D-Bus protocol (`:ro` only protects the socket *file*, not bus messages). A vulnerability in any HA integration becomes more impactful in this configuration. Prefer the [`socat` host bridge](#host-bridge-fallback-socat) when isolation matters.
- **Status polling competes with prints.** Bluetooth Classic accepts one client at a time, so each status check is a real RFCOMM open and many cheap printers audibly beep on every connect. Set **Status check interval** to **60 seconds or longer**, or leave at `0` to disable polling and rely on print success/failure for liveness. Aggressive polling beeps the printer, drains battery on portable models, and contends with in-flight print jobs. This is enforced: for Bluetooth entries, `0` disables polling, `1`–`59` is rejected with a form error, and `60` or higher is accepted.

## Troubleshooting

### Pairing problems

- **The scan in the setup dialog finds nothing**: Make sure the printer is in pairing mode, power-cycle it and scan again. Printers that are already connected to a phone usually don't answer a scan.
- **Pairing fails in the setup dialog with "refused the PIN"**: Enter the PIN from the printer's manual. If the printer has none, pair it once with `bluetoothctl` (see above) and add it afterwards.
- **Printer doesn't appear in `bluetoothctl devices` even after scanning**: Power-cycle the printer, make sure it's in pairing mode (often signalled by a fast-blinking LED), and confirm it's within ~10 m of the HA host. Some printers stop advertising after a minute or two.
- **`bluetoothctl pair` fails or times out**: Try again with the printer freshly powered on. If prompted for a PIN, try `0000` or `1234`. Some printers need to be removed first: `bluetoothctl remove XX:XX:XX:XX:XX:XX`, then re-pair.
- **Printer disappears after rebooting HA**: You skipped `bluetoothctl trust`. Run it now; trusting is what tells BlueZ to auto-reconnect.
- **`bluetoothctl` command not found**: You're probably in the standard **Terminal & SSH** add-on which runs in a restricted container. Switch to the **Advanced SSH & Web Terminal** add-on, which runs in the host context.

### HA-side problems

- **"No Bluetooth printers found" in the config flow**: Choose **Scan for nearby printers**. If you paired by hand, restart Home Assistant (**Settings → System → Restart**). If it still doesn't appear, choose **Enter the MAC address manually** and use the address from `bluetoothctl devices`.
- **`bt_unavailable`**: Kernel doesn't expose `AF_BLUETOOTH`. HA Container without `--net=host` is the typical culprit.
- **`bt_permission_denied`**: HA process lacks Bluetooth socket permission. Add to the `bluetooth` group on bare Linux.
- **`bt_device_not_found`**: Printer was never paired on the host, or pairing didn't persist. Re-run Steps 3–4.
- **`bt_host_down`**: Printer powered off, out of range, or already connected to another host (phones in particular like to grab BT printers).
- **`bt_channel_refused`**: Wrong RFCOMM channel; almost always means use 1. See "Confirming the RFCOMM channel" above.
- **Paired-device list empty in the flow**: D-Bus not reachable; the flow falls through to manual MAC entry.

See [troubleshooting.md](troubleshooting.md#bluetooth-issues) for the full error-key reference.
