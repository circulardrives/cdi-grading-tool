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
CDI Health CLI - Command Line Interface

Main entry point for the CDI Health Scanner tool.
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from datetime import datetime
from typing import TYPE_CHECKING

from cdi_health.classes.colors import Colors
from cdi_health.classes.formatter import get_formatter
from cdi_health.logger import get_logger, setup_logging

if TYPE_CHECKING:
    from argparse import Namespace

logger = get_logger(__name__)


# Version - try to get from package metadata, fallback to _version
try:
    from importlib.metadata import PackageNotFoundError, version

    try:
        __version__ = version("cdi_health")
    except PackageNotFoundError:
        # Fallback to _version if package not installed (development mode)
        try:
            from cdi_health._version import __version__
        except ImportError:
            __version__ = "dev"
except ImportError:
    # Python < 3.8 fallback
    try:
        import pkg_resources

        __version__ = pkg_resources.get_distribution("cdi_health").version
    except Exception:
        try:
            from cdi_health._version import __version__
        except ImportError:
            __version__ = "dev"


# Required tools for real device scanning
REQUIRED_TOOLS = {
    "nvme": ["nvme", "smartctl"],  # NVMe requires both nvme and smartctl
    "ata": ["smartctl"],
    "scsi": ["sg_map26", "sg_turs"],
}

# Default required tools (always checked)
DEFAULT_REQUIRED_TOOLS = ["nvme", "smartctl"]


def check_prerequisites(ignore_ata=False, ignore_nvme=False, ignore_scsi=False) -> list[str]:
    """Check for required tools and return list of missing ones based on device types."""
    missing = []

    # Always check default required tools (nvme and smartctl)
    for tool in DEFAULT_REQUIRED_TOOLS:
        if not shutil.which(tool):
            missing.append(tool)

    # Check NVMe-specific tools if not ignoring NVMe (already checked above, but keep for clarity)
    if not ignore_nvme:
        for tool in REQUIRED_TOOLS["nvme"]:
            if tool not in DEFAULT_REQUIRED_TOOLS and not shutil.which(tool):
                missing.append(tool)

    # Check ATA tools if not ignoring ATA (smartctl is already checked above)
    if not ignore_ata:
        for tool in REQUIRED_TOOLS["ata"]:
            if tool not in DEFAULT_REQUIRED_TOOLS and not shutil.which(tool):
                missing.append(tool)

    # Check SCSI tools if not ignoring SCSI
    if not ignore_scsi:
        for tool in REQUIRED_TOOLS["scsi"]:
            if tool not in DEFAULT_REQUIRED_TOOLS and not shutil.which(tool):
                missing.append(tool)

    return missing


def load_threshold_config(config_path: str | None, grading_profile: str | None = None) -> None:
    """
    Load threshold configuration.

    Uses the explicit --config path when given, otherwise falls back to the
    packaged thresholds.yaml so the shipped defaults are actually applied.

    Optional ``grading_profile`` (from ``--grading-profile``) overrides
    ``grading.profile`` after the YAML is loaded (#115 / #125).
    """
    from cdi_health.classes.config import configure_thresholds, get_config, get_default_config_path

    if config_path:
        configure_thresholds(config_path)
        logger.info("Loaded configuration from: %s", config_path)
    else:
        default_path = get_default_config_path()
        if default_path:
            configure_thresholds(default_path)
            logger.debug("Loaded default configuration from: %s", default_path)

    if grading_profile:
        applied = get_config().set_grading_profile(grading_profile)
        logger.info("Grading profile: %s", applied)


def scan_devices_real(ignore_ata=False, ignore_nvme=False, ignore_scsi=False) -> list[dict]:
    """Scan real devices."""
    from cdi_health.classes.devices import Devices

    devices = Devices(
        ignore_ata=ignore_ata,
        ignore_nvme=ignore_nvme,
        ignore_scsi=ignore_scsi,
    )

    # Surface drives that could not be opened or analysed so they are not
    # silently missing from results (the worst failure mode on a grading bench).
    if devices.failures:
        logger.warning("%d device(s) could not be analysed:", len(devices.failures))
        for failure in devices.failures:
            name = failure.get("name", "<unknown>")
            error = failure.get("error") or failure.get("open_error") or "unknown error"
            logger.warning("  %s: %s", name, error)

    return devices.devices


def scan_devices_mock(mock_path: str, ignore_ata=False, ignore_nvme=False, ignore_scsi=False) -> list[dict]:
    """Scan mock devices from directory."""
    from cdi_health.classes.mock import MockDevices

    devices = MockDevices(
        mock_data_path=mock_path,
        ignore_ata=ignore_ata,
        ignore_nvme=ignore_nvme,
        ignore_scsi=ignore_scsi,
    )
    return devices.devices


def scan_single_mock(mock_file: str) -> list[dict]:
    """Scan single mock device from file."""
    from cdi_health.classes.mock import create_mock_device

    device = create_mock_device(json_file=mock_file)
    return [device.to_dict(pop=True)]


_NVME_CONTROLLER_RE = re.compile(r"/dev/nvme\d+")
_NVME_NAMESPACE_RE = re.compile(r"/dev/nvme\d+n\d+")
_NVME_NAMESPACE_SUFFIX_RE = re.compile(r"n\d+(p\d+)?")
_NVME_PARTITION_SUFFIX_RE = re.compile(r"p\d+")


def _filter_devices_by_path(devices: list[dict], path: str) -> list[dict]:
    """Keep devices whose ``dut`` matches *path* (exact, or NVMe controller vs namespace)."""
    path = path.strip()
    if not path:
        return devices
    out: list[dict] = []
    for d in devices:
        dut = (d.get("dut") or "").strip()
        if not dut:
            continue
        if dut == path:
            out.append(d)
            continue
        if "/nvme" not in dut:
            continue
        # e.g. dut=/dev/nvme0 and path=/dev/nvme0n1, or the reverse. A
        # controller matches a namespace (or its partition) and a namespace
        # matches its partition: /dev/nvme1 is not /dev/nvme12, and
        # /dev/nvme1 (a controller) does not match /dev/nvme1p1.
        if not (path.startswith(dut) or dut.startswith(path)):
            continue
        base, longer = (dut, path) if len(dut) < len(path) else (path, dut)
        suffix = longer[len(base) :]
        if (_NVME_CONTROLLER_RE.fullmatch(base) and _NVME_NAMESPACE_SUFFIX_RE.fullmatch(suffix)) or (
            _NVME_NAMESPACE_RE.fullmatch(base) and _NVME_PARTITION_SUFFIX_RE.fullmatch(suffix)
        ):
            out.append(d)
    return out


