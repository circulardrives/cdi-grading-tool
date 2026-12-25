#
# Copyright (c) 2026 Circular Drive Initiative.
#
# This file is part of CDI Health.
# See https://github.com/circulardrives/cdi-grading-tool/ for further info.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#


"""Explicit whole-disk SMART tests using the same outcome contract as NVMe."""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from typing import Any

from cdi_health.classes.exceptions import CommandException
from cdi_health.classes.tools import Command, resolve_tool_path

SMART_DISK = re.compile(r"/dev/sd[a-z]+")
# Background/foreground short and extended test codes from SCSI LOG SENSE 10h.
_SCSI_TYPES = {1: 1, 2: 2, 5: 1, 6: 2}


def _field(value: Any) -> Any:
    return value.get("value") if isinstance(value, dict) else value


def decode_smart_log(data: dict) -> dict:
    """Convert ATA (high nibble) and SCSI result codes to the common API fields."""
    ata = data.get("ata_smart_data") or {}
    execution = ata.get("self_test", {}).get("status", {})
    progress = _field(execution)
    active = isinstance(progress, int) and progress >> 4 == 15
    remaining = execution.get("remaining_percent") if isinstance(execution, dict) else None
    log = data.get("ata_smart_self_test_log", {})
    section = log.get("extended") or log.get("standard") or {}
    rows = section.get("table") or []
    sas = not ata and not log
    if sas:
        rows = [data[f"scsi_self_test_{n}"] for n in range(20) if f"scsi_self_test_{n}" in data]
        if not rows:
            rows = data.get("scsi_self_test_log", {}).get("table", [])
    entries = []
    for n, row in enumerate(rows):
        code = _field(row.get("code" if sas else "type"))
        test = _SCSI_TYPES.get(code) if sas else (code & 127 if isinstance(code, int) else None)
        raw = _field(row.get("result" if sas else "status"))
        if not isinstance(raw, int):
            continue
        result = raw if sas else raw >> 4
        if result == 15 or row.get("self_test_in_progress"):
            active |= n == 0
            continue
        if test not in (1, 2):
            continue
        if result == 0:
            status, label = 0, "Completed without error"
        elif result in (1, 2):
            status, label = 1, "Aborted or interrupted"
        elif 3 <= result <= 7 or (not sas and result == 8):
            status, label = 7, "Failed"
        else:
            status, label = None, "Unknown"
        entries.append(
            dict(
                result=status,
                result_string=label,
                type=test,
                type_string="Short" if test == 1 else "Extended",
                power_on_hours=row.get(
                    "lifetime_hours",
                    (row.get("power_on_time") or {}).get("hours", row.get("accumulated_power_on_hours")),
                ),
            )
        )
    return {
        "entries": entries,
        "in_progress": active,
        "status": "In progress" if active else "Idle",
        "percent": 100 - remaining if active and isinstance(remaining, int) and 0 <= remaining <= 100 else None,
        "current_self_test_operation": {"value": int(active), "string": "Running" if active else "Idle"},
    }


class SmartSelfTest:
    def __init__(self, device: str):
        if not SMART_DISK.fullmatch(device):
            raise ValueError("Expected a whole /dev/sdX disk")
        self.device_path = device
        self.tool = shlex.quote(resolve_tool_path("smartctl", fallback="smartctl"))

    def _command(self, args: str) -> Command:
        cmd = Command(f"sudo {self.tool} {args} {self.device_path}", timeout=30)
        cmd.run()
        # Health/log bits (3..7) must not mask successful commands on a failing disk.
        if cmd.return_code is None or cmd.return_code < 0 or cmd.return_code & 7:
            raise CommandException(f"smartctl failed on {self.device_path} (status {cmd.return_code})")
        cmd.return_code = 0
        return cmd

    def _read(self) -> dict:
        cmd = self._command("-j -i -c -l selftest")
        try:
            data = json.loads(cmd.output or b"")
        except ValueError as exc:
            raise CommandException("Invalid SMART JSON") from exc
        if isinstance(data, dict) and data.get("device", {}).get("protocol") == "SCSI":
            # A successful LOG SENSE call may return no rows on a new SAS drive.
            data.setdefault("scsi_self_test_supported", True)
        if not isinstance(data, dict) or not any(
            key in data
            for key in (
                "ata_smart_self_test_log",
                "scsi_self_test_log",
                "scsi_self_test_0",
                "ata_smart_data",
                "scsi_self_test_supported",
            )
        ):
            raise CommandException("No SMART test status available")
        return data

    def is_supported(self) -> bool:
        data = self._read()
        flags = data.get("ata_smart_data", {}).get("capabilities", {})
        return bool(
            flags.get("self_tests_supported", "ata_smart_self_test_log" in data)
            or data.get("scsi_self_test_supported")
            or "scsi_self_test_0" in data
            or "scsi_self_test_log" in data
        )

    def get_results(self) -> dict:
        return decode_smart_log(self._read())

    def get_current_status(self) -> dict:
        return self.get_results()

    def _start(self, kind: str) -> Command:
        if self.get_current_status()["in_progress"]:
            raise CommandException("A SMART self-test is already running")
        return self._command("-t " + kind)

    def execute_short(self) -> Command:
        return self._start("short")

    def execute_extended(self) -> Command:
        return self._start("long")

    def abort(self) -> Command:
        return self._command("-X")

    def get_last_test_date(self) -> None:
        # SMART records power-on hours, not wall-clock timestamps.
        return None

    @staticmethod
    def discover() -> list[str]:
        return sorted(
            str(p)
            for p in Path("/dev").glob("sd*")
            if SMART_DISK.fullmatch(str(p)) and p.is_block_device() and not p.is_symlink()
        )
