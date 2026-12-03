"""CLI tool to drive a Kamoer stepper motor via USB-Serial to RS485 (Modbus-RTU)."""

from __future__ import annotations

import argparse
import logging
import sys
import time
from typing import List, Optional

from kamoer_stepper import PROFILES, KamoerStepper, scan_modbus_bus
from modbus_rtu import (
    ModbusError,
    ModbusRTUClient,
    find_usb_rs485_ports,
    list_serial_ports,
)


def parse_int(text: str) -> int:
    """Parse decimal or hex (0x...) integers from CLI arguments."""
    return int(text, 0)


def resolve_port(port: Optional[str]) -> str:
    """Return explicit port or auto-select if exactly one USB-RS485 adapter is connected."""
    if port:
        return port
    usb_ports = find_usb_rs485_ports()
    if len(usb_ports) == 1:
        chosen = usb_ports[0]
        print(f"Auto-detected USB-RS485 port: {chosen.device} ({chosen.description})")
        return chosen.device
    all_ports = list_serial_ports()
    if not all_ports:
        raise SystemExit("No serial ports found. Plug in your USB-to-RS485 adapter and retry.")
    listing = "\n".join(f"  - {p.device}: {p.description} [{p.hwid}]" for p in all_ports)
    raise SystemExit(
        "Could not uniquely auto-detect the USB-RS485 port. Specify --port <COMx>.\n"
        f"Available ports:\n{listing}"
    )


def build_client(args: argparse.Namespace) -> ModbusRTUClient:
    """Construct a ModbusRTUClient from parsed CLI arguments."""
    port = resolve_port(args.port)
    return ModbusRTUClient(
        port=port,
        baudrate=args.baud,
        parity=args.parity,
        stopbits=args.stopbits,
        timeout=args.timeout,
        rs485_rts_mode=args.rts_rs485,
        wait_response=not args.no_reply,
    )


def cmd_ports(_args: argparse.Namespace) -> int:
    usb_devices = {p.device for p in find_usb_rs485_ports()}
    ports = list_serial_ports()
    if not ports:
        print("No serial ports found.")
        return 0
    for p in ports:
        tag = " [USB-RS485 candidate]" if p.device in usb_devices else ""
        print(f"{p.device:<8} {p.description}{tag}  ({p.hwid})")
    return 0


def cmd_scan(args: argparse.Namespace) -> int:
    if args.common:
        candidates: List[int] = [1, 192]
    else:
        candidates = list(range(args.start, args.end + 1))

    with build_client(args) as client:
        print(
            f"Scanning {len(candidates)} Modbus address(es) at {args.baud} baud "
            f"(probe reg=0x{args.reg:04X})..."
        )
        found = scan_modbus_bus(
            client,
            candidate_ids=candidates,
            probe_register=args.reg,
            use_input_reg=args.input,
        )
    if not found:
        print("No responding Modbus devices found.")
        return 1
    for sid in found:
        print(f"Found device at slave ID {sid} (0x{sid:02X})")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    cw = args.dir == "cw"
    with build_client(args) as client:
        motor = KamoerStepper(client, slave_id=args.id, profile=args.profile)
        if args.revolutions is not None:
            print(
                f"Moving {args.revolutions} rev at {args.rpm} RPM ({args.dir.upper()}) "
                f"[id={motor.slave_id}, profile={motor.profile.name}]"
            )
            motor.move_revolutions(rpm=args.rpm, revolutions=args.revolutions, cw=cw)
            return 0

        if args.duration is not None:
            print(
                f"Running at {args.rpm} RPM ({args.dir.upper()}) for {args.duration}s "
                f"[id={motor.slave_id}, profile={motor.profile.name}]..."
            )
            motor.run_for(
                rpm=args.rpm,
                duration_s=args.duration,
                cw=cw,
                step_angle=args.step_angle,
                subdivision=args.subdivision,
            )
            print("Stopped.")
            return 0

        print(
            f"Starting continuous run at {args.rpm} RPM ({args.dir.upper()}) "
            f"[id={motor.slave_id}, profile={motor.profile.name}]. Press Ctrl+C to stop."
        )
        motor.run(
            rpm=args.rpm,
            cw=cw,
            step_angle=args.step_angle,
            subdivision=args.subdivision,
        )
        try:
            while True:
                time.sleep(0.25)
        except KeyboardInterrupt:
            print("\nCtrl+C received -> stopping motor...")
            motor.stop()
            print("Stopped.")
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    with build_client(args) as client:
        motor = KamoerStepper(client, slave_id=args.id, profile=args.profile)
        motor.stop()
        print(f"Stop command sent to slave {motor.slave_id} (0x{motor.slave_id:02X}).")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    with build_client(args) as client:
        motor = KamoerStepper(client, slave_id=args.id, profile=args.profile)
        status = motor.read_status()
    for key, val in status.items():
        print(f"{key}: {val}")
    return 0


