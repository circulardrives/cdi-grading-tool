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

"""Tests for CLI functionality."""

from __future__ import annotations

import sys
from unittest.mock import MagicMock, patch

import pytest

from cdi_health.cli import (
    _filter_devices_by_path,
    check_prerequisites,
    cmd_export_mock,
    cmd_scan,
    cmd_validate,
    create_parser,
    scan_devices_mock,
    scan_single_mock,
)


class TestPrerequisites:
    """Test prerequisite checking."""

    @patch("shutil.which")
    def test_check_prerequisites_all_found(self, mock_which: MagicMock) -> None:
        """Test when all prerequisites are found."""
        mock_which.return_value = "/usr/bin/tool"
        missing = check_prerequisites()
        # Should return empty list if all tools found
        assert isinstance(missing, list)

    @patch("shutil.which")
    def test_check_prerequisites_some_missing(self, mock_which: MagicMock) -> None:
        """Test when some prerequisites are missing."""

        def side_effect(tool: str) -> str | None:
            if tool == "nvme":
                return "/usr/bin/nvme"
            return None

        mock_which.side_effect = side_effect
        missing = check_prerequisites()
        # Should list missing tools
        assert isinstance(missing, list)

    @patch("shutil.which")
    def test_ignore_nvme_keeps_smartctl_discovery(self, which: MagicMock) -> None:
        which.side_effect = lambda tool: None if tool in {"nvme", "smartctl"} else "/usr/bin/" + tool
        assert check_prerequisites(ignore_nvme=True, ignore_ata=True) == ["smartctl"]
        assert set(check_prerequisites()) == {"nvme", "smartctl"}


class TestScanCommands:
    """Test scan command functionality."""

    def test_scan_single_mock(self, mock_data_dir) -> None:
        """Test scanning single mock device."""
        import os

        mock_file = os.path.join(mock_data_dir, "nvme", "healthy_ssd.json")
        if os.path.exists(mock_file):
            devices = scan_single_mock(mock_file)
            assert isinstance(devices, list)
            assert len(devices) > 0

    def test_scan_devices_mock(self, mock_data_dir) -> None:
        """Test scanning mock devices from directory."""
        devices = scan_devices_mock(str(mock_data_dir))
        assert isinstance(devices, list)

    @patch("cdi_health.cli.scan_devices_mock")
    @patch("cdi_health.cli.setup_logging")
    def test_cmd_scan_mock_mode(self, mock_setup_logging: MagicMock, mock_scan: MagicMock) -> None:
        """Test scan command with mock data."""
        from argparse import Namespace

        mock_scan.return_value = [{"dut": "/dev/nvme0", "model_number": "Test"}]

        args = Namespace(
            mock_data="test/path",
            mock_file=None,
            ignore_ata=False,
            ignore_nvme=False,
            ignore_scsi=False,
            output="table",
            details=True,
            explain=False,
            device=None,
            verbose=False,
            no_color=False,
            config=None,
        )

        result = cmd_scan(args)
        assert result == 0


class TestFilterDevicesByPath:
    """Test device path filtering for ``scan --device``."""

    def test_exact_match(self) -> None:
        devs = [{"dut": "/dev/sda"}, {"dut": "/dev/sdb"}]
        assert _filter_devices_by_path(devs, "/dev/sda") == [{"dut": "/dev/sda"}]

    def test_nvme_controller_to_namespace(self) -> None:
        devs = [{"dut": "/dev/nvme0"}]
        assert _filter_devices_by_path(devs, "/dev/nvme0n1") == [{"dut": "/dev/nvme0"}]

    def test_nvme_namespace_to_controller(self) -> None:
        devs = [{"dut": "/dev/nvme0n1"}]
        assert _filter_devices_by_path(devs, "/dev/nvme0") == [{"dut": "/dev/nvme0n1"}]

    @pytest.mark.parametrize(
        ("path", "expected"),
        [
            ("/dev/nvme1", ["/dev/nvme1"]),
            ("/dev/nvme1n1", ["/dev/nvme1"]),
            ("/dev/nvme1n1p2", ["/dev/nvme1"]),
            # --device /dev/nvme12 used to return the /dev/nvme1 drive.
            ("/dev/nvme12", ["/dev/nvme12"]),
            ("/dev/nvme12n1", ["/dev/nvme12"]),
            ("/dev/nvme10", []),
            ("/dev/nvme1xyz", []),
        ],
    )
    def test_nvme_controller_numbers_are_not_prefix_matched(self, path: str, expected: list[str]) -> None:
        devs = [{"dut": "/dev/nvme1"}, {"dut": "/dev/nvme12"}, {"dut": "/dev/nvme2"}]
        assert [d["dut"] for d in _filter_devices_by_path(devs, path)] == expected

    def test_namespace_duts_are_not_prefix_matched(self) -> None:
        devs = [{"dut": "/dev/nvme1n1"}, {"dut": "/dev/nvme1n10"}, {"dut": "/dev/nvme10n1"}]
        assert [d["dut"] for d in _filter_devices_by_path(devs, "/dev/nvme1")] == ["/dev/nvme1n1", "/dev/nvme1n10"]
        assert [d["dut"] for d in _filter_devices_by_path(devs, "/dev/nvme1n1")] == ["/dev/nvme1n1"]