def cmd_scan(args: Namespace) -> int:
    """
    Execute scan command.

    Args:
        args: Parsed command-line arguments

    Returns:
        Exit code (0 for success, non-zero for error)
    """
    # Setup logging
    setup_logging(verbose=args.verbose, no_color=args.no_color)

    # Auto-detect color support unless explicitly set
    if args.no_color:
        Colors.disable()
    else:
        Colors.auto_detect()

    # Determine if using mock mode
    mock_mode = args.mock_data is not None or args.mock_file is not None

    # Check prerequisites for real device scanning
    if not mock_mode:
        missing = check_prerequisites(
            ignore_ata=args.ignore_ata,
            ignore_nvme=args.ignore_nvme,
            ignore_scsi=args.ignore_scsi,
        )
        if missing:
            logger.error("Required tools not found: %s", ", ".join(missing))
            logger.info("Please install them before scanning real devices.")
            return 1

    # Load configuration (custom via --config, or packaged defaults)
    load_threshold_config(args.config, grading_profile=getattr(args, "grading_profile", None))

    # Scan devices
    try:
        if args.mock_file:
            logger.debug("Loading mock device from: %s", args.mock_file)
            devices = scan_single_mock(args.mock_file)
            logger.info("Loaded mock device from: %s", args.mock_file)
        elif args.mock_data:
            logger.debug("Loading mock devices from: %s", args.mock_data)
            devices = scan_devices_mock(
                args.mock_data,
                ignore_ata=args.ignore_ata,
                ignore_nvme=args.ignore_nvme,
                ignore_scsi=args.ignore_scsi,
            )
            logger.info("Loaded %d mock devices from: %s", len(devices), args.mock_data)
        else:
            devices = scan_devices_real(
                ignore_ata=args.ignore_ata,
                ignore_nvme=args.ignore_nvme,
                ignore_scsi=args.ignore_scsi,
            )
            if args.verbose:
                print(f"Scanned {len(devices)} devices")
    except Exception as e:
        print(f"Error scanning devices: {e}", file=sys.stderr)
        return 1

    if not devices:
        print("No devices found.")
        return 0

    if getattr(args, "device", None):
        devices = _filter_devices_by_path(devices, args.device)
        if not devices:
            print(f"No scanned device matched --device {args.device!r}.", file=sys.stderr)
            return 1

    # Format output
    try:
        if getattr(args, "explain", False) and args.output == "table":
            from cdi_health.classes.explain import ExplainFormatter

            formatter = ExplainFormatter()
        elif args.output == "table":
            formatter = get_formatter(args.output, detailed=args.details)
        else:
            # JSON/YAML always include explainability fields; --explain is a no-op hint.
            formatter = get_formatter(args.output)
        output = formatter.format(devices)
        print(output)
    except ValueError as e:
        logger.error("Formatting error: %s", e)
        return 1

    return 0


def cmd_validate(args: Namespace) -> int:
    """
    Validate scan output schema/consistency via validate_devices_output().

    Supports the same --mock-data / --mock-file scanning path as ``scan``.
    Exits non-zero when any device has validation errors.

    Args:
        args: Parsed command-line arguments

    Returns:
        Exit code (0 for success, 1 on validation or scan errors)
    """
    from cdi_health.classes.validation import validate_devices_output

    setup_logging(verbose=args.verbose, no_color=args.no_color)

    if args.no_color:
        Colors.disable()
    else:
        Colors.auto_detect()

    mock_mode = args.mock_data is not None or args.mock_file is not None

    if not mock_mode:
        missing = check_prerequisites(
            ignore_ata=args.ignore_ata,
            ignore_nvme=args.ignore_nvme,
            ignore_scsi=args.ignore_scsi,
        )
        if missing:
            logger.error("Required tools not found: %s", ", ".join(missing))
            logger.info("Please install them before scanning real devices.")
            return 1

    load_threshold_config(args.config, grading_profile=getattr(args, "grading_profile", None))

    try:
        if args.mock_file:
            devices = scan_single_mock(args.mock_file)
        elif args.mock_data:
            devices = scan_devices_mock(
                args.mock_data,
                ignore_ata=args.ignore_ata,
                ignore_nvme=args.ignore_nvme,
                ignore_scsi=args.ignore_scsi,
            )
        else:
            devices = scan_devices_real(
                ignore_ata=args.ignore_ata,
                ignore_nvme=args.ignore_nvme,
                ignore_scsi=args.ignore_scsi,
            )
    except Exception as e:
        print(f"Error scanning devices: {e}", file=sys.stderr)
        return 1

    if not devices:
        print("No devices found.")
        return 0

    results = validate_devices_output(devices)
    error_count = 0
    warning_count = 0

    for result in results:
        warning_count += len(result.warnings)
        if result.errors:
            error_count += len(result.errors)
            dut = result.device_id or "unknown"
            print(f"{dut}: {len(result.errors)} error(s)", file=sys.stderr)
            for issue in result.errors:
                print(f"  ERROR [{issue.field}] {issue.message}", file=sys.stderr)
            if args.verbose:
                for issue in result.warnings:
                    print(f"  WARN  [{issue.field}] {issue.message}", file=sys.stderr)
        elif args.verbose:
            for issue in result.warnings:
                print(f"{result.device_id}: WARN [{issue.field}] {issue.message}")

    print(f"Validated {len(devices)} device(s): {error_count} error(s), {warning_count} warning(s)")
    return 1 if error_count else 0


