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

from __future__ import annotations

import collections
import hashlib
import json
import os
import threading
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cdi_health.api.machines import resolve_data_dir
from cdi_health.api.schemas import (
    NVME_DEVICE_PATTERN,
    ReportRequest,
    ScanRequest,
    SelfTestStartRequest,
)
from cdi_health.classes.config import ThresholdConfig, get_default_config_path
from cdi_health.classes.nvme_selftest import (
    CODE_EXTENDED,
    CODE_SHORT,
    MAX_STATUS_FAILURES,
    NVMeSelfTest,
    classify_result,
    validate_nvme_device_path,
    wait_for_new_entry,
)
from cdi_health.classes.reporter import ReportGenerator, format_scan_time
from cdi_health.classes.smart_selftest import SMART_DISK, SmartSelfTest
from cdi_health.cli import __version__ as PACKAGE_VERSION
from cdi_health.cli import (
    _filter_devices_by_path,
    check_prerequisites,
    scan_devices_mock,
    scan_devices_real,
    scan_single_mock,
)

ALLOWED_REPORT_EXTENSIONS = {".html", ".pdf", ".csv"}

DEFAULT_MOCK_DATA_ENV = "CDI_HEALTH_API_MOCK_DATA"
# Fleet / report display name of this API process's own drives.
LOCAL_HOST_NAME = "Local API"
FRESH_SCAN_SOURCE_LABEL = "Fresh scan on this bench"
NO_SAVED_SCANS_DETAIL = "No saved scans to report on — run Scan all hosts first"
ALLOWED_DATA_PATHS_ENV = "CDI_HEALTH_API_ALLOWED_DATA_PATHS"
PACKAGE_DIR = Path(__file__).resolve().parents[1]
SYSTEM_CONFIG_DIR = Path("/etc/cdi-health")


def utc_now() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


def weasyprint_available() -> bool:
    """Return True when PDF generation dependency is importable."""
    try:
        import weasyprint  # noqa: F401
    except ImportError:
        return False
    return True


def reports_directory() -> Path:
    """Return the dedicated reports output directory under the API data dir."""
    path = resolve_data_dir() / "reports"
    path.mkdir(parents=True, exist_ok=True)
    return path.resolve()


def validate_report_filename(filename: str) -> None:
    """Reject unsafe or unsupported report download filenames."""
    if not filename or filename != Path(filename).name:
        raise ValueError("Invalid report filename")
    if ".." in filename or filename.startswith("."):
        raise ValueError("Invalid report filename")
    if Path(filename).suffix.lower() not in ALLOWED_REPORT_EXTENSIONS:
        raise ValueError("Unsupported report format")


_report_name_lock = threading.Lock()
# Default report names handed out recently, whose files may not exist yet.
# Bounded rather than pruned by timestamp: forgetting a second's names when a
# later second is seen is what let a delayed request reuse them.
_report_names_issued: collections.deque[str] = collections.deque(maxlen=1024)


def resolve_report_output_path(output_file: str | None, report_format: str) -> Path:
    """
    Resolve a report output path constrained to the dedicated reports directory.

    Accepts a basename, a relative path under the reports dir, or an absolute
    path that resolves inside the allowlisted directory. Rejects traversal and
    symlink escapes.
    """
    reports_dir = reports_directory()
    if output_file:
        candidate = Path(output_file).expanduser()
        if candidate.is_absolute():
            resolved = candidate.resolve()
        else:
            # Basename-only or relative under reports/
            if candidate.name != candidate.as_posix() and ".." in candidate.parts:
                raise ValueError("Report output path must stay within the reports directory")
            resolved = (reports_dir / candidate.name).resolve()
    else:
        # Two reports in the same second must not share a file. Checking
        # exists() alone is not enough: both requests can pass it before
        # either has written anything, and one report then holds the other's
        # drives. Names are handed out under a lock and remembered.
        with _report_name_lock:
            # Read the clock under the lock, so names are issued in time
            # order. A request that read it earlier and was then delayed
            # would otherwise ask for a second whose names were handed out
            # before the files existed.
            timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            suffix = 1
            while True:
                name = f"cdi-report-{timestamp}{'' if suffix == 1 else f'-{suffix}'}.{report_format}"
                resolved = (reports_dir / name).resolve()
                if name not in _report_names_issued and not resolved.exists():
                    break
                suffix += 1
            _report_names_issued.append(name)

    try:
        resolved.relative_to(reports_dir)
    except ValueError as exc:
        raise ValueError("Report output path must stay within the reports directory") from exc

    if resolved.suffix.lower() not in ALLOWED_REPORT_EXTENSIONS:
        raise ValueError("Unsupported report format")
    # The download's content type comes from the extension. A CSV saved as
    # "export.html" would be served inline as HTML, with its cells unescaped.
    if resolved.suffix.lower() != f".{str(report_format).lower()}":
        raise ValueError(f"Report file name must end in .{str(report_format).lower()}")

    # Reject if an existing symlink would escape the allowlist after open.
    if resolved.exists() and resolved.is_symlink():
        link_target = resolved.resolve()
        try:
            link_target.relative_to(reports_dir)
        except ValueError as exc:
            raise ValueError("Report output path must stay within the reports directory") from exc

    return resolved


