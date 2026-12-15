"""
ESP32-C3 Firmware Patcher & USB Flasher Utility
Patches the @@HARD_ID@@ slot inside a compiled ESP32-C3 .bin image,
recalculates the XOR checksum and SHA-256 digest, verifies image integrity,
and flashes the board via esptool over USB.
"""

import hashlib
import json
import os
import re
import shlex
import struct
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from typing import Callable, List, Optional, Tuple


ID_SLOT_TAG = b"@@HARD_ID@@\x00"


@dataclass
class FlashArtifactSet:
    """Resolved flash files and parameters parsed from a compiled Arduino bin folder."""
    bin_dir: str
    chip: str
    flash_mode: str
    flash_freq: str
    flash_size: str
    upload_speed: int
    fqbn: str
    segments: List[Tuple[str, str]]
    app_bin_path: str


@dataclass
class FlashResult:
    """Outcome of a USB firmware flash operation."""
    success: bool
    patched_id: int
    previous_id: Optional[int] = None
    mac_address: str = ""
    elapsed_s: float = 0.0
    error_msg: str = ""


def get_default_bin_dir() -> str:
    """Return the default compiled ESP32-C3 binFile directory in firmware/binFile."""
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    firmware_bin = os.path.join(project_root, "firmware", "binFile")
    candidate = os.path.join(firmware_bin, "esp32.esp32.adafruit_qtpy_esp32c3")
    if os.path.isdir(candidate):
        return candidate
    return firmware_bin


def load_flash_artifacts(bin_dir: str) -> FlashArtifactSet:
    """
    Parse flash_args and build.options.json in bin_dir to collect all binaries
    and flash parameters required for flashing.
    """
    if not bin_dir or not os.path.isdir(bin_dir):
        raise FileNotFoundError(f"Firmware directory not found: {bin_dir}")

    # Allow pointing at the parent binFile folder by descending into the board subfolder
    flash_args_path = os.path.join(bin_dir, "flash_args")
    if not os.path.isfile(flash_args_path):
        board_sub = os.path.join(bin_dir, "esp32.esp32.adafruit_qtpy_esp32c3")
        if os.path.isfile(os.path.join(board_sub, "flash_args")):
            bin_dir = board_sub
            flash_args_path = os.path.join(bin_dir, "flash_args")

    if not os.path.isfile(flash_args_path):
        raise FileNotFoundError(f"flash_args file not found in: {bin_dir}")

    with open(flash_args_path, "r", encoding="utf-8") as f:
        tokens = shlex.split(f.read())

    flash_mode = "dio"
    flash_freq = "80m"
    flash_size = "4MB"
    segments: List[Tuple[str, str]] = []

    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in ("--flash-mode", "--flash_mode") and i + 1 < len(tokens):
            flash_mode = tokens[i + 1]
            i += 2
        elif tok in ("--flash-freq", "--flash_freq") and i + 1 < len(tokens):
            flash_freq = tokens[i + 1]
            i += 2
        elif tok in ("--flash-size", "--flash_size") and i + 1 < len(tokens):
            flash_size = tokens[i + 1]
            i += 2
        elif tok.startswith("0x") and i + 1 < len(tokens):
            addr = tok
            rel_file = tokens[i + 1]
            full_path = os.path.join(bin_dir, rel_file)
            if not os.path.isfile(full_path):
                raise FileNotFoundError(f"Referenced binary not found: {full_path}")
            segments.append((addr, full_path))
            i += 2
        else:
            i += 1

    if not segments:
        raise ValueError(f"No flash address/binary pairs found in {flash_args_path}")

    # Identify the main application binary (prefer 0x10000, else largest .bin without bootloader/partitions/boot_app0)
    app_bin_path = ""
    for addr, path in segments:
        if addr.lower() == "0x10000":
            app_bin_path = path
            break
    if not app_bin_path:
        for _, path in segments:
            name = os.path.basename(path).lower()
            if "bootloader" not in name and "partitions" not in name and "boot_app0" not in name:
                app_bin_path = path
                break
    if not app_bin_path:
        app_bin_path = segments[-1][1]

    # Parse build.options.json for upload speed & board metadata
    upload_speed = 921600
    fqbn = "esp32:esp32:adafruit_qtpy_esp32c3"
    build_opts_path = os.path.join(bin_dir, "build.options.json")
    if os.path.isfile(build_opts_path):
        try:
            with open(build_opts_path, "r", encoding="utf-8") as f:
                opts = json.load(f)
            fqbn = opts.get("fqbn", fqbn)
            m_speed = re.search(r"UploadSpeed=(\d+)", fqbn)
            if m_speed:
                upload_speed = int(m_speed.group(1))
        except Exception:
            pass

    return FlashArtifactSet(
        bin_dir=bin_dir,
        chip="esp32c3",
        flash_mode=flash_mode,
        flash_freq=flash_freq,
        flash_size=flash_size,
        upload_speed=upload_speed,
        fqbn=fqbn,
        segments=segments,
        app_bin_path=app_bin_path,
    )


