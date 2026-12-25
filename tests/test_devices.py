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

"""Unit tests for Device / Devices / protocol parsers."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from cdi_health.classes.devices import ATAProtocol, Device, Devices
from cdi_health.classes.exceptions import CommandException
from cdi_health.classes.mock import MockSG3Utils, MockSmartctl, create_mock_device
from cdi_health.classes.revert import (
    FLAG_MISSING_DEFECT_DATA,
    FLAG_POH_NOT_REPORTED,
    FLAG_SMART_RESET_SUSPECTED,
    FLAG_TUR_NOT_READY,
    FLAG_TUR_UNAVAILABLE,
    fail_reason_codes,
    missing_defect_data,
    warning_flags,
)
from cdi_health.classes.scoring import HealthScoreCalculator


@pytest.fixture
def mock_data_dir() -> Path:
    return Path(__file__).parent.parent / "src" / "cdi_health" / "mock_data"


def _load_mock(mock_data_dir: Path, *parts: str) -> dict:
    with (mock_data_dir.joinpath(*parts)).open() as f:
        return json.load(f)


def _device_from_mock(mock_data: dict, *, sg3: MockSG3Utils | None = None) -> Device:
    device_id = mock_data.get("device", {}).get("name", "/dev/mock0")
    smartctl = MockSmartctl(device_id=device_id, mock_data=mock_data)
    sg = sg3 or MockSG3Utils(device_id=device_id)
    return Device(device_id=device_id, smartctl_provider=smartctl, sg3utils_provider=sg)


class TestDeviceReady:
    """is_ready / are_ready (#73)."""

    def test_is_ready_uses_state(self, mock_data_dir: Path) -> None:
        data = _load_mock(mock_data_dir, "ata", "healthy_hdd.json")
        device = _device_from_mock(data)
        assert device.state == "Ready"
        assert device.is_ready is True

        device.state = "Not Ready"
        assert device.is_ready is False

    def test_are_ready_all_dicts(self) -> None:
        devices = Devices.__new__(Devices)
        devices.devices = [{"state": "Ready"}, {"state": "Ready"}]
        assert devices.are_ready is True

        devices.devices = [{"state": "Ready"}, {"state": "Not Ready"}]
        assert devices.are_ready is False

    def test_are_ready_empty(self) -> None:
        devices = Devices.__new__(Devices)
        devices.devices = []
        assert devices.are_ready is True


class TestGetSmartAttributeById:
    """Selector modes for get_smart_attribute_by_id (#81)."""

    SAMPLE = [
        {
            "id": 5,
            "value": 100,
            "worst": 99,
            "threshold": 10,
            "flags": {"value": 1, "string": "POSR--"},
            "raw": {"value": 42, "string": "42"},
        }
    ]

    def test_raw_default(self) -> None:
        assert ATAProtocol.get_smart_attribute_by_id(self.SAMPLE, attribute_id=5) == 42

    def test_actual_value(self) -> None:
        assert ATAProtocol.get_smart_attribute_by_id(self.SAMPLE, attribute_id=5, actual_value=True) == 100

    def test_worst_value(self) -> None:
        assert ATAProtocol.get_smart_attribute_by_id(self.SAMPLE, attribute_id=5, worst_value=True) == 99

    def test_threshold(self) -> None:
        assert ATAProtocol.get_smart_attribute_by_id(self.SAMPLE, attribute_id=5, threshold=True) == 10

    def test_flags(self) -> None:
        flags = ATAProtocol.get_smart_attribute_by_id(self.SAMPLE, attribute_id=5, flags=True)
        assert flags == {"value": 1, "string": "POSR--"}

    def test_missing_returns_default(self) -> None:
        assert ATAProtocol.get_smart_attribute_by_id(self.SAMPLE, attribute_id=999, default=-1) == -1


class TestATAProtocol:
    def test_healthy_hdd(self, mock_data_dir: Path) -> None:
        data = _load_mock(mock_data_dir, "ata", "healthy_hdd.json")
        device = _device_from_mock(data)
        assert device.transport_protocol == "ATA"
        assert device.media_type == "HDD"
        assert device.smart_status is True
        assert device.pending_sectors == 0
        assert device.uncorrectable_errors == 0
        assert device.pending_reallocated_sectors == device.pending_sectors
        assert device.offline_uncorrectable_sectors == device.uncorrectable_errors
        assert device.cdi_grade in {"A", "B", "C", "D", "F"}

    def test_ata_ssd_without_rotation_rate_classifies_ssd(self, mock_data_dir: Path) -> None:
        data = _load_mock(mock_data_dir, "ata", "SDSSDH3_512G_healthy.json")
        data = copy.deepcopy(data)
        data.pop("rotation_rate", None)
        device = _device_from_mock(data)
        assert device.media_type == "SSD"
        assert device.transport_protocol == "ATA"


class TestNVMeProtocol:
    def test_health_log_maps_temperature(self, mock_data_dir: Path) -> None:
        data = _load_mock(mock_data_dir, "nvme", "KCD81VUG6T40_healthy.json")
        device = _device_from_mock(data)
        assert device.transport_protocol == "NVMe"
        expected = data["nvme_smart_health_information_log"]["temperature"]
        assert device.current_temperature == expected
        assert device.percentage_used == data["nvme_smart_health_information_log"]["percentage_used"]
        assert isinstance(device.smart_status, bool)

    def test_parses_composite_temp_thresholds_from_smartctl_output(self, mock_data_dir: Path) -> None:
        """NVMe WCTEMP/CCTEMP from smartctl text must drive scoring, not YAML 60 °C."""
        data = _load_mock(mock_data_dir, "nvme", "SSDPEK1A118GA_healthy.json")
        device = _device_from_mock(data)
        assert device.warning_temperature == 70
        assert device.maximum_temperature == 78
        assert device.warning_temp_time == 1
        assert device.critical_comp_time == 0
        # Drive at 61 °C is below manufacturer WCTEMP — must not Grade F.
        # WCTT=1 yields a warning deduction only.
        device.current_temperature = 61
        device.apply_health_grade()
        assert device.cdi_grade == "A"


class TestSCSIProtocol:
    def test_error_counter_log(self, mock_data_dir: Path) -> None:
        data = _load_mock(mock_data_dir, "scsi", "healthy_sas.json")
        device = _device_from_mock(data)
        assert device.transport_protocol == "SCSI"
        assert device.uncorrectable_errors == 0
        assert device.offline_uncorrectable_sectors == 0
        assert device.reallocated_sectors == 0  # grown defects


class TestDeviceErrorPaths:
    def test_malformed_smartctl_json_raises(self) -> None:
        smartctl = MagicMock()
        smartctl.get_all_as_json.side_effect = CommandException("Failed to parse smartctl JSON")
        sg = MockSG3Utils(device_id="/dev/sda")
        with pytest.raises(CommandException, match="Failed to parse"):
            Device(device_id="/dev/sda", smartctl_provider=smartctl, sg3utils_provider=sg)

    def test_sg_map26_false_falls_back_to_block_path(self, mock_data_dir: Path) -> None:
        data = _load_mock(mock_data_dir, "ata", "healthy_hdd.json")
        device_id = data["device"]["name"]

        class FailingMapSG(MockSG3Utils):
            def sg_map26(self):
                return False

        sg = FailingMapSG(device_id=device_id)
        smartctl = MockSmartctl(device_id=device_id, mock_data=data)
        device = Device(device_id=device_id, smartctl_provider=smartctl, sg3utils_provider=sg)
        assert device.dut_sg == device_id


class TestCreateMockDeviceHelper:
    def test_create_mock_device_ata(self, mock_data_dir: Path) -> None:
        device = create_mock_device(json_file=mock_data_dir / "ata" / "healthy_hdd.json")
        assert device.media_type == "HDD"
        assert device.is_ready is True


class TestATASelfTestScoring:
    def test_failed_ata_selftest_is_grade_f(self) -> None:
        from cdi_health.classes.config import ThresholdConfig

        ThresholdConfig.reset_instance()
        ThresholdConfig.get_instance().set_grading_profile("binary")
        try:
            calculator = HealthScoreCalculator()
            device = {
                "transport_protocol": "ATA",
                "media_type": "HDD",
                "smart_status": True,
                "smart_self_tests": [
                    {
                        "type": {"value": 1, "string": "Short offline"},
                        "status": {"value": 7, "string": "Completed: read failure", "passed": False},
                        "lifetime_hours": 100,
                    }
                ],
            }
            result = calculator.calculate(device)
            assert result.grade == "F"
            assert result.score == 0
            assert any("self-test" in d.reason.lower() for d in result.deductions)
        finally:
            ThresholdConfig.reset_instance()

    def test_passed_ata_selftest_no_deduction(self) -> None:
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "ATA",
            "media_type": "HDD",
            "smart_status": True,
            "smart_self_tests": [
                {
                    "status": {"value": 0, "string": "Completed without error", "passed": True},
                }
            ],
        }
        result = calculator.calculate(device)
        assert result.grade == "A"
        assert not any("self-test" in d.reason.lower() for d in result.deductions)