class TestCLIParser:
    """Test CLI argument parser."""

    def test_create_parser(self) -> None:
        """Test parser creation."""
        parser = create_parser()
        assert parser is not None
        assert parser.prog == "cdi-health"

    def test_parser_has_subcommands(self) -> None:
        """Test that parser has expected subcommands."""
        parser = create_parser()
        # Parse args without --help (which causes SystemExit)
        args = parser.parse_args(["scan", "--output", "json"])
        assert args.command == "scan"
        assert args.output == "json"

    def test_parser_validate(self) -> None:
        """Test validate subcommand parsing (#82)."""
        parser = create_parser()
        args = parser.parse_args(["validate", "--mock-data", "src/cdi_health/mock_data"])
        assert args.command == "validate"
        assert args.mock_data == "src/cdi_health/mock_data"

    def test_parser_version(self) -> None:
        """Test version argument."""
        parser = create_parser()
        with pytest.raises(SystemExit):
            parser.parse_args(["--version"])

    def test_parser_export_mock(self) -> None:
        """Test export mock subcommand parsing."""
        parser = create_parser()
        args = parser.parse_args(["export", "mock", "-o", "/tmp/mock-out"])
        assert args.command == "export"
        assert args.export_command == "mock"
        assert args.output == "/tmp/mock-out"
        assert args.no_anonymize is False


class TestValidateCommand:
    """Test validate subcommand (#82)."""

    @patch("cdi_health.cli.scan_devices_mock")
    @patch("cdi_health.cli.setup_logging")
    def test_cmd_validate_mock_ok(self, _setup: MagicMock, mock_scan: MagicMock) -> None:
        from argparse import Namespace

        mock_scan.return_value = [
            {
                "dut": "/dev/sda",
                "dut_sg": "/dev/sg0",
                "vendor": "TEST",
                "model_number": "MODEL",
                "serial_number": "SN",
                "firmware_revision": "1.0",
                "transport_protocol": "ATA",
                "media_type": "HDD",
                "cdi_grade": "A",
                "cdi_eligible": True,
                "cdi_certified": True,
                "smart_supported": True,
                "smart_enabled": True,
                "smart_status": True,
                "bytes": 1000,
                "kilobytes": 1.0,
                "megabytes": 0.001,
                "gigabytes": 0.000001,
                "terabytes": 0.0,
                "sectors": 1,
                "logical_sector_size": 512,
                "physical_sector_size": 512,
            }
        ]
        args = Namespace(
            mock_data="path",
            mock_file=None,
            ignore_ata=False,
            ignore_nvme=False,
            ignore_scsi=False,
            verbose=False,
            no_color=False,
            config=None,
        )
        assert cmd_validate(args) == 0


class TestExportMock:
    """Test export mock command."""

    @patch("cdi_health.classes.mock_export.export_mock_snapshots_to_dir")
    @patch("cdi_health.cli.scan_devices_real")
    @patch("cdi_health.cli.check_prerequisites")
    @patch("cdi_health.cli.setup_logging")
    def test_cmd_export_mock_writes(
        self,
        _setup_logging: MagicMock,
        mock_prereq: MagicMock,
        mock_scan: MagicMock,
        mock_export: MagicMock,
    ) -> None:
        """Export mock runs scan and writes snapshots."""
        from argparse import Namespace

        mock_prereq.return_value = []
        mock_scan.return_value = [
            {
                "dut": "/dev/sda",
                "transport_protocol": "ata",
                "model_number": "ModelX",
                "serial_number": "SECRET",
                "smart_status": True,
                "health_grade": "A",
            },
        ]
        mock_export.return_value = (1, 0)

        args = Namespace(
            mock_data=None,
            mock_file=None,
            ignore_ata=False,
            ignore_nvme=False,
            ignore_scsi=False,
            verbose=False,
            no_color=False,
            config=None,
            output="/tmp/x",
            no_anonymize=False,
            device=None,
        )

        assert cmd_export_mock(args) == 0
        mock_export.assert_called_once()
        call_kw = mock_export.call_args.kwargs
        assert call_kw["anonymize"] is True