def cmd_report(args: Namespace) -> int:
    """
    Execute report command.

    Args:
        args: Parsed command-line arguments

    Returns:
        Exit code (0 for success, non-zero for error)
    """
    # Setup logging
    setup_logging(verbose=args.verbose, no_color=args.no_color)

    # Determine if using mock mode
    mock_mode = args.mock_data is not None or args.mock_file is not None

    # Check prerequisites for real device scanning
    if not mock_mode:
        missing = check_prerequisites(
            ignore_ata=args.ignore_ata,
            ignore_nvme=args.ignore_nvme,
            ignore_scsi=args.ignore_scsi,
        )
        if missing:
            logger.error("Required tools not found: %s", ", ".join(missing))
            return 1

    # Load configuration (custom via --config, or packaged defaults)
    load_threshold_config(args.config, grading_profile=getattr(args, "grading_profile", None))

    # Scan devices
    try:
        if args.mock_file:
            devices = scan_single_mock(args.mock_file)
        elif args.mock_data:
            devices = scan_devices_mock(
                args.mock_data,
                ignore_ata=args.ignore_ata,
                ignore_nvme=args.ignore_nvme,
                ignore_scsi=args.ignore_scsi,
            )
        else:
            devices = scan_devices_real(
                ignore_ata=args.ignore_ata,
                ignore_nvme=args.ignore_nvme,
                ignore_scsi=args.ignore_scsi,
            )
    except Exception as e:
        print(f"Error scanning devices: {e}", file=sys.stderr)
        return 1

    if not devices:
        print("No devices found.")
        return 0

    # Generate report
    from cdi_health.classes.reporter import ReportGenerator

    reporter = ReportGenerator()

    # Determine output file
    if args.output_file:
        output_path = args.output_file
    else:
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        ext = {"html": "html", "pdf": "pdf", "csv": "csv"}[args.format]
        output_path = f"cdi-report-{timestamp}.{ext}"

    try:
        if args.format == "html":
            reporter.generate_html(devices, output_path)
        elif args.format == "csv":
            reporter.generate_csv(devices, output_path)
        else:
            reporter.generate_pdf(devices, output_path)

        logger.info("Report generated: %s", output_path)
    except Exception as e:
        logger.error("Error generating report: %s", e, exc_info=args.verbose)
        return 1

    return 0


