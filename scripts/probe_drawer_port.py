#!/usr/bin/env python3
"""Probe a printer's drawer-kick ("geek") port: status queries, ASB push, pulse.

Investigation tool for the geek-port design, not part of the integration.
Sends only status queries unless --pulse is given.

  python scripts/probe_drawer_port.py --host 192.168.1.50
  python scripts/probe_drawer_port.py --usb 04b8:0e15 --listen 60   # stop after 60 s
  python scripts/probe_drawer_port.py --host 192.168.1.50 --pulse 2 --on-ms 200
  python scripts/probe_drawer_port.py --host 192.168.1.50 --no-asb --listen 60  # poll pin 3

While it listens: bridge pin 3 to pin 6, open/close the cover, press FEED.
Raw hex is always printed, so a wrong decode never hides what the printer sent.
"""

from __future__ import annotations

import argparse
import socket
import time

DLE_EOT = b"\x10\x04"
GS = b"\x1d"
ESC = b"\x1b"


class Tcp:
    def __init__(self, host: str, port: int) -> None:
        self.s = socket.create_connection((host, port), timeout=5)

    def write(self, data: bytes) -> None:
        self.s.sendall(data)

    def read(self, timeout: float) -> bytes:
        self.s.settimeout(timeout)
        try:
            data = self.s.recv(64)
        except TimeoutError:
            return b""
        if not data:
            raise ConnectionError("printer closed the connection")
        return data

    def close(self) -> None:
        self.s.close()


class Usb:
    def __init__(self, vidpid: str) -> None:
        import usb.core  # noqa: PLC0415 - only needed for --usb
        import usb.util  # noqa: PLC0415

        self._usb = usb
        vid, pid = (int(x, 16) for x in vidpid.split(":"))
        dev = usb.core.find(idVendor=vid, idProduct=pid)
        if dev is None:
            raise SystemExit(f"USB device {vidpid} not found")
        if dev.is_kernel_driver_active(0):
            dev.detach_kernel_driver(0)
        dev.set_configuration()
        intf = dev.get_active_configuration()[(0, 0)]
        is_dir = usb.util.endpoint_direction
        self.out = next(e for e in intf if is_dir(e.bEndpointAddress) == usb.util.ENDPOINT_OUT)
        self.inp = next(
            (e for e in intf if is_dir(e.bEndpointAddress) == usb.util.ENDPOINT_IN), None
        )
        print(
            f"USB endpoints: OUT={self.out.bEndpointAddress:#x} "
            f"IN={self.inp.bEndpointAddress if self.inp else None}"
        )
        if self.inp is None:
            raise SystemExit("no IN endpoint: this printer cannot report status over USB")

    def write(self, data: bytes) -> None:
        self.out.write(data)

    def read(self, timeout: float) -> bytes:
        try:
            return bytes(self.inp.read(64, int(timeout * 1000)))
        except self._usb.core.USBTimeoutError:
            return b""

    def close(self) -> None:
        pass


def bits(b: int, names: dict[int, tuple[str, str]]) -> str:
    return ", ".join(v[1] if b & (1 << k) else v[0] for k, v in names.items())


def decode(data: bytes) -> str:
    """Best-effort decode per the Epson spec; clones may differ."""
    out = []
    i = 0
    while i < len(data):
        b = data[i]
        if (b & 0x93) == 0x10 and i + 4 <= len(data):  # ASB block, 4 bytes
            b1, b2, b3, _ = data[i : i + 4]
            out.append(
                "ASB["
                + bits(
                    b1,
                    {
                        2: ("pin3=LOW", "pin3=HIGH"),
                        3: ("online", "OFFLINE"),
                        5: ("cover closed", "COVER OPEN"),
                        6: ("", "feed button"),
                    },
                )
                + f" | err={b2 & 0x6C:#04x} | paper="
                + ("END" if b3 & 0x0C else "near-end" if b3 & 0x03 else "ok")
                + "]"
            )
            i += 4
        elif (b & 0x93) == 0x12:  # real-time status reply (which n is positional)
            out.append(
                f"RT[{b:#04x} bit2={b >> 2 & 1} bit3={b >> 3 & 1} "
                f"bit5={b >> 5 & 1} bit6={b >> 6 & 1}]"
            )
            i += 1
        else:
            out.append(f"?[{b:#04x}]")
            i += 1
    return " ".join(out)


def read_window(t: Tcp | Usb, timeout: float) -> bytes:
    """Collect everything that arrives within `timeout` seconds (slow or split replies)."""
    end = time.monotonic() + timeout
    buf = b""
    while (left := end - time.monotonic()) > 0:
        buf += t.read(min(left, 0.25))
    return buf


def show(label: str, data: bytes, t0: float) -> None:
    body = f"{data.hex(' ')}  {decode(data)}" if data else "(no reply)"
    print(f"{time.monotonic() - t0:7.2f}s  {label:<14} {body}")


