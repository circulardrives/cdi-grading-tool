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

"""
Circular Drive Initiative - Toolkit Classes

@language Python 3.12
@version  0.0.1
"""

from __future__ import annotations

# Modules
import json
import os
import re
import shlex
import shutil
import subprocess

# Date and Time
from datetime import datetime
from pathlib import Path

# Exceptions
from cdi_health.classes.exceptions import CommandException


def resolve_tool_path(tool_name: str, fallback: str | None = None) -> str:
    """
    Resolve an executable path from PATH, then common install locations.

    :param tool_name: Binary name (e.g. "nvme", "smartctl", "sudo")
    :param fallback: Path to return if discovery fails (defaults to tool_name)
    :return: Absolute path when found, otherwise fallback or bare tool name
    """
    path = shutil.which(tool_name)
    if path:
        return path

    for base in ("/usr/bin", "/usr/sbin", "/bin", "/sbin"):
        candidate = os.path.join(base, tool_name)
        if os.path.exists(candidate) and os.access(candidate, os.X_OK):
            return candidate

    try:
        result = subprocess.run(
            ["whereis", tool_name],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0:
            for candidate in result.stdout.strip().split()[1:]:
                if candidate.startswith("/") and "man" not in candidate.lower():
                    if os.path.exists(candidate) and os.access(candidate, os.X_OK):
                        return candidate
    except (subprocess.TimeoutExpired, OSError, FileNotFoundError):
        pass

    return fallback if fallback is not None else tool_name


# TEST UNIT READY outcomes (#128). "Unknown" means the TUR could not be run
# or interpreted (tool missing, timeout, permission error) and is a warning,
# not a fail-gate; only "Not Ready" is a genuine device response.
TUR_READY = "Ready"
TUR_NOT_READY = "Not Ready"
TUR_UNKNOWN = "Unknown"

# sg3_utils exit statuses (sg_lib.h SG_LIB_CAT_*) that carry a genuine device
# sense response meaning the unit is not ready: 2 = NOT READY sense key,
# 3 = MEDIUM ERROR / HARDWARE ERROR. Everything else (1 syntax / sudo failure,
# 15 device open failure, 33 transport timeout, 50+ OS errors, 97-99 other)
# is inconclusive.
TUR_DEVICE_NOT_READY_CODES = frozenset({2, 3})

# NVMe readiness is the kernel's view of the controller (#162). A SCSI TEST
# UNIT READY reaches an NVMe drive only through sg3_utils' SCSI-to-NVMe
# translation, which sends Get Features with a broadcast namespace ID. Some
# firmware rejects that: the drive looks Not Ready and every scan adds
# entries to its error log.
NVME_SYSFS_ROOT = Path("/sys/class/nvme")
_NVME_CONTROLLER_RE = re.compile(r"^nvme\d+")


def is_nvme_path(device_id: str) -> bool:
    """True for NVMe controller, namespace and partition device paths."""
    return "/dev/nvme" in device_id


def nvme_controller_name(device_id: str) -> str | None:
    """``/dev/nvme0``, ``/dev/nvme0n1`` and ``/dev/nvme0n1p2`` are all ``nvme0``."""
    match = _NVME_CONTROLLER_RE.match(Path(device_id).name)
    return match.group(0) if match else None


def nvme_readiness(device_id: str) -> str:
    """
    Readiness of an NVMe drive, from its controller state in sysfs (#162).

    ``live`` is Ready. ``dead`` means the kernel gave up on the controller
    (for example after a fatal controller status) and is Not Ready. A
    controller in a transitional state (``resetting``, ``connecting``,
    ``deleting``, ``new``), or a state that cannot be read at all, is
    Unknown: that is not evidence of a bad drive.

    :return: "Ready" | "Not Ready" | "Unknown"
    """
    controller = nvme_controller_name(device_id)
    if controller is None:
        return TUR_UNKNOWN
    try:
        state = (NVME_SYSFS_ROOT / controller / "state").read_text(encoding="utf-8").strip().lower()
    except (OSError, ValueError):
        return TUR_UNKNOWN
    if state == "live":
        return TUR_READY
    if state == "dead":
        return TUR_NOT_READY
    return TUR_UNKNOWN


class Command:
    """
    Command Class
    """

    # Default timeout for subprocesses; generous enough for slow spun-down HDDs
    # responding to smartctl --xall, but bounded so a wedged drive or bridge
    # cannot stall a scan thread forever.
    DEFAULT_TIMEOUT: int = 120

    def __init__(self, command: str = None, timeout: int | None = DEFAULT_TIMEOUT):
        """
        Constructor
        :param command: command string to run
        :param timeout: seconds before the subprocess is killed (None disables)
        """

        # Properties
        self.command = " ".join(command.split()) if command else None
        self.timeout = timeout
        self.arguments = None
        self.process = None
        self.process_id = None
        self.return_code = None
        self.output = None
        self.errors = None
        self.started = None
        self.finished = None
        self.duration = None

    def run(self):
        """
        Run
        :return:
        """

        # Try
        try:
            # Start Time
            start_time = datetime.now()

            # Build argv safely (supports quoted args)
            argv = shlex.split(self.command)
            if not argv:
                raise CommandException("Empty command")

            # If already running as root, drop leading sudo to avoid unnecessary
            # dependency on sudo binary and nested privilege escalation.
            if os.path.basename(argv[0]) == "sudo" and hasattr(os, "geteuid") and os.geteuid() == 0:
                argv = argv[1:]
                if not argv:
                    raise CommandException("Invalid command: sudo without target command")

            # Launch Process
            self.process = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )

            # Capture Args
            self.arguments = self.process.args

            # Capture Output
            try:
                self.output, self.errors = self.process.communicate(timeout=self.timeout)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.communicate()
                raise CommandException(f"Command timed out after {self.timeout}s: {self.command}")

            # Capture Return Code
            self.return_code = self.process.returncode

            # Capture Process ID
            self.process_id = self.process.pid

            # Finished Time
            finished_time = datetime.now()

            # Start Time
            self.started = start_time.strftime("%d/%m/%Y %H:%M:%S")

            # End Time
            self.finished = finished_time.strftime("%d/%m/%Y %H:%M:%S")

            # Capture Process Duration
            self.duration = str(finished_time - start_time)

        # If FileNotFoundError
        except FileNotFoundError:
            # Raise Command Exception
            raise CommandException("Command not found")

        # If Command Exception (e.g. timeout) - propagate unchanged
        except CommandException:
            raise

        # If Exception
        except Exception:
            # Raise Command Exception
            raise CommandException("An Error occurred while running the Command")

    def get_command(self):
        """
        Command Property
        :return:
        """

        return self.command

    def get_arguments(self):
        """
        Arguments Property
        :return:
        """

        return self.arguments

    def get_return_code(self):
        """
        Return Code Property
        :return:
        """

        return self.return_code

    def get_process_id(self):
        """
        Process ID Property
        :return:
        """

        return self.process_id

    def get_output(self):
        """
        Output Property
        :return:
        """

        return self.output

    def get_errors(self):
        """
        Errors Property
        :return:
        """

        return self.errors

    def execute(self):
        """
        Execute command and return (output, errors, return_code) tuple.
        Convenience method that runs the command and returns decoded output.
        :return: tuple of (output, errors, return_code)
        """
        # Run the command
        self.run()

        # Get output and decode if bytes
        output = self.get_output()
        if isinstance(output, bytes):
            output = output.decode("utf-8")
        output = output.strip()

        # Get errors and decode if bytes
        errors = self.get_errors()
        if isinstance(errors, bytes):
            errors = errors.decode("utf-8")
        errors = errors.strip() if errors else ""

        # Get return code
        return_code = self.get_return_code()

        return output, errors, return_code

    def get_duration(self):
        """
        Duration Property
        :return:
        """

        return self.duration

    def has_errors(self):
        """
        Has Errors Property
        :return:
        """

        # If Return Code is not 0
        if self.return_code != 0:
            return True

        return False


