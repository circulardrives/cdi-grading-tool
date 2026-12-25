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

"""Tests for health scoring system (binary / CDI v0.11.0 profile)."""

from __future__ import annotations

import pytest

from cdi_health.classes.config import ThresholdConfig
from cdi_health.classes.scoring import HealthScoreCalculator


@pytest.fixture(autouse=True)
def _binary_grading_profile() -> None:
    """Keep legacy scoring tests on the binary profile (v0.11.0 BC)."""
    ThresholdConfig.reset_instance()
    ThresholdConfig.get_instance().set_grading_profile("binary")
    yield
    ThresholdConfig.reset_instance()


class TestHealthScoreCalculator:
    """Test cases for HealthScoreCalculator."""

    def test_calculate_perfect_device(self) -> None:
        """Test scoring for a perfect device."""
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "NVME",  # Must use transport_protocol and be uppercase
            "smart_status": "PASSED",
            "reallocated_sectors": 0,
            "pending_sectors": 0,
            "uncorrectable_errors": 0,
            "temperature": 30,
            "percentage_used": 0,
        }

        result = calculator.calculate(device)

        assert result.score == 100
        assert result.grade == "A"
        assert result.status == "Excellent"
        assert result.is_certified is True
        assert len(result.deductions) == 0

    def test_calculate_failed_smart(self) -> None:
        """Test scoring for device with failed SMART status."""
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "NVME",  # Must use transport_protocol
            "smart_status": "FAILED",
        }

        result = calculator.calculate(device)

        # Failed SMART is a hard fail-gate, not a salvageable D grade.
        assert result.score == 0
        assert result.grade == "F"
        assert result.status == "Failed"
        assert result.is_certified is False
        assert any(d.severity == "critical" for d in result.deductions)
        assert any("SMART status failed" in d.reason for d in result.deductions)

    @pytest.mark.parametrize("smart_status", [False, "FAILED", "failed", "false", "bad"])
    def test_smart_fail_gate_forces_grade_f(self, smart_status: bool | str) -> None:
        """Partner 600-drive run: explicit SMART failures must be disposition failures."""
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "SCSI",
            "smart_supported": True,
            "smart_status": smart_status,
        }

        result = calculator.calculate(device)

        assert result.score == 0
        assert result.grade == "F"
        assert result.status == "Failed"
        assert result.is_certified is False
        assert any(d.field == "smart_status" and d.severity == "critical" for d in result.deductions)

    def test_failed_operational_state_forces_grade_f_even_when_smart_passes(self) -> None:
        """Partner 600-drive run: State=Fail with SMART passing is still a failed drive."""
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "SCSI",
            "state": "Fail",
            "smart_supported": True,
            "smart_status": "PASSED",
        }

        result = calculator.calculate(device)

        assert result.score == 0
        assert result.grade == "F"
        assert result.status == "Failed"
        assert result.is_certified is False
        assert any(d.field == "state" and d.severity == "critical" for d in result.deductions)

    def test_not_ready_tur_forces_grade_f(self) -> None:
        """TUR Not Ready is F-NO-RESPONSE (#123); state is never literal 'fail' post-3537842."""
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "SCSI",
            "state": "Not Ready",
            "smart_status": "PASSED",
        }
        result = calculator.calculate(device)
        assert result.grade == "F"
        assert result.score == 0
        assert any(d.field == "state" and "not ready" in d.reason.lower() for d in result.deductions)

    def test_unresponsive_failed_state_forces_grade_f(self) -> None:
        """Partner 600-drive run: DOA/unresponsive drives should not become Grade D."""
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "SCSI",
            "state": "Fail",
            "smart_supported": False,
            "smart_status": "UNKNOWN",
            "capacity": 0,
            "power_on_hours": 0,
        }

        result = calculator.calculate(device)

        assert result.score == 0
        assert result.grade == "F"
        assert result.status == "Failed"
        assert result.is_certified is False
        assert any(d.field == "state" and d.severity == "critical" for d in result.deductions)

    def test_unknown_smart_without_failed_state_is_not_a_hard_fail(self) -> None:
        """Missing/unknown SMART alone should not hard-fail a drive without failed state evidence."""
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "SCSI",
            "smart_supported": False,
            "smart_status": "UNKNOWN",
        }

        result = calculator.calculate(device)

        assert result.score == 100
        assert result.grade == "A"

    def test_calculate_failed_selftest(self) -> None:
        """Test scoring for device with failed self-test."""
        calculator = HealthScoreCalculator()
        # Need to provide self-test log with failed entry and correct protocol
        device = {
            "transport_protocol": "NVME",  # Must be uppercase and use transport_protocol
            "smart_status": "PASSED",
            "nvme_self_test_log": {
                "current_self_test_operation": {"value": 0, "string": "No test in progress"},
                "current_self_test_completion": 0,
                "entries": [
                    {
                        "result": 7,  # Completed: one or more segments failed (NVMe 06h)
                        "result_string": "Failed",
                        "type": 1,  # Short test
                        "type_string": "Short",
                        "completion_time": 0,
                    }
                ],
            },
        }

        result = calculator.calculate(device)

        # Failed self-test should result in score 0 and Grade F
        assert result.score == 0
        assert result.grade == "F"
        assert result.status == "Failed"
        assert result.is_certified is False
        assert any("self-test" in d.reason.lower() and "failed" in d.reason.lower() for d in result.deductions)

    def test_calculate_reallocated_sectors(self) -> None:
        """Test scoring with reallocated sectors at HDD failure threshold (10)."""
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "ATA",  # Must be uppercase and use transport_protocol
            "smart_status": "PASSED",
            "reallocated_sectors": 10,
        }

        result = calculator.calculate(device)

        # At the failure threshold, this is a critical health condition and hard-fails.
        assert result.score == 0
        assert result.grade == "F"
        assert any("reallocated" in d.reason.lower() for d in result.deductions)
        assert any(d.severity == "critical" and d.points == 10 for d in result.deductions)

    def test_grade_thresholds(self) -> None:
        """Test grade assignment at HDD sector defect boundaries."""
        calculator = HealthScoreCalculator()

        # At or below concern threshold (2): no deduction
        device_a = {
            "transport_protocol": "ATA",
            "smart_status": "PASSED",
            "reallocated_sectors": 1,
        }
        result_a = calculator.calculate(device_a)
        assert result_a.grade == "A"
        assert result_a.score == 100

        # Mid range: 5 reallocated => (5-2)/(10-2)*10 ≈ 3.75 -> 4 pts
        device_b = {
            "transport_protocol": "ATA",
            "smart_status": "PASSED",
            "reallocated_sectors": 5,
        }
        result_b = calculator.calculate(device_b)
        assert result_b.score == 96
        assert result_b.grade == "A"

    def test_hdd_reallocated_excess_beyond_failure_threshold(self) -> None:
        """Large reallocated counts on HDD should deduct beyond the M-at-F cap (CDI_HEALTH_SPEC)."""
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "ATA",
            "smart_status": "PASSED",
            "media_type": "HDD",
            "reallocated_sectors": 48,
        }
        result = calculator.calculate(device)
        # M=10 + min(40, 38*1) = 48
        assert result.score == 0
        assert result.grade == "F"
        assert any(d.field == "reallocated_sectors" and d.points == 48 for d in result.deductions)

    def test_hdd_pending_excess_with_rotation_rate(self) -> None:
        """Infer HDD from rotation_rate when media_type is unset (mock-style dicts)."""
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "ATA",
            "smart_status": "PASSED",
            "rotation_rate": 5400,
            "pending_sectors": 66,
        }
        result = calculator.calculate(device)
        # M=10 + min(40, 56) = 50
        assert result.score == 0
        assert result.grade == "F"
        assert any(d.field == "pending_sectors" and d.points == 50 for d in result.deductions)

    def test_ata_ssd_reallocated_per_sector_not_hdd_curve(self) -> None:
        """ATA SSDs use per-sector handling for reallocated count, not the HDD sector curve."""
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "ATA",
            "smart_status": "PASSED",
            "media_type": "SSD",
            "reallocated_sectors": 10,
        }
        result = calculator.calculate(device)
        assert result.score == 50
        assert any(d.field == "reallocated_sectors" and d.points == 50 for d in result.deductions)

    def test_ata_ssd_inferred_from_rotation_rate_zero(self) -> None:
        """rotation_rate 0 implies SSD — reallocated uses SSD-style scoring."""
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "ATA",
            "smart_status": "PASSED",
            "rotation_rate": 0,
            "reallocated_sectors": 4,
        }
        result = calculator.calculate(device)
        assert result.score == 80
        assert any(d.field == "reallocated_sectors" and d.points == 20 for d in result.deductions)

    def test_critical_nvme_warning_forces_grade_f(self) -> None:
        """NVMe SMART critical warning bits are a hard fail-gate."""
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "NVME",
            "smart_status": "PASSED",
            "critical_warning": 1,
        }

        result = calculator.calculate(device)

        assert result.score == 0
        assert result.grade == "F"
        assert result.is_certified is False
        assert any(d.field == "critical_warning" and d.severity == "critical" for d in result.deductions)

    def test_nvme_available_spare_uses_device_threshold(self) -> None:
        """NVMe available spare should use the drive-reported threshold when present."""
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "NVME",
            "smart_status": "PASSED",
            "available_spare": 12,
            "available_spare_threshold": 10,
        }

        result = calculator.calculate(device)

        # Above AVSPT, so not a fail-gate; in the spare D band (< 40%) the
        # binary profile adds a warning deduction (#133).
        assert result.score == 90
        assert result.grade == "A"
        assert any(d.field == "available_spare" and d.severity == "warning" for d in result.deductions)

        device["available_spare"] = 9
        result = calculator.calculate(device)

        assert result.score == 0
        assert result.grade == "F"
        assert any(d.field == "available_spare" and d.threshold == 10 for d in result.deductions)

    def test_nvme_media_errors_are_hard_failures(self) -> None:
        """NVMe media/data-integrity errors are critical, even when count is low."""
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "NVME",
            "smart_status": "PASSED",
            "media_errors": 1,
        }

        result = calculator.calculate(device)

        assert result.score == 0
        assert result.grade == "F"
        assert any(d.field == "media_errors" and d.severity == "critical" for d in result.deductions)

    def test_nvme_selftest_table_result_value_failure_forces_grade_f(self) -> None:
        """smartctl NVMe self-test JSON uses table[].self_test_result.value for failures."""
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "NVME",
            "smart_status": "PASSED",
            "nvme_self_test_log": {
                "current_self_test_operation": {"value": 0, "string": "No test in progress"},
                "table": [
                    {
                        "self_test_result": {"value": 7, "string": "Completed: failed segments"},
                        "self_test_code": {"value": 2, "string": "Extended"},
                    }
                ],
            },
        }

        result = calculator.calculate(device)

        assert result.score == 0
        assert result.grade == "F"
        assert any(d.field == "nvme_self_test" and d.severity == "critical" for d in result.deductions)

    def test_nvme_failed_count_forces_grade_f_without_log_shape(self) -> None:
        """Device parsing can precompute failed self-test count from alternate log shapes."""
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "NVME",
            "smart_status": "PASSED",
            "nvme_self_test_failed_count": 1,
        }

        result = calculator.calculate(device)

        assert result.score == 0
        assert result.grade == "F"
        assert any(d.field == "nvme_self_test" and d.severity == "critical" for d in result.deductions)

    def test_nvme_missing_selftest_history_does_not_use_poh_as_score_input(self) -> None:
        """POH is telemetry; missing self-test history should not deduct from health score."""
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "NVME",
            "smart_status": "PASSED",
            "power_on_hours": 20000,
        }

        result = calculator.calculate(device)

        assert result.score == 100
        assert result.grade == "A"
        assert not any(d.field in {"nvme_self_test", "nvme_self_test_log"} for d in result.deductions)

    def test_scsi_offline_uncorrectable_alias_is_scored(self) -> None:
        """SCSI parser stores total uncorrected errors under offline_uncorrectable_sectors."""
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "SCSI",
            "smart_status": "PASSED",
            "offline_uncorrectable_sectors": 11,
        }

        result = calculator.calculate(device)

        assert result.score == 0
        assert result.grade == "F"
        assert any(d.field == "uncorrected_errors" and d.severity == "critical" for d in result.deductions)

    def test_nvme_temp_below_drive_wctemp_is_not_failed(self) -> None:
        """61 °C against YAML 60 was a false F; drive WCTEMP/CCTEMP must win."""
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "NVME",
            "smart_status": "PASSED",
            "current_temperature": 61,
            "warning_temperature": 78,
            "maximum_temperature": 82,
            "critical_warning": 0,
            "percentage_used": 3,
            "available_spare": 100,
            "media_errors": 0,
        }

        result = calculator.calculate(device)

        assert result.grade == "A"
        assert result.score == 100
        assert not any(d.field == "current_temperature" for d in result.deductions)

    @pytest.mark.parametrize("temperature", [56, 62, 69])
    def test_nvme_with_wctemp_only_never_uses_the_yaml_ceiling(self, temperature: int) -> None:
        """A drive reporting WCTEMP but no CCTEMP failed at 62 °C against the HDD fallback of 60."""
        device = {
            "transport_protocol": "NVMe",
            "smart_status": "PASSED",
            "current_temperature": temperature,
            "warning_temperature": 70,
            "critical_warning": 0,
            "percentage_used": 3,
            "available_spare": 100,
            "media_errors": 0,
        }

        result = HealthScoreCalculator().calculate(device)

        assert result.grade == "A"
        assert not any(d.field == "current_temperature" for d in result.deductions)

    def test_nvme_with_wctemp_only_still_warns_at_its_own_threshold(self) -> None:
        device = {
            "transport_protocol": "NVMe",
            "smart_status": "PASSED",
            "current_temperature": 71,
            "warning_temperature": 70,
        }

        result = HealthScoreCalculator().calculate(device)

        assert result.grade != "F"
        assert [(d.severity, d.threshold) for d in result.deductions if d.field == "current_temperature"] == [
            ("warning", 70)
        ]

    def test_nvme_with_cctemp_only_has_no_yaml_warning_band(self) -> None:
        """56 °C drew a warning against the HDD fallback of 55 on a drive whose only limit is 85."""
        device = {
            "transport_protocol": "NVMe",
            "smart_status": "PASSED",
            "current_temperature": 56,
            "maximum_temperature": 85,
        }

        result = HealthScoreCalculator().calculate(device)

        assert result.score == 100
        assert not any(d.field == "current_temperature" for d in result.deductions)

    @pytest.mark.parametrize(
        ("temperature", "severity", "threshold"),
        [(77, None, None), (78, "warning", 78), (81, "warning", 78), (82, "critical", 82), (90, "critical", 82)],
    )
    def test_nvme_thresholds_are_inclusive(self, temperature: int, severity: str | None, threshold: int | None) -> None:
        """docs/NVME_HEALTH_POLICY.md: >= WCTEMP is a warning, >= CCTEMP is the fail-gate."""
        device = {
            "transport_protocol": "NVMe",
            "smart_status": "PASSED",
            "current_temperature": temperature,
            "warning_temperature": 78,
            "maximum_temperature": 82,
        }

        result = HealthScoreCalculator().calculate(device)

        found = [(d.severity, d.threshold) for d in result.deductions if d.field == "current_temperature"]
        assert found == ([(severity, threshold)] if severity else [])
        assert (result.grade == "F") == (severity == "critical")

    def test_ata_at_its_maximum_operating_temperature_is_not_failed(self) -> None:
        """ATA/SCSI fail above the operating maximum, not at it."""
        device = {
            "transport_protocol": "ATA",
            "media_type": "HDD",
            "smart_status": "PASSED",
            "current_temperature": 60,
            "maximum_temperature": 60,
            "reallocated_sectors": 0,
            "pending_sectors": 0,
        }

        result = HealthScoreCalculator().calculate(device)

        assert not any(d.severity == "critical" for d in result.deductions)

    def test_nvme_temp_above_drive_cctemp_is_critical(self) -> None:
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "NVME",
            "smart_status": "PASSED",
            "current_temperature": 83,
            "warning_temperature": 78,
            "maximum_temperature": 82,
        }

        result = calculator.calculate(device)

        assert result.grade == "F"
        assert result.score == 0
        assert any(
            d.field == "current_temperature" and d.severity == "critical" and d.threshold == 82
            for d in result.deductions
        )

    def test_nvme_temp_between_wctemp_and_cctemp_is_warning_not_f(self) -> None:
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "NVME",
            "smart_status": "PASSED",
            "current_temperature": 79,
            "warning_temperature": 78,
            "maximum_temperature": 82,
        }

        result = calculator.calculate(device)

        assert result.grade != "F"
        assert any(
            d.field == "current_temperature" and d.severity == "warning" and d.threshold == 78
            for d in result.deductions
        )

    def test_yaml_temp_fallback_still_applies_without_drive_limits(self) -> None:
        """ATA/SCSI without drive max still use YAML 55/60; NVMe does not."""
        calculator = HealthScoreCalculator()
        ata = {
            "transport_protocol": "ATA",
            "smart_status": "PASSED",
            "current_temperature": 61,
        }
        assert calculator.calculate(ata).grade == "F"
        assert any(
            d.field == "current_temperature" and d.severity == "critical" and d.threshold == 60
            for d in calculator.calculate(ata).deductions
        )

        nvme = {
            "transport_protocol": "NVME",
            "smart_status": "PASSED",
            "current_temperature": 61,
            "critical_warning": 0,
        }
        result = calculator.calculate(nvme)
        assert result.grade == "A"
        assert not any(d.field == "current_temperature" for d in result.deductions)

    def test_nvme_cctt_explicit_zero_limit_preserves_grade_f(self) -> None:
        from cdi_health.classes.config import ThresholdConfig

        config = ThresholdConfig()
        config.load_from_dict({"nvme": {"cctt_critical_minutes": 0}})
        calculator = HealthScoreCalculator(config)
        device = {
            "transport_protocol": "NVME",
            "smart_status": "PASSED",
            "critical_comp_time": 5,
            "warning_temp_time": 0,
            "critical_warning": 0,
        }
        result = calculator.calculate(device)
        assert result.grade == "F"
        assert any(d.field == "critical_comp_time" and d.severity == "critical" for d in result.deductions)

    def test_nvme_wctt_is_warning_not_f(self) -> None:
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "NVME",
            "smart_status": "PASSED",
            "warning_temp_time": 53,
            "critical_comp_time": 0,
            "critical_warning": 0,
        }
        result = calculator.calculate(device)
        assert result.grade != "F"
        assert any(d.field == "warning_temp_time" and d.severity == "warning" for d in result.deductions)

    def test_nvme_critical_warning_decodes_bits(self) -> None:
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "NVME",
            "smart_status": "PASSED",
            "critical_warning": 0b1010,  # AMRO + TTC
        }
        result = calculator.calculate(device)
        assert result.grade == "F"
        cw = next(d for d in result.deductions if d.field == "critical_warning")
        assert "Temperature Threshold Condition" in cw.reason
        assert "All Media Read-Only" in cw.reason

    def test_nvme_egcws_forces_grade_f(self) -> None:
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "NVME",
            "smart_status": "PASSED",
            "critical_warning": 0,
            "endurance_group_critical_warning_summary": 0b1000,  # EG read-only
        }
        result = calculator.calculate(device)
        assert result.grade == "F"
        assert any(
            d.field == "endurance_group_critical_warning_summary" and "Read-Only" in d.reason for d in result.deductions
        )

    def test_nvme_spare_fallback_uses_ten_not_ninety_seven(self) -> None:
        calculator = HealthScoreCalculator()
        # Missing AVSPT: spare 50 must pass with fallback 10
        ok = {
            "transport_protocol": "NVME",
            "smart_status": "PASSED",
            "available_spare": 50,
            "critical_warning": 0,
        }
        assert calculator.calculate(ok).grade == "A"

        bad = {
            "transport_protocol": "NVME",
            "smart_status": "PASSED",
            "available_spare": 5,
            "critical_warning": 0,
        }
        result = calculator.calculate(bad)
        assert result.grade == "F"
        assert any(d.field == "available_spare" and d.threshold == 10 for d in result.deductions)

    def test_ocp_uncorrectable_reads_force_grade_f(self) -> None:
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "NVME",
            "smart_status": "PASSED",
            "critical_warning": 0,
            "ocp_smart_log": {
                "Capacitor health": 158,
                "Uncorrectable read error count": 3,
                "Bad user nand blocks - Normalized": 100,
                "System data percent used": 0,
                "Incomplete shutdowns": 0,
                "Number of Thermal throttling events": 0,
                "Current throttling status": 0,
            },
        }
        result = calculator.calculate(device)
        assert result.grade == "F"
        assert any(d.field == "ocp_uncorrectable_read_error_count" for d in result.deductions)

    def test_ocp_healthy_log_does_not_deduct(self) -> None:
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "NVME",
            "smart_status": "PASSED",
            "critical_warning": 0,
            "ocp_smart_log": {
                "Capacitor health": 158,
                "Uncorrectable read error count": 0,
                "End to end detected errors": 0,
                "End to end corrected errors": 0,
                "Bad user nand blocks - Normalized": 100,
                "System data percent used": 0,
                "Incomplete shutdowns": 0,
                "Number of Thermal throttling events": 2,
                "Current throttling status": 0,
            },
        }
        result = calculator.calculate(device)
        assert result.grade == "A"
        assert result.score == 100
        assert not any(d.field and d.field.startswith("ocp_") for d in result.deductions)

    def test_ocp_capacitor_health_below_margin_is_critical(self) -> None:
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "NVME",
            "smart_status": "PASSED",
            "critical_warning": 0,
            "ocp_smart_log": {
                "Capacitor health": 80,
                "Uncorrectable read error count": 0,
                "Bad user nand blocks - Normalized": 100,
            },
        }
        result = calculator.calculate(device)
        assert result.grade == "F"
        assert any(d.field == "ocp_capacitor_health" for d in result.deductions)

    def test_ocp_ffff_capacitor_skipped(self) -> None:
        calculator = HealthScoreCalculator()
        device = {
            "transport_protocol": "NVME",
            "smart_status": "PASSED",
            "critical_warning": 0,
            "ocp_smart_log": {
                "Capacitor health": 0xFFFF,
                "Uncorrectable read error count": 0,
                "Bad user nand blocks - Normalized": 100,
            },
        }
        result = calculator.calculate(device)
        assert result.grade == "A"
        assert not any(d.field == "ocp_capacitor_health" for d in result.deductions)