def cmd_selftest(args: Namespace) -> int:
    """
    Execute self-test command.

    Args:
        args: Parsed command-line arguments

    Returns:
        Exit code (0 for success, non-zero for error)
    """
    # Setup logging
    setup_logging(verbose=args.verbose, no_color=args.no_color)

    # Without a device these fell through to "start a test on every drive".
    if (getattr(args, "abort", False) or getattr(args, "status", False)) and not args.device:
        flag = "--abort" if getattr(args, "abort", False) else "--status"
        print(f"selftest {flag} needs --device (for example: --device /dev/nvme0).", file=sys.stderr)
        return 2

    import time

    from cdi_health.classes.devices import Device
    from cdi_health.classes.exceptions import CommandException
    from cdi_health.classes.nvme_selftest import (
        CODE_EXTENDED,
        CODE_SHORT,
        NVMeSelfTest,
        classify_result,
        find_new_entry,
    )
    from cdi_health.classes.selftest_formatter import format_selftest_summary

    def _apply_entry_outcome(result: dict, entry: dict) -> None:
        """Set test_passed / test_failed / test_aborted from a decoded log entry."""
        outcome = classify_result(entry.get("result"))
        result["test_passed"] = outcome == "passed"
        result["test_failed"] = outcome == "failed"
        result["test_aborted"] = outcome == "aborted"
        if outcome == "unknown":
            result["test_result_unknown"] = True
            result["test_error"] = f"Unrecognised self-test result: {entry.get('result_string', 'Unknown')}"

    def _wait_for_new_entry(handler, baseline, expected_code, attempts: int = 3) -> dict | None:
        """Poll Log Page 06h briefly for the entry of the test that just finished."""
        for attempt in range(attempts):
            time.sleep(1 + attempt)  # log page may lag the operation field
            try:
                entries = handler.get_results().get("entries", [])
            except Exception as exc:
                logger.debug("Could not read self-test log: %s", exc)
                continue
            entry = find_new_entry(baseline, entries, expected_code)
            if entry is not None:
                return entry
        return None

    # If device specified, handle single device operations
    if args.device:
        device_path = args.device

        # Check if device is NVMe
        if not device_path.startswith("/dev/nvme"):
            logger.error("Self-test currently only supports NVMe devices")
            logger.error("Device %s is not an NVMe device", device_path)
            return 1

        try:
            selftest = NVMeSelfTest(device_path)

            # Check support
            if not selftest.is_supported():
                logger.error("Device %s does not support self-test", device_path)
                return 1

            # Handle status request
            if args.status:
                status = selftest.get_current_status()
                print(f"Self-Test Status for {device_path}:")
                print(f"  Current Operation: {status['status']}")
                print(f"  In Progress: {status['in_progress']}")

                entries = status.get("entries", [])
                if entries:
                    print(f"\nSelf-Test History ({len(entries)} entries):")
                    for i, entry in enumerate(entries[:10], 1):  # Show last 10
                        print(f"  {i}. {entry.get('type_string', 'Unknown')} - {entry.get('result_string', 'Unknown')}")
                else:
                    print("  No self-tests logged.")

                if entries:
                    last_poh = entries[0].get("power_on_hours")
                    hours_since = selftest.hours_since_last_test()
                    if hours_since is not None:
                        print(
                            f"\nLast Test: at {last_poh} power-on hours "
                            f"({hours_since} power-on hours / ~{hours_since // 24} days ago)"
                        )
                    elif last_poh is not None:
                        print(f"\nLast Test: at {last_poh} power-on hours")
                else:
                    print("\nNo previous self-tests found.")

                failed = selftest.get_failed_tests()
                if failed:
                    logger.warning("%d failed self-test(s) found in last 90 days", len(failed))

                return 0

            # Handle abort request
            if args.abort:
                logger.info("Aborting self-test on %s", device_path)
                cmd = selftest.abort()
                if cmd.return_code == 0:
                    logger.info("Self-test aborted successfully")
                    return 0
                else:
                    error_msg = cmd.errors.decode("utf-8") if cmd.errors else "Unknown error"
                    logger.error("Error aborting self-test: %s", error_msg)
                    return 1

            # Execute self-test
            test_type = args.type
            logger.info("Starting %s self-test on %s", test_type, device_path)
            logger.info("Note: Extended tests may take several hours to complete")

            # Snapshot the log so the finished test's entry can be identified later
            baseline = None
            if args.wait:
                try:
                    baseline = selftest.get_results().get("entries", [])
                except Exception as exc:
                    logger.debug("Could not read self-test log baseline: %s", exc)

            expected_code = CODE_SHORT if test_type == "short" else CODE_EXTENDED
            if test_type == "short":
                cmd = selftest.execute_short()
            else:
                cmd = selftest.execute_extended()

            if cmd.return_code == 0:
                logger.info("%s self-test started successfully", test_type.capitalize())
                if args.wait:
                    logger.info("Waiting for self-test to complete...")
                    logger.info("This may take a long time for extended tests")
                    # Poll for completion
                    while True:
                        time.sleep(30)  # Check every 30 seconds
                        status = selftest.get_current_status()
                        if not status["in_progress"]:
                            logger.info("Self-test no longer running")
                            entry = _wait_for_new_entry(selftest, baseline, expected_code)
                            if entry is None:
                                logger.error("Self-test result unknown: no new entry for this test in Log Page 06h")
                                return 1
                            outcome = classify_result(entry.get("result"))
                            label = entry.get("result_string", "Unknown")
                            if outcome == "passed":
                                logger.info("Self-test passed")
                                return 0
                            if outcome == "aborted":
                                logger.warning("Self-test aborted: %s", label)
                                return 1
                            if outcome == "unknown":
                                logger.error("Self-test result unrecognised: %s", label)
                                return 1
                            if entry.get("segment"):
                                label = f"{label} (segment {entry['segment']})"
                            logger.error("Self-test failed: %s", label)
                            return 1
                else:
                    logger.info("Use 'cdi-health selftest --device %s --status' to check progress", device_path)
                return 0
            else:
                error_msg = cmd.errors.decode("utf-8") if cmd.errors else "Unknown error"
                logger.error("Error starting self-test: %s", error_msg)
                return 1

        except CommandException as e:
            logger.error("Command error: %s", e)
            return 1
        except Exception as e:
            logger.error("Unexpected error: %s", e, exc_info=args.verbose)
            return 1

    # No device specified - scan all NVMe devices and run tests
    try:
        # Find all NVMe devices that support self-test
        logger.debug("Scanning for NVMe devices...")

        supported_devices = NVMeSelfTest.find_supported_devices()

        if not supported_devices:
            logger.warning("No NVMe devices found")
            return 0

        # Filter to only supported devices
        testable_devices = [d for d in supported_devices if d["supported"]]

        if not testable_devices:
            logger.warning("No NVMe devices found that support self-test")
            logger.info("Devices found:")
            for dev in supported_devices:
                logger.info("  %s: Self-test not supported", dev["device"])
            return 0

        logger.info("Found %d device(s) that support self-test:", len(testable_devices))
        for dev in testable_devices:
            logger.info("  %s", dev["device"])

        # Get device information for summary
        results = []
        test_type = args.type

        # First, check all devices for existing test status/results
        devices_with_tests = []
        devices_without_tests = []
        # Log Page 06h entries captured before any test we wait on, per device,
        # plus the Self-test Code expected for that test (None = unknown).
        baselines: dict[str, list | None] = {}
        expected_codes: dict[str, int | None] = {}

        for dev_info in testable_devices:
            device_path = dev_info["device"]
            handler = dev_info["handler"]

            # Get device model and serial info
            model = "Unknown"
            serial = "Unknown"
            try:
                # Try to get model and serial from nvme id-ctrl (try with sudo first)
                import subprocess

                for use_sudo in [True, False]:
                    sudo_prefix = ["sudo"] if use_sudo else []
                    id_ctrl = subprocess.run(
                        sudo_prefix + ["nvme", "id-ctrl", device_path, "-o", "json"],
                        capture_output=True,
                        text=True,
                        timeout=5,
                    )
                    if id_ctrl.returncode == 0:
                        import json

                        data = json.loads(id_ctrl.stdout)
                        model = data.get("mn", "Unknown").strip() or "Unknown"
                        serial = data.get("sn", "Unknown").strip() or "Unknown"
                        if model != "Unknown":
                            break
            except Exception:
                # Fallback: try Device class
                try:
                    device = Device(device_id=device_path)
                    model = device.model_number or "Unknown"
                    serial = device.serial_number or "Unknown"
                except Exception:
                    pass

            # Check for existing test status/results
            has_existing_test = False
            result = {
                "device": device_path,
                "model": model,
                "serial": serial,
                "supported": True,
                "test_type": test_type,
                "test_started": False,
                "test_completed": False,
                "test_passed": False,
                "test_failed": False,
                "test_in_progress": False,
                "test_error": None,
                "last_test_date": None,
            }

            try:
                # Get current status
                status = handler.get_current_status()
                result["test_in_progress"] = status.get("in_progress", False)

                # Check for recent test results
                test_results = handler.get_results()
                entries = test_results.get("entries", [])
                baselines[device_path] = entries

                # If test is in progress, we have an existing test
                if result["test_in_progress"]:
                    has_existing_test = True
                    result["test_started"] = True
                    # get_current_status() may guess the operation type, so don't
                    # require a specific Self-test Code for a test we didn't start.
                    expected_codes[device_path] = None
                    # Try to determine test type from status or entries
                    if entries:
                        latest = entries[0]
                        result["test_type"] = latest.get("type_string", test_type) or test_type
                    else:
                        # Check status string for test type
                        status_str = status.get("status", "")
                        if "short" in status_str.lower():
                            result["test_type"] = "short"
                        elif "extended" in status_str.lower():
                            result["test_type"] = "extended"
                        else:
                            result["test_type"] = test_type

                elif entries:
                    # A completed (possibly old) entry is history only: it
                    # does not count as already testing, so a new test is
                    # started below. Keep its outcome until then; starting
                    # a test clears it.
                    latest = entries[0]
                    result["test_type"] = latest.get("type_string", test_type) or test_type
                    result["test_started"] = True
                    result["test_completed"] = True

                    # Entries are decoded per spec (unused slots already dropped)
                    _apply_entry_outcome(result, latest)

                    # Log entries record power-on hours, not wall-clock time
                    last_poh = latest.get("power_on_hours")
                    if last_poh is not None:
                        result["last_test_date"] = f"POH {last_poh}"

            except Exception as e:
                logger.debug("Could not check status for %s: %s", device_path, e)

            # Only a test currently in progress counts as already testing;
            # devices with no entries or only completed entries get a new test.
            if has_existing_test:
                devices_with_tests.append((dev_info, result))
            else:
                devices_without_tests.append((dev_info, result))

        # Devices with a test already in progress are shown as-is; every
        # other supported device gets a new test started below.
        if devices_with_tests:
            logger.info(
                "Found %d device(s) with a test already in progress. Displaying status...",
                len(devices_with_tests),
            )
            # Show brief message even without verbose
            in_progress_count = sum(1 for _, r in devices_with_tests if r.get("test_in_progress"))
            completed_count = sum(1 for _, r in devices_with_tests if r.get("test_completed"))
            if in_progress_count > 0:
                logger.info("Displaying status of %d in-progress test(s)...", in_progress_count)
            elif completed_count > 0:
                logger.info("Displaying results from %d completed test(s)...", completed_count)

            for dev_info, result in devices_with_tests:
                results.append(result)

        # Start new tests on every device that is not already testing
        # (no entries, or only completed/old entries).
        if devices_without_tests:
            logger.info("Starting new %s self-tests on %d device(s)...", test_type, len(devices_without_tests))

            for dev_info, result in devices_without_tests:
                device_path = result["device"]
                handler = dev_info["handler"]

                # A previous completed entry (if any) is history, not the
                # new test: clear its outcome so the wait loop and summary
                # reflect the new test.
                result["test_started"] = False
                result["test_completed"] = False
                result["test_passed"] = False
                result["test_failed"] = False
                result["test_aborted"] = False
                result["test_result_unknown"] = False
                result["test_error"] = None
                result["last_test_date"] = None

                # Refresh the log baseline immediately before starting the test
                try:
                    baselines[device_path] = handler.get_results().get("entries", [])
                except Exception as e:
                    logger.debug("Could not read self-test log baseline for %s: %s", device_path, e)

                # Execute self-test
                try:
                    if test_type == "short":
                        cmd = handler.execute_short()
                    else:
                        cmd = handler.execute_extended()

                    if cmd.return_code == 0:
                        result["test_started"] = True
                        result["test_in_progress"] = True
                        expected_codes[device_path] = CODE_SHORT if test_type == "short" else CODE_EXTENDED
                        logger.debug("Test started on %s", device_path)
                    else:
                        error_msg = cmd.errors.decode("utf-8") if cmd.errors else "Unknown error"
                        # Check if error is "already in progress"
                        if "in progress" in error_msg.lower() or "0x411d" in error_msg:
                            result["test_started"] = True
                            result["test_in_progress"] = True
                            expected_codes[device_path] = None  # some other test is running
                            logger.debug("Test already in progress on %s", device_path)
                        else:
                            result["test_error"] = error_msg
                            logger.warning("Failed to start test on %s: %s", device_path, error_msg)
                except Exception as e:
                    result["test_error"] = str(e)
                    logger.error("Error on %s: %s", device_path, e, exc_info=args.verbose)

                results.append(result)

        # Add devices that don't support self-test to results
        for dev_info in supported_devices:
            if not dev_info["supported"]:
                model = "Unknown"
                serial = "Unknown"
                try:
                    # Try to get model and serial from nvme id-ctrl (try with sudo first)
                    import subprocess

                    for use_sudo in [True, False]:
                        sudo_prefix = ["sudo"] if use_sudo else []
                        id_ctrl = subprocess.run(
                            sudo_prefix + ["nvme", "id-ctrl", dev_info["device"], "-o", "json"],
                            capture_output=True,
                            text=True,
                            timeout=5,
                        )
                        if id_ctrl.returncode == 0:
                            import json

                            data = json.loads(id_ctrl.stdout)
                            model = data.get("mn", "Unknown").strip() or "Unknown"
                            serial = data.get("sn", "Unknown").strip() or "Unknown"
                            if model != "Unknown":
                                break
                except Exception:
                    # Fallback: try Device class
                    try:
                        device = Device(device_id=dev_info["device"])
                        model = device.model_number or "Unknown"
                        serial = device.serial_number or "Unknown"
                    except Exception:
                        pass

                results.append(
                    {
                        "device": dev_info["device"],
                        "model": model,
                        "serial": serial,
                        "supported": False,
                        "test_type": "-",
                        "test_started": False,
                        "test_completed": False,
                        "test_passed": False,
                        "test_failed": False,
                        "test_in_progress": False,
                        "test_error": None,
                        "last_test_date": None,
                    }
                )

        # Print summary based on output format. When waiting, suppress the
        # initial machine-readable summary so stdout contains only the
        # final summary (a single JSON array / CSV table); table output
        # may keep the initial summary.
        output_format = getattr(args, "output", "table")

        if args.wait and output_format in ("json", "csv"):
            pass
        elif output_format == "json":
            import json as json_lib

            # Remove ANSI codes and format as JSON
            json_results = []
            for r in results:
                json_result = {
                    "device": r.get("device"),
                    "model": r.get("model"),
                    "serial": r.get("serial", "Unknown"),
                    "supported": r.get("supported", False),
                    "test_started": r.get("test_started", False),
                    "test_completed": r.get("test_completed", False),
                    "test_passed": r.get("test_passed", False),
                    "test_failed": r.get("test_failed", False),
                    "test_aborted": r.get("test_aborted", False),
                    "test_result_unknown": r.get("test_result_unknown", False),
                    "test_in_progress": r.get("test_in_progress", False),
                    "test_type": r.get("test_type"),
                    "test_error": r.get("test_error"),
                    "last_test_date": r.get("last_test_date"),
                }
                json_results.append(json_result)
            print(json_lib.dumps(json_results, indent=2))
        elif output_format == "csv":
            import csv as csv_lib
            import io

            output_buffer = io.StringIO()
            fieldnames = [
                "device",
                "model",
                "serial",
                "supported",
                "test_status",
                "test_result",
                "test_type",
                "last_test_date",
            ]
            writer = csv_lib.DictWriter(output_buffer, fieldnames=fieldnames)
            writer.writeheader()

            for r in results:
                # Determine test status
                if r.get("test_in_progress"):
                    test_status = "Running"
                elif r.get("test_completed"):
                    test_status = "Complete"
                elif r.get("test_started"):
                    test_status = "Started"
                elif r.get("test_error"):
                    test_status = "Error"
                elif r.get("supported"):
                    test_status = "Ready"
                else:
                    test_status = "Not Supported"

                # Determine test result
                if r.get("test_passed"):
                    test_result = "Passed"
                elif r.get("test_failed"):
                    test_result = "Failed"
                elif r.get("test_aborted"):
                    test_result = "Aborted"
                elif r.get("test_result_unknown"):
                    test_result = "Unknown"
                else:
                    test_result = "-"

                writer.writerow(
                    {
                        "device": r.get("device", ""),
                        "model": r.get("model", "Unknown"),
                        "serial": r.get("serial", "Unknown"),
                        "supported": "Yes" if r.get("supported") else "No",
                        "test_status": test_status,
                        "test_result": test_result,
                        "test_type": r.get("test_type", "-"),
                        "last_test_date": r.get("last_test_date", "-"),
                    }
                )

            print(output_buffer.getvalue())
        else:
            # Default table format
            print(format_selftest_summary(results))

        wait_failed = False
        # If wait requested, poll for completion
        if args.wait:
            logger.info("Waiting for self-tests to complete...")
            logger.info("Short tests typically take 1-2 minutes. Extended tests may take hours.")
            logger.info("Checking status every 30 seconds...")

            start_time = time.time()
            check_count = 0
            consecutive_failures: dict[str, int] = {}
            stopped_devices: set[str] = set()

            while True:
                time.sleep(30)  # Check every 30 seconds
                check_count += 1
                elapsed = int(time.time() - start_time)

                all_complete = True
                in_progress_count = 0

                for result in results:
                    if result.get("device") in stopped_devices:
                        continue
                    if result.get("test_started") and not result.get("test_completed"):
                        try:
                            handler = NVMeSelfTest(result["device"])
                            status = handler.get_current_status()
                            consecutive_failures[result["device"]] = 0
                            if not status.get("in_progress", False):
                                result["test_completed"] = True
                                result["test_in_progress"] = False

                                # Only trust an entry that was added after our baseline
                                # snapshot; an empty or unchanged log is NOT a pass.
                                entry = _wait_for_new_entry(
                                    handler,
                                    baselines.get(result["device"]),
                                    expected_codes.get(result["device"]),
                                )
                                if entry is not None:
                                    _apply_entry_outcome(result, entry)
                                    poh = entry.get("power_on_hours")
                                    if poh is not None:
                                        result["last_test_date"] = f"POH {poh}"
                                else:
                                    logger.warning(
                                        "No new Log Page 06h entry for %s; self-test result unknown",
                                        result["device"],
                                    )
                                    result["test_result_unknown"] = True
                                    result["test_error"] = "Self-test finished but no new log entry was found"
                            else:
                                all_complete = False
                                in_progress_count += 1
                        except Exception as e:
                            device_path = result.get("device")
                            consecutive_failures[device_path] = consecutive_failures.get(device_path, 0) + 1
                            if consecutive_failures[device_path] >= 5:
                                logger.warning(
                                    "Giving up waiting on %s after %d consecutive status-check failures: %s",
                                    device_path,
                                    consecutive_failures[device_path],
                                    e,
                                )
                                result["test_in_progress"] = False
                                result["test_error"] = (
                                    f"Status check failed {consecutive_failures[device_path]} consecutive times: {e}"
                                )
                                stopped_devices.add(device_path)
                                wait_failed = True
                            else:
                                logger.debug("Error checking status: %s", e)
                                all_complete = False
                                in_progress_count += 1
                    elif result.get("test_started"):
                        # Already completed
                        pass
                    else:
                        # Not started, skip
                        pass

                # Show progress every check
                if in_progress_count > 0:
                    logger.info(
                        "Still waiting... %d test(s) in progress (elapsed: %dm %ds)",
                        in_progress_count,
                        elapsed // 60,
                        elapsed % 60,
                    )

                if all_complete:
                    logger.info("All self-tests completed!")
                    break

            # Print final summary
            # Print final summary based on output format
            output_format = getattr(args, "output", "table")

            if output_format == "json":
                import json as json_lib

                json_results = []
                for r in results:
                    json_result = {
                        "device": r.get("device"),
                        "model": r.get("model"),
                        "serial": r.get("serial", "Unknown"),
                        "supported": r.get("supported", False),
                        "test_started": r.get("test_started", False),
                        "test_completed": r.get("test_completed", False),
                        "test_passed": r.get("test_passed", False),
                        "test_failed": r.get("test_failed", False),
                        "test_aborted": r.get("test_aborted", False),
                        "test_result_unknown": r.get("test_result_unknown", False),
                        "test_in_progress": r.get("test_in_progress", False),
                        "test_type": r.get("test_type"),
                        "test_error": r.get("test_error"),
                        "last_test_date": r.get("last_test_date"),
                    }
                    json_results.append(json_result)
                print("\n" + json_lib.dumps(json_results, indent=2))
            elif output_format == "csv":
                import csv as csv_lib
                import io

                output_buffer = io.StringIO()
                fieldnames = [
                    "device",
                    "model",
                    "serial",
                    "supported",
                    "test_status",
                    "test_result",
                    "test_type",
                    "last_test_date",
                ]
                writer = csv_lib.DictWriter(output_buffer, fieldnames=fieldnames)
                writer.writeheader()

                for r in results:
                    if r.get("test_in_progress"):
                        test_status = "Running"
                    elif r.get("test_completed"):
                        test_status = "Complete"
                    elif r.get("test_started"):
                        test_status = "Started"
                    elif r.get("test_error"):
                        test_status = "Error"
                    elif r.get("supported"):
                        test_status = "Ready"
                    else:
                        test_status = "Not Supported"

                    if r.get("test_passed"):
                        test_result = "Passed"
                    elif r.get("test_failed"):
                        test_result = "Failed"
                    elif r.get("test_aborted"):
                        test_result = "Aborted"
                    elif r.get("test_result_unknown"):
                        test_result = "Unknown"
                    else:
                        test_result = "-"

                    writer.writerow(
                        {
                            "device": r.get("device", ""),
                            "model": r.get("model", "Unknown"),
                            "serial": r.get("serial", "Unknown"),
                            "supported": "Yes" if r.get("supported") else "No",
                            "test_status": test_status,
                            "test_result": test_result,
                            "test_type": r.get("test_type", "-"),
                            "last_test_date": r.get("last_test_date", "-"),
                        }
                    )

                print("\n" + output_buffer.getvalue())
            else:
                print("\n" + format_selftest_summary(results))
        else:
            # Not waiting - show helpful message
            logger.info("Self-tests started. Use 'cdi-health selftest --wait' to wait for completion,")
            logger.info("or run 'cdi-health selftest --device <path> --status' to check one drive.")
            logger.info("(Running 'cdi-health selftest' again starts new tests once these finish.)")
            logger.info("Short tests typically complete in 1-2 minutes.")

        return 1 if wait_failed else 0

    except Exception as e:
        logger.error("Error: %s", e, exc_info=args.verbose)
        return 1