def resolve_report_file(filename: str, registered_paths: set[str] | None = None) -> Path:
    """
    Resolve a report filename to an on-disk path.

    Prefer explicitly registered generation paths; fall back only to the
    dedicated reports directory (never an arbitrary CWD reports/ folder).
    """
    validate_report_filename(filename)
    reports_dir = reports_directory()
    candidates: list[Path] = []

    if registered_paths:
        for path_str in registered_paths:
            candidate = Path(path_str)
            if candidate.name == filename:
                candidates.append(candidate)

    # Scoped fallback: only files under the dedicated reports directory.
    candidates.append(reports_dir / filename)

    seen: set[str] = set()
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        resolved_key = str(resolved)
        if resolved_key in seen:
            continue
        seen.add(resolved_key)
        try:
            resolved.relative_to(reports_dir)
        except ValueError:
            continue
        if resolved.is_file() and not resolved.is_symlink():
            return resolved
        # Allow regular files reached via a non-escaping path.
        if resolved.is_file():
            return resolved

    raise FileNotFoundError(f"Report not found: {filename}")


def media_type_for_report(filename: str) -> str:
    """Return the HTTP media type for a generated report filename."""
    return {
        ".html": "text/html; charset=utf-8",
        ".pdf": "application/pdf",
        ".csv": "text/csv; charset=utf-8",
    }.get(Path(filename).suffix.lower(), "application/octet-stream")


def _serialize(value: Any) -> Any:
    """Convert values recursively to JSON-safe structures."""
    if isinstance(value, dict):
        return {str(k): _serialize(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_serialize(item) for item in value]
    if isinstance(value, tuple):
        return [_serialize(item) for item in value]
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, str | int | float | bool) or value is None:
        return value
    return str(value)


def _decode(value: bytes | str | None) -> str:
    """Decode command output/errors to a clean string."""
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace").strip()
    return value.strip()


def allowed_data_roots() -> list[Path]:
    """
    Directories that request-supplied ``mock_data`` / ``mock_file`` / ``config``
    paths may resolve into.

    The API runs as root, so arbitrary readable paths (e.g. ``/root``) must not
    be accepted. Allowed: the packaged mock data and config directories, the
    API data directory, ``/etc/cdi-health``, the operator's ``--mock-data``
    default, and any extra roots listed in ``CDI_HEALTH_API_ALLOWED_DATA_PATHS``
    (``os.pathsep``-separated).
    """
    roots: list[Path] = [
        PACKAGE_DIR / "mock_data",
        PACKAGE_DIR / "config",
        resolve_data_dir(),
        SYSTEM_CONFIG_DIR,
    ]
    default_mock = os.getenv(DEFAULT_MOCK_DATA_ENV)
    if default_mock:
        roots.append(Path(default_mock).expanduser())
    for extra in (os.getenv(ALLOWED_DATA_PATHS_ENV) or "").split(os.pathsep):
        if extra.strip():
            roots.append(Path(extra.strip()).expanduser())

    resolved: list[Path] = []
    for root in roots:
        try:
            resolved.append(root.resolve())
        except OSError:
            continue
    return resolved


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def resolve_data_path(path: str) -> str:
    """
    Resolve a mock/config path (absolute, cwd-relative, or repo-relative) and
    require it to fall inside :func:`allowed_data_roots` after symlink resolution.
    """
    candidate = Path(path).expanduser()
    if any(part == ".." for part in candidate.parts):
        raise ValueError("Path traversal is not allowed")

    if candidate.is_absolute():
        options = [candidate]
    else:
        repo_root = PACKAGE_DIR.parents[1]
        options = [Path.cwd() / candidate, repo_root / candidate]

    # Check the allowlist before touching the filesystem: probing paths outside
    # it (e.g. /root/...) can raise PermissionError and leaks existence.
    roots = allowed_data_roots()
    allowed = [resolved for resolved in (option.resolve() for option in options) if _is_within_any(resolved, roots)]
    if not allowed:
        raise ValueError("Path is outside the allowed data directories")
    return str(next((option for option in allowed if _exists(option)), allowed[0]))