class _StaticTurSG(MockSG3Utils):
    """MockSG3Utils returning a fixed TUR state."""

    tur_state = "Ready"

    def test_unit_ready(self) -> str:
        return self.tur_state


def _sg_with_state(device_id: str, state: str | None) -> MockSG3Utils:
    sg = _StaticTurSG(device_id=device_id)
    sg.tur_state = state
    return sg


class TestTurStateGrading:
    """TUR Unknown / ATA-NVMe Not Ready must not auto-fail drives (#128)."""

    @pytest.mark.parametrize(
        "rel",
        [("ata", "healthy_hdd.json"), ("nvme", "SSDPE2KE032T8_healthy.json"), ("scsi", "healthy_sas.json")],
    )
    def test_unknown_tur_does_not_fail(self, mock_data_dir: Path, rel: tuple[str, str]) -> None:
        data = _load_mock(mock_data_dir, *rel)
        device_id = data.get("device", {}).get("name", "/dev/mock0")
        device = _device_from_mock(data, sg3=_sg_with_state(device_id, "Unknown"))
        assert device.state == "Unknown"
        assert device.cdi_grade != "F"
        d = device.to_dict(pop=True)
        result = HealthScoreCalculator().calculate(d)
        assert not any(x.field == "state" for x in result.deductions)
        assert FLAG_TUR_UNAVAILABLE in warning_flags(d)

    def test_provider_returning_none_is_unknown(self, mock_data_dir: Path) -> None:
        data = _load_mock(mock_data_dir, "ata", "healthy_hdd.json")
        device = _device_from_mock(data, sg3=_sg_with_state(data["device"]["name"], None))
        assert device.state == "Unknown"

    @pytest.mark.parametrize("rel", [("ata", "healthy_hdd.json"), ("nvme", "SSDPE2KE032T8_healthy.json")])
    def test_ata_nvme_not_ready_with_valid_smart_is_waived(self, mock_data_dir: Path, rel: tuple[str, str]) -> None:
        data = _load_mock(mock_data_dir, *rel)
        device_id = data.get("device", {}).get("name", "/dev/mock0")
        device = _device_from_mock(data, sg3=_sg_with_state(device_id, "Not Ready"))
        assert device.state == "Not Ready"
        assert device.cdi_grade != "F"
        d = device.to_dict(pop=True)
        result = HealthScoreCalculator().calculate(d)
        assert "F-NO-RESPONSE" not in fail_reason_codes(result.deductions)
        assert FLAG_TUR_NOT_READY in warning_flags(d)

    def test_scsi_genuine_not_ready_still_fails(self, mock_data_dir: Path) -> None:
        data = _load_mock(mock_data_dir, "scsi", "healthy_sas.json")
        device_id = data.get("device", {}).get("name", "/dev/mock0")
        device = _device_from_mock(data, sg3=_sg_with_state(device_id, "Not Ready"))
        assert device.cdi_grade == "F"
        result = HealthScoreCalculator().calculate(device.to_dict(pop=True))
        assert "F-NO-RESPONSE" in fail_reason_codes(result.deductions)


