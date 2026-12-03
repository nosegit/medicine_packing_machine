"""Unit tests for the self-contained `rpi_dispenser` folder and UI."""

from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Callable, List

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from rpi_dispenser.motor_driver import KamoerStepDriver  # noqa: E402
from rpi_dispenser.rpi_dispenser_ui import (  # noqa: E402
    DEFAULT_BAUDRATE,
    DEFAULT_BOUNCE_TIME,
    DEFAULT_MOTOR_ID,
    DEFAULT_MOTOR_PORT,
    DEFAULT_PULL_UP,
    DEFAULT_SENSOR_PIN,
    DEFAULT_SPEED,
    DEFAULT_STEP_ANGLE,
    DEFAULT_SUBDIVISION,
    DispenserConfig,
    DispenserController,
    RpiDispenserApp,
    load_config,
    save_config,
)


class _FakeSerial:
    def __init__(self) -> None:
        self.tx_frames: List[bytes] = []
        self.is_open = True

    def reset_input_buffer(self) -> None:
        pass

    def write(self, data: bytes) -> int:
        frame = bytes(data)
        self.tx_frames.append(frame)
        return len(frame)

    def flush(self) -> None:
        pass

    def read(self, _size: int = 1) -> bytes:
        return b""

    def close(self) -> None:
        self.is_open = False


class _FakeSensor:
    def __init__(self, pin: int, pull_up: bool, bounce_time: float, cb: Callable[[], None]) -> None:
        self.pin = pin
        self.pull_up = pull_up
        self.bounce_time = bounce_time
        self.callback = cb
        self.closed = False

    def pulse(self) -> None:
        self.callback()

    def close(self) -> None:
        self.closed = True