def _is_within_any(path: Path, roots: list[Path]) -> bool:
    return any(_is_within(path, root) for root in roots)


def _exists(path: Path) -> bool:
    try:
        return path.exists()
    except OSError:
        return False


def apply_scan_defaults(request: ScanRequest) -> ScanRequest:
    """Apply server default mock data and normalize relative mock paths."""
    updates: dict[str, str] = {}
    if request.mock_data:
        updates["mock_data"] = resolve_data_path(request.mock_data)
    if request.mock_file:
        updates["mock_file"] = resolve_data_path(request.mock_file)

    if not request.mock_data and not request.mock_file:
        default_mock = os.getenv(DEFAULT_MOCK_DATA_ENV)
        if default_mock:
            updates["mock_data"] = resolve_data_path(default_mock)

    if not updates:
        return request
    return request.model_copy(update=updates)


def build_threshold_config(
    config_path: str | None = None,
    grading_profile: str | None = None,
) -> ThresholdConfig:
    """
    Build a request-local threshold configuration (never touches the global).

    Mirrors the CLI's ``load_threshold_config``: an explicit ``config`` path
    wins, otherwise the packaged ``thresholds.yaml`` defaults apply; an
    explicit ``grading_profile`` (like ``--grading-profile``) overrides
    ``grading.profile`` from the YAML.
    """
    path: str | Path | None = resolve_data_path(config_path) if config_path else get_default_config_path()
    threshold_config = ThresholdConfig(path) if path else ThresholdConfig()
    if grading_profile:
        threshold_config.set_grading_profile(grading_profile)
    return threshold_config


def report_generator_for(threshold_config: ThresholdConfig, *, preserve_grades: bool = False) -> ReportGenerator:
    """Bind the policy to this request without changing process-wide defaults."""
    return ReportGenerator(preserve_grades=preserve_grades, config=threshold_config)


def _enrich_devices_with_scores(
    devices: list[dict[str, Any]],
    threshold_config: ThresholdConfig,
) -> list[dict[str, Any]]:
    """
    Score devices and attach explainability plus Revert §13/§15 fields.

    Reuses the report generator's enrichment so API payloads match CLI/report
    semantics (``revert_fields`` UNGRADED overrides, duplicate-serial flags,
    ``report_category``).
    """
    reporter = report_generator_for(threshold_config)
    return [_serialize(device) for device in reporter._enrich_devices(devices)]


def summarize_devices(devices: list[dict[str, Any]]) -> dict[str, int]:
    """Summary counts; UNGRADED drives are counted separately, never as failed."""
    counts = {"total": len(devices), "healthy": 0, "warning": 0, "failed": 0, "ungraded": 0}
    for device in devices:
        counts[ReportGenerator._score_bucket(device)] += 1
    return counts


def _collect_devices(request: ScanRequest) -> list[dict[str, Any]]:
    """Collect raw (unscored) device dictionaries for a normalized scan request."""
    mock_mode = bool(request.mock_data or request.mock_file)
    if mock_mode:
        if request.mock_file:
            devices = scan_single_mock(request.mock_file)
        elif request.mock_data:
            devices = scan_devices_mock(
                request.mock_data,
                ignore_ata=request.ignore_ata,
                ignore_nvme=request.ignore_nvme,
                ignore_scsi=request.ignore_scsi,
            )
        else:
            devices = []
    else:
        missing_tools = check_prerequisites(
            ignore_ata=request.ignore_ata,
            ignore_nvme=request.ignore_nvme,
            ignore_scsi=request.ignore_scsi,
        )
        if missing_tools:
            raise RuntimeError(f"Missing required tools: {', '.join(missing_tools)}")

        devices = scan_devices_real(
            ignore_ata=request.ignore_ata,
            ignore_nvme=request.ignore_nvme,
            ignore_scsi=request.ignore_scsi,
        )

    if request.device:
        devices = _filter_devices_by_path(devices, request.device)
    return devices


