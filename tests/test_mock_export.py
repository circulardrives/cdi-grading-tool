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

"""Tests for mock export / anonymization helpers."""

from __future__ import annotations

from cdi_health.classes.mock_export import (
    anonymize_serial,
    deep_replace_str,
    nvme_controller_from_dut,
)


def test_anonymize_serial_edge_cases() -> None:
    assert anonymize_serial("", 3) == "MOCK000003"
    assert anonymize_serial("Not Reported", 1) == "MOCK000001"
    assert anonymize_serial("123456", 5) == "MOCK000005"


def test_anonymize_serial_letter_prefix() -> None:
    assert anonymize_serial("AB1234567", 2) == "AB000002"


def test_nvme_controller_from_dut() -> None:
    assert nvme_controller_from_dut("/dev/nvme0n1") == "/dev/nvme0"
    assert nvme_controller_from_dut("/dev/nvme196n1") == "/dev/nvme196"
    assert nvme_controller_from_dut("/dev/nvme0") == "/dev/nvme0"
    assert nvme_controller_from_dut("/dev/sda") == "/dev/sda"


def test_deep_replace_str_nested() -> None:
    obj = {"a": "prefix-SECRET-suffix", "b": [{"x": "SECRET"}]}
    assert deep_replace_str(obj, "SECRET", "X") == {"a": "prefix-X-suffix", "b": [{"x": "X"}]}
    assert deep_replace_str({"k": 1}, "OLD", "NEW") == {"k": 1}


import json

from cdi_health.classes import mock_export
from cdi_health.classes.mock_export import (
    _filter_nvme_list_for_device,
    anonymize_json,
    export_mock_snapshots_to_dir,
)


def _run_export(monkeypatch, tmp_path, device, smartctl_data, nvme_bundle):
    monkeypatch.setattr(mock_export, "get_smartctl_json", lambda device_path: smartctl_data)
    monkeypatch.setattr(mock_export, "collect_nvme_cli_bundle", lambda device_path: nvme_bundle)
    written, skipped = export_mock_snapshots_to_dir([device], tmp_path, anonymize=True, progress=lambda _msg: None)
    assert (written, skipped) == (1, 0)
    files = list(tmp_path.rglob("*.json"))
    assert len(files) == 1
    text = files[0].read_text(encoding="utf-8")
    return json.loads(text), text


def test_filter_nvme_list_keeps_only_same_controller() -> None:
    paths = [
        "/dev/nvme1",
        "/dev/nvme1n1",
        "/dev/nvme1n1p1",
        "/dev/nvme1n2",
        "/dev/nvme10",
        "/dev/nvme10n1",
        "/dev/nvme11n1",
        "/dev/nvme2n1",
        "/dev/nvme1n",
        "/dev/nvme1n1p",
    ]
    list_data = {"Devices": [{"DevicePath": p} for p in paths]}
    expected = ["/dev/nvme1", "/dev/nvme1n1", "/dev/nvme1n1p1", "/dev/nvme1n2"]
    for dut in ("/dev/nvme1", "/dev/nvme1n1"):
        filtered = _filter_nvme_list_for_device(list_data, dut)
        assert [d["DevicePath"] for d in filtered["Devices"]] == expected


def test_filter_nvme_list_nvme0_does_not_keep_nvme10() -> None:
    list_data = {"Devices": [{"DevicePath": p} for p in ("/dev/nvme0", "/dev/nvme0n1", "/dev/nvme10n1", "/dev/nvme10")]}
    filtered = _filter_nvme_list_for_device(list_data, "/dev/nvme0n1")
    assert [d["DevicePath"] for d in filtered["Devices"]] == [
        "/dev/nvme0",
        "/dev/nvme0n1",
    ]


def test_anonymize_json_not_reported_falls_back_to_data_serial() -> None:
    data = {
        "serial_number": "AB1234567",
        "smartctl": {"output": ["Serial Number: AB1234567", "Model: Example"]},
    }
    result = anonymize_json(data, 2, "Not Reported")
    assert result["serial_number"] == "AB000002"
    assert all("AB1234567" not in line for line in result["smartctl"]["output"])
    assert "AB000002" in result["smartctl"]["output"][0]


def test_anonymize_json_not_reported_with_no_real_serial() -> None:
    data = {
        "serial_number": "Not Reported",
        "smartctl": {"output": ["Serial Number: Not Reported"]},
    }
    result = anonymize_json(data, 1, "Not Reported")
    assert result["serial_number"] == "MOCK000001"


def test_export_masks_real_serial_when_device_serial_not_reported(monkeypatch, tmp_path) -> None:
    device = {
        "dut": "/dev/nvme1n1",
        "transport_protocol": "nvme",
        "model_number": "TestDrive",
        "serial_number": "Not Reported",
        "smart_status": True,
    }
    smartctl_data = {
        "serial_number": "REAL123456",
        "smartctl": {"output": ["Serial Number: REAL123456"]},
    }
    nvme_bundle = {
        "list": {"Devices": [{"DevicePath": "/dev/nvme1n1", "SerialNumber": "REAL123456"}]},
        "id_ctrl": {"sn": "REAL123456", "mn": "TestDrive"},
    }
    payload, text = _run_export(monkeypatch, tmp_path, device, smartctl_data, nvme_bundle)
    assert "REAL123456" not in text
    assert payload["serial_number"] == "REA000000"
    assert payload["nvme_cli"]["id_ctrl"]["sn"] == "REA000000"
    assert all("REAL123456" not in line for line in payload["smartctl"]["output"])


def test_export_masks_serials_when_device_serial_missing(monkeypatch, tmp_path) -> None:
    device = {
        "dut": "/dev/nvme1n1",
        "transport_protocol": "nvme",
        "model_number": "TestDrive",
        "smart_status": True,
    }
    smartctl_data = {
        "serial_number": "SC987654",
        "smartctl": {"output": ["Serial Number: SC987654"]},
    }
    nvme_bundle = {"id_ctrl": {"sn": "NVME111222", "mn": "TestDrive"}}
    payload, text = _run_export(monkeypatch, tmp_path, device, smartctl_data, nvme_bundle)
    assert "SC987654" not in text
    assert "NVME111222" not in text
    assert payload["serial_number"] == "SC000000"
    assert payload["nvme_cli"]["id_ctrl"]["sn"] == "NVM000000"
    assert all("SC987654" not in line for line in payload["smartctl"]["output"])
