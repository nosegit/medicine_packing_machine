import os
import sys
import threading
import unittest

UI_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if UI_SRC not in sys.path:
    sys.path.insert(0, UI_SRC)

from dispenser_protocol import PingResult
from sequence_controller import DispenseJob, run_sequence


class FakeConveyor:
    def __init__(self):
        self.queries = []
        self.motions = []
        self.ops = []
        self.stop_calls = 0

    def query(self, cmd, expected_prefixes=("OK",), timeout=1.0, retries=2,
              retry_delay=0.08, stop_event=None):
        self.queries.append(cmd)
        self.ops.append(("query", cmd))
        return True, f"OK {cmd}"

    def wait_motion(self, cmd, done_line, timeout=60.0, stop_event=None):
        self.motions.append(cmd)
        self.ops.append(("motion", cmd))
        return True, done_line

    def send_stop(self):
        self.stop_calls += 1


class FakeDispenser:
    def __init__(self, stop_event=None, trigger_stop=False):
        self.stop_event = stop_event
        self.trigger_stop = trigger_stop
        self.pings = []
        self.ping_kwargs = []
        self.triggers = []
        self.status_polls = []
        self.resets = []
        self.on_status = None

    def ping_board(self, board_id, retries=3, timeout=0.5, retry_delay=0.08, stop_event=None):
        self.pings.append(board_id)
        self.ping_kwargs.append({"retries": retries, "timeout": timeout})
        return PingResult(board_id=board_id, success=True, version="V7.5", raw_response="ONLINE")

    def trigger_dispense(self, board_id, quantity=5):
        self.triggers.append((board_id, quantity))
        if self.trigger_stop and self.stop_event is not None:
            self.stop_event.set()
        return True, f"ACK_DISPENSE_{board_id}_{quantity}"

    def get_dispenser_status(self, board_id):
        self.status_polls.append(board_id)
        if self.on_status:
            self.on_status(board_id)
        return True, "DONE", f"STATUS_D{board_id}_DONE_1"

    def reset_dispenser(self, board_id):
        self.resets.append(board_id)
        return True, f"RESET_DONE_{board_id}"