class SG3Utils:
    """
    SG3Utils Class
    """

    # TUR should answer in well under a second; keep a bounded timeout so a
    # wedged path cannot stall a scan thread for the full Command default.
    TUR_TIMEOUT: int = 30
    START_UNIT_TIMEOUT: int = 60

    # Tool paths are process-wide; cache so each Device does not re-run whereis.
    _path_cache: dict[str, str] = {}

    def __init__(self, device_id: str):
        """
        Constructor
        """

        # Get the full paths for sg3_utils binaries
        self.sg_map26_path = self.get_sg3utils_path("sg_map26")
        self.sg_turs_path = self.get_sg3utils_path("sg_turs")
        self.sg_start_path = self.get_sg3utils_path("sg_start")

        # Properties
        self.dut = device_id

    def get_sg3utils_path(self, tool_name: str) -> str:
        """
        Get the full path of sg3_utils tools.

        Searches in the following order:
        1. Class-level cache from a prior lookup
        2. PATH / standard paths / whereis via resolve_tool_path
        3. Returns tool name as fallback (will use from PATH at runtime)

        Args:
            tool_name: Name of the tool (e.g., "sg_map26", "sg_turs")

        Returns:
            Full path of the tool or tool name if not found
        """
        cached = SG3Utils._path_cache.get(tool_name)
        if cached:
            return cached

        path = resolve_tool_path(tool_name, fallback=tool_name)
        SG3Utils._path_cache[tool_name] = path
        return path

    def sg_map26(self) -> str | bool:
        """
        Map26 Command
        Returns the SCSI Generic ID for the Block Device
        :return str SCSI Generic ID | bool False for Failure:
        """

        # If it's an NVMe device, return as is
        if is_nvme_path(self.dut):
            return self.dut

        # Try
        try:
            # Set Command
            command = Command(f"sudo {self.sg_map26_path} {self.dut}")

            # Run Command
            command.run()

            # If Error
            if command.get_return_code() != 0:
                # Return
                return False

            # Return
            return command.get_output().strip().decode("utf-8")

        # If Command Exception
        except CommandException:
            # Return
            return False

    def _run_tur(self) -> str:
        """
        Run one TEST UNIT READY and classify the outcome.

        :return: "Ready", "Not Ready" (the device answered with a genuine
            NOT READY / MEDIUM-HARDWARE ERROR sense response) or "Unknown"
            (sg_turs missing, timed out, permission/sudo failure, device open
            failure or any other tool-side error — not evidence of a bad drive)
        """
        try:
            command = Command(f"sudo {self.sg_turs_path} -vvvv {self.dut}", timeout=self.TUR_TIMEOUT)
            command.run()
        except CommandException:
            # Tool missing (FileNotFoundError), subprocess timeout, or launch error
            return TUR_UNKNOWN

        return_code = command.get_return_code()
        if return_code == 0:
            return TUR_READY
        if return_code in TUR_DEVICE_NOT_READY_CODES:
            return TUR_NOT_READY
        return TUR_UNKNOWN

    def _start_unit(self) -> None:
        """
        Best-effort START STOP UNIT (start) so a spun-down / "initializing
        command required" SAS drive gets a fair second TUR. Failures ignored.
        """
        try:
            Command(f"sudo {self.sg_start_path} --start {self.dut}", timeout=self.START_UNIT_TIMEOUT).run()
        except CommandException:
            pass

    def test_unit_ready(self) -> str:
        """
        Test Unit Ready (#128).

        A genuine NOT READY response is retried once (after a best-effort
        START UNIT) before it is reported, because Not Ready is a Stage 1
        fail-gate (F-NO-RESPONSE). Tool-side errors are reported as
        "Unknown" so a missing sg3_utils install never fails a drive.

        NVMe drives are never sent a SCSI TUR (#162); their readiness is the
        controller state the kernel reports.

        :return: "Ready" | "Not Ready" | "Unknown"
        """
        if is_nvme_path(self.dut):
            return nvme_readiness(self.dut)

        state = self._run_tur()
        if state != TUR_NOT_READY:
            return state

        self._start_unit()
        retry = self._run_tur()
        if retry == TUR_READY:
            return retry
        # Only report Not Ready when the device itself answered NOT READY on
        # the final attempt; otherwise the outcome is inconclusive.
        return TUR_NOT_READY if retry == TUR_NOT_READY else TUR_UNKNOWN