def patch_firmware_id(bin_path: str, new_id: int) -> Tuple[bytes, int, int]:
    """
    Read an ESP32-C3 application .bin, patch the uint16 ID_SLOT immediately
    following @@HARD_ID@@\\0 to new_id, and update the XOR checksum + SHA-256 digest.

    Does NOT modify bin_path on disk.
    Returns: (patched_bytes, previous_id, tag_offset)
    """
    if not (0 <= new_id <= 65535):
        raise ValueError(f"Hardware ID must be 0..65535, got {new_id}")

    with open(bin_path, "rb") as f:
        data = bytearray(f.read())

    if len(data) < 64:
        raise ValueError(f"Firmware binary is too small ({len(data)} bytes): {bin_path}")

    idx = data.find(ID_SLOT_TAG)
    if idx == -1:
        raise ValueError(f"Tag {ID_SLOT_TAG!r} not found in {bin_path}")

    second_idx = data.find(ID_SLOT_TAG, idx + len(ID_SLOT_TAG))
    if second_idx != -1:
        raise ValueError(f"Multiple {ID_SLOT_TAG!r} tags found in {bin_path}")

    id_offset = idx + len(ID_SLOT_TAG)
    if id_offset + 2 > len(data):
        raise ValueError("ID_SLOT extends past end of firmware binary")

    old_bytes = bytes(data[id_offset : id_offset + 2])
    old_id = struct.unpack("<H", old_bytes)[0]
    new_bytes = struct.pack("<H", new_id)
    data[id_offset : id_offset + 2] = new_bytes

    # ESP32 extended header byte 23 indicates whether a 32-byte SHA-256 digest is appended
    has_sha256 = (data[23] == 1) if len(data) > 23 else False
    if has_sha256:
        # Verify the original file had a valid SHA-256 footer before patching
        # (note: we already patched data[id_offset:id_offset+2], so check checksum byte at -33)
        checksum_idx = len(data) - 33
        data[checksum_idx] ^= old_bytes[0] ^ old_bytes[1] ^ new_bytes[0] ^ new_bytes[1]
        data[-32:] = hashlib.sha256(data[:-32]).digest()
    else:
        checksum_idx = len(data) - 1
        data[checksum_idx] ^= old_bytes[0] ^ old_bytes[1] ^ new_bytes[0] ^ new_bytes[1]

    return bytes(data), old_id, idx


def verify_esp32c3_image(bin_path: str) -> None:
    """Verify ESP32-C3 image header, XOR checksum, and SHA-256 digest using esptool."""
    import esptool.bin_image as bi

    img = bi.LoadFirmwareImage("esp32c3", bin_path)
    img.verify()


def _get_esptool_major_version() -> int:
    import esptool

    ver_str = getattr(esptool, "__version__", "5.0.0")
    try:
        return int(ver_str.split(".")[0])
    except (ValueError, IndexError):
        return 5


def build_esptool_flash_command(
    port: str,
    baud: int,
    artifacts: FlashArtifactSet,
    patched_app_path: str,
    esptool_major: Optional[int] = None,
) -> List[str]:
    """Build the python -m esptool command line matching the esptool major version."""
    major = esptool_major if esptool_major is not None else _get_esptool_major_version()
    if major >= 5:
        before_arg = "default-reset"
        after_arg = "hard-reset"
        write_cmd = "write-flash"
    else:
        before_arg = "default_reset"
        after_arg = "hard_reset"
        write_cmd = "write_flash"

    cmd = [
        sys.executable,
        "-m",
        "esptool",
        "--chip",
        artifacts.chip,
        "--port",
        port,
        "--baud",
        str(baud),
        "--before",
        before_arg,
        "--after",
        after_arg,
        write_cmd,
        "-z",
        "--flash-mode",
        artifacts.flash_mode,
        "--flash-freq",
        artifacts.flash_freq,
        "--flash-size",
        artifacts.flash_size,
    ]

    for addr, path in artifacts.segments:
        target = patched_app_path if os.path.abspath(path) == os.path.abspath(artifacts.app_bin_path) else path
        cmd.extend([addr, target])

    return cmd