def cmd_export_mock(args: Namespace) -> int:
    """
    Export JSON snapshots for offline mock use (smartctl + NVMe CLI on NVMe).

    Scans live devices (same as ``scan``). Each file includes ``smartctl --xall
    --json=ov``. NVMe devices also embed an ``nvme_cli`` block (``nvme list``,
    ``id-ctrl``, ``smart-log``, etc.). Serial numbers and WWN are redacted by default.
    """
    from pathlib import Path

    setup_logging(verbose=args.verbose, no_color=args.no_color)

    if args.no_color:
        Colors.disable()
    else:
        Colors.auto_detect()

    missing = check_prerequisites(
        ignore_ata=args.ignore_ata,
        ignore_nvme=args.ignore_nvme,
        ignore_scsi=args.ignore_scsi,
    )
    if missing:
        logger.error("Required tools not found: %s", ", ".join(missing))
        logger.info("Install smartctl/nvme-cli (and sg utils for SCSI) before exporting.")
        return 1

    load_threshold_config(args.config, grading_profile=getattr(args, "grading_profile", None))

    try:
        devices = scan_devices_real(
            ignore_ata=args.ignore_ata,
            ignore_nvme=args.ignore_nvme,
            ignore_scsi=args.ignore_scsi,
        )
    except Exception as e:
        logger.error("Error scanning devices: %s", e, exc_info=args.verbose)
        return 1

    if args.device:
        devices = [d for d in devices if d.get("dut") == args.device]

    if not devices:
        logger.warning("No devices to export.")
        return 1

    output_dir = Path(args.output)
    anonymize = not args.no_anonymize

    from cdi_health.classes.mock_export import export_mock_snapshots_to_dir

    written, skipped = export_mock_snapshots_to_dir(
        devices,
        output_dir,
        anonymize=anonymize,
    )

    logger.info("Done. Wrote %d file(s), skipped %d. Output root: %s", written, skipped, output_dir)

    if written == 0:
        return 1
    return 0


