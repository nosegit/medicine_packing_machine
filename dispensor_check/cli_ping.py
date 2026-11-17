"""
Command-Line Interface (CLI) for ESP32 RS-485 Daisy-Chain Ping Verifier
Run quick automated checks without opening the GUI.
"""

import sys
import argparse
import time
from dispenser_protocol import RS485BusController, PingResult

try:
    import colorama
    from colorama import Fore, Style
    colorama.init(autoreset=True)
    HAS_COLOR = True
except ImportError:
    HAS_COLOR = False


def cprint(text: str, color: str = ""):
    if HAS_COLOR and color:
        print(f"{color}{text}{Style.RESET_ALL}")
    else:
        print(text)


def parse_id_range(range_str: str):
    ids = set()
    parts = range_str.replace(" ", ",").split(",")
    for part in parts:
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            sub = part.split("-")
            if len(sub) == 2 and sub[0].isdigit() and sub[1].isdigit():
                start, end = int(sub[0]), int(sub[1])
                if start <= end:
                    ids.update(range(start, end + 1))
                else:
                    ids.update(range(end, start + 1))
        elif part.isdigit():
            ids.add(int(part))
    return sorted(list(ids))


def main():
    parser = argparse.ArgumentParser(description="ESP32 RS-485 Daisy Chain Board Ping Utility")
    parser.add_argument("--port", "-p", type=str, required=False, help="Serial port (e.g. COM3 or /dev/ttyUSB0)")
    parser.add_argument("--baud", "-b", type=int, default=9600, help="Baud rate (default: 9600)")
    parser.add_argument("--range", "-r", type=str, default="1-20", help="ID range to ping (e.g. '1-20' or '1,2,5-10')")
    parser.add_argument("--retries", type=int, default=3, help="Max ping retries per board (default: 3)")
    parser.add_argument("--timeout", "-t", type=float, default=0.6, help="Timeout in seconds per attempt (default: 0.6)")
    parser.add_argument("--delay", type=float, default=0.05, help="Inter-board delay in seconds (default: 0.05)")
    parser.add_argument("--list-ports", action="store_true", help="List available serial ports and exit")

    args = parser.parse_args()

    if args.list_ports:
        print("Available Serial Ports:")
        ports = RS485BusController.get_available_ports()
        if not ports:
            print("  No serial ports found.")
        for dev, desc in ports:
            print(f"  {dev:10} - {desc}")
        sys.exit(0)

    if not args.port:
        ports = RS485BusController.get_available_ports()
        if not ports:
            cprint("Error: No serial port specified and no active ports detected.", Fore.RED if HAS_COLOR else "")
            print("Use --list-ports to check available COM ports or specify --port COMx")
            sys.exit(1)
        args.port = ports[0][0]
        cprint(f"Auto-selected serial port: {args.port}", Fore.CYAN if HAS_COLOR else "")

    target_ids = parse_id_range(args.range)
    if not target_ids:
        cprint(f"Error: Invalid range '{args.range}'", Fore.RED if HAS_COLOR else "")
        sys.exit(1)

    print("=" * 65)
    print(f" ESP32 RS-485 Daisy-Chain Ping Test")
    print(f" Port: {args.port} | Baud: {args.baud} | Timeout: {args.timeout}s | Retries: {args.retries}")
    print(f" Targets: {len(target_ids)} boards ({args.range})")
    print("=" * 65)

    controller = RS485BusController(
        port=args.port,
        baudrate=args.baud,
        timeout=args.timeout,
    )

    if not controller.connect():
        cprint(f"Failed to connect to {args.port}", Fore.RED if HAS_COLOR else "")
        sys.exit(1)

    passed_count = 0
    failed_count = 0
    results = []

    try:
        for idx, board_id in enumerate(target_ids, start=1):
            sys.stdout.write(f"[{idx:2d}/{len(target_ids):2d}] Pinging Board ID {board_id:3d} ... ")
            sys.stdout.flush()

            res: PingResult = controller.ping_board(
                board_id=board_id,
                retries=args.retries,
                timeout=args.timeout,
            )
            results.append(res)

            if res.success:
                passed_count += 1
                cprint(
                    f"PASS (v{res.version}) in {res.response_time_ms:.1f}ms [{res.attempts}/{args.retries} tries]",
                    Fore.GREEN if HAS_COLOR else "",
                )
            else:
                failed_count += 1
                cprint(
                    f"FAIL ({res.error_msg}) after {res.attempts} tries",
                    Fore.RED if HAS_COLOR else "",
                )

            if idx < len(target_ids):
                time.sleep(args.delay)

    except KeyboardInterrupt:
        print("\nScan interrupted by user.")
    finally:
        controller.disconnect()

    # Summary
    print("\n" + "=" * 65)
    print(" SCAN SUMMARY")
    print("=" * 65)
    print(f" Total Boards Scanned : {len(results)}")
    print(f" Passed (Online)      : {passed_count}")
    print(f" Failed (Offline)     : {failed_count}")
    rate = (passed_count / len(results) * 100.0) if results else 0.0
    print(f" Success Rate         : {rate:.1f}%")
    print("=" * 65)


if __name__ == "__main__":
    main()
