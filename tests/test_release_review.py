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

"""Cross-layer grading, CLI and self-test regressions. All hardware calls are simulated."""

from __future__ import annotations

import json
from argparse import Namespace
from unittest.mock import MagicMock, patch

import pytest

from cdi_health import cli
from cdi_health.api import services
from cdi_health.api.schemas import ScanRequest, ScanResponse, SelfTestStartRequest
from cdi_health.classes import mock_export, nvme_selftest
from cdi_health.classes.config import ThresholdConfig
from cdi_health.classes.exceptions import CommandException
from cdi_health.classes.nvme_selftest import NVMeSelfTest

PATH = "/dev/nvme0"
OLD_PASS = {"type": 1, "type_string": "Short", "result": 0, "power_on_hours": 40}


@pytest.mark.parametrize("profile", ["binary", "abcdf"])
def test_scan_has_consistent_grades_and_certification(mock_data_dir, profile):
    req = ScanRequest(mock_data=str(mock_data_dir), grading_profile=profile)
    rows = ScanResponse(**services.run_scan(req)).devices
    assert rows
    mismatches = [
        (d["model_number"], d["cdi_grade"], d["health_grade"], d["cdi_certified"], d["is_certified"])
        for d in rows
        if d["grading_status"] == "GRADED"
        and (
            d["cdi_grade"] != d["health_grade"]
            or d["cdi_certified"] != d["is_certified"]
            or d["cdi_eligible"] != d["revert_eligible"]
        )
    ]
    assert not mismatches, mismatches


def grade(config, **changes):
    cfg = ThresholdConfig()
    cfg.load_from_dict(config)
    device = dict(
        transport_protocol="NVME",
        smart_status=True,
        smart_data_readable=True,
        percentage_used=0,
        available_spare=100,
        available_spare_threshold=10,
        power_on_hours=100,
    )
    device.update(changes)
    return services._enrich_devices_with_scores([device], cfg)[0]


def test_request_limit_controls_endurance_flag():
    row = grade({"nvme": {"maximum_percentage_used": 90}}, percentage_used=95)
    assert row["final_grade"] == "C"
    assert "ENDURANCE_EXCEEDED" in row["warning_flags"]


def test_binary_missing_data_cap_survives_custom_grade_floor():
    row = grade({"grading": {"profile": "binary", "grade_bands": {"A": 85}}}, available_spare=None)
    assert "MISSING_DEFECT_DATA" in row["warning_flags"]
    assert row["final_grade"] != "A"


def test_applied_points_respect_grade_floor():
    row = grade({}, percentage_used=95, current_temperature=63, warning_temperature=60, maximum_temperature=70)
    assert row["final_grade"] == "A"
    assert row["points_deducted"] == 100 - row["health_score"]


def test_api_wait_never_credits_previous_short_pass_to_new_extended_test():
    handler = MagicMock()
    handler.execute_extended.return_value.return_code = 0
    handler.get_current_status.return_value = {"status": "idle", "in_progress": False}
    handler.get_results.return_value = {"entries": [OLD_PASS]}
    handler.get_last_test_date.return_value = None
    targets = [{"device": PATH, "supported": True, "handler": handler}]
    with patch.object(services, "_supported_nvme_targets", return_value=targets), patch("time.sleep"):
        result = services.run_selftest_start(SelfTestStartRequest(device=PATH, test_type="extended", wait=True))
    row = result["devices"][0]
    assert not row["passed"], row
    assert row["status"] == "result_unknown"
    assert row["latest_result"] is None
    assert row["recent_results"][0]["result_code"] == 0


def args(**kw):
    options = dict(
        device=None, status=False, abort=False, type="short", wait=True, output="json", verbose=False, no_color=True
    )
    return Namespace(**{**options, **kw})


def test_cli_wait_treats_unreadable_status_as_unknown(capsys):
    # Exercise the real status method. Mocking it to raise directly misses its fallback.
    initial = MagicMock()
    initial.get_current_status.return_value = {"in_progress": False}
    initial.get_results.return_value = {"entries": []}
    initial.execute_short.return_value.return_code = 0
    targets = [{"device": PATH, "handler": initial, "supported": True}]
    with (
        patch.object(cli, "setup_logging"),
        patch.object(NVMeSelfTest, "_find_nvme_cli", return_value="nvme"),
        patch.object(NVMeSelfTest, "find_supported_devices", return_value=targets),
        patch.object(NVMeSelfTest, "get_status_via_command", return_value={}),
        patch.object(NVMeSelfTest, "get_results", side_effect=CommandException("read failed")),
        patch("subprocess.run", return_value=MagicMock(returncode=1)),
        patch("time.sleep"),
    ):
        rc = cli.cmd_selftest(args())
    output = capsys.readouterr().out
    row = json.loads(output)[0]
    assert rc == 1
    assert not row["test_completed"] and row["test_result_unknown"]
    assert "5 consecutive" in row["test_error"]