def add_common_arguments(parser: argparse.ArgumentParser, *, include_mock: bool = True) -> None:
    """Add common arguments to a parser."""
    # Global options
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Show detailed information",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="Disable colored output",
    )
    parser.add_argument(
        "--config",
        metavar="FILE",
        help="Path to YAML config file for custom thresholds",
    )
    parser.add_argument(
        "--grading-profile",
        metavar="PROFILE",
        choices=["binary", "abcdf", "passfail", "revert", "graduated", "cdi"],
        help=(
            "Grading profile: binary (CDI v0.11.0 fail-gate/numeric; aliases: "
            "passfail, cdi) or abcdf (Revert Standard v2.0 graduated; aliases: "
            "revert, graduated). Overrides grading.profile from --config / defaults."
        ),
    )

    # Mock mode options
    if include_mock:
        parser.add_argument(
            "--mock-data",
            metavar="PATH",
            help="Use mock data directory instead of real devices",
        )
        parser.add_argument(
            "--mock-file",
            metavar="FILE",
            help="Use specific mock JSON file for single device",
        )

    # Device filtering
    parser.add_argument(
        "--ignore-ata",
        action="store_true",
        help="Ignore ATA devices",
    )
    parser.add_argument(
        "--ignore-nvme",
        action="store_true",
        help="Ignore NVMe devices",
    )
    parser.add_argument(
        "--ignore-scsi",
        action="store_true",
        help="Ignore SCSI devices",
    )