def run_variants(t: Tcp | Usb, pin: int, t0: float) -> None:
    """Fire every pulse encoding we know of, 3x each, with paper markers as proof of receipt."""
    m = 0 if pin == 2 else 1
    variants = [
        ("ESC p m=binary, 500 ms", ESC + b"p" + bytes([m, 250, 250])),
        ("ESC p m=ASCII, 500 ms", ESC + b"p" + bytes([m + 48, 250, 250])),
        ("ESC p python-escpos default (100 ms)", ESC + b"p" + bytes([m, 50, 50])),
        ("DLE DC4 1 real-time pulse, 500 ms", b"\x10\x14\x01" + bytes([m, 5])),
        ("ESC p max (510 ms)", ESC + b"p" + bytes([m, 255, 255])),
    ]
    t.write(b"\x1b@geek-port pulse test: pin " + str(pin).encode() + b"\n")
    print(f"{time.monotonic() - t0:7.2f}s  printed start marker (paper should show it)")
    time.sleep(3)
    for n, (label, cmd) in enumerate(variants, 1):
        print(f"{time.monotonic() - t0:7.2f}s  [{n}] {label}  ({cmd.hex(' ')}) x3 ...")
        for _ in range(3):
            t.write(cmd)
            time.sleep(1.2)
        time.sleep(3)
    t.write(b"geek-port pulse test done\n\n\n\n")
    print(f"{time.monotonic() - t0:7.2f}s  printed end marker")
    time.sleep(2)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--host")
    src.add_argument("--usb", metavar="VID:PID")
    ap.add_argument("--port", type=int, default=9100)
    ap.add_argument(
        "--listen", type=float, default=0, help="seconds to listen (default 0 = until Ctrl-C)"
    )
    ap.add_argument(
        "--no-asb", action="store_true", help="disable ASB (GS a 0) and poll DLE EOT instead"
    )
    ap.add_argument(
        "--poll", type=float, default=3.0, help="seconds between polls with --no-asb (default 3)"
    )
    ap.add_argument(
        "--poll-n",
        type=int,
        choices=(1, 2, 3, 4),
        default=1,
        help="which DLE EOT n to poll with --no-asb (default 1: drawer pin 3)",
    )
    ap.add_argument(
        "--reply-timeout",
        type=float,
        default=3.0,
        help="seconds to wait for each query reply (default 3)",
    )
    ap.add_argument("--pulse", type=int, choices=(2, 5), help="fire a drive pulse on this pin")
    ap.add_argument("--on-ms", type=int, default=100, help="pulse on-time, 2-510 ms")
    ap.add_argument(
        "--pulse-only",
        action="store_true",
        help="send nothing but ESC p (no status queries that a clone might misparse)",
    )
    ap.add_argument(
        "--variants",
        action="store_true",
        help="with --pulse: try each known pulse encoding in turn, bracketed by printed markers",
    )
    ap.add_argument("--count", type=int, default=1, help="pulses to fire with --pulse-only")
    ap.add_argument(
        "--gap", type=float, default=2.0, help="seconds between pulses with --pulse-only"
    )
    args = ap.parse_args()
    if (args.pulse_only or args.variants) and not args.pulse:
        ap.error("--pulse-only / --variants need --pulse 2 or --pulse 5")

    t = Tcp(args.host, args.port) if args.host else Usb(args.usb)
    t0 = time.monotonic()
    if args.variants:
        try:
            run_variants(t, args.pulse, t0)
        finally:
            t.close()
        return
    if args.pulse_only:
        t1 = max(1, min(255, args.on_ms // 2))
        cmd = ESC + b"p" + bytes([0 if args.pulse == 2 else 1, t1, 250])
        try:
            for k in range(args.count):
                t.write(cmd)
                print(
                    f"{time.monotonic() - t0:7.2f}s  pulse {k + 1}/{args.count}: "
                    f"pin {args.pulse}, {t1 * 2} ms  ({cmd.hex(' ')})"
                )
                time.sleep(args.gap)
        finally:
            t.close()
        return
    rt = args.reply_timeout
    try:
        if args.no_asb:
            # A previous session may have left ASB on; make sure replies below
            # are answers to our queries, not pushed blocks.
            t.write(GS + b"a\x00")
            show("GS a 0 (drain)", read_window(t, rt), t0)

        print(f"== Real-time status queries (DLE EOT n), {rt:.1f}s reply window each ==")
        for n, what in (
            (1, "printer/drawer: bit2 = pin 3"),
            (2, "offline cause"),
            (3, "error cause"),
            (4, "paper sensor"),
        ):
            t.write(DLE_EOT + bytes([n]))
            show(f"DLE EOT {n}", read_window(t, rt), t0)
            print(f"{'':24}^ {what}")

        print("== Drawer status (GS r 2) ==")
        t.write(GS + b"r\x02")
        show("GS r 2", read_window(t, rt), t0)

        if not args.no_asb:
            print("== Enable ASB (GS a 0x0F); an immediate 4-byte block means it is supported ==")
            t.write(GS + b"a\x0f")
            show("after GS a", read_window(t, rt), t0)

        if args.pulse:
            t1 = max(1, min(255, args.on_ms // 2))
            print(f"== Pulse pin {args.pulse} for {t1 * 2} ms (ESC p) ==")
            t.write(ESC + b"p" + bytes([0 if args.pulse == 2 else 1, t1, 250]))

        how_long = f"{args.listen:.0f}s" if args.listen else "until Ctrl-C"
        if args.no_asb:
            print(
                f"== Polling DLE EOT {args.poll_n} every {args.poll:.0f}s for {how_long}: "
                "bridge pin 3-6 for a few polls, then release =="
            )
        else:
            print(f"== Listening {how_long}: bridge pin 3-6, open the cover, press FEED ==")
        end = time.monotonic() + args.listen if args.listen else float("inf")
        while time.monotonic() < end:
            if args.no_asb:
                sent = time.monotonic()
                t.write(DLE_EOT + bytes([args.poll_n]))
                show(f"poll EOT {args.poll_n}", read_window(t, min(rt, args.poll)), t0)
                time.sleep(max(0.0, args.poll - (time.monotonic() - sent)))
            else:
                data = t.read(0.5)
                if data:
                    show("unsolicited", data, t0)
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        try:
            if not args.no_asb:
                t.write(GS + b"a\x00")
        finally:
            t.close()


if __name__ == "__main__":
    main()
