"""
Medicine packing sequence orchestration.

Flow:
  1. Optionally ping/preflight every selected dispenser.
  2. Configure conveyor speed / carriers.
  3. If enabled, open the selected servo (before ANY conveyor movement).
  4. Move conveyor to HOME.
  5. For each selected dispenser job:
       - Trigger DISPENSE_<id>_<qty> over RS-485.
       - Poll STATUS_D<id> every second until DONE / ERROR / stopped.
       - If another job follows, advance conveyor to next HOME carrier (MOVE 1).
  6. Final move, selected by final_mode:
       - "rotation": full loop (MOVE <carriers>).
       - "smart": move directly to station by configured sensor trigger count
         (station_move_carriers, default 2/3/4/5 for Station 1-4). The source
         can be "home" (MOVE N, counts HOME sensor) or "station" (STATION k N,
         counts Station k sensor triggers).
       - "station": move until the selected station sensor triggers.
     When servo is enabled, the selected servo opens before any conveyor move
     and closes after the final move completes.
"""

import time
from dataclasses import dataclass
from typing import Callable, List, Optional, Tuple

from dispenser_protocol import PingResult, RS485BusController
from conveyor_protocol import ConveyorController


@dataclass
class DispenseJob:
    dispenser_id: int
    quantity: int


class SequenceAborted(Exception):
    pass