class TestPowerOnHoursUnknown:
    """POH is never faked to 0 (#129)."""

    @pytest.mark.parametrize("rel", [("ata", "healthy_hdd.json"), ("nvme", "SSDPE2KE032T8_healthy.json")])
    def test_not_ready_keeps_real_poh(self, mock_data_dir: Path, rel: tuple[str, str]) -> None:
        data = _load_mock(mock_data_dir, *rel)
        expected = data["power_on_time"]["hours"]
        assert expected > 0
        device_id = data.get("device", {}).get("name", "/dev/mock0")
        device = _device_from_mock(data, sg3=_sg_with_state(device_id, "Not Ready"))
        assert device.power_on_hours == expected

    @pytest.mark.parametrize(
        "rel",
        [("ata", "healthy_hdd.json"), ("nvme", "SSDPE2KE032T8_healthy.json"), ("scsi", "healthy_sas.json")],
    )
    @pytest.mark.parametrize("state", ["Ready", "Not Ready", "Unknown"])
    def test_missing_poh_is_not_reported_not_zero(self, mock_data_dir: Path, rel: tuple[str, str], state: str) -> None:
        data = copy.deepcopy(_load_mock(mock_data_dir, *rel))
        data.pop("power_on_time", None)
        device_id = data.get("device", {}).get("name", "/dev/mock0")
        device = _device_from_mock(data, sg3=_sg_with_state(device_id, state))
        assert device.power_on_hours == "Not Reported"
        d = device.to_dict(pop=True)
        flags = warning_flags(d)
        assert FLAG_POH_NOT_REPORTED in flags
        assert FLAG_SMART_RESET_SUSPECTED not in flags

    def test_unknown_poh_with_many_power_cycles_is_not_smart_reset(self) -> None:
        # Previously POH forced to "0" + power cycles >= 100 tripped §15.1.
        device = {"transport_protocol": "ATA", "power_on_hours": "Not Reported", "power_cycle_count": 5000}
        flags = warning_flags(device)
        assert FLAG_SMART_RESET_SUSPECTED not in flags
        assert FLAG_POH_NOT_REPORTED in flags

    def test_not_ready_ata_high_poh_still_age_capped(self, mock_data_dir: Path) -> None:
        # A fake 0 used to defeat the §5 age cap; the real POH must drive it.
        data = copy.deepcopy(_load_mock(mock_data_dir, "ata", "healthy_hdd.json"))
        data["power_on_time"] = {"hours": 65000}
        device_id = data["device"]["name"]
        device = _device_from_mock(data, sg3=_sg_with_state(device_id, "Not Ready"))
        result = HealthScoreCalculator().calculate(device.to_dict(pop=True))
        assert device.power_on_hours == 65000
        assert result.age_cap_grade == "D"

    def test_ungraded_failure_record_not_flagged(self) -> None:
        record = Devices._ungraded_placeholder({"name": "/dev/sdz", "error": "open failed"})
        assert FLAG_POH_NOT_REPORTED not in warning_flags(record)