class SequenceTests(unittest.TestCase):
    def test_full_rotation_flow(self):
        conv = FakeConveyor()
        disp = FakeDispenser()
        events = []
        stop = threading.Event()
        jobs = [DispenseJob(1, 3), DispenseJob(5, 2)]

        ok = run_sequence(
            conv, disp, threading.Lock(), jobs,
            final_mode="rotation", station=1, carriers=16, speed=200,
            stop_event=stop,
            emit=lambda event, **kw: events.append((event, kw)),
            status_poll_interval=0.01,
        )

        self.assertTrue(ok)
        self.assertEqual(disp.pings, [1, 5])
        self.assertEqual(conv.queries, ["SET_SPEED 200", "SET_CARRIERS 16"])
        self.assertEqual(conv.motions, ["HOME", "MOVE 1", "MOVE 16"])
        self.assertEqual(disp.triggers, [(1, 3), (5, 2)])
        self.assertEqual(disp.resets, [])
        self.assertTrue(any(e[0] == "stage" and "complete" in e[1]["text"].lower() for e in events))

    def test_station_final_move_flow(self):
        conv = FakeConveyor()
        disp = FakeDispenser()
        stop = threading.Event()
        jobs = [DispenseJob(2, 1), DispenseJob(4, 4), DispenseJob(6, 1)]

        ok = run_sequence(
            conv, disp, threading.Lock(), jobs,
            final_mode="station", station=3, carriers=16, speed=255,
            stop_event=stop,
            emit=lambda event, **kw: None,
            status_poll_interval=0.01,
        )

        self.assertTrue(ok)
        self.assertEqual(conv.motions, ["HOME", "MOVE 1", "MOVE 1", "STATION 3"])
        self.assertEqual(disp.triggers, [(2, 1), (4, 4), (6, 1)])

    def test_stop_during_dispense_resets_active_board(self):
        stop = threading.Event()
        conv = FakeConveyor()
        disp = FakeDispenser(stop_event=stop, trigger_stop=True)
        jobs = [DispenseJob(7, 2), DispenseJob(8, 1)]

        ok = run_sequence(
            conv, disp, threading.Lock(), jobs,
            final_mode="rotation", station=1, carriers=16, speed=255,
            stop_event=stop,
            emit=lambda event, **kw: None,
            status_poll_interval=0.01,
        )

        self.assertFalse(ok)
        self.assertEqual(disp.triggers, [(7, 2)])
        self.assertIn(7, disp.resets)
        self.assertGreaterEqual(conv.stop_calls, 1)
        self.assertEqual(conv.motions, ["HOME"])

    def test_unresponsive_dispenser_aborts(self):
        conv = FakeConveyor()
        stop = threading.Event()

        class OfflineDispenser(FakeDispenser):
            def ping_board(self, board_id, retries=3, timeout=0.5, retry_delay=0.08, stop_event=None):
                return PingResult(board_id=board_id, success=False, error_msg="Timeout")

        ok = run_sequence(
            conv, OfflineDispenser(), threading.Lock(), [DispenseJob(9, 1)],
            final_mode="rotation", station=1, carriers=16, speed=255,
            stop_event=stop,
            emit=lambda event, **kw: None,
            status_poll_interval=0.01,
        )
        self.assertFalse(ok)
        self.assertEqual(conv.motions, [])
        self.assertGreaterEqual(conv.stop_calls, 1)

    def test_timing_and_preflight_parameters_are_applied(self):
        import time

        conv = FakeConveyor()
        disp = FakeDispenser()
        stop = threading.Event()
        jobs = [DispenseJob(1, 2), DispenseJob(3, 1)]
        delay = 0.1

        start = time.time()
        ok = run_sequence(
            conv, disp, threading.Lock(), jobs,
            final_mode="rotation", station=1, carriers=16, speed=180,
            stop_event=stop,
            emit=lambda event, **kw: None,
            status_poll_interval=0.01,
            home_settle_delay=delay,
            dispense_done_delay=delay,
            carrier_settle_delay=delay,
            final_settle_delay=delay,
            dispense_turnaround_delay=0.0,
            ping_retries=4,
            ping_timeout=1.25,
            motion_timeout=30.0,
        )
        elapsed = time.time() - start

        self.assertTrue(ok)
        # HOME + 2x dispense + carrier + final = 5 delay windows.
        self.assertGreaterEqual(elapsed, delay * 4)
        self.assertEqual(disp.ping_kwargs, [{"retries": 4, "timeout": 1.25}] * 2)

    def test_stop_during_settle_delay_aborts(self):
        conv = FakeConveyor()
        disp = FakeDispenser()
        stop = threading.Event()

        def emit(event, **kw):
            if event == "log" and kw.get("message") == "Conveyor at HOME.":
                # Request stop as soon as the post-HOME settle delay begins.
                stop.set()

        ok = run_sequence(
            conv, disp, threading.Lock(), [DispenseJob(1, 1)],
            final_mode="rotation", station=1, carriers=16, speed=255,
            stop_event=stop,
            emit=emit,
            status_poll_interval=0.01,
            home_settle_delay=5.0,
        )

        self.assertFalse(ok)
        self.assertEqual(disp.triggers, [])
        self.assertEqual(conv.motions, ["HOME"])

    def test_servo_opens_before_home_and_closes_after_final_move(self):
        conv = FakeConveyor()
        disp = FakeDispenser()
        stop = threading.Event()

        ok = run_sequence(
            conv, disp, threading.Lock(), [DispenseJob(4, 2)],
            final_mode="station", station=3, carriers=16, speed=255,
            stop_event=stop,
            emit=lambda event, **kw: None,
            status_poll_interval=0.01,
            dispense_turnaround_delay=0.0,
            servo_num=2,
            servo_open_angle=120,
            servo_close_angle=15,
            servo_settle_delay=0.0,
        )

        self.assertTrue(ok)
        open_op = ("query", "SERVO 2 120")
        close_op = ("query", "SERVO 2 15")
        self.assertIn(open_op, conv.ops)
        self.assertIn(close_op, conv.ops)
        self.assertLess(conv.ops.index(open_op), conv.ops.index(("motion", "HOME")))
        self.assertGreater(conv.ops.index(close_op), conv.ops.index(("motion", "STATION 3")))
        self.assertEqual(conv.ops[-1], close_op)
        self.assertEqual(conv.motions, ["HOME", "STATION 3"])

    def test_stop_during_final_move_closes_open_servo(self):
        stop = threading.Event()
        conv = FakeConveyor()
        original_wait = conv.wait_motion

        def stop_on_station(cmd, done_line, timeout=60.0, stop_event=None):
            if cmd.startswith("STATION"):
                conv.motions.append(cmd)
                conv.ops.append(("motion", cmd))
                stop.set()
                return False, "Stopped"
            return original_wait(cmd, done_line, timeout, stop_event)

        conv.wait_motion = stop_on_station
        disp = FakeDispenser()
        ok = run_sequence(
            conv, disp, threading.Lock(), [DispenseJob(4, 2)],
            final_mode="station", station=3, carriers=16, speed=255,
            stop_event=stop,
            emit=lambda event, **kw: None,
            status_poll_interval=0.01,
            dispense_turnaround_delay=0.0,
            servo_num=2,
            servo_open_angle=120,
            servo_close_angle=15,
            servo_settle_delay=0.0,
        )

        self.assertFalse(ok)
        self.assertIn("SERVO 2 120", conv.queries)
        self.assertEqual(conv.ops[-1], ("query", "SERVO 2 15"))
        self.assertGreaterEqual(conv.stop_calls, 1)

    def test_smart_station_uses_configured_sensor_trigger_count(self):
        conv = FakeConveyor()
        disp = FakeDispenser()
        stop = threading.Event()

        ok = run_sequence(
            conv, disp, threading.Lock(), [DispenseJob(1, 2)],
            final_mode="smart", station=3, carriers=16, speed=255,
            stop_event=stop,
            emit=lambda event, **kw: None,
            status_poll_interval=0.01,
            dispense_turnaround_delay=0.0,
            dispense_done_delay=0.0,
            station_move_carriers=[1, 2, 5, 4],
        )

        self.assertTrue(ok)
        self.assertEqual(conv.motions, ["HOME", "MOVE 5"])
        self.assertNotIn("STATION 3", conv.motions)

    def test_smart_station_can_count_target_station_sensor_triggers(self):
        conv = FakeConveyor()
        disp = FakeDispenser()
        stop = threading.Event()

        ok = run_sequence(
            conv, disp, threading.Lock(), [DispenseJob(1, 2)],
            final_mode="smart", station=3, carriers=16, speed=255,
            stop_event=stop,
            emit=lambda event, **kw: None,
            status_poll_interval=0.01,
            dispense_turnaround_delay=0.0,
            dispense_done_delay=0.0,
            station_move_carriers=[2, 3, 4, 5],
            smart_station_source="station",
        )

        self.assertTrue(ok)
        self.assertEqual(conv.motions, ["HOME", "STATION 3 4"])

    def test_smart_station_defaults_to_sensor_trigger_counts(self):
        conv = FakeConveyor()
        disp = FakeDispenser()
        stop = threading.Event()

        ok = run_sequence(
            conv, disp, threading.Lock(), [DispenseJob(1, 1)],
            final_mode="smart", station=3, carriers=16, speed=255,
            stop_event=stop,
            emit=lambda event, **kw: None,
            status_poll_interval=0.01,
            dispense_turnaround_delay=0.0,
            dispense_done_delay=0.0,
        )

        self.assertTrue(ok)
        self.assertEqual(conv.motions, ["HOME", "MOVE 4"])

    def test_pill_drop_delay_runs_after_done_before_final_move(self):
        import time

        conv = FakeConveyor()
        disp = FakeDispenser()
        stop = threading.Event()
        marks = {}

        def emit(event, **kw):
            if event == "log":
                msg = kw.get("message", "")
                if msg.startswith("Waiting ") and "pills" in msg:
                    marks["wait_start"] = time.time()
                elif msg.startswith("Sending MOVE "):
                    marks["move_start"] = time.time()

        ok = run_sequence(
            conv, disp, threading.Lock(), [DispenseJob(1, 1)],
            final_mode="rotation", station=1, carriers=16, speed=255,
            stop_event=stop,
            emit=emit,
            status_poll_interval=0.01,
            dispense_turnaround_delay=0.0,
            dispense_done_delay=0.2,
        )

        self.assertTrue(ok)
        self.assertIn("wait_start", marks)
        self.assertIn("move_start", marks)
        self.assertGreaterEqual(marks["move_start"] - marks["wait_start"], 0.15)
        self.assertEqual(conv.motions, ["HOME", "MOVE 16"])


if __name__ == "__main__":
    unittest.main()