class TestDispenserDefaultsAndController(unittest.TestCase):
    def test_defaults_match_old_main_machine(self) -> None:
        cfg = DispenserConfig()
        self.assertEqual(cfg.motor_port, DEFAULT_MOTOR_PORT)
        self.assertEqual(cfg.motor_port, "/dev/ttyUSB0")
        self.assertEqual(cfg.sensor_pin, DEFAULT_SENSOR_PIN)
        self.assertEqual(cfg.sensor_pin, 17)
        self.assertEqual(cfg.motor_id, DEFAULT_MOTOR_ID)
        self.assertEqual(cfg.motor_id, 1)
        self.assertEqual(cfg.speed, DEFAULT_SPEED)
        self.assertEqual(cfg.speed, 20)
        self.assertEqual(cfg.step_angle, DEFAULT_STEP_ANGLE)
        self.assertEqual(cfg.step_angle, 180)
        self.assertEqual(cfg.subdivision, DEFAULT_SUBDIVISION)
        self.assertEqual(cfg.subdivision, 32)
        self.assertEqual(cfg.baudrate, DEFAULT_BAUDRATE)
        self.assertEqual(cfg.baudrate, 9600)
        self.assertEqual(cfg.bounce_time, DEFAULT_BOUNCE_TIME)
        self.assertEqual(cfg.bounce_time, 0.02)
        self.assertEqual(cfg.pull_up, DEFAULT_PULL_UP)
        self.assertTrue(cfg.pull_up)

    def test_connect_speed_start_stop_and_dispense_n(self) -> None:
        fake_serial = _FakeSerial()
        sensors: List[_FakeSensor] = []

        def make_driver(cfg: DispenserConfig) -> KamoerStepDriver:
            return KamoerStepDriver(
                port=cfg.motor_port,
                baudrate=cfg.baudrate,
                slave_id=cfg.motor_id,
                wait_response=False,
                speed_settle_s=0.0,
                config_settle_s=0.0,
                inter_frame_delay=0.0,
                serial_instance=fake_serial,
            )

        def make_sensor(
            pin: int, pull_up: bool, bounce_time: float, cb: Callable[[], None]
        ) -> _FakeSensor:
            s = _FakeSensor(pin, pull_up, bounce_time, cb)
            sensors.append(s)
            return s

        cfg = DispenserConfig(simulation_mode=False)
        ctrl = DispenserController(
            config=cfg,
            driver_factory=make_driver,
            sensor_factory=make_sensor,
        )
        ctrl.connect()

        self.assertTrue(ctrl.motor_connected)
        self.assertTrue(ctrl.sensor_connected)
        self.assertEqual(len(sensors), 1)
        self.assertEqual(sensors[0].pin, 17)

        # Verify boot frames match old/main_machine.py
        self.assertEqual(fake_serial.tx_frames[0][:6], bytes.fromhex("01 06 00 00 00 B4"))  # angle 180
        self.assertEqual(fake_serial.tx_frames[1][:6], bytes.fromhex("01 06 00 01 00 20"))  # subdiv 32
        self.assertEqual(fake_serial.tx_frames[2][:6], bytes.fromhex("01 06 00 08 00 14"))  # speed 20
        self.assertEqual(fake_serial.tx_frames[3][:6], bytes.fromhex("01 05 00 04 00 00"))  # fwd stop
        self.assertEqual(fake_serial.tx_frames[4][:6], bytes.fromhex("01 05 00 05 00 00"))  # rev stop

        # Speed change
        fake_serial.tx_frames.clear()
        ctrl.set_speed(45)
        self.assertEqual(ctrl.config.speed, 45)
        self.assertEqual(fake_serial.tx_frames[0][:6], bytes.fromhex("01 06 00 08 00 2D"))

        # Continuous Start and Stop
        fake_serial.tx_frames.clear()
        ctrl.start_continuous()
        self.assertTrue(ctrl.motor_running)
        # Matches old/main_machine.py: speed then single forward-run coil 0x0004 = FF 00
        self.assertEqual(len(fake_serial.tx_frames), 2)
        self.assertEqual(fake_serial.tx_frames[0][:6], bytes.fromhex("01 06 00 08 00 2D"))
        self.assertEqual(fake_serial.tx_frames[1][:6], bytes.fromhex("01 05 00 04 FF 00"))
        ctrl.stop()
        self.assertFalse(ctrl.motor_running)
        self.assertEqual(fake_serial.tx_frames[-2][:6], bytes.fromhex("01 05 00 04 00 00"))
        self.assertEqual(fake_serial.tx_frames[-1][:6], bytes.fromhex("01 05 00 05 00 00"))

        # Dispense N pills -> auto-stop on 3rd pulse
        fake_serial.tx_frames.clear()
        ctrl.dispense_n(3)
        self.assertTrue(ctrl.motor_running)
        self.assertTrue(ctrl.dispense_active)

        sensors[0].pulse()
        sensors[0].pulse()
        self.assertEqual(ctrl.total_pills, 2)
        self.assertEqual(ctrl.batch_pills, 2)
        self.assertTrue(ctrl.dispense_active)

        sensors[0].pulse()
        deadline = time.time() + 1.0
        while ctrl.motor_running and time.time() < deadline:
            time.sleep(0.01)

        self.assertFalse(ctrl.motor_running)
        self.assertFalse(ctrl.dispense_active)
        self.assertTrue(ctrl.dispense_completed)
        self.assertEqual(ctrl.total_pills, 3)
        self.assertEqual(ctrl.batch_pills, 3)
        self.assertEqual(fake_serial.tx_frames[-2][:6], bytes.fromhex("01 05 00 04 00 00"))

        # Reset count
        ctrl.reset_count()
        self.assertEqual(ctrl.total_pills, 0)
        self.assertEqual(ctrl.batch_pills, 0)

        ctrl.disconnect()
        self.assertTrue(sensors[0].closed)