def _drop_ata_attrs(data: dict, *ids: int) -> dict:
    data = copy.deepcopy(data)
    table = data["ata_smart_attributes"]["table"]
    data["ata_smart_attributes"]["table"] = [a for a in table if a.get("id") not in ids]
    return data


class TestMissingDefectData:
    """Missing critical defect data must not grade as a clean A (#134)."""

    @pytest.mark.parametrize("profile", ["abcdf", "binary"])
    def test_scsi_missing_grown_defects(self, mock_data_dir: Path, profile: str) -> None:
        from cdi_health.classes.config import get_config

        get_config().set_grading_profile(profile)
        data = copy.deepcopy(_load_mock(mock_data_dir, "scsi", "healthy_sas.json"))
        data.pop("scsi_grown_defect_list", None)
        device = _device_from_mock(data)
        assert device.reallocated_sectors is None  # not a -1 sentinel
        d = device.to_dict(pop=True)
        assert FLAG_MISSING_DEFECT_DATA in warning_flags(d)
        assert device.cdi_grade != "A"
        result = HealthScoreCalculator().calculate(d)
        assert result.grade == "B"
        assert any(x.field == "missing_defect_data" for x in result.deductions)

    def test_scsi_legacy_minus_one_sentinel_is_missing(self) -> None:
        device = {
            "transport_protocol": "SCSI",
            "smart_status": True,
            "reallocated_sectors": -1,
            "uncorrectable_errors": 0,
        }
        assert missing_defect_data(device) == ["grown_defects"]
        assert HealthScoreCalculator().calculate(device).grade == "B"

    @pytest.mark.parametrize("attr_ids", [(5,), (197,), (5, 197)])
    def test_ata_hdd_missing_realloc_or_pending(self, mock_data_dir: Path, attr_ids: tuple[int, ...]) -> None:
        data = _drop_ata_attrs(_load_mock(mock_data_dir, "ata", "healthy_hdd.json"), *attr_ids)
        device = _device_from_mock(data)
        d = device.to_dict(pop=True)
        assert FLAG_MISSING_DEFECT_DATA in warning_flags(d)
        assert device.cdi_grade == "B"
        if 5 in attr_ids:
            assert device.reallocated_sectors is None
            assert "reallocated_sectors" not in HealthScoreCalculator().calculate(d).attribute_grades

    def test_ata_hdd_missing_optional_198_not_flagged(self, mock_data_dir: Path) -> None:
        data = _drop_ata_attrs(_load_mock(mock_data_dir, "ata", "healthy_hdd.json"), 198)
        device = _device_from_mock(data)
        assert device.uncorrectable_errors is None
        assert FLAG_MISSING_DEFECT_DATA not in warning_flags(device.to_dict(pop=True))
        assert device.cdi_grade == "A"

    def test_ata_ssd_without_197_not_flagged(self, mock_data_dir: Path) -> None:
        # Many SSDs (Samsung, Intel) legitimately omit 197; only 5 is critical.
        data = _drop_ata_attrs(_load_mock(mock_data_dir, "ata", "MK000960GWSSD_healthy.json"), 197, 198)
        device = _device_from_mock(data)
        assert device.media_type == "SSD"
        assert FLAG_MISSING_DEFECT_DATA not in warning_flags(device.to_dict(pop=True))
        assert device.cdi_grade == "A"

    def test_nvme_missing_available_spare(self, mock_data_dir: Path) -> None:
        data = copy.deepcopy(_load_mock(mock_data_dir, "nvme", "SSDPE2KE032T8_healthy.json"))
        data["nvme_smart_health_information_log"].pop("available_spare", None)
        device = _device_from_mock(data)
        assert device.available_spare is None
        d = device.to_dict(pop=True)
        assert FLAG_MISSING_DEFECT_DATA in warning_flags(d)
        assert device.cdi_grade == "B"
        result = HealthScoreCalculator().calculate(d)
        # Unknown spare is not assumed 100 and not a fail-gate either
        assert not any(x.field == "available_spare" for x in result.deductions)

    def test_grade_cap_is_configurable(self, mock_data_dir: Path) -> None:
        from cdi_health.classes.config import get_config

        get_config().load_from_dict({"grading": {"missing_defect_data_grade_cap": "C"}})
        data = copy.deepcopy(_load_mock(mock_data_dir, "scsi", "healthy_sas.json"))
        data.pop("scsi_grown_defect_list", None)
        assert _device_from_mock(data).cdi_grade == "C"

    def test_ungraded_record_not_flagged(self) -> None:
        record = Devices._ungraded_placeholder({"name": "/dev/sdz", "error": "open failed", "protocol": "ATA"})
        assert missing_defect_data(record) == []