def create_parser() -> argparse.ArgumentParser:
    """Create argument parser with all subcommands."""
    parser = argparse.ArgumentParser(
        prog="cdi-health",
        description="CDI Health Scanner - Storage Device Health Assessment Tool",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Scan all devices (default: table output)
  cdi-health scan

  # Scan with JSON output
  cdi-health scan -o json

  # Explain grade/score/certification (deduction breakdown)
  cdi-health scan --explain --mock-data src/cdi_health/mock_data
  cdi-health scan --explain --device /dev/nvme0n1

  # Test with mock data
  cdi-health scan --mock-data src/cdi_health/mock_data

  # Validate scan output schema (CI-friendly; non-zero on errors)
  cdi-health validate --mock-data src/cdi_health/mock_data

  # Generate HTML report
  cdi-health report --format html --mock-data src/cdi_health/mock_data

  # Export live devices to anonymized smartctl JSON for offline mock use
  cdi-health export mock -o ./my-mock-bundle
""",
    )

    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    # Subcommands
    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    # Scan command
    scan_parser = subparsers.add_parser(
        "scan",
        help="Scan and display drive health (default)",
        description="Scan storage devices and display health information.",
    )
    add_common_arguments(scan_parser)
    scan_parser.add_argument(
        "-o",
        "--output",
        choices=["table", "json", "csv", "yaml"],
        default="table",
        help="Output format (default: table)",
    )
    scan_parser.add_argument(
        "--details",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Detailed table: POH, errors, Used%% (table output only; default: --details)",
    )
    scan_parser.add_argument(
        "--explain",
        action="store_true",
        help=(
            "Show grading explainability: score/grade/status, certification rationale, "
            "and full deduction list (reason/field/value/threshold/severity/points). "
            "For table output this replaces the summary table; JSON/YAML always include "
            "the same explainability fields."
        ),
    )
    scan_parser.add_argument(
        "--device",
        metavar="PATH",
        help="Only include this device path (matches device ``dut``; NVMe namespace/controller aliases allowed)",
    )

    # Validate command
    validate_parser = subparsers.add_parser(
        "validate",
        help="Validate scan output schema and consistency",
        description=(
            "Run validate_devices_output() over scan results. "
            "Exits non-zero when any device has validation errors. "
            "Supports --mock-data / --mock-file like scan."
        ),
    )
    add_common_arguments(validate_parser)

    # Report command
    report_parser = subparsers.add_parser(
        "report",
        help="Generate detailed health report",
        description="Generate HTML, PDF, or CSV (advanced columns, spreadsheet-friendly).",
    )
    add_common_arguments(report_parser)
    report_parser.add_argument(
        "--format",
        choices=["html", "pdf", "csv"],
        default="html",
        help="Report format: html, pdf, or csv (default: html)",
    )
    report_parser.add_argument(
        "--output-file",
        metavar="PATH",
        help="Output file path (default: cdi-report-{timestamp}.<ext>)",
    )

    # Self-test command
    selftest_parser = subparsers.add_parser(
        "selftest",
        help="Run device self-tests",
        description="Execute and manage device self-tests (NVMe only). By default, finds all NVMe devices that support self-test and runs short tests.",
    )
    add_common_arguments(selftest_parser)  # Add verbose, no-color, etc.
    selftest_parser.add_argument(
        "--device",
        metavar="PATH",
        help="Specific device to test (e.g., /dev/nvme0). If not specified, tests all supported NVMe devices.",
    )
    selftest_parser.add_argument(
        "--type",
        choices=["short", "extended"],
        default="short",
        help="Self-test type (default: short)",
    )
    selftest_parser.add_argument(
        "--abort",
        action="store_true",
        help="Abort running self-test (requires --device)",
    )
    selftest_parser.add_argument(
        "--status",
        action="store_true",
        help="Show self-test status and history (requires --device)",
    )
    selftest_parser.add_argument(
        "--wait",
        action="store_true",
        help="Wait for self-test to complete (extended tests may take hours)",
    )
    selftest_parser.add_argument(
        "-o",
        "--output",
        choices=["table", "json", "csv"],
        default="table",
        help="Output format (default: table)",
    )

    export_parser = subparsers.add_parser(
        "export",
        help="Export snapshots for offline or mock use",
    )
    export_subparsers = export_parser.add_subparsers(dest="export_command", required=True)
    export_mock_parser = export_subparsers.add_parser(
        "mock",
        help="Export smartctl (+ nvme-cli for NVMe) JSON per device (default: anonymize serials)",
        description=(
            "Run smartctl on each live device and write JSON under <output>/<protocol>/. "
            "NVMe exports also include nvme-cli JSON under the nvme_cli key. "
            "By default serial numbers and WWN are redacted."
        ),
    )
    add_common_arguments(export_mock_parser, include_mock=False)
    export_mock_parser.add_argument(
        "-o",
        "--output",
        default="cdi-mock-export",
        metavar="DIR",
        help="Output directory (default: ./cdi-mock-export)",
    )
    export_mock_parser.add_argument(
        "--no-anonymize",
        action="store_true",
        help="Keep original serial numbers and WWN in exported JSON",
    )
    export_mock_parser.add_argument(
        "--device",
        metavar="PATH",
        help="Export only this device (e.g. /dev/nvme0n1)",
    )

    return parser


def main() -> int:
    """Main entry point."""
    parser = create_parser()

    # Handle no arguments - show help or run scan
    if len(sys.argv) == 1:
        # Default to scan command with table output
        sys.argv.append("scan")

    args = parser.parse_args()

    # Copy global args to command-specific namespace if needed
    if not hasattr(args, "ignore_ata"):
        args.ignore_ata = False
    if not hasattr(args, "ignore_nvme"):
        args.ignore_nvme = False
    if not hasattr(args, "ignore_scsi"):
        args.ignore_scsi = False

    # An explicit --config that cannot be loaded / validated is a hard error
    # rather than a silent fallback to default thresholds (#137).
    from cdi_health.classes.config import ConfigError

    try:
        return _dispatch_command(parser, args)
    except ConfigError as exc:
        logger.error("Configuration error: %s", exc)
        return 2


def _dispatch_command(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    """Run the selected sub-command."""
    # Execute command
    if args.command == "scan" or args.command is None:
        # Default output format for scan
        if not hasattr(args, "output"):
            args.output = "table"
        return cmd_scan(args)
    elif args.command == "validate":
        return cmd_validate(args)
    elif args.command == "report":
        return cmd_report(args)
    elif args.command == "selftest":
        return cmd_selftest(args)
    elif args.command == "export":
        return cmd_export_mock(args)
    else:
        parser.print_help()
        return 0


if __name__ == "__main__":
    sys.exit(main())