def run_scan(request: ScanRequest) -> dict[str, Any]:
    """Execute a device scan and return structured JSON data."""
    request = apply_scan_defaults(request)
    threshold_config = build_threshold_config(request.config, request.grading_profile)

    devices = _collect_devices(request)
    enriched = _enrich_devices_with_scores(devices, threshold_config)

    return {
        "scanned_at": utc_now().isoformat(),
        "tool_version": PACKAGE_VERSION,
        "thresholds_sha256": hashlib.sha256(
            json.dumps(threshold_config.to_dict(), sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
        "mock": bool(request.mock_data or request.mock_file),
        "grading_profile": threshold_config.grading_profile,
        "summary": summarize_devices(enriched),
        "devices": enriched,
    }


def _assert_nvme_device(device: str | None) -> None:
    """Re-validate NVMe device paths before invoking nvme-cli wrappers."""
    if device is None:
        return
    if not NVME_DEVICE_PATTERN.fullmatch(device):
        raise ValueError("Self-test only supports NVMe controller paths (e.g., /dev/nvme0)")
    validate_nvme_device_path(device)


def _supported_nvme_targets(device: str | None = None) -> list[dict[str, Any]]:
    """Return supported target metadata for a specific device or all devices."""
    _assert_nvme_device(device)
    if device:
        targets = [{"device": device, "supported": False}]
        try:
            handler = NVMeSelfTest(device)
            targets[0]["supported"] = handler.is_supported()
            targets[0]["handler"] = handler if targets[0]["supported"] else None
        except Exception:
            targets[0]["handler"] = None
        return targets

    return NVMeSelfTest.find_supported_devices()


def _targets(device: str | None, *, discover_smart: bool = False) -> list[dict[str, Any]]:
    if device and SMART_DISK.fullmatch(device):
        disks = [device]
        targets = []
    else:
        targets = _supported_nvme_targets(device)
        disks = SmartSelfTest.discover() if not device and discover_smart else []
    for path in disks:
        handler = SmartSelfTest(path)
        try:
            supported = handler.is_supported()
        except Exception:
            supported = False
        targets.append({"device": path, "supported": supported, "handler": handler if supported else None})
    return targets


def _serialize_selftest_entry(entry: dict[str, Any]) -> dict[str, Any]:
    """Normalize one device self-test log entry for API responses."""
    result_code = entry.get("result")
    type_code = entry.get("type")
    return {
        "result_code": result_code,
        "result": entry.get("result_string") or NVMeSelfTest._result_to_string(result_code or 0),
        "test_type_code": type_code,
        "test_type": entry.get("type_string") or NVMeSelfTest._type_to_string(type_code or 0),
        "completion_time": entry.get("completion_time", 0),
    }


def _read_selftest_outcome(handler: NVMeSelfTest | SmartSelfTest) -> dict[str, Any]:
    """Map hardware log entries to API result fields."""
    outcome: dict[str, Any] = {
        "passed": False,
        "failed": False,
        "aborted": False,
        "latest_result": None,
        "recent_results": [],
        "current_completion": None,
        "current_operation": None,
        "logs_message": None,
    }
    try:
        results = handler.get_results()
        current_op = results.get("current_self_test_operation", {})
        op_value = current_op.get("value", 0)
        outcome["current_completion"] = results.get("current_self_test_completion")
        outcome["current_operation"] = current_op.get("string") or current_op.get("value")

        entries = results.get("entries", [])
        valid_entries = [
            e
            for e in entries
            if classify_result(e.get("result")) in ("passed", "failed", "aborted") and e.get("type") in (1, 2)
        ]
        outcome["recent_results"] = [_serialize_selftest_entry(entry) for entry in valid_entries[:5]]

        if not valid_entries:
            if op_value in (1, 2):
                outcome["logs_message"] = "Self-test in progress; Log entries appear after completion."
            else:
                outcome["logs_message"] = "No completed self-test entries in the device log."
            return outcome

        latest = valid_entries[0]
        # NVMe Log Page 06h: 0 passed, 5-7 failed, 1-4/8/9 aborted (#130)
        status = classify_result(latest.get("result"))
        outcome["passed"] = status == "passed"
        outcome["failed"] = status == "failed"
        outcome["aborted"] = status == "aborted"

        outcome["latest_result"] = _serialize_selftest_entry(latest)
    except Exception as exc:
        outcome["logs_message"] = f"Could not read device self-test log: {exc}"
        return outcome
    return outcome


def run_selftest_start(
    request: SelfTestStartRequest,
    *,
    on_started: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """
    Start device self-tests and optionally wait for completion.

    ``on_started`` is invoked once the start commands have been issued (before
    any ``wait`` polling) so callers can release the hardware lock early.
    """
    targets = _targets(request.device)
    if not targets:
        if on_started is not None:
            on_started()
        return {"devices": [], "summary": {"total": 0, "started": 0, "completed": 0, "failed_to_start": 0}}

    results: list[dict[str, Any]] = []
    handlers: dict[str, NVMeSelfTest | SmartSelfTest] = {}
    baselines: dict[str, list | None] = {}
    expected_code = CODE_SHORT if request.test_type == "short" else CODE_EXTENDED

    for target in targets:
        device_path = target.get("device")
        supported = bool(target.get("supported"))
        handler = target.get("handler")

        entry: dict[str, Any] = {
            "device": device_path,
            "test_type": request.test_type,
            "supported": supported,
            "started": False,
            "in_progress": False,
            "completed": False,
            "passed": False,
            "failed": False,
            "aborted": False,
            "status": "not_supported" if not supported else "ready",
            "error": None,
            "last_test_date": None,
        }

        if not supported or handler is None:
            results.append(entry)
            continue

        if request.wait:
            try:
                baselines[device_path] = handler.get_results()["entries"]
            except Exception:
                # Without a baseline a later pass might be historical.
                baselines[device_path] = None

        try:
            cmd = handler.execute_short() if request.test_type == "short" else handler.execute_extended()
            if cmd.return_code == 0:
                entry["started"] = True
                entry["in_progress"] = True
                entry["status"] = "started"
                handlers[device_path] = handler
            else:
                error_msg = _decode(cmd.errors) or "Unknown error"
                if "in progress" in error_msg.lower() or "0x411d" in error_msg:
                    entry["started"] = True
                    entry["in_progress"] = True
                    entry["status"] = "already_running"
                    handlers[device_path] = handler
                else:
                    entry["status"] = "start_failed"
                    entry["error"] = error_msg
        except Exception as exc:
            entry["status"] = "start_failed"
            entry["error"] = str(exc)

        results.append(entry)

    if on_started is not None:
        on_started()

    if request.wait:
        deadline = time.monotonic() + request.timeout_seconds
        pending = {r["device"] for r in results if r.get("started") and r.get("in_progress")}

        failures: collections.Counter[str] = collections.Counter()
        while pending and time.monotonic() < deadline:
            time.sleep(min(request.poll_interval_seconds, max(0, deadline - time.monotonic())))
            for result in results:
                device_path = result["device"]
                if device_path not in pending:
                    continue
                handler = handlers.get(device_path)
                if handler is None:
                    pending.discard(device_path)
                    continue
                try:
                    status = handler.get_current_status()
                    in_progress = status["in_progress"]
                except Exception as exc:
                    failures[device_path] += 1
                    if failures[device_path] >= MAX_STATUS_FAILURES:
                        result.update(status="status_check_failed", error=str(exc), in_progress=False)
                        pending.discard(device_path)
                    continue

                failures[device_path] = 0
                result["status"] = status.get("status", "unknown")
                result["in_progress"] = in_progress
                if in_progress:
                    continue

                pending.discard(device_path)
                result["completed"] = True
                recent: list[dict] = []
                latest = wait_for_new_entry(
                    handler, baselines[device_path], expected_code, deadline=deadline, recent=recent
                )
                result["recent_results"] = [_serialize_selftest_entry(e) for e in recent[:5]]
                result["latest_result"] = None
                outcome = classify_result(latest.get("result")) if latest else "unknown"
                if latest is None or outcome not in ("passed", "failed", "aborted"):
                    result["status"] = "result_unknown"
                    result["error"] = "No confirmed new result for this test in the device log"
                    continue
                result[outcome] = True
                result["latest_result"] = _serialize_selftest_entry(latest)
                try:
                    last_test = handler.get_last_test_date()
                    if last_test:
                        result["last_test_date"] = last_test.isoformat()
                except Exception:
                    # A timestamp estimate is optional and cannot invalidate a result.
                    pass

        if pending:
            for result in results:
                if result["device"] in pending:
                    result["status"] = "timeout"
                    result["error"] = f"Timed out after {request.timeout_seconds} seconds"
                    result["in_progress"] = True

    started = sum(1 for r in results if r.get("started"))
    completed = sum(1 for r in results if r.get("completed"))
    failed_to_start = sum(1 for r in results if r.get("status") == "start_failed")

    return {
        "devices": _serialize(results),
        "summary": {
            "total": len(results),
            "started": started,
            "completed": completed,
            "failed_to_start": failed_to_start,
        },
    }


def get_selftest_status(device: str | None = None) -> dict[str, Any]:
    """Return current self-test status for one or all supported devices."""
    targets = _targets(device, discover_smart=True)
    statuses = []

    for target in targets:
        device_path = target.get("device")
        supported = bool(target.get("supported"))
        handler = target.get("handler")
        status_entry: dict[str, Any] = {
            "device": device_path,
            "supported": supported,
            "status": "not_supported" if not supported else "unknown",
            "in_progress": False,
            "passed": False,
            "failed": False,
            "aborted": False,
            "last_test_date": None,
            "error": None,
            "latest_result": None,
            "recent_results": [],
            "logs_message": None,
        }

        if not supported or handler is None:
            if not supported:
                status_entry["logs_message"] = "No supported self-test log available."
            statuses.append(status_entry)
            continue

        try:
            current = handler.get_current_status()
            status_entry["status"] = current.get("status", "unknown")
            status_entry["in_progress"] = bool(current.get("in_progress", False))
            if status_entry["in_progress"]:
                status_entry["progress_percent"] = current.get("percent")
            status_entry.update(_read_selftest_outcome(handler))
            last_test = handler.get_last_test_date()
            if last_test:
                status_entry["last_test_date"] = last_test.isoformat()
        except Exception as exc:
            status_entry["status"] = "error"
            status_entry["error"] = str(exc)

        statuses.append(status_entry)

    return {"devices": _serialize(statuses), "total": len(statuses)}


def abort_selftest(device: str) -> dict[str, Any]:
    """Abort active self-test on a specific device."""
    if SMART_DISK.fullmatch(device):
        handler = SmartSelfTest(device)
    else:
        _assert_nvme_device(device)
        handler = NVMeSelfTest(device)
    if not handler.is_supported():
        raise RuntimeError(f"Device {device} does not support device self-test")

    cmd = handler.abort()
    if cmd.return_code != 0:
        raise RuntimeError(_decode(cmd.errors) or "Failed to abort self-test")

    return {"device": device, "aborted": True}


def generate_report(request: ReportRequest) -> dict[str, Any]:
    """Generate an HTML/PDF/CSV report from a fresh scan with the request options."""
    scan_request = apply_scan_defaults(
        ScanRequest(
            ignore_ata=request.ignore_ata,
            ignore_nvme=request.ignore_nvme,
            ignore_scsi=request.ignore_scsi,
            device=request.device,
            config=request.config,
            mock_data=request.mock_data,
            mock_file=request.mock_file,
            grading_profile=request.grading_profile,
        )
    )
    output_path = resolve_report_output_path(request.output_file, request.format)
    threshold_config = build_threshold_config(scan_request.config, scan_request.grading_profile)
    devices = _collect_devices(scan_request)

    output_path.parent.mkdir(parents=True, exist_ok=True)

    # Same path as `cdi-health report`: the reporter scores raw devices itself.
    reporter = report_generator_for(threshold_config)
    _write_report(reporter, request.format, devices, output_path, FRESH_SCAN_SOURCE_LABEL)

    generated_at = utc_now().isoformat()
    resolved_path = output_path.resolve()
    return {
        "generated_at": generated_at,
        "output_file": str(resolved_path),
        "filename": resolved_path.name,
        "format": request.format,
        "devices_count": len(devices),
        "source": "scan",
        "hosts": [
            {
                "name": LOCAL_HOST_NAME,
                "machine_id": None,
                "scanned_at": generated_at,
                "device_count": len(devices),
            }
        ],
    }


def _write_report(
    reporter: ReportGenerator,
    report_format: str,
    devices: list[dict[str, Any]],
    output_path: Path,
    source_label: str,
) -> None:
    if report_format == "html":
        reporter.generate_html(devices, str(output_path), source_label=source_label)
    elif report_format == "csv":
        reporter.generate_csv(devices, str(output_path))
    else:
        reporter.generate_pdf(devices, str(output_path), source_label=source_label)


def saved_scans_source_label(hosts: list[dict[str, Any]]) -> str:
    """``Saved scans — bench-01 (2026-09-26 08:59 UTC), bench-02 (…)``."""
    parts = [f"{host['name']} ({format_scan_time(host.get('scanned_at'))})" for host in hosts]
    return "Saved scans — " + ", ".join(parts)


def generate_report_from_scans(request: ReportRequest, scans: list[dict[str, Any]]) -> dict[str, Any]:
    """
    Generate a report from stored scans (``source`` fleet / history) without rescanning.

    ``scans`` items are ``{"name", "machine_id", "scanned_at", "devices"}``. Devices
    keep the grades recorded when they were scanned (``preserve_grades``) and are
    tagged with their host so the report shows Host / Scanned at columns. No
    hardware, mock data, or config paths are touched.
    """
    devices: list[dict[str, Any]] = []
    hosts: list[dict[str, Any]] = []
    for scan in scans:
        host_devices = [d for d in scan.get("devices") or [] if isinstance(d, dict)]
        scanned_at = scan.get("scanned_at")
        scanned_at = scanned_at.isoformat() if isinstance(scanned_at, datetime) else scanned_at
        hosts.append(
            {
                "name": str(scan.get("name") or LOCAL_HOST_NAME),
                "machine_id": scan.get("machine_id"),
                "scanned_at": str(scanned_at) if scanned_at else None,
                "device_count": len(host_devices),
            }
        )
        for device in host_devices:
            devices.append(
                {
                    **device,
                    "machine_id": scan.get("machine_id"),
                    "machine_name": hosts[-1]["name"],
                    "host_scanned_at": hosts[-1]["scanned_at"],
                }
            )
    if not devices:
        raise ValueError(NO_SAVED_SCANS_DETAIL)

    output_path = resolve_report_output_path(request.output_file, request.format)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    # Thresholds only matter for devices without a recorded grade (legacy snapshots).
    threshold_config = build_threshold_config(None, request.grading_profile)
    reporter = report_generator_for(threshold_config, preserve_grades=True)
    _write_report(reporter, request.format, devices, output_path, saved_scans_source_label(hosts))

    resolved_path = output_path.resolve()
    return {
        "generated_at": utc_now().isoformat(),
        "output_file": str(resolved_path),
        "filename": resolved_path.name,
        "format": request.format,
        "devices_count": len(devices),
        "source": request.source,
        "hosts": hosts,
    }


def http_error_detail(exc: Exception, *, context: str) -> tuple[int, str]:
    """
    Map known exceptions to safe client-facing messages.

    Returns (status_code, detail). Unexpected errors become generic 500s;
    full exception text is logged server-side by the caller.
    """
    if isinstance(exc, ValueError):
        message = str(exc)
        # Keep short, actionable validation messages; avoid dumping paths/tool output.
        if len(message) > 200 or any(token in message for token in ("/", "\\", "Traceback")):
            return 400, f"Invalid {context} request"
        return 400, message
    if isinstance(exc, FileNotFoundError):
        return 404, f"{context.capitalize()} not found"
    if isinstance(exc, PermissionError):
        return 403, "Permission denied"
    if isinstance(exc, RuntimeError):
        message = str(exc)
        if message.startswith("Missing required tools:"):
            return 400, message
        return 400, f"{context.capitalize()} failed"
    return 500, f"{context.capitalize()} failed due to an internal error"