def _ata_ssd_with_wear(mock_data_dir: Path, model: str, attributes: list[dict]) -> dict:
    """ATA SSD smartctl JSON with the given wear attributes and no Device Statistics wear."""
    data = copy.deepcopy(_load_mock(mock_data_dir, "ata", "MK000960GWSSD_healthy.json"))
    data["model_name"] = model
    data["rotation_rate"] = 0
    data.pop("ata_device_statistics", None)
    base = [a for a in data["ata_smart_attributes"]["table"] if a["id"] in (5, 9, 12)]
    data["ata_smart_attributes"]["table"] = base + attributes
    return data


def _attr(attr_id: int, name: str, value: int, raw: int = 0) -> dict:
    return {"id": attr_id, "name": name, "value": value, "worst": value, "thresh": 0, "raw": {"value": raw}}


class TestATASSDWearSemantics:
    """Per-vendor ATA SSD wear attribute semantics (#135)."""

    def test_micron_202_percent_lifetime_remain_is_remaining(self, mock_data_dir: Path) -> None:
        # New Micron drive: normalized 100 = 100% life remaining -> 0% used (was 100% used).
        data = _ata_ssd_with_wear(
            mock_data_dir, "Micron_5300_MTFDDAK960TDS", [_attr(202, "Percent_Lifetime_Remain", 100, 0)]
        )
        device = _device_from_mock(data)
        assert device.ssd_percentage_used_endurance == 0
        assert device.cdi_grade == "A"

    def test_crucial_202_by_vendor_when_name_unknown(self, mock_data_dir: Path) -> None:
        data = _ata_ssd_with_wear(mock_data_dir, "Crucial_CT500MX200SSD1", [_attr(202, "Unknown_SSD_Attribute", 93)])
        assert _device_from_mock(data).ssd_percentage_used_endurance == 7

    def test_kingston_231_ssd_life_left_is_remaining(self, mock_data_dir: Path) -> None:
        data = _ata_ssd_with_wear(mock_data_dir, "KINGSTON SA400S37240G", [_attr(231, "SSD_Life_Left", 97)])
        assert _device_from_mock(data).ssd_percentage_used_endurance == 3

    def test_kingston_231_by_vendor_when_name_unknown(self, mock_data_dir: Path) -> None:
        data = _ata_ssd_with_wear(mock_data_dir, "KINGSTON SV300S37A120G", [_attr(231, "Unknown_Attribute", 90)])
        assert _device_from_mock(data).ssd_percentage_used_endurance == 10

    def test_samsung_177_wear_leveling_count(self, mock_data_dir: Path) -> None:
        data = _ata_ssd_with_wear(
            mock_data_dir, "Samsung SSD 860 EVO 500GB", [_attr(177, "Wear_Leveling_Count", 88, 150)]
        )
        assert _device_from_mock(data).ssd_percentage_used_endurance == 12

    def test_intel_233_media_wearout_indicator(self, mock_data_dir: Path) -> None:
        data = _ata_ssd_with_wear(mock_data_dir, "INTEL SSDSC2KB480G8", [_attr(233, "Media_Wearout_Indicator", 98)])
        assert _device_from_mock(data).ssd_percentage_used_endurance == 2

    def test_used_named_attribute_reads_raw(self, mock_data_dir: Path) -> None:
        data = _ata_ssd_with_wear(mock_data_dir, "Generic SSD", [_attr(202, "Perc_Rated_Life_Used", 100, 42)])
        assert _device_from_mock(data).ssd_percentage_used_endurance == 42

    def test_unknown_semantics_are_not_guessed(self, mock_data_dir: Path) -> None:
        # Unknown vendor + generic name: normalized 100 used to read as 100% used (F-ENDURANCE).
        data = _ata_ssd_with_wear(mock_data_dir, "Generic SSD", [_attr(202, "Unknown_SSD_Attribute", 100)])
        device = _device_from_mock(data)
        assert device.ssd_percentage_used_endurance is None
        assert device.cdi_grade != "F"

    def test_resolve_prefers_name_over_vendor_rule(self) -> None:
        from cdi_health.classes.devices import WEAR_USED, resolve_wear_semantics

        attr = _attr(202, "Percent_Lifetime_Used", 10, 90)
        assert resolve_wear_semantics(attr, "Crucial_CT500MX200SSD1")[0] == WEAR_USED


class TestVendorPrefixDetection:
    """HGST / Toshiba / WDC prefixes were dead behind a digit guard (#135)."""

    @pytest.mark.parametrize(
        ("model", "brand"),
        [
            ("HUS726T4TALA6L4", "HGST"),
            ("HUSMM1640ASS204", "HGST"),
            ("THNSNJ256GCSU", "Toshiba"),
            ("WDC-WD40EFRX", "Western Digital"),
            ("MB4000GCWDC", "HPE"),
            ("SSDSC2KB480G8", "Intel"),
        ],
    )
    def test_prefix_detection(self, model: str, brand: str) -> None:
        assert Device.determine_brand_by_model_number_starts_with(model) == brand

    def test_brand_list_shared(self) -> None:
        from cdi_health.classes.devices import KNOWN_BRANDS

        assert len(KNOWN_BRANDS) == len(set(KNOWN_BRANDS))
        assert Device.determine_brand_by_model_number("KINGSTON SA400") == "KINGSTON"
        assert Device.determine_model_by_model_number("KINGSTON SA400") == "SA400"


class TestDevicesScanWithoutDrives:
    def test_scan_without_devices_key_is_zero_devices(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """smartctl --scan-open -j omits "devices" when none are visible; that is not an error."""
        from cdi_health.classes import devices as devices_module

        class FakeCommand:
            def __init__(self, command: str, **_kwargs) -> None:
                self.command = command

            def run(self) -> None:
                pass

            def get_return_code(self) -> int:
                return 0

            def has_errors(self) -> bool:
                return False

            def get_output(self) -> str:
                return json.dumps({"json_format_version": [1, 0], "smartctl": {"exit_status": 0}})

        monkeypatch.setattr(devices_module, "Command", FakeCommand)
        monkeypatch.setattr(devices_module.Smartctl, "get_smartctl_path", lambda self: "/usr/sbin/smartctl")

        devices = Devices(dev_root="/nonexistent-cdi-test-dev")

        assert devices.devices == []
        assert devices.failures == []


class TestSynologySataDevices:
    """Synology DSM 7.x exposes SATA disks only as /dev/sataN (not in --scan-open)."""

    @staticmethod
    def _fake_dev(tmp_path: Path, *names: str) -> Path:
        dev = tmp_path / "dev"
        dev.mkdir()
        for name in names:
            (dev / name).touch()
        return dev

    @staticmethod
    def _install_fake_commands(
        monkeypatch: pytest.MonkeyPatch, scan_devices: list[dict], smart_json: dict
    ) -> list[str]:
        from cdi_health.classes import devices as devices_module
        from cdi_health.classes import tools as tools_module

        issued: list[str] = []

        class FakeCommand:
            def __init__(self, command: str, **_kwargs) -> None:
                self.command = command
                issued.append(command)

            def run(self) -> None:
                pass

            def get_return_code(self) -> int:
                # sg_map26 fails (no sg node) so the block path is used; TUR/smartctl succeed
                return 1 if "sg_map26" in self.command else 0

            def has_errors(self) -> bool:
                return False

            def get_errors(self) -> bytes:
                return b""

            def get_output(self) -> bytes:
                if "--scan-open" in self.command:
                    return json.dumps({"devices": scan_devices}).encode()
                if "--xall" in self.command:
                    return json.dumps(smart_json).encode()
                return b""

        monkeypatch.setattr(devices_module, "Command", FakeCommand)
        monkeypatch.setattr(tools_module, "Command", FakeCommand)
        monkeypatch.setattr(tools_module, "resolve_tool_path", lambda name, fallback=None: f"/usr/sbin/{name}")
        monkeypatch.setattr(tools_module.SG3Utils, "_path_cache", {})
        return issued

    def test_sata_disks_added_as_ata_with_d_sat(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mock_data_dir: Path
    ) -> None:
        dev = self._fake_dev(tmp_path, "sata1", "sata2", "sata10", "sata1p1", "sata2p5", "satax", "sda")
        smart = _load_mock(mock_data_dir, "ata", "healthy_hdd.json")
        issued = self._install_fake_commands(monkeypatch, [], smart)

        devices = Devices(dev_root=str(dev))

        expected = [str(dev / "sata1"), str(dev / "sata2"), str(dev / "sata10")]
        assert [d["name"] for d in devices.scanned] == expected
        assert all(d["protocol"] == "ATA" and d["type"] == "sat" for d in devices.scanned)
        assert [d["name"] for d in devices.ata_devices] == expected
        assert len(devices.devices) == 3
        assert devices.failures == []

        smart_cmds = sorted(c for c in issued if "--xall" in c)
        assert smart_cmds == sorted(f"sudo /usr/sbin/smartctl -d sat --xall {path} --json=ov" for path in expected)

    def test_sata_disk_already_in_scan_not_duplicated(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mock_data_dir: Path
    ) -> None:
        dev = self._fake_dev(tmp_path, "sata1")
        smart = _load_mock(mock_data_dir, "ata", "healthy_hdd.json")
        scan = [
            {"name": str(dev / "sata1"), "info_name": "x", "type": "sat", "protocol": "ATA"},
            {"name": "/dev/sda", "info_name": "/dev/sda", "type": "sat", "protocol": "ATA"},
        ]
        issued = self._install_fake_commands(monkeypatch, scan, smart)

        devices = Devices(dev_root=str(dev))

        assert [d["name"] for d in devices.scanned] == [str(dev / "sata1"), "/dev/sda"]
        smart_cmds = sorted(c for c in issued if "--xall" in c)
        # Preserve SAT passthrough reported during discovery, including USB bridges.
        assert smart_cmds == sorted(
            [
                "sudo /usr/sbin/smartctl -d sat --xall /dev/sda --json=ov",
                f"sudo /usr/sbin/smartctl -d sat --xall {dev / 'sata1'} --json=ov",
            ]
        )

    def test_ignore_ata_skips_sata_disks(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        dev = self._fake_dev(tmp_path, "sata1")
        self._install_fake_commands(monkeypatch, [], {})

        devices = Devices(ignore_ata=True, dev_root=str(dev))

        assert devices.scanned == []
        assert devices.devices == []

    def test_missing_dev_root_is_zero_extra_devices(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self._install_fake_commands(monkeypatch, [], {})

        devices = Devices(dev_root=str(tmp_path / "does-not-exist"))

        assert devices.scanned == []


class TestNvmeSelfTestFailedCount:
    """NVMe Log Page 06h: results 5-7 are failures; 1-4, 8 and 9 are aborts (#130)."""

    @staticmethod
    def _device(tmp_path: Path, results: list[int]) -> dict:
        source = Path(__file__).parent.parent / "src/cdi_health/mock_data/nvme/SSDPE2KE032T8_healthy.json"
        payload = json.loads(source.read_text(encoding="utf-8"))
        payload["nvme_self_test_log"] = {
            "current_self_test_operation": {"value": 0, "string": "No self-test in progress"},
            "table": [
                {"self_test_code": {"value": 2}, "self_test_result": {"value": result}, "power_on_hours": 100 + index}
                for index, result in enumerate(results)
            ],
        }
        capture = tmp_path / "nvme.json"
        capture.write_text(json.dumps(payload), encoding="utf-8")
        return create_mock_device(json_file=str(capture)).to_dict(pop=True)

    def test_aborted_test_is_not_a_failure(self, tmp_path: Path) -> None:
        """Result 1 is what the tool's own abort leaves in the log; it failed the drive under binary."""
        device = self._device(tmp_path, [1, 0])
        assert device["nvme_self_test_failed_count"] == 0

        from cdi_health.classes.config import ThresholdConfig

        ThresholdConfig.reset_instance()
        try:
            ThresholdConfig.get_instance().set_grading_profile("binary")
            score = HealthScoreCalculator().calculate(device)
        finally:
            ThresholdConfig.reset_instance()
        assert score.grade != "F"
        assert not any("self-test" in d.reason.lower() for d in score.deductions)

    @pytest.mark.parametrize("result", [5, 6, 7])
    def test_real_failures_are_counted(self, tmp_path: Path, result: int) -> None:
        assert self._device(tmp_path, [result, 0])["nvme_self_test_failed_count"] == 1

    @pytest.mark.parametrize("result", [0, 1, 2, 3, 4, 8, 9, 15])
    def test_pass_abort_and_unused_are_not_counted(self, tmp_path: Path, result: int) -> None:
        assert self._device(tmp_path, [result])["nvme_self_test_failed_count"] == 0


class TestScsiIdentityKeys:
    """smartctl 7.3 renamed the SCSI identity keys; both spellings must be read."""

    SOURCE = Path(__file__).parent.parent / "src/cdi_health/mock_data/scsi/healthy_sas.json"

    @staticmethod
    def _device(tmp_path: Path, payload: dict) -> dict:
        capture = tmp_path / "sas.json"
        capture.write_text(json.dumps(payload), encoding="utf-8")
        return create_mock_device(json_file=str(capture)).to_dict(pop=True)

    def test_smartctl_7_2_bare_keys(self, tmp_path: Path) -> None:
        """Every SAS drive scanned with smartctl 7.2 showed "Not Reported" for all three."""
        payload = json.loads(self.SOURCE.read_text(encoding="utf-8"))
        assert "vendor" in payload and "scsi_vendor" not in payload

        device = self._device(tmp_path, payload)

        assert device["vendor"] == "SEAGATE"
        assert device["model_number"] == "ST600MM0026"
        assert device["firmware_revision"] == "0004"
        assert device["interface_link"] == "SAS"

    def test_smartctl_7_3_prefixed_keys(self, tmp_path: Path) -> None:
        payload = json.loads(self.SOURCE.read_text(encoding="utf-8"))
        for bare in ("vendor", "product", "model_name", "revision"):
            payload[f"scsi_{bare}"] = payload.pop(bare)
        payload.pop("transport_protocol")
        payload["scsi_transport_protocol"] = {"name": "SAS (SPL-4)", "value": 6}

        device = self._device(tmp_path, payload)

        assert device["vendor"] == "SEAGATE"
        assert device["model_number"] == "ST600MM0026"
        assert device["firmware_revision"] == "0004"
        # A readable name, not the repr of smartctl's {"name": ..., "value": ...} object.
        assert device["interface_link"] == "SAS (SPL-4)"
        assert device["transport_version"] == "SAS (SPL-4)"

    def test_unreported_identity_stays_not_reported(self, tmp_path: Path) -> None:
        payload = json.loads(self.SOURCE.read_text(encoding="utf-8"))
        for key in ("vendor", "product", "model_name", "revision"):
            payload.pop(key)

        device = self._device(tmp_path, payload)

        assert device["vendor"] == "Not Reported"
        assert device["firmware_revision"] == "Not Reported"


# --- tests/test_devices.py ---
from cdi_health.classes.devices import Device


def test_determine_brand_by_model_number_case_insensitive():
    assert Device.determine_brand_by_model_number("Samsung SSD 870 EVO 500GB") == "SAMSUNG"
    assert Device.determine_brand_by_model_number("Micron_5300_MTFD") == "MICRON"
    assert Device.determine_brand_by_model_number("Crucial CT500MX500SSD1") == "CRUCIAL"
    assert Device.determine_brand_by_model_number("samsung 990 pro") == "SAMSUNG"
    assert Device.determine_brand_by_model_number("SAMSUNG 990 PRO") == "SAMSUNG"
    assert Device.determine_brand_by_model_number("UnknownDrive XYZ123") is None
    assert Device.determine_brand_by_model_number(None) is None


def test_determine_brand_by_model_number_starts_with_case_insensitive():
    assert Device.determine_brand_by_model_number_starts_with("mz-v7e500bw") == "Samsung"
    assert Device.determine_brand_by_model_number_starts_with("MZ7KD1T9") == "Samsung"
    assert Device.determine_brand_by_model_number_starts_with("st500lm021") == "Seagate"
    assert Device.determine_brand_by_model_number_starts_with("ST500LM021") == "Seagate"
    assert Device.determine_brand_by_model_number_starts_with("hus728t8") == "HGST"
    assert Device.determine_brand_by_model_number_starts_with("ssdsdn2") == "Intel"
    assert Device.determine_brand_by_model_number_starts_with("thnsf810") == "Toshiba"
    assert Device.determine_brand_by_model_number_starts_with("wdc-wd10ezex") == "Western Digital"
    assert Device.determine_brand_by_model_number_starts_with("mb123456") == "HPE"
    assert Device.determine_brand_by_model_number_starts_with("mk123456") == "HPE"
    assert Device.determine_brand_by_model_number_starts_with("mb12") is None
    assert Device.determine_brand_by_model_number_starts_with("") is None
    assert Device.determine_brand_by_model_number_starts_with(None) is None