class TestTurStateScoring:
    """#128: only a genuine Not Ready is a fail-gate."""

    def test_unknown_state_is_not_a_fail_gate(self) -> None:
        result = HealthScoreCalculator().calculate(
            {"transport_protocol": "SCSI", "state": "Unknown", "smart_status": "PASSED"}
        )
        assert result.grade != "F"
        assert not any(d.field == "state" for d in result.deductions)

    def test_ata_not_ready_without_readable_smart_still_fails(self) -> None:
        # No evidence the drive answered SMART -> keep the #123 fail-gate.
        result = HealthScoreCalculator().calculate(
            {"transport_protocol": "ATA", "state": "Not Ready", "smart_status": "PASSED"}
        )
        assert result.grade == "F"

    def test_nvme_not_ready_with_readable_smart_is_waived(self) -> None:
        result = HealthScoreCalculator().calculate(
            {
                "transport_protocol": "NVMe",
                "state": "Not Ready",
                "smart_status": True,
                "smart_data_readable": True,
                "percentage_used": 1,
                "available_spare": 100,
                "available_spare_threshold": 10,
            }
        )
        assert not any(d.field == "state" for d in result.deductions)
        assert result.grade != "F"


@pytest.mark.parametrize(
    ("code", "failed"), [(0, False), (1, False), (2, False), (5, True), (6, True), (7, True), (9, False)]
)
def test_nvme_selftest_result_codes_follow_spec(code: int, failed: bool) -> None:
    """Only NVMe 06h results 5-7 are failures; 1-4/8/9 are aborts (#130)."""
    assert HealthScoreCalculator._nvme_selftest_entry_failed({"self_test_result": {"value": code}}) is failed