import json
from argparse import Namespace

from cdi_health.cli import cmd_selftest


def _selftest_args(**overrides):
    args = Namespace(
        verbose=False,
        no_color=False,
        device=None,
        abort=False,
        status=False,
        type="short",
        wait=False,
        output="table",
    )
    for key, value in overrides.items():
        setattr(args, key, value)
    return args


def _handler_mock(*, in_progress=False, entries=None):
    handler = MagicMock()
    handler.get_current_status.return_value = {
        "in_progress": in_progress,
        "status": "short" if in_progress else "idle",
    }
    handler.get_results.return_value = {"entries": list(entries or [])}
    handler.execute_short.return_value = MagicMock(return_code=0, errors=b"")
    handler.execute_extended.return_value = MagicMock(return_code=0, errors=b"")
    return handler


_COMPLETED_ENTRY = {
    "type_string": "Short",
    "result": 0,
    "result_string": "Passed",
    "power_on_hours": 100,
}


class TestFilterDevicesByPathPartitions:
    def test_partition_matches_namespace_dut(self) -> None:
        devs = [{"dut": "/dev/nvme0n1"}]
        assert _filter_devices_by_path(devs, "/dev/nvme0n1p1") == devs

    def test_namespace_matches_partition_dut(self) -> None:
        devs = [{"dut": "/dev/nvme0n1p1"}]
        assert _filter_devices_by_path(devs, "/dev/nvme0n1") == devs

    def test_controller_matches_partition(self) -> None:
        assert _filter_devices_by_path([{"dut": "/dev/nvme0"}], "/dev/nvme0n1p1") == [{"dut": "/dev/nvme0"}]
        assert _filter_devices_by_path([{"dut": "/dev/nvme0n1p1"}], "/dev/nvme0") == [{"dut": "/dev/nvme0n1p1"}]

    def test_controller_does_not_match_bare_partition(self) -> None:
        assert _filter_devices_by_path([{"dut": "/dev/nvme1"}], "/dev/nvme1p1") == []
        assert _filter_devices_by_path([{"dut": "/dev/nvme1n1"}], "/dev/nvme1n10p1") == []


class TestSelftestAllDevices:
    def test_completed_history_still_starts_new_test(self, capsys) -> None:
        old = _handler_mock(entries=[dict(_COMPLETED_ENTRY)])
        new = _handler_mock()
        with (
            patch("cdi_health.cli.setup_logging"),
            patch("subprocess.run", return_value=MagicMock(returncode=1, stdout="")),
            patch("cdi_health.classes.devices.Device", side_effect=Exception("no device")),
            patch("cdi_health.classes.nvme_selftest.NVMeSelfTest") as MockSelfTest,
            patch("time.sleep"),
        ):
            MockSelfTest.find_supported_devices.return_value = [
                {"device": "/dev/nvme0n1", "handler": old, "supported": True},
                {"device": "/dev/nvme1n1", "handler": new, "supported": True},
            ]
            assert cmd_selftest(_selftest_args(output="json")) == 0
        old.execute_short.assert_called_once()
        new.execute_short.assert_called_once()
        parsed = json.loads(capsys.readouterr().out)
        assert all(r["test_in_progress"] for r in parsed)
        assert all(not r["test_completed"] for r in parsed)

    def test_in_progress_device_not_restarted_but_others_are(self) -> None:
        running = _handler_mock(in_progress=True)
        idle = _handler_mock()
        with (
            patch("cdi_health.cli.setup_logging"),
            patch("subprocess.run", return_value=MagicMock(returncode=1, stdout="")),
            patch("cdi_health.classes.devices.Device", side_effect=Exception("no device")),
            patch("cdi_health.classes.nvme_selftest.NVMeSelfTest") as MockSelfTest,
            patch("time.sleep"),
        ):
            MockSelfTest.find_supported_devices.return_value = [
                {"device": "/dev/nvme0n1", "handler": running, "supported": True},
                {"device": "/dev/nvme1n1", "handler": idle, "supported": True},
            ]
            assert cmd_selftest(_selftest_args(output="json")) == 0
        running.execute_short.assert_not_called()
        idle.execute_short.assert_called_once()