class TestRpiDispenserAppSmoke(unittest.TestCase):
    def test_gui_sim_workflow_and_shortcuts(self) -> None:
        cfg = DispenserConfig(simulation_mode=True)
        app = RpiDispenserApp(initial_config=cfg, auto_connect=False)
        try:
            app.withdraw()
            app.controller.connect(cfg)
            app._drain_ui_queue()

            self.assertEqual(app.var_set_pin.get(), "17")
            self.assertEqual(app.var_set_port.get(), "/dev/ttyUSB0")
            self.assertEqual(app.var_set_speed.get(), "20")
            self.assertEqual(app.var_set_bounce.get(), "0.020")
            self.assertEqual(app.var_set_bounce_ms.get(), "20 ms")

            # Verify 4 separate pages/tabs exist
            self.assertEqual(len(app.notebook.tabs()), 4)

            # Test pin & debounce controls
            app._nudge_pin(10)
            self.assertEqual(app.var_set_pin.get(), "27")
            app._nudge_bounce_ms(30)
            self.assertEqual(app.var_set_bounce.get(), "0.050")
            self.assertEqual(app.var_set_bounce_ms.get(), "50 ms")
            app._set_bounce_ms(0)
            self.assertEqual(app.var_set_bounce.get(), "0.000")
            self.assertEqual(app.var_set_bounce_ms.get(), "0 ms (Off)")
            app.on_reset_sensor_defaults()
            self.assertEqual(app.var_set_pin.get(), "17")
            self.assertEqual(app.var_set_bounce.get(), "0.020")
            self.assertEqual(app.var_set_bounce_ms.get(), "20 ms")

            # Change speed and verify
            app.controller.set_speed(35)
            app._drain_ui_queue()
            self.assertEqual(app.controller.config.speed, 35)

            # Test 10 / 20 / 30 shortcuts set target N without starting immediately
            for shortcut_n in (10, 20, 30):
                app.on_dispense_shortcut(shortcut_n)
                self.assertEqual(app.var_target_n.get(), shortcut_n)
                self.assertEqual(app.controller.config.target_pills, shortcut_n)
                self.assertFalse(app.controller.motor_running)
                self.assertFalse(app.controller.dispense_active)

            # Start dispensing via DISPENSE N PILLS button
            app.on_dispense_shortcut(10)
            app.on_dispense_n()
            deadline = time.time() + 1.0
            while not app.controller.motor_running and time.time() < deadline:
                time.sleep(0.01)
            self.assertTrue(app.controller.dispense_active)
            self.assertEqual(app.controller.target_pills, 10)
            app.controller.stop()

            # Dispense 2 pills via manual test pulses
            app.controller.dispense_n(2, reset_total=True)
            app.controller.trigger_test_pill()
            app.controller.trigger_test_pill()
            deadline = time.time() + 1.0
            while app.controller.motor_running and time.time() < deadline:
                time.sleep(0.01)
            app._drain_ui_queue()

            self.assertEqual(app.var_pill_count.get(), "2")
            self.assertFalse(app.controller.motor_running)

            # Reset count
            app.on_reset_count()
            app._drain_ui_queue()
            self.assertEqual(app.var_pill_count.get(), "0")
        finally:
            app._on_close()

    def test_settings_persist_across_reopen(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "dispenser_settings.json"
            init_cfg = DispenserConfig(simulation_mode=True)
            save_config(init_cfg, cfg_path)

            app1 = RpiDispenserApp(config_path=cfg_path, auto_connect=False)
            try:
                app1.withdraw()
                app1.var_set_port.set("/dev/ttyUSB1")
                app1.var_set_pin.set("27")
                app1._set_bounce_ms(50)
                app1.var_set_motor_id.set("3")
                app1.var_set_speed.set("65")
                app1.var_set_step_angle.set("90")
                app1.var_set_subdiv.set("16")
                app1.var_set_pull_up.set(False)
                app1.var_set_sim.set(True)
                app1.var_target_n.set(25)
                app1.on_apply_settings()
                time.sleep(0.05)
                app1._drain_ui_queue()
            finally:
                app1._on_close()

            loaded = load_config(cfg_path)
            self.assertEqual(loaded.motor_port, "/dev/ttyUSB1")
            self.assertEqual(loaded.sensor_pin, 27)
            self.assertAlmostEqual(loaded.bounce_time, 0.05)
            self.assertEqual(loaded.motor_id, 3)
            self.assertEqual(loaded.speed, 65)
            self.assertEqual(loaded.step_angle, 90)
            self.assertEqual(loaded.subdivision, 16)
            self.assertFalse(loaded.pull_up)
            self.assertTrue(loaded.simulation_mode)
            self.assertEqual(loaded.target_pills, 25)

            # Verify auto-save works even if settings are changed without clicking Apply
            app2 = RpiDispenserApp(config_path=cfg_path, auto_connect=False)
            try:
                app2.withdraw()
                self.assertEqual(app2.var_set_port.get(), "/dev/ttyUSB1")
                self.assertEqual(app2.var_set_pin.get(), "27")
                self.assertEqual(app2.var_set_bounce.get(), "0.050")
                self.assertEqual(app2.var_set_bounce_ms.get(), "50 ms")
                self.assertEqual(app2.var_set_motor_id.get(), "3")
                self.assertEqual(app2.var_set_speed.get(), "65")
                self.assertEqual(app2.var_speed.get(), 65)
                self.assertEqual(app2.var_set_step_angle.get(), "90")
                self.assertEqual(app2.var_set_subdiv.get(), "16")
                self.assertFalse(app2.var_set_pull_up.get())
                self.assertEqual(app2.var_target_n.get(), 25)

                # Change pin & speed without calling on_apply_settings()
                app2._nudge_pin(-5)
                app2.var_set_speed.set("42")
            finally:
                app2._on_close()

            reloaded = load_config(cfg_path)
            self.assertEqual(reloaded.sensor_pin, 22)
            self.assertEqual(reloaded.speed, 42)


if __name__ == "__main__":
    unittest.main()
