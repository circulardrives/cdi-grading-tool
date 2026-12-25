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

"""Offline report CLI integration tests."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from cdi_health.cli import cmd_report, create_parser


def _report(path: Path, target: Path, *extra: str) -> int:
    args = create_parser().parse_args(["report", "--from", str(path), "--output-file", str(target), *extra])
    with (
        patch("cdi_health.cli.check_prerequisites") as checks,
        patch("cdi_health.cli.scan_devices_real") as scan,
        patch("cdi_health.cli.scan_devices_mock") as mock,
        patch("cdi_health.classes.reporter.grade_for_output") as grade,
    ):
        code = cmd_report(args)
        checks.assert_not_called()
        scan.assert_not_called()
        mock.assert_not_called()
        grade.assert_not_called()
        return code


def test_saved_scan_cli_array_and_api_object(tmp_path: Path) -> None:
    path = tmp_path / "drive.json"
    devices = [{"health_grade": "D", "health_score": 45, "serial_number": "A-01", "transport_protocol": "ATA"}]
    path.write_text(json.dumps(devices))
    output = tmp_path / "report.csv"
    assert _report(path, output, "--format", "csv") == 0
    with output.open(encoding="utf-8-sig") as file:
        (row,) = csv.DictReader(file)
    assert row["Grade"] == "D"
    assert row["Serial"] == "A-01"
    path.write_text(json.dumps({"devices": devices, "machine_id": "host-a", "scanned_at": "2026-10-31T13:29:00Z"}))
    output = tmp_path / "report.html"
    assert _report(path, output) == 0
    html = output.read_text()
    assert "Saved scan" in html
    assert "A-01" in html
    assert "host-a" in html


@pytest.mark.parametrize("text", ["invalid", "[]", '[{"serial_number":"test"}]', '{"devices":[1]}'])
def test_reject_invalid_or_ungraded_source(tmp_path: Path, text: str) -> None:
    path = tmp_path / "drive.json"
    path.write_text(text)
    output = tmp_path / "report.html"
    assert _report(path, output) == 1
    assert not output.exists()


def test_refuse_overwriting_input_and_regrading(tmp_path: Path) -> None:
    path = tmp_path / "dump.json"
    payload = '[{"health_grade":"A"}]'
    path.write_text(payload)
    assert _report(path, path) == 1
    assert path.read_text() == payload
    assert _report(path, tmp_path / "dump.html", "--grading-profile", "binary") == 2
    assert _report(path, tmp_path / "dump.html", "--mock-data", "anything") == 2