def flash_board_with_patched_id(
    port: str,
    bin_dir: str,
    target_id: int = 696,
    baud: Optional[int] = None,
    log_callback: Optional[Callable[[str, str], None]] = None,
    stop_event: Optional[threading.Event] = None,
) -> FlashResult:
    """
    Patch the firmware image to target_id in a temporary file, verify its checksum/SHA-256,
    and flash all segments to the ESP32-C3 over USB using esptool.
    """
    t0 = time.perf_counter()

    def _log(msg: str, level: str = "INFO") -> None:
        if log_callback:
            log_callback(msg, level)

    try:
        artifacts = load_flash_artifacts(bin_dir)
    except Exception as ex:
        return FlashResult(
            success=False,
            patched_id=target_id,
            elapsed_s=time.perf_counter() - t0,
            error_msg=str(ex),
        )

    use_baud = baud if baud is not None else artifacts.upload_speed
    _log(
        f"Loaded firmware from {artifacts.bin_dir} (mode={artifacts.flash_mode}, "
        f"freq={artifacts.flash_freq}, size={artifacts.flash_size}, baud={use_baud})",
        "INFO",
    )

    try:
        patched_bytes, prev_id, tag_off = patch_firmware_id(artifacts.app_bin_path, target_id)
        _log(
            f"Patched ID_SLOT @ 0x{tag_off:x}: HARD_ID {prev_id} -> {target_id} "
            f"(checksum & SHA-256 updated)",
            "INFO",
        )
    except Exception as ex:
        return FlashResult(
            success=False,
            patched_id=target_id,
            elapsed_s=time.perf_counter() - t0,
            error_msg=f"Failed to patch firmware: {ex}",
        )

    # Simulated USB flash mode for offline / GUI testing
    if port.startswith("DEMO_USB_FLASH"):
        _log(f"[SIM] Simulating esptool flash to {port} (ID={target_id})...", "INFO")
        for pct in (25, 50, 75, 100):
            if stop_event and stop_event.is_set():
                return FlashResult(
                    success=False,
                    patched_id=target_id,
                    previous_id=prev_id,
                    elapsed_s=time.perf_counter() - t0,
                    error_msg="Flashing aborted by operator",
                )
            _log(f"[SIM] Writing at 0x00010000... ({pct} %)", "INFO")
            time.sleep(0.15)
        mac = "DE:AD:BE:EF:06:96"
        _log(f"[SIM] Hard resetting via RTS pin... MAC: {mac}", "PASS")
        return FlashResult(
            success=True,
            patched_id=target_id,
            previous_id=prev_id,
            mac_address=mac,
            elapsed_s=time.perf_counter() - t0,
        )

    tmp_fd, tmp_path = tempfile.mkstemp(prefix=f"dispenser_id{target_id}_", suffix=".bin")
    os.close(tmp_fd)
    proc: Optional[subprocess.Popen] = None
    mac_address = ""

    try:
        with open(tmp_path, "wb") as f:
            f.write(patched_bytes)

        try:
            verify_esp32c3_image(tmp_path)
            _log("Verified patched ESP32-C3 image checksum and SHA-256.", "INFO")
        except ImportError:
            return FlashResult(
                success=False,
                patched_id=target_id,
                previous_id=prev_id,
                elapsed_s=time.perf_counter() - t0,
                error_msg="esptool Python package is not installed. Run: pip install esptool",
            )
        except Exception as ex:
            return FlashResult(
                success=False,
                patched_id=target_id,
                previous_id=prev_id,
                elapsed_s=time.perf_counter() - t0,
                error_msg=f"Patched image verification failed: {ex}",
            )

        cmd = build_esptool_flash_command(port, use_baud, artifacts, tmp_path)
        _log(f"Running: {' '.join(cmd)}", "TX")

        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=creation_flags,
        )

        output_lines: List[str] = []
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            if stop_event and stop_event.is_set():
                proc.terminate()
                return FlashResult(
                    success=False,
                    patched_id=target_id,
                    previous_id=prev_id,
                    mac_address=mac_address,
                    elapsed_s=time.perf_counter() - t0,
                    error_msg="Flashing aborted by operator",
                )
            line = raw_line.strip()
            if not line:
                continue
            output_lines.append(line)
            m_mac = re.search(r"MAC:\s*([0-9a-fA-F:]{17})", line)
            if m_mac:
                mac_address = m_mac.group(1).upper()
            lvl = "ERROR" if ("error" in line.lower() or "failed" in line.lower()) else "INFO"
            _log(line, lvl)

        ret_code = proc.wait()
        elapsed = time.perf_counter() - t0
        if ret_code == 0:
            _log(f"USB Flash complete in {elapsed:.1f}s (ID={target_id})", "PASS")
            return FlashResult(
                success=True,
                patched_id=target_id,
                previous_id=prev_id,
                mac_address=mac_address,
                elapsed_s=elapsed,
            )

        tail = " | ".join(output_lines[-3:]) if output_lines else f"esptool exit code {ret_code}"
        _log(f"USB Flash failed (code {ret_code}): {tail}", "FAIL")
        return FlashResult(
            success=False,
            patched_id=target_id,
            previous_id=prev_id,
            mac_address=mac_address,
            elapsed_s=elapsed,
            error_msg=tail,
        )

    except Exception as ex:
        return FlashResult(
            success=False,
            patched_id=target_id,
            previous_id=prev_id,
            mac_address=mac_address,
            elapsed_s=time.perf_counter() - t0,
            error_msg=str(ex),
        )
    finally:
        if proc and proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass
