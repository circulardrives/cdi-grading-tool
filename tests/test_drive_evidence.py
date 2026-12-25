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

"""Regression coverage for hardware evidence, classification and grading policy."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cdi_health.classes import evidence
from cdi_health.classes.config import ConfigError, ThresholdConfig
from cdi_health.classes.devices import Devices
from cdi_health.classes.formatter import CSVFormatter, JSONFormatter
from cdi_health.classes.mock import create_mock_device
from cdi_health.classes.reporter import ReportGenerator
from cdi_health.classes.scoring import HealthScoreCalculator
from cdi_health.classes.tools import Smartctl


@pytest.mark.parametrize(
    ("minutes", "grade"),
    [(0, "A"), (1, "B"), (59, "B"), (60, "C"), (199, "C"), (274, "C"), (599, "C"), (600, "D"), (986, "D")],
)
@pytest.mark.parametrize("profile", ["abcdf", "binary"])
def test_lifetime_heat(profile, minutes, grade):
    cfg = ThresholdConfig()
    cfg.load_from_dict({"grading": {"profile": profile}})
    calculator = HealthScoreCalculator(cfg)
    drive = {"transport_protocol": "NVMe", "smart_status": True, "critical_comp_time": minutes, "available_spare": 99}
    score = calculator.calculate(drive)
    assert score.grade == grade
    assert calculator.get_grade(score.score) == grade
    assert not score.fail_gates
    assert calculator.calculate(dict(drive, critical_warning=2)).grade == "F"
    assert calculator.calculate(dict(drive, current_temperature=73, maximum_temperature=73)).grade == "F"


def test_lifetime_heat_override():
    cfg = ThresholdConfig()
    cfg.load_from_dict({"nvme": {"cctt_bands": {"C": 15}, "cctt_critical_minutes": 300}})
    calculator = HealthScoreCalculator(cfg)
    assert [
        calculator.calculate({"transport_protocol": "NVMe", "critical_comp_time": m}).grade for m in (14, 15, 300, 301)
    ] == ["B", "C", "C", "F"]


@pytest.mark.parametrize(
    "bad",
    [
        {"cctt_bands": {"C": 600}},
        {"cctt_bands": {"C": 0}},
        {"cctt_bands": {"B": 1.5}},
        {"cctt_critical_minutes": False},
        {"cctt_critical_minutes": -10},
    ],
)
def test_invalid_heat_policy_rejected(bad):
    with pytest.raises(ConfigError):
        ThresholdConfig().load_from_dict({"nvme": bad})


@pytest.mark.parametrize(
    "model",
    [
        "INTEL SSDSC2BA012T4",
        "MICRON 5300",
        "Samsung PM883",
        "KINGSTON SEDC500",
        "Seagate Exos X16",
        "TOSHIBA MG08ACA16TE",
    ],
)
def test_dc_age_cap_and_override(model):
    calculator = HealthScoreCalculator()
    drive = {"transport_protocol": "ATA", "model_number": model, "power_on_hours": 38369, "smart_status": True}
    score = calculator.calculate(drive)
    assert (score.drive_class, score.grade) == ("enterprise", "A")
    assert "model" in score.drive_class_reason
    assert calculator.calculate(dict(drive, drive_class="consumer")).grade == "B"


def test_named_power_loss_protection_only():
    row = {
        "transport_protocol": "ATA",
        "power_on_hours": 38369,
        "smart_attributes": [{"id": 175, "name": "Vendor_Specific"}],
    }
    assert HealthScoreCalculator().calculate(row).grade == "B"
    row["smart_attributes"][0]["name"] = "Power_Loss_Cap_Test"
    assert HealthScoreCalculator().calculate(row).grade == "A"


@pytest.mark.parametrize(("defects", "errors", "poh"), [(13, 6, 3192), (31, 0, 3190), (19, 11, 3172), (49, 0, 30160)])
def test_scsi_resale_examples(defects, errors, poh):
    drive = {
        "transport_protocol": "SCSI",
        "smart_status": True,
        "grown_defects": defects,
        "uncorrected_errors": errors,
        "power_on_hours": poh,
    }
    result = HealthScoreCalculator().calculate(drive)
    assert result.grade == "C" and result.is_certified and not result.fail_gates


@pytest.mark.parametrize(("value", "grade"), [(0, "A"), (4, "B"), (22, "C"), (51, "D"), (101, "F")])
@pytest.mark.parametrize("media", ["HDD", "SSD"])
def test_ata_defect_bands(media, value, grade):
    result = HealthScoreCalculator().calculate(
        {"transport_protocol": "ATA", "smart_status": True, "media_type": media, "reallocated_sectors": value}
    )
    assert result.grade == grade


@pytest.mark.parametrize(
    ("entry", "failed"),
    [
        ({"result": {"value": 0, "string": "Completed without error"}}, False),
        ({"result": {"value": 6}}, True),
        ({"result": {"value": 2}}, False),
        ({"status": {"value": 112}}, True),
        ({"status": {"value": 240, "string": "in progress"}}, False),
        ({"status": {"string": "Aborted by host", "passed": False}}, False),
    ],
)
def test_selftest_ata_and_scsi(entry, failed):
    assert HealthScoreCalculator._ata_scsi_selftest_entry_failed(entry) is failed


def test_megaraid_volume_requires_confirmed_driver_channel_and_physical_targets(tmp_path):
    volume = {"name": "/dev/sda", "type": "scsi", "protocol": "SCSI"}
    targets = [{"name": "/dev/bus/0", "type": f"megaraid,{slot}", "protocol": "SCSI"} for slot in (2, 3)]
    buses = evidence.megaraid_buses([volume, *targets])
    assert buses == {"0"}
    assert not evidence.is_megaraid_volume(volume, buses, tmp_path)
    driver = tmp_path / "scsi_host/host0/proc_name"
    driver.parent.mkdir(parents=True)
    driver.write_text("megaraid_sas\n")
    device = tmp_path / "block/sda/device"
    device.parent.mkdir(parents=True)
    for channel in range(4):
        target = tmp_path / f"0:{channel}:0:0"
        target.mkdir()
        device.symlink_to(target)
        assert evidence.is_megaraid_volume(volume, buses, tmp_path) == (channel >= 2)
        device.unlink()
    device.symlink_to(tmp_path / "0:2:0:0")
    assert not evidence.is_megaraid_volume(volume, {"1"}, tmp_path)
    assert not evidence.is_megaraid_volume(volume, set(), tmp_path)
    assert not evidence.is_megaraid_volume(dict(volume, type="megaraid,3"), buses, tmp_path)
    assert not evidence.megaraid_buses([dict(targets[0], open_error="busy"), dict(targets[1], type="unknown")])
    driver.write_text("other_driver")
    assert not evidence.is_megaraid_volume(volume, buses, tmp_path)


def test_two_megaraid_drives_share_a_bus(monkeypatch, tmp_path):
    from cdi_health.classes.devices import Command

    scan = [{"name": "/dev/bus/0", "type": f"megaraid,{n}", "protocol": "SCSI"} for n in (3, 5)]
    scan.append({"name": "/dev/bus/1", "type": "unknown", "protocol": "SCSI"})
    scan.append({"name": "/dev/sda", "type": "sat+megaraid,missing", "protocol": "ATA"})
    monkeypatch.setattr(Command, "run", lambda self: None)
    monkeypatch.setattr(Command, "get_return_code", lambda self: 0)
    monkeypatch.setattr(Command, "get_output", lambda self: json.dumps({"devices": scan}))

    def fake_smart(self):
        assert self.dut == "/dev/bus/0"
        assert f"-d {self.device_type} " in self.get_all_device_information_command
        return {
            "device": {"protocol": "SCSI"},
            "scsi_grown_defect_list": 0,
            "scsi_error_counter_log": {
                "read": {"total_uncorrected_errors": 0},
                "write": {"total_uncorrected_errors": 0},
            },
            "serial_number": self.device_type,
            "smart_status": {"passed": True},
        }

    monkeypatch.setattr(Smartctl, "get_all_as_json", fake_smart)
    drives = Devices(dev_root=str(tmp_path)).devices
    assert [(d["transport"], d["serial_number"], d["cdi_grade"]) for d in drives[:2]] == [
        ("megaraid,3", "megaraid,3", "A"),
        ("megaraid,5", "megaraid,5", "A"),
    ]
    assert drives[2]["ungraded_reasons"] == drives[3]["ungraded_reasons"] == ["RAID_PASSTHROUGH_FAILURE"]


@pytest.mark.parametrize(
    "kind", ["sat", "usbjmicron", "sntasmedia", "sntrealtek", "sat+megaraid,3", "cciss,10", "areca,1/2"]
)
def test_smart_passthrough(kind):
    assert evidence.passthrough_type(kind) == kind
    assert f"-d {kind} " in Smartctl("/dev/sda", device_type=kind).get_all_device_information_command
    assert evidence.passthrough_type(kind + " --xall") is None


def test_incomplete_passthrough(monkeypatch):
    monkeypatch.setattr(evidence, "_query", lambda *_: pytest.fail("hardware probe in mock"))
    drive = create_mock_device(
        mock_data={
            "device": {"protocol": "ATA", "name": "/dev/sda", "type": "usbjmicron"},
            "model_name": "generic",
            "ata_smart_attributes": {"table": [{"id": 5, "raw": {"value": 0}}]},
        }
    )
    assert drive.grading_status == "UNGRADED"
    assert "PASSTHROUGH_INCOMPLETE" in drive.warning_flags


def test_locked_smr_mock(monkeypatch):
    monkeypatch.setattr(evidence, "_query", lambda *_: pytest.fail("hardware probe in mock"))
    drive = create_mock_device(
        mock_data={
            "device": {"protocol": "ATA", "name": "/dev/sda", "type": "sat"},
            "smart_status": {"passed": True},
            "model_name": "WDC WD40EFAX-00",
            "sedutil_query": "Locked = Y, LockingEnabled = Y, LockingSupported = Y",
        }
    )
    row = json.loads(JSONFormatter().format([drive.to_dict(pop=True)]))[0]
    assert row["final_grade"] == "UNGRADED"
    assert row["security_locked"] and row["sed_locking_enabled"]
    assert "F-SECURITY-LOCK" in row["fail_reason_codes"]
    assert "SMR_DRIVE" in row["warning_flags"]


@pytest.mark.parametrize(
    ("log", "state", "verified"),
    [
        ({}, "unknown", None),
        ({"sstat": 1}, "completed", False),
        ({"sstat": "0x101"}, "completed", True),
        ({"sstat": 258}, "in progress", None),
        ({"sstat": 259}, "failed", None),
        ({"sstat": -1}, "unknown", None),
        ({"nvme0": {"sstat": {"status": "(1) completed successfully", "global_erased": 1}}}, "completed", True),
        ({"nvme0": {"sstat": {"status": "(1) completed successfully"}}}, "completed", None),
    ],
)
def test_nvme_log_read_only(monkeypatch, log, state, verified):
    calls = []

    def record(*args):
        calls.append(args)
        return json.dumps(log) if args[0] == "nvme" else ""

    monkeypatch.setattr(evidence, "_query", record)
    result = evidence.collect_evidence({}, "/dev/nvme0n1", live=True)
    assert calls == [("sedutil-cli", "--query", "/dev/nvme0n1"), ("nvme", "sanitize-log", "/dev/nvme0", "-o", "json")]
    assert result["sanitize_status"] == state and result["erase_verified"] is verified


def test_zoned():
    fields = evidence.collect_evidence({"zoned_device": {"capabilities": "host_aware"}}, "/dev/sda", live=False)
    assert fields["recording_type"] == "host-aware"
    assert evidence.collect_evidence({"model_name": "WD80EFAX"}, "/dev/sda", live=False)["recording_type"] == "unknown"


def test_firmware_and_grading_evidence_in_reports(tmp_path: Path):
    drive = {
        "transport_protocol": "SCSI",
        "vendor": "HP",
        "model_number": "MO0400JFFCF",
        "firmware_revision": "HPD7",
        "smart_status": True,
    }
    rows = json.loads(JSONFormatter().format([drive, dict(drive, firmware_revision="HPD8")]))
    assert "FIRMWARE_ADVISORY" in rows[0]["warning_flags"]
    assert "FIRMWARE_ADVISORY" not in rows[1]["warning_flags"]
    assert rows[0]["firmware_advisories"][0]["severity"] == "critical"
    assert "support.hpe.com" in CSVFormatter().format([drive])
    reporter = ReportGenerator()
    path = tmp_path / "report.html"
    reporter.generate_html([drive], str(path))
    assert "support.hpe.com" in path.read_text()
    reporter.generate_csv([drive], str(tmp_path / "report.csv"))
    assert "support.hpe.com" in (tmp_path / "report.csv").read_text()


@pytest.mark.parametrize(
    "invalid", [{"vendor": "("}, {"versions": "HPD7"}, {"url": "file:///local"}, {"severity": "unknown"}]
)
def test_firmware_rules_validation(invalid):
    rule = dict(vendor="X", model="Y", versions=["1"], severity="warning", url="https://example.org")
    with pytest.raises(ConfigError):
        ThresholdConfig().load_from_dict({"firmware_advisories": [{**rule, **invalid}]})


def test_report_assets_embedded_offline(tmp_path):
    path = tmp_path / "offline.html"
    ReportGenerator().generate_html([{"transport_protocol": "SCSI", "smart_status": True}], str(path))
    html = path.read_text()
    assert "@import" not in html and "<script src=" not in html
    assert "<script>" in html and 'query.addEventListener("input", filter)' in html
    assert "data-default-tab" not in html
    assert "data:font/woff2;base64," in html
    assert ".evidence-card {" in html