# smartctl -d values we pass through (e.g. "sat", "nvme", "scsi", "sat,12").
# Anything else is rejected so a device type can never smuggle in extra args.
SMARTCTL_DEVICE_TYPE_RE = re.compile(r"(?:[a-z][a-z0-9_+,]*|(?:sat\+)?areca,[0-9]+/[0-9]+)")


class Smartctl:
    """
    Smartctl Class
    """

    def __init__(self, device_id: str = None, device_type: str | None = None):
        """
        Smartctl
        :param device_id:
        :param device_type: optional smartctl ``-d`` device type (e.g. "sat"
            for Synology DSM /dev/sataN disks); None lets smartctl autodetect
        """

        # Get the full path of smartctl
        self.smartctl_path = self.get_smartctl_path()

        # Set Device ID
        self.dut = device_id

        # Set Bit Mask Codes (used by get_all_as_json for hard-failure messages)
        self.bitmask_codes = {
            0: "Command line did not parse correctly",
            1: "Device open failed, or device did not return an IDENTIFY DEVICE structure",
            2: "S.M.A.R.T command failed, or there was a checksum error in the S.M.A.R.T data structure",
            3: "S.M.A.R.T Status returned 'DISK FAILING'",
            4: "S.M.A.R.T Status returned 'DISK OK' but found pre-fail attributes that have previously exceeded threshold",
            5: "S.M.A.R.T Status returned 'DISK OK' but found usage or pre-fail attributes have previously exceeded threshold in the past",
            6: "S.M.A.R.T Error Log contains 1 or more record of errors",
            7: "S.M.A.R.T Self-test Log contains 1 or more record of failed self-tests",
        }

        if device_type is not None and not SMARTCTL_DEVICE_TYPE_RE.fullmatch(device_type):
            raise ValueError(f"Invalid smartctl device type: {device_type!r}")
        self.device_type = device_type

        type_args = f" -d {device_type}" if device_type else ""
        self.get_all_device_information_command = f"sudo {self.smartctl_path}{type_args} --xall"

    def get_smartctl_path(self) -> str:
        """
        Get the full path of smartctl using PATH discovery.
        :return: Full path of smartctl
        """
        return resolve_tool_path("smartctl", fallback="smartctl")

    def get_all_as_json(self) -> dict:
        """
        Get All as JSON
        :return: dict of smartctl JSON output
        :raises CommandException: on hard smartctl failure or unparseable output
        """

        # Prepare Command String
        get_all_command = f"{self.get_all_device_information_command} {self.dut} --json=ov"

        # Prepare Command
        command = Command(get_all_command)

        # Run Command
        command.run()

        # Return Code
        return_code = command.get_return_code()

        # Bits 0 (command line did not parse) and 1 (device open failed) are hard
        # failures. Higher bits indicate a failing/failed disk but smartctl still
        # emits valid JSON, which is exactly what a grading scan needs to see.
        if return_code is not None and return_code & 0b11:
            messages = [message for bit, message in self.bitmask_codes.items() if return_code & (1 << bit)]
            errors = command.get_errors()
            if isinstance(errors, bytes):
                errors = errors.decode("utf-8", errors="replace")
            raise CommandException(
                f"smartctl failed for {self.dut} (return code {return_code}): "
                f"{'; '.join(messages) or 'unknown error'}"
                f"{f' | stderr: {errors.strip()[:200]}' if errors and errors.strip() else ''}"
            )

        # Decode Output
        output = command.get_output()
        if isinstance(output, bytes):
            output = output.decode("utf-8", errors="replace")
        output = (output or "").strip()

        # If Empty Output
        if not output:
            raise CommandException(f"smartctl returned empty output for {self.dut} (return code {return_code})")

        # Try Decode JSON
        try:
            # Return Smartctl Output as JSON
            return json.loads(output)

        # If JSON Decode Error
        except json.JSONDecodeError as exception:
            raise CommandException(f"Failed to parse smartctl JSON for {self.dut}: {exception}. Output: {output[:200]}")