def test_status_displays_history_when_fast_status_succeeds(capsys):
    with (
        patch.object(cli, "setup_logging"),
        patch.object(NVMeSelfTest, "_find_nvme_cli", return_value="nvme"),
        patch.object(NVMeSelfTest, "is_supported", return_value=True),
        patch.object(NVMeSelfTest, "get_status_via_command", return_value={"in_progress": False}),
        patch.object(NVMeSelfTest, "get_results", return_value={"entries": [OLD_PASS]}),
        patch.object(NVMeSelfTest, "get_power_on_hours", return_value=44),
        patch.object(nvme_selftest, "Command") as command,
    ):
        assert cli.cmd_selftest(args(device=PATH, status=True, output="table", wait=False)) == 0
        command.assert_not_called()
    assert "Short" in capsys.readouterr().out


def test_anonymized_export_covers_list_only_serial(tmp_path):
    device = {"transport_protocol": "NVME", "dut": PATH, "serial_number": "Not Reported"}
    raw = {"device": {"name": PATH}}
    bundle = {"list": {"Devices": [{"DevicePath": PATH + "n1", "SerialNumber": "SYNTHETIC-887766"}]}}
    with (
        patch.object(mock_export, "get_smartctl_json", return_value=raw),
        patch.object(mock_export, "collect_nvme_cli_bundle", return_value=bundle),
    ):
        assert mock_export.export_mock_snapshots_to_dir([device], tmp_path, anonymize=True) == (1, 0)
    assert "SYNTHETIC-887766" not in next(tmp_path.rglob("*.json")).read_text()


def test_nvme_list_nonzero_uses_controller_fallback():
    with (
        patch.object(NVMeSelfTest, "_find_nvme_cli", return_value="nvme"),
        patch("shutil.which", return_value="/usr/bin/nvme"),
        patch.object(nvme_selftest, "Command", return_value=MagicMock(return_code=1)),
        patch("glob.glob", return_value=[PATH, PATH + "n1", PATH + "n1p1"]),
    ):
        assert NVMeSelfTest.find_nvme_devices() == [PATH]


def fake_target(entries=()):
    handler = MagicMock()
    handler.get_current_status.return_value = {"in_progress": False}
    handler.get_results.return_value = {"entries": list(entries)}
    handler.execute_short.return_value.return_code = 0
    handler.execute_extended.return_value.return_code = 0
    return {"device": PATH, "handler": handler, "supported": True}


def simulate_cli(target, argv):
    with (
        patch.object(cli, "setup_logging"),
        patch.object(NVMeSelfTest, "find_supported_devices", return_value=[target]),
        patch("subprocess.run", return_value=MagicMock(returncode=1)),
        patch.object(nvme_selftest, "Command"),
    ):
        parser = cli.create_parser()
        try:
            return cli._dispatch_command(parser, parser.parse_args(argv))
        except SystemExit as exc:
            return exc.code


def test_selftest_rejects_mock_directory_before_hardware_access():
    target = fake_target()
    rc = simulate_cli(target, ["selftest", "--mock-data", "src/cdi_health/mock_data"])
    target["handler"].execute_short.assert_not_called()
    assert rc == 2


def test_selftest_rejects_mock_file_before_hardware_access():
    target = fake_target()
    rc = simulate_cli(target, ["selftest", "--mock-file", "src/cdi_health/mock_data/ata/healthy_hdd.json"])
    target["handler"].execute_short.assert_not_called()
    assert rc == 2


def test_selftest_rejects_ignore_nvme_before_hardware_access():
    target = fake_target()
    rc = simulate_cli(target, ["selftest", "--ignore-nvme"])
    target["handler"].execute_short.assert_not_called()
    assert rc == 2


def test_extended_test_does_not_inherit_type_from_history(capsys):
    target = fake_target([OLD_PASS])
    rc = simulate_cli(target, ["selftest", "--type", "extended", "-o", "json"])
    assert rc == 0
    target["handler"].execute_extended.assert_called_once()
    row = json.loads(capsys.readouterr().out)[0]
    assert row["test_type"].lower() == "extended"


