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

"""Render a recorded CLI or API scan without new measurements or grade calculations."""

from __future__ import annotations

import json
from argparse import Namespace
from datetime import datetime
from pathlib import Path
from typing import Any

from cdi_health.classes.reporter import ReportGenerator
from cdi_health.logger import get_logger

logger = get_logger(__name__)


def _saved_devices(source: Path) -> list[dict[str, Any]]:
    """Accept the CLI JSON array and API history or scan objects."""
    payload = json.loads(source.read_text(encoding="utf-8-sig"))
    header = payload if isinstance(payload, dict) else {}
    devices = header.get("devices") if isinstance(payload, dict) else payload
    if not isinstance(devices, list) or not devices:
        raise ValueError("Expected a nonempty JSON scan array or an object containing devices")
    for device in devices:
        if not isinstance(device, dict) or not (device.get("final_grade") or device.get("health_grade")):
            raise ValueError("Every device must have a recorded grade. Raw SMART data is not a saved scan.")
        if header.get("scanned_at") or header.get("machine_id"):
            device["machine_name"] = str(header.get("machine_id") or "Local API")
            device["host_scanned_at"] = header.get("scanned_at")
    return devices


def saved_report(args: Namespace) -> int:
    """Generate a report from saved decisions only. Never fall back to a live scan."""
    options = ("mock_data", "mock_file", "config", "grading_profile", "ignore_nvme", "ignore_ata", "ignore_scsi")
    if any(getattr(args, option, None) for option in options):
        logger.error("--from cannot be combined with scan, filtering or grading options")
        return 2

    source = Path(args.saved_scan)
    target = Path(args.output_file or f"cdi-report-{datetime.now():%Y%m%d-%H%M%S}.{args.format}")
    try:
        if target.exists() and target.samefile(source):
            raise ValueError("Output must be different from the input scan")
        devices = _saved_devices(source)
        reporter = ReportGenerator(preserve_grades=True)
        label = f"Saved scan — {source.name}"
        if args.format == "csv":
            reporter.generate_csv(devices, str(target))
        elif args.format == "html":
            reporter.generate_html(devices, str(target), source_label=label)
        else:
            reporter.generate_pdf(devices, str(target), source_label=label)
        logger.info("Report generated: %s", target)
    except Exception as error:
        logger.error("Cannot render saved scan: %s", error, exc_info=args.verbose)
        return 1
    return 0