class TestSelftestWait:
    def _setup_wait(self, MockSelfTest, wait_handler, *, output="json"):
        initial = _handler_mock()
        MockSelfTest.find_supported_devices.return_value = [
            {"device": "/dev/nvme0n1", "handler": initial, "supported": True}
        ]
        MockSelfTest.return_value = wait_handler
        return initial

    def test_transient_status_error_does_not_exit_early(self) -> None:
        wait_handler = MagicMock()
        wait_handler.get_current_status.side_effect = [
            RuntimeError("boom"),
            {"in_progress": True},
            {"in_progress": False},
        ]
        wait_handler.get_results.return_value = {"entries": [{**_COMPLETED_ENTRY, "type": 1}]}
        with (
            patch("cdi_health.cli.setup_logging"),
            patch("subprocess.run", return_value=MagicMock(returncode=1, stdout="")),
            patch("cdi_health.classes.devices.Device", side_effect=Exception("no device")),
            patch("cdi_health.classes.nvme_selftest.NVMeSelfTest") as MockSelfTest,
            patch("time.sleep"),
        ):
            self._setup_wait(MockSelfTest, wait_handler)
            assert cmd_selftest(_selftest_args(wait=True, output="json")) == 0
        assert wait_handler.get_current_status.call_count == 3

    def test_five_consecutive_status_errors_mark_error_and_exit_nonzero(self, capsys) -> None:
        wait_handler = MagicMock()
        wait_handler.get_current_status.side_effect = RuntimeError("boom")
        wait_handler.get_results.return_value = {"entries": [{**_COMPLETED_ENTRY, "type": 1}]}
        with (
            patch("cdi_health.cli.setup_logging"),
            patch("subprocess.run", return_value=MagicMock(returncode=1, stdout="")),
            patch("cdi_health.classes.devices.Device", side_effect=Exception("no device")),
            patch("cdi_health.classes.nvme_selftest.NVMeSelfTest") as MockSelfTest,
            patch("time.sleep"),
        ):
            self._setup_wait(MockSelfTest, wait_handler)
            assert cmd_selftest(_selftest_args(wait=True, output="json")) == 1
        assert wait_handler.get_current_status.call_count == 5
        parsed = json.loads(capsys.readouterr().out)
        assert parsed[0]["test_error"]

    def test_wait_json_prints_single_summary(self, capsys) -> None:
        wait_handler = MagicMock()
        wait_handler.get_current_status.return_value = {"in_progress": False}
        wait_handler.get_results.return_value = {"entries": [{**_COMPLETED_ENTRY, "type": 1}]}
        with (
            patch("cdi_health.cli.setup_logging"),
            patch("subprocess.run", return_value=MagicMock(returncode=1, stdout="")),
            patch("cdi_health.classes.devices.Device", side_effect=Exception("no device")),
            patch("cdi_health.classes.nvme_selftest.NVMeSelfTest") as MockSelfTest,
            patch("time.sleep"),
        ):
            self._setup_wait(MockSelfTest, wait_handler)
            assert cmd_selftest(_selftest_args(wait=True, output="json")) == 0
        out = capsys.readouterr().out
        assert len(json.loads(out)) == 1
        assert out.count('"device"') == 1

    def test_wait_csv_prints_single_header(self, capsys) -> None:
        wait_handler = MagicMock()
        wait_handler.get_current_status.return_value = {"in_progress": False}
        wait_handler.get_results.return_value = {"entries": [{**_COMPLETED_ENTRY, "type": 1}]}
        with (
            patch("cdi_health.cli.setup_logging"),
            patch("subprocess.run", return_value=MagicMock(returncode=1, stdout="")),
            patch("cdi_health.classes.devices.Device", side_effect=Exception("no device")),
            patch("cdi_health.classes.nvme_selftest.NVMeSelfTest") as MockSelfTest,
            patch("time.sleep"),
        ):
            self._setup_wait(MockSelfTest, wait_handler, output="csv")
            assert cmd_selftest(_selftest_args(wait=True, output="csv")) == 0
        assert capsys.readouterr().out.count("device,model,serial") == 1