def cmd_set_id(args: argparse.Namespace) -> int:
    with build_client(args) as client:
        motor = KamoerStepper(client, slave_id=args.id, profile=args.profile)
        old_id = motor.slave_id
        reg = motor.change_slave_id(
            new_slave_id=args.new_id,
            register_addr=args.reg,
            save_to_flash=args.save,
        )
    print(
        f"Changed slave ID from {old_id} (0x{old_id:02X}) to "
        f"{args.new_id} (0x{args.new_id:02X}) via register 0x{reg:04X}."
    )
    return 0


def cmd_raw(args: argparse.Namespace) -> int:
    fc = parse_int(args.fc)
    addr = parse_int(args.addr)
    slave_id = args.id if args.id is not None else 1

    with build_client(args) as client:
        if fc == 0x01:
            bits = client.read_coils(slave_id, addr, args.count)
            print(f"Coils @ 0x{addr:04X}: {bits}")
        elif fc == 0x03:
            regs = client.read_holding_registers(slave_id, addr, args.count)
            formatted = ", ".join(f"{r} (0x{r:04X})" for r in regs)
            print(f"Holding regs @ 0x{addr:04X}: [{formatted}]")
        elif fc == 0x04:
            regs = client.read_input_registers(slave_id, addr, args.count)
            formatted = ", ".join(f"{r} (0x{r:04X})" for r in regs)
            print(f"Input regs @ 0x{addr:04X}: [{formatted}]")
        elif fc == 0x05:
            if not args.values:
                raise SystemExit("FC 0x05 requires --values (0 or 1)")
            state = bool(parse_int(args.values[0]))
            client.write_single_coil(slave_id, addr, state)
            print(f"Wrote coil 0x{addr:04X} = {state}")
        elif fc == 0x06:
            if not args.values:
                raise SystemExit("FC 0x06 requires --values <val>")
            val = parse_int(args.values[0])
            client.write_single_register(slave_id, addr, val)
            print(f"Wrote register 0x{addr:04X} = {val} (0x{val:04X})")
        elif fc == 0x10:
            if not args.values:
                raise SystemExit("FC 0x10 requires --values <v1> [<v2> ...]")
            vals = [parse_int(v) for v in args.values]
            client.write_multiple_registers(slave_id, addr, vals)
            print(f"Wrote {len(vals)} register(s) starting @ 0x{addr:04X}: {vals}")
        else:
            raise SystemExit(f"Unsupported function code: 0x{fc:02X}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Drive a Kamoer stepper motor over USB-Serial RS485 (Modbus-RTU)."
    )
    parser.add_argument("--port", help="Serial port (e.g. COM4 or /dev/ttyUSB0). Auto-detected if omitted.")
    parser.add_argument("--baud", type=int, default=9600, help="RS485 baud rate (default: 9600)")
    parser.add_argument("--parity", choices=["N", "E", "O"], default="N", help="Serial parity (default: N)")
    parser.add_argument("--stopbits", type=int, choices=[1, 2], default=1, help="Stop bits (default: 1)")
    parser.add_argument("--timeout", type=float, default=0.5, help="Modbus response timeout in seconds")
    parser.add_argument(
        "--rts-rs485",
        action="store_true",
        help="Enable pyserial RTS RS485 direction control (usually unnecessary for auto-TX/RX USB dongles)",
    )
    parser.add_argument(
        "--id",
        type=parse_int,
        default=None,
        help="Modbus slave ID (decimal or hex like 0xC0). Defaults to profile default.",
    )
    parser.add_argument(
        "--profile",
        choices=sorted(PROFILES),
        default="kamoer_step",
        help="Kamoer Modbus register profile (default: kamoer_step)",
    )
    parser.add_argument(
        "--no-reply",
        action="store_true",
        help="Do not wait for Modbus reply on writes (matches old/main_machine.py write-only behavior)",
    )
    parser.add_argument("--debug", action="store_true", help="Log raw TX/RX Modbus RTU hex frames")

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("ports", help="List available serial ports")

    p_scan = sub.add_parser("scan", help="Scan RS485 bus for responding Kamoer slave IDs")
    p_scan.add_argument("--start", type=parse_int, default=1, help="First slave ID (default: 1)")
    p_scan.add_argument("--end", type=parse_int, default=247, help="Last slave ID (default: 247)")
    p_scan.add_argument("--common", action="store_true", help="Only probe common Kamoer IDs (1 and 192/0xC0)")
    p_scan.add_argument("--reg", type=parse_int, default=0x0000, help="Probe register address (default: 0x0000)")
    p_scan.add_argument("--input", action="store_true", help="Probe using FC 0x04 input register instead of FC 0x03")

    p_run = sub.add_parser("run", help="Run the stepper motor")
    p_run.add_argument("--rpm", type=float, default=20.0, help="Target speed (default: 20.0)")
    p_run.add_argument("--dir", choices=["cw", "ccw"], default="cw", help="Rotation direction (default: cw)")
    p_run.add_argument("--duration", type=float, default=None, help="Run duration in seconds (omit to run until Ctrl+C)")
    p_run.add_argument("--revolutions", type=float, default=None, help="Move a specific number of revolutions")
    p_run.add_argument("--step-angle", type=int, default=None, help="Optional step angle register (e.g. 180 for 1.8 deg)")
    p_run.add_argument("--subdivision", type=int, default=None, help="Optional microstep subdivision (e.g. 32)")

    sub.add_parser("stop", help="Immediately stop the motor")
    sub.add_parser("status", help="Read coil and telemetry status")

    p_set_id = sub.add_parser("set-id", help="Program a new Modbus slave ID onto the motor")
    p_set_id.add_argument("--new-id", type=parse_int, required=True, help="New slave ID (1..247)")
    p_set_id.add_argument(
        "--reg",
        type=parse_int,
        default=None,
        help="Slave-ID holding register (defaults to profile register, e.g. 0x4001 on 4460_5)",
    )
    p_set_id.add_argument(
        "--save",
        action="store_true",
        help="Send flash-save coil command after writing the new slave ID",
    )

    p_raw = sub.add_parser("raw", help="Send a raw Modbus function (01/03/04/05/06/10)")
    p_raw.add_argument("--fc", required=True, help="Function code (e.g. 0x03, 0x05, 0x06, 0x10)")
    p_raw.add_argument("--addr", required=True, help="Register/coil address (e.g. 0x1004)")
    p_raw.add_argument("--count", type=int, default=1, help="Read count for FC 01/03/04 (default: 1)")
    p_raw.add_argument("--values", nargs="*", help="Value(s) to write for FC 05/06/10")

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )

    handlers = {
        "ports": cmd_ports,
        "scan": cmd_scan,
        "run": cmd_run,
        "stop": cmd_stop,
        "status": cmd_status,
        "set-id": cmd_set_id,
        "raw": cmd_raw,
    }
    try:
        return handlers[args.command](args)
    except ModbusError as exc:
        print(f"Modbus error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