def test_verbose_scan_stdout_is_json(capsys):
    with (
        patch.object(cli, "setup_logging"),
        patch.object(cli, "check_prerequisites", return_value=[]),
        patch.object(cli, "scan_devices_real", return_value=[{"dut": PATH, "transport_protocol": "NVME"}]),
    ):
        assert cli.cmd_scan(cli.create_parser().parse_args(["scan", "-v", "-o", "json"])) == 0
    assert len(json.loads(capsys.readouterr().out)) == 1


def test_empty_scan_stdout_is_json(capsys):
    with (
        patch.object(cli, "setup_logging"),
        patch.object(cli, "check_prerequisites", return_value=[]),
        patch.object(cli, "scan_devices_real", return_value=[]),
    ):
        assert cli.cmd_scan(cli.create_parser().parse_args(["scan", "-o", "json"])) == 0
    assert json.loads(capsys.readouterr().out) == []


def test_api_wait_distinguishes_an_unreachable_drive_from_a_verified_pass():
    inaccessible = fake_target()
    inaccessible["handler"].get_current_status.side_effect = CommandException("read failed")
    working = fake_target()
    working["device"] = "/dev/nvme1"
    handler = working["handler"]
    handler.get_current_status.side_effect = [CommandException("transient"), {"in_progress": False}]
    handler.get_results.side_effect = [{"entries": []}, {"entries": []}, {"entries": [OLD_PASS]}]
    handler.get_last_test_date.return_value = None
    with patch.object(services, "_supported_nvme_targets", return_value=[inaccessible, working]), patch("time.sleep"):
        result = services.run_selftest_start(SelfTestStartRequest(wait=True))
    assert result["summary"]["completed"] == 1
    error, passed = result["devices"]
    assert error["status"] == "status_check_failed"
    assert not error["completed"] and not error["passed"]
    assert inaccessible["handler"].get_current_status.call_count == 5
    assert passed["passed"] and passed["completed"]


def test_unchanged_same_type_pass_cannot_be_reused():
    target = fake_target([OLD_PASS])
    with patch.object(services, "_supported_nvme_targets", return_value=[target]), patch("time.sleep"):
        result = services.run_selftest_start(SelfTestStartRequest(wait=True))
    assert result["devices"][0]["status"] == "result_unknown"


def test_report_flags_old_cdi_conflicts_without_rewriting_snapshot():
    old = {"cdi_grade": "C", "health_grade": "F", "health_score": 0, "warning_flags": []}
    reporter = services.report_generator_for(ThresholdConfig(), preserve_grades=True)
    row = reporter._enrich_devices([old])[0]
    assert row["warning_flags"] == ["CONFLICTING_RECORDED_GRADES"]
    assert row["health_grade"] == "F"
    assert old["warning_flags"] == []


def test_summary_uses_the_configured_grade():
    row = grade({"grading": {"grade_bands": {"B": 81}, "grade_band_base_scores": {"C": 80}}}, percentage_used=105)
    assert row["health_score"] == 80 and row["final_grade"] == "C"
    assert services.summarize_devices([row])["warning"] == 1


def test_export_redacts_progress_and_text_only_serial(tmp_path, capsys):
    device = {"transport_protocol": "ATA", "dut": "/dev/sda", "serial_number": "SCAN-12345"}
    raw = {"smartctl": {"output": ["Serial Number: TEXT-776655"]}, "device": {"serial_number": "OTHER-9911"}}
    with patch.object(mock_export, "get_smartctl_json", return_value=raw):
        assert mock_export.export_mock_snapshots_to_dir([device], tmp_path) == (1, 0)
    output = capsys.readouterr().out + next(tmp_path.rglob("*.json")).read_text()
    for serial in ("SCAN-12345", "TEXT-776655", "OTHER-9911"):
        assert serial not in output


@pytest.mark.parametrize("fmt", ["csv", "yaml"])
def test_empty_scan_streams_keep_the_requested_format(fmt, capsys):
    with patch.object(cli, "setup_logging"), patch.object(cli, "scan_devices_mock", return_value=[]):
        assert cli.cmd_scan(cli.create_parser().parse_args(["scan", "--mock-data", "unused", "-o", fmt])) == 0
    stdout = capsys.readouterr().out.strip()
    if fmt == "yaml":
        assert stdout == "[]"
    else:
        assert len(stdout.splitlines()) == 1 and "serial_number" in stdout


def test_unreadable_preflight_does_not_start_a_second_test(capsys):
    target = fake_target()
    target["handler"].get_current_status.side_effect = CommandException("unknown operation")
    assert simulate_cli(target, ["selftest", "-o", "json"]) == 1
    target["handler"].execute_short.assert_not_called()
    assert json.loads(capsys.readouterr().out)[0]["test_result_unknown"]
