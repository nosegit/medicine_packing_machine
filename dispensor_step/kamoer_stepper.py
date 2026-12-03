"""Kamoer MODBUS-RTU stepper motor / peristaltic pump driver."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional

from modbus_rtu import ModbusError, ModbusExceptionResponse, ModbusRTUClient, ModbusTimeoutError

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class KamoerProfile:
    """Register map and scaling configuration for a Kamoer MODBUS device variant."""

    name: str
    default_slave_id: int
    default_baudrate: int

    # Coil addresses: either a single run/stop + direction coil, OR separate forward/reverse coils
    coil_run_stop: Optional[int] = None
    coil_direction: Optional[int] = None
    coil_forward_run: Optional[int] = None
    coil_reverse_run: Optional[int] = None
    coil_mode: Optional[int] = None
    coil_flash_save: Optional[int] = None
    coil_remote_enable: Optional[int] = None

    # Direction coil polarity (used when `coil_direction` is set)
    cw_coil_value: bool = False
    ccw_coil_value: bool = True

    # Speed setpoint register configuration
    reg_speed: Optional[int] = None
    speed_is_u32: bool = True
    speed_scale: float = 100.0  # e.g., 100.0 => 15.50 RPM = 1550
    speed_settle_s: float = 0.0

    # Optional position / revolutions / duration registers (M3-STP / BT series)
    reg_revolutions: Optional[int] = None
    revolutions_is_u32: bool = True
    revolutions_scale: float = 100.0
    reg_runtime_ms: Optional[int] = None

    # Optional stepper configuration registers
    reg_step_angle: Optional[int] = None
    reg_subdivision: Optional[int] = None
    reg_max_speed: Optional[int] = None
    reg_slave_id: Optional[int] = None
    config_settle_s: float = 0.0

    # Optional telemetry registers (read via FC 0x04 or 0x03)
    telemetry_use_input_regs: bool = True
    reg_fw_version: Optional[int] = None
    reg_hw_version: Optional[int] = None
    reg_error_code: Optional[int] = None
    reg_actual_speed: Optional[int] = None


# Built-in register profiles covering Kamoer's Modbus-RTU variants.
PROFILES: Dict[str, KamoerProfile] = {
    # Exact register/coil map verified in old/main_machine.py:
    #   FC 0x06 reg 0x0000 = stepAngle (e.g. 180 => 1.80 deg)
    #   FC 0x06 reg 0x0001 = subdivision (e.g. 32)
    #   FC 0x06 reg 0x0008 = speed (integer value, 0.3s settle)
    #   FC 0x05 coil 0x0004 = forward run (0xFF00) / stop (0x0000)
    #   FC 0x05 coil 0x0005 = reverse run (0xFF00) / stop (0x0000)
    "kamoer_step": KamoerProfile(
        name="kamoer_step",
        default_slave_id=1,
        default_baudrate=9600,
        coil_forward_run=0x0004,
        coil_reverse_run=0x0005,
        reg_step_angle=0x0000,
        reg_subdivision=0x0001,
        reg_speed=0x0008,
        speed_is_u32=False,
        speed_scale=1.0,
        speed_settle_s=0.3,
        config_settle_s=0.05,
    ),
    "m3_stp": KamoerProfile(
        name="m3_stp",
        default_slave_id=1,
        default_baudrate=9600,
        coil_run_stop=0x0001,
        coil_direction=0x0002,
        coil_mode=0x0003,
        coil_flash_save=0x0004,
        cw_coil_value=False,
        ccw_coil_value=True,
        reg_speed=0x4001,
        speed_is_u32=True,
        speed_scale=100.0,
        reg_revolutions=0x4003,
        revolutions_is_u32=True,
        revolutions_scale=100.0,
        reg_runtime_ms=0x4005,
        telemetry_use_input_regs=True,
        reg_fw_version=0x3001,
        reg_hw_version=0x3002,
        reg_error_code=0x3003,
        reg_actual_speed=0x3004,
    ),
    "4460_5": KamoerProfile(
        name="4460_5",
        default_slave_id=1,
        default_baudrate=9600,
        coil_run_stop=0x0001,
        coil_direction=0x0002,
        coil_flash_save=0x0003,
        cw_coil_value=False,
        ccw_coil_value=True,
        reg_speed=0x4007,  # Start/Target speed on 4460.5 (16-bit, RPM * 100)
        speed_is_u32=False,
        speed_scale=100.0,
        reg_subdivision=0x4003,
        reg_max_speed=0x4004,
        reg_slave_id=0x4001,
        telemetry_use_input_regs=True,
        reg_fw_version=0x3001,
        reg_hw_version=0x3002,
        reg_error_code=0x3003,
        reg_actual_speed=0x3004,
    ),
    "kcm_uip": KamoerProfile(
        name="kcm_uip",
        default_slave_id=0xC0,  # 192
        default_baudrate=9600,
        coil_run_stop=0x1001,
        coil_direction=0x1002,
        coil_flash_save=0x1003,
        coil_remote_enable=0x1004,
        cw_coil_value=True,
        ccw_coil_value=False,
        reg_speed=0x2001,
        speed_is_u32=False,
        speed_scale=10.0,  # 0.1 RPM resolution
    ),
}


def get_profile(name: str) -> KamoerProfile:
    """Lookup a built-in Kamoer register profile by name (case-insensitive)."""
    key = name.lower().strip()
    if key not in PROFILES:
        valid = ", ".join(sorted(PROFILES))
        raise ValueError(f"Unknown Kamoer profile '{name}'. Choose from: {valid}")
    return PROFILES[key]


class KamoerStepper:
    """High-level controller for a Kamoer stepper motor driver over RS485 Modbus-RTU."""

    def __init__(
        self,
        client: ModbusRTUClient,
        slave_id: Optional[int] = None,
        profile: str | KamoerProfile = "kamoer_step",
    ) -> None:
        self.client = client
        self.profile = get_profile(profile) if isinstance(profile, str) else profile
        self.slave_id = self.profile.default_slave_id if slave_id is None else slave_id
        self._remote_enabled = False
        self._cw = True

    def ensure_remote_enabled(self) -> None:
        """Enable RS485 remote control mode if required by the profile (e.g., 0x1004)."""
        if self.profile.coil_remote_enable is not None and not self._remote_enabled:
            self.enable_remote(True)

    def enable_remote(self, enabled: bool = True) -> None:
        """Write the RS485 remote-enable coil (if present on the active profile)."""
        if self.profile.coil_remote_enable is None:
            return
        self.client.write_single_coil(self.slave_id, self.profile.coil_remote_enable, enabled)
        self._remote_enabled = enabled

    def _uses_dual_run_coils(self) -> bool:
        return (
            self.profile.coil_forward_run is not None
            and self.profile.coil_reverse_run is not None
        )

    def set_direction(self, cw: bool = True) -> None:
        """Set motor rotation direction (`cw=True` for forward/CW, `cw=False` for reverse/CCW)."""
        self._cw = cw
        if self._uses_dual_run_coils():
            # Direction is selected by which run coil (forward vs reverse) is activated in start().
            return
        if self.profile.coil_direction is None:
            raise NotImplementedError(f"Profile '{self.profile.name}' defines no direction coil")
        self.ensure_remote_enabled()
        coil_val = self.profile.cw_coil_value if cw else self.profile.ccw_coil_value
        self.client.write_single_coil(self.slave_id, self.profile.coil_direction, coil_val)

    def set_mode(self, position_mode: bool = False) -> None:
        """Switch between speed mode (`False`) and ration/position mode (`True`) if supported."""
        if self.profile.coil_mode is None:
            raise NotImplementedError(f"Profile '{self.profile.name}' defines no mode coil")
        self.ensure_remote_enabled()
        self.client.write_single_coil(self.slave_id, self.profile.coil_mode, position_mode)

    def set_step_angle(self, step_angle: int = 180) -> None:
        """Set motor step angle register (e.g. `180` for 1.80 deg on `kamoer_step`)."""
        if self.profile.reg_step_angle is None:
            raise NotImplementedError(
                f"Profile '{self.profile.name}' defines no step-angle register"
            )
        if not 1 <= step_angle <= 0xFFFF:
            raise ValueError("step_angle must be in 1..65535")
        self.client.write_single_register(self.slave_id, self.profile.reg_step_angle, step_angle)
        if self.profile.config_settle_s > 0:
            time.sleep(self.profile.config_settle_s)

    def set_subdivision(self, microsteps: int) -> None:
        """Set stepper micro-stepping subdivision (e.g. 32 on `kamoer_step` / `4460_5`)."""
        if self.profile.reg_subdivision is None:
            raise NotImplementedError(
                f"Profile '{self.profile.name}' defines no subdivision register"
            )
        if not 1 <= microsteps <= 256:
            raise ValueError("microsteps must be between 1 and 256")
        self.client.write_single_register(self.slave_id, self.profile.reg_subdivision, microsteps)
        if self.profile.config_settle_s > 0:
            time.sleep(self.profile.config_settle_s)

    def set_speed(self, rpm: float) -> None:
        """Set target motor speed (RPM or speed units depending on profile scaling)."""
        if rpm < 0:
            raise ValueError("Speed must be >= 0; use set_direction(cw=False) to reverse.")
        if self.profile.reg_speed is None:
            raise NotImplementedError(f"Profile '{self.profile.name}' defines no speed register")
        self.ensure_remote_enabled()
        raw_speed = int(round(rpm * self.profile.speed_scale))
        if self.profile.speed_is_u32:
            self.client.write_u32(self.slave_id, self.profile.reg_speed, raw_speed)
        else:
            if raw_speed > 0xFFFF:
                raise ValueError(
                    f"Scaled speed {raw_speed} exceeds 16-bit register max (65535)"
                )
            self.client.write_single_register(self.slave_id, self.profile.reg_speed, raw_speed)
        if self.profile.speed_settle_s > 0:
            time.sleep(self.profile.speed_settle_s)

    def configure_motor(
        self,
        speed: float,
        step_angle: Optional[int] = None,
        subdivision: Optional[int] = None,
    ) -> None:
        """Apply step angle, subdivision, and speed parameters in sequence."""
        if step_angle is not None and self.profile.reg_step_angle is not None:
            self.set_step_angle(step_angle)
        if subdivision is not None and self.profile.reg_subdivision is not None:
            self.set_subdivision(subdivision)
        if self.profile.reg_speed is not None:
            self.set_speed(speed)

    def start(self, cw: Optional[bool] = None) -> None:
        """Start motor rotation in the selected (or previously set) direction."""
        if cw is not None:
            self.set_direction(cw=cw)

        self.ensure_remote_enabled()
        if self._uses_dual_run_coils():
            assert self.profile.coil_forward_run is not None
            assert self.profile.coil_reverse_run is not None
            if self._cw:
                self.client.write_single_coil(self.slave_id, self.profile.coil_reverse_run, False)
                self.client.write_single_coil(self.slave_id, self.profile.coil_forward_run, True)
            else:
                self.client.write_single_coil(self.slave_id, self.profile.coil_forward_run, False)
                self.client.write_single_coil(self.slave_id, self.profile.coil_reverse_run, True)
            return

        if self.profile.coil_run_stop is None:
            raise NotImplementedError(f"Profile '{self.profile.name}' defines no run/stop coil")
        self.client.write_single_coil(self.slave_id, self.profile.coil_run_stop, True)

    def stop(self) -> None:
        """Stop motor rotation (disables both forward and reverse coils if dual-coil)."""
        self.ensure_remote_enabled()
        if self._uses_dual_run_coils():
            assert self.profile.coil_forward_run is not None
            assert self.profile.coil_reverse_run is not None
            self.client.write_single_coil(self.slave_id, self.profile.coil_forward_run, False)
            self.client.write_single_coil(self.slave_id, self.profile.coil_reverse_run, False)
            return

        if self.profile.coil_run_stop is None:
            raise NotImplementedError(f"Profile '{self.profile.name}' defines no run/stop coil")
        self.client.write_single_coil(self.slave_id, self.profile.coil_run_stop, False)

    def run(
        self,
        rpm: float,
        cw: bool = True,
        step_angle: Optional[int] = None,
        subdivision: Optional[int] = None,
    ) -> None:
        """Configure direction, optional motor parameters, and speed, then start rotation."""
        if self.profile.coil_mode is not None:
            self.set_mode(position_mode=False)
        self.set_direction(cw=cw)
        self.configure_motor(speed=rpm, step_angle=step_angle, subdivision=subdivision)
        self.start()

    def run_for(
        self,
        rpm: float,
        duration_s: float,
        cw: bool = True,
        step_angle: Optional[int] = None,
        subdivision: Optional[int] = None,
    ) -> None:
        """Run the motor at `rpm` for `duration_s` seconds, stopping reliably on exit/Ctrl+C."""
        if duration_s <= 0:
            raise ValueError("duration_s must be > 0")
        self.run(rpm=rpm, cw=cw, step_angle=step_angle, subdivision=subdivision)
        try:
            time.sleep(duration_s)
        finally:
            try:
                self.stop()
            except Exception as exc:
                logger.error("Failed to send stop command during cleanup: %s", exc)

    def move_revolutions(self, rpm: float, revolutions: float, cw: bool = True) -> None:
        """Rotate a specific number of revolutions using ration mode if supported, else timed run."""
        if revolutions <= 0:
            raise ValueError("revolutions must be > 0")
        if rpm <= 0:
            raise ValueError("rpm must be > 0")

        if self.profile.reg_revolutions is not None and self.profile.coil_mode is not None:
            self.set_mode(position_mode=True)
            self.set_direction(cw=cw)
            self.set_speed(rpm)
            raw_rev = int(round(revolutions * self.profile.revolutions_scale))
            if self.profile.revolutions_is_u32:
                self.client.write_u32(self.slave_id, self.profile.reg_revolutions, raw_rev)
            else:
                self.client.write_single_register(
                    self.slave_id, self.profile.reg_revolutions, raw_rev
                )
            self.start()
            return

        # Timed fallback when profile has no dedicated revolution register
        duration_s = (revolutions / rpm) * 60.0
        self.run_for(rpm=rpm, duration_s=duration_s, cw=cw)

    def save_to_flash(self) -> None:
        """Persist current RAM configuration to device non-volatile flash memory."""
        if self.profile.coil_flash_save is None:
            raise NotImplementedError(f"Profile '{self.profile.name}' defines no flash-save coil")
        self.ensure_remote_enabled()
        self.client.write_single_coil(self.slave_id, self.profile.coil_flash_save, True)

    def change_slave_id(
        self,
        new_slave_id: int,
        register_addr: Optional[int] = None,
        save_to_flash: bool = False,
    ) -> int:
        """Program a new Modbus slave ID (1..247) into the motor's address register."""
        if not 1 <= new_slave_id <= 247:
            raise ValueError(f"new_slave_id must be in 1..247, got {new_slave_id}")
        target_reg = register_addr if register_addr is not None else self.profile.reg_slave_id
        if target_reg is None:
            raise ValueError(
                f"Profile '{self.profile.name}' has no default slave-ID register; "
                "specify register_addr explicitly."
            )
        self.ensure_remote_enabled()
        old_id = self.slave_id
        try:
            # Some drives switch address immediately and reply using new_slave_id.
            self.client.write_single_register(
                old_id,
                target_reg,
                new_slave_id,
                accepted_rx_slave_ids=(old_id, new_slave_id),
            )
        except ModbusTimeoutError:
            # If the drive applied the new ID without replying under old_id, verify via new_slave_id.
            if self.profile.config_settle_s > 0:
                time.sleep(self.profile.config_settle_s)
            verified = False
            try:
                val = self.client.read_holding_registers(new_slave_id, target_reg, 1)[0]
                verified = val == new_slave_id
            except ModbusExceptionResponse:
                verified = True
            except ModbusError:
                verified = False
            if not verified:
                raise

        if self.profile.config_settle_s > 0:
            time.sleep(self.profile.config_settle_s)
        self.slave_id = new_slave_id

        if save_to_flash and self.profile.coil_flash_save is not None:
            # Try saving under the new ID first, falling back to old ID if change needs reboot.
            try:
                self.client.write_single_coil(new_slave_id, self.profile.coil_flash_save, True)
            except ModbusTimeoutError:
                self.client.write_single_coil(old_id, self.profile.coil_flash_save, True)
        return target_reg

    def _read_telemetry_reg(self, address: int) -> int:
        if self.profile.telemetry_use_input_regs:
            try:
                return self.client.read_input_registers(self.slave_id, address, 1)[0]
            except ModbusExceptionResponse:
                return self.client.read_holding_registers(self.slave_id, address, 1)[0]
        return self.client.read_holding_registers(self.slave_id, address, 1)[0]

    def read_status(self) -> Dict[str, object]:
        """Read available coils and telemetry registers into a summary dictionary."""
        status: Dict[str, object] = {
            "slave_id": self.slave_id,
            "profile": self.profile.name,
        }
        if self._uses_dual_run_coils():
            assert self.profile.coil_forward_run is not None
            assert self.profile.coil_reverse_run is not None
            try:
                fwd = self.client.read_coils(self.slave_id, self.profile.coil_forward_run, 1)[0]
                rev = self.client.read_coils(self.slave_id, self.profile.coil_reverse_run, 1)[0]
                status["running"] = fwd or rev
                status["direction"] = "CW" if fwd else ("CCW" if rev else "STOPPED")
            except ModbusError as exc:
                status["running_error"] = str(exc)
        elif self.profile.coil_run_stop is not None:
            try:
                status["running"] = self.client.read_coils(
                    self.slave_id, self.profile.coil_run_stop, 1
                )[0]
            except ModbusError as exc:
                status["running_error"] = str(exc)

            if self.profile.coil_direction is not None:
                try:
                    dir_bit = self.client.read_coils(
                        self.slave_id, self.profile.coil_direction, 1
                    )[0]
                    status["direction"] = "CW" if dir_bit == self.profile.cw_coil_value else "CCW"
                except ModbusError as exc:
                    status["direction_error"] = str(exc)

        for key, addr in (
            ("fw_version_raw", self.profile.reg_fw_version),
            ("hw_version_raw", self.profile.reg_hw_version),
            ("error_code", self.profile.reg_error_code),
        ):
            if addr is not None:
                try:
                    status[key] = self._read_telemetry_reg(addr)
                except ModbusError as exc:
                    status[f"{key}_error"] = str(exc)

        if self.profile.reg_actual_speed is not None:
            try:
                raw_actual = self.client.read_u32(
                    self.slave_id,
                    self.profile.reg_actual_speed,
                    input_reg=self.profile.telemetry_use_input_regs,
                )
                status["actual_rpm"] = raw_actual / self.profile.speed_scale
            except ModbusError as exc:
                status["actual_rpm_error"] = str(exc)

        return status


def scan_modbus_bus(
    client: ModbusRTUClient,
    candidate_ids: Optional[Iterable[int]] = None,
    probe_register: int = 0x0000,
    use_input_reg: bool = False,
) -> List[int]:
    """Probe Modbus slave IDs and return any ID that answers (data or Modbus exception)."""
    if candidate_ids is None:
        seen = {1, 0xC0}
        ordered = [1, 0xC0] + [i for i in range(2, 248) if i not in seen]
    else:
        ordered = list(candidate_ids)

    found: List[int] = []
    for sid in ordered:
        try:
            if use_input_reg:
                client.read_input_registers(sid, probe_register, 1)
            else:
                client.read_holding_registers(sid, probe_register, 1)
            found.append(sid)
        except ModbusExceptionResponse:
            found.append(sid)
        except ModbusTimeoutError:
            continue
        except ModbusError:
            continue
    return found