def _sleep_interruptible(seconds: float, stop_event) -> bool:
    """Sleep up to `seconds`. Returns True if stop was requested."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        if stop_event.is_set():
            return True
        time.sleep(0.05)
    return stop_event.is_set()


def run_sequence(
    conveyor: ConveyorController,
    dispenser: RS485BusController,
    dispenser_lock,
    jobs: List[DispenseJob],
    final_mode: str,
    station: int,
    carriers: int,
    speed: int,
    stop_event,
    emit: Callable[..., None],
    status_poll_interval: float = 1.0,
    home_settle_delay: float = 0.0,
    dispense_done_delay: float = 0.0,
    carrier_settle_delay: float = 0.0,
    final_settle_delay: float = 0.0,
    dispense_turnaround_delay: float = 0.15,
    ping_retries: int = 2,
    ping_timeout: float = 0.5,
    motion_timeout: float = 60.0,
    servo_num: Optional[int] = None,
    servo_open_angle: Optional[int] = None,
    servo_close_angle: Optional[int] = None,
    servo_settle_delay: float = 0.0,
    station_move_carriers: Optional[List[int]] = None,
    smart_station_source: str = "home",
) -> bool:
    """
    Execute the full packing sequence in the current worker thread.
    `emit(event_name, **payload)` is used to post UI updates/logs thread-safely.
    Returns True on success, False if stopped or if an error occurred.
    """
    active_board: Optional[int] = None
    servo_opened = False
    servo_enabled = (
        servo_num is not None
        and servo_open_angle is not None
        and servo_close_angle is not None
    )

    def log(message: str, level: str = "INFO"):
        emit("log", message=message, level=level)

    def wait_delay(seconds: float):
        if seconds > 0 and _sleep_interruptible(seconds, stop_event):
            raise SequenceAborted()

    def send_servo(angle: int, timeout: float = 1.5) -> Tuple[bool, str]:
        assert servo_num is not None
        return conveyor.query(
            f"SERVO {servo_num} {angle}",
            expected_prefixes=("OK SERVO",),
            timeout=timeout,
            retries=1,
        )

    def cleanup_on_abort():
        nonlocal servo_opened
        try:
            conveyor.send_stop()
        except Exception:
            pass
        if servo_opened and servo_num is not None and servo_close_angle is not None:
            try:
                c_ok, c_resp = send_servo(servo_close_angle)
                if c_ok:
                    log(f"Servo {servo_num} closed ({servo_close_angle} deg) after stop.", "PASS")
                else:
                    log(f"Servo {servo_num} close failed during cleanup: {c_resp}", "WARN")
            except Exception as ex:
                log(f"Servo {servo_num} close error during cleanup: {ex}", "WARN")
            servo_opened = False
        if active_board is not None:
            try:
                with dispenser_lock:
                    dispenser.reset_dispenser(active_board)
            except Exception:
                pass

    try:
        if not jobs:
            raise RuntimeError("No dispensers selected.")

        # 1. Preflight: verify each selected dispenser responds
        log("Preflight: checking selected dispensers...", "INFO")
        for idx, job in enumerate(jobs):
            if stop_event.is_set():
                raise SequenceAborted()
            emit("stage", text=f"Checking dispenser {job.dispenser_id} ({idx + 1}/{len(jobs)})...")
            with dispenser_lock:
                res: PingResult = dispenser.ping_board(
                    job.dispenser_id,
                    retries=ping_retries,
                    timeout=ping_timeout,
                    stop_event=stop_event,
                )
            if not res.success:
                raise RuntimeError(f"Dispenser {job.dispenser_id} is not responding ({res.error_msg})")
            log(f"Dispenser {job.dispenser_id} online ({res.version or 'OK'})", "PASS")

        # 2. Configure conveyor firmware
        if stop_event.is_set():
            raise SequenceAborted()

        ok, resp = conveyor.query(
            f"SET_SPEED {speed}",
            expected_prefixes=("OK SET_SPEED",),
            timeout=1.5,
            stop_event=stop_event,
        )
        if not ok:
            raise RuntimeError(f"Conveyor SET_SPEED failed: {resp}")

        ok, resp = conveyor.query(
            f"SET_CARRIERS {carriers}",
            expected_prefixes=("OK SET_CARRIERS",),
            timeout=1.5,
            stop_event=stop_event,
        )
        if not ok:
            raise RuntimeError(f"Conveyor SET_CARRIERS failed: {resp}")

        # 3. Optional servo: open before ANY conveyor movement (including HOME)
        if stop_event.is_set():
            raise SequenceAborted()
        if servo_enabled:
            assert servo_num is not None and servo_open_angle is not None
            emit("stage", text=f"Opening servo {servo_num} to {servo_open_angle} deg...")
            log(f"Sending SERVO {servo_num} {servo_open_angle} (open)...", "INFO")
            ok, resp = conveyor.query(
                f"SERVO {servo_num} {servo_open_angle}",
                expected_prefixes=("OK SERVO",),
                timeout=1.5,
                retries=1,
                stop_event=stop_event,
            )
            if not ok:
                if stop_event.is_set():
                    raise SequenceAborted()
                raise RuntimeError(f"Servo {servo_num} open failed: {resp}")
            servo_opened = True
            log(f"Servo {servo_num} open ({servo_open_angle} deg).", "PASS")
            wait_delay(servo_settle_delay)

        # 4. Move conveyor to HOME
        if stop_event.is_set():
            raise SequenceAborted()
        emit("stage", text="Moving conveyor to HOME...")
        log("Sending HOME to conveyor...", "INFO")
        ok, resp = conveyor.wait_motion("HOME", "DONE HOME", timeout=motion_timeout, stop_event=stop_event)
        if not ok:
            if stop_event.is_set():
                raise SequenceAborted()
            raise RuntimeError(f"Conveyor HOME failed: {resp}")
        log("Conveyor at HOME.", "PASS")
        wait_delay(home_settle_delay)

        # 5. Dispense per job, advancing one carrier between jobs
        for idx, job in enumerate(jobs):
            if stop_event.is_set():
                raise SequenceAborted()

            bid = job.dispenser_id
            qty = job.quantity
            emit("job_status", index=idx, text="Dispensing...", tag="RUNNING")
            emit(
                "stage",
                text=f"Dispensing {qty} pill(s) from dispenser {bid} "
                     f"({idx + 1}/{len(jobs)})...",
            )
            log(f"Trigger DISPENSE_{bid}_{qty}", "INFO")
            with dispenser_lock:
                ok, resp = dispenser.trigger_dispense(bid, quantity=qty)
            if not ok:
                emit("job_status", index=idx, text="Trigger failed", tag="FAIL")
                raise RuntimeError(f"Dispenser {bid} trigger failed: {resp}")

            active_board = bid
            start_t = time.time()
            # Wait for transceiver to switch TX -> RX
            if _sleep_interruptible(dispense_turnaround_delay, stop_event):
                with dispenser_lock:
                    dispenser.reset_dispenser(bid)
                active_board = None
                raise SequenceAborted()

            while True:
                if stop_event.is_set():
                    with dispenser_lock:
                        dispenser.reset_dispenser(bid)
                    active_board = None
                    emit("job_status", index=idx, text="Stopped", tag="WARN")
                    raise SequenceAborted()

                with dispenser_lock:
                    q_ok, state_type, raw_resp = dispenser.get_dispenser_status(bid)
                elapsed = time.time() - start_t

                if state_type == "DONE":
                    active_board = None
                    emit("job_status", index=idx, text="Done", tag="PASS")
                    log(f"Dispenser {bid} done: {raw_resp} ({elapsed:.1f}s)", "PASS")
                    break

                if state_type == "ERROR":
                    with dispenser_lock:
                        dispenser.reset_dispenser(bid)
                    active_board = None
                    emit("job_status", index=idx, text="Error", tag="FAIL")
                    raise RuntimeError(f"Dispenser {bid} reported error: {raw_resp}")

                if state_type == "BUSY":
                    emit(
                        "job_status",
                        index=idx,
                        text=f"Busy ({raw_resp.split('_')[-1]}, {elapsed:.0f}s)",
                        tag="RUNNING",
                    )
                else:
                    # Transient timeout / IDLE — keep polling with log
                    if not q_ok:
                        log(f"STATUS_D{bid} poll warning: {raw_resp}", "WARN")
                    emit(
                        "job_status",
                        index=idx,
                        text=f"Waiting ({elapsed:.0f}s)",
                        tag="RUNNING",
                    )

                if _sleep_interruptible(status_poll_interval, stop_event):
                    with dispenser_lock:
                        dispenser.reset_dispenser(bid)
                    active_board = None
                    emit("job_status", index=idx, text="Stopped", tag="WARN")
                    raise SequenceAborted()

            if dispense_done_delay > 0:
                log(f"Waiting {dispense_done_delay:g}s for pills to drop...", "INFO")
            wait_delay(dispense_done_delay)

            # Advance to next HOME carrier if there is another dispenser job
            if idx < len(jobs) - 1:
                if stop_event.is_set():
                    raise SequenceAborted()
                next_bid = jobs[idx + 1].dispenser_id
                emit("stage", text=f"Moving conveyor to next HOME for dispenser {next_bid}...")
                log("Sending MOVE 1 to conveyor...", "INFO")
                ok, resp = conveyor.wait_motion(
                    "MOVE 1", "DONE MOVE 1", timeout=motion_timeout, stop_event=stop_event
                )
                if not ok:
                    if stop_event.is_set():
                        raise SequenceAborted()
                    raise RuntimeError(f"Conveyor advance failed: {resp}")
                log("Conveyor at next HOME.", "PASS")
                wait_delay(carrier_settle_delay)

        # 6. Final move
        if stop_event.is_set():
            raise SequenceAborted()

        if final_mode == "rotation":
            emit("stage", text=f"Final move: full loop ({carriers} carriers)...")
            log(f"Sending MOVE {carriers} to conveyor...", "INFO")
            ok, resp = conveyor.wait_motion(
                f"MOVE {carriers}",
                f"DONE MOVE {carriers}",
                timeout=max(motion_timeout, carriers * 10.0),
                stop_event=stop_event,
            )
        elif final_mode == "smart":
            if station_move_carriers is not None and 1 <= station <= len(station_move_carriers):
                move_carriers = int(station_move_carriers[station - 1])
            else:
                default_counts = (2, 3, 4, 5)
                move_carriers = (
                    default_counts[station - 1] if 1 <= station <= 4 else station
                )
            if move_carriers < 1 or move_carriers > 255:
                raise RuntimeError(
                    f"Invalid smart station {station} sensor trigger count: "
                    f"{move_carriers} (must be 1-255)"
                )
            source = (smart_station_source or "home").strip().lower()
            if source == "station":
                emit(
                    "stage",
                    text=f"Final move: smart station {station} via Station {station} "
                         f"sensor ({move_carriers} trigger(s))...",
                )
                log(
                    f"Smart station {station}: sending STATION {station} {move_carriers} "
                    f"(Station {station} sensor x{move_carriers})...",
                    "INFO",
                )
                ok, resp = conveyor.wait_motion(
                    f"STATION {station} {move_carriers}",
                    f"DONE STATION {station} {move_carriers}",
                    timeout=max(motion_timeout, move_carriers * 10.0),
                    stop_event=stop_event,
                )
            else:
                emit(
                    "stage",
                    text=f"Final move: smart station {station} via HOME sensor "
                         f"(MOVE {move_carriers} = {move_carriers} trigger(s))...",
                )
                log(
                    f"Smart station {station}: sending MOVE {move_carriers} "
                    f"({move_carriers} HOME sensor trigger(s) from HOME)...",
                    "INFO",
                )
                ok, resp = conveyor.wait_motion(
                    f"MOVE {move_carriers}",
                    f"DONE MOVE {move_carriers}",
                    timeout=max(motion_timeout, move_carriers * 10.0),
                    stop_event=stop_event,
                )
        else:
            emit("stage", text=f"Final move: conveyor to station {station} sensor...")
            log(f"Sending STATION {station} to conveyor...", "INFO")
            ok, resp = conveyor.wait_motion(
                f"STATION {station}",
                f"DONE STATION {station}",
                timeout=max(motion_timeout, carriers * 10.0),
                stop_event=stop_event,
            )

        if not ok:
            if stop_event.is_set():
                raise SequenceAborted()
            raise RuntimeError(f"Final move failed: {resp}")

        if servo_opened:
            assert servo_num is not None and servo_close_angle is not None
            emit("stage", text=f"Closing servo {servo_num} to {servo_close_angle} deg...")
            log(f"Sending SERVO {servo_num} {servo_close_angle} (close)...", "INFO")
            c_ok, c_resp = send_servo(servo_close_angle)
            if not c_ok:
                raise RuntimeError(f"Servo {servo_num} close failed: {c_resp}")
            servo_opened = False
            log(f"Servo {servo_num} closed ({servo_close_angle} deg).", "PASS")
            wait_delay(servo_settle_delay)

        wait_delay(final_settle_delay)
        emit("stage", text="Sequence complete.")
        log("Sequence complete!", "PASS")
        return True

    except SequenceAborted:
        cleanup_on_abort()
        emit("stage", text="Stopped.")
        log("Sequence stopped by operator.", "WARN")
        return False

    except Exception as ex:
        cleanup_on_abort()
        emit("stage", text=f"Error: {ex}")
        log(f"Sequence error: {ex}", "ERROR")
        return False
