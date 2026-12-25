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
Health Scoring System for CDI Health

Supports two selectable grading profiles (issues #115 / #125):

``binary`` (aliases: passfail, cdi)
    CDI v0.11.0-compatible behaviour. Critical fail-gates (SMART failed,
    operational Not Ready/Fail, threshold breaches, any failed self-test)
    force Grade F / score 0. Otherwise numeric 0–100 deductions map to A–F.
    No POH age cap. Certification is Yes/No (true/false).

``abcdf`` (aliases: revert, graduated) — default
    Revert Drive Grading Standard v2.0 three-stage pipeline:
    Stage 1 — Universal fail-gates (§4): failed SMART status, failed/Not Ready
    operational state, and protocol-specific critical conditions (including
    any per-attribute F band, e.g. grown defects > 100) go to Grade F.
    Stage 2 — Age cap (§5): power-on hours cap the maximum achievable grade
    by drive class (enterprise vs consumer), when age_cap.enabled.
    Stage 3 — Graduated defect scoring (§6–§10, §12): per-attribute A–F
    bands; worst-attribute-wins (§12.4); multi-factor degradation (§12.5);
    final = worse(age_cap, defect) (§12.6). Certification is tri-state
    (§12.7): A/B/C=true, D=Advisory, F=false.

Select via ``grading.profile`` in thresholds.yaml, ThresholdConfig, or
``--grading-profile binary|abcdf``.
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import Any

from cdi_health.classes.config import (
    GRADING_PROFILE_ABCDF,
    GRADING_PROFILE_BINARY,
    ThresholdConfig,
    get_config,
)
from cdi_health.classes.evidence import drive_classification, matched_advisories
from cdi_health.classes.nvme_selftest import classify_result
from cdi_health.classes.revert import missing_defect_data, tur_not_ready_waived

# Grade ordering, best to worst
GRADE_ORDER: tuple[str, ...] = ("A", "B", "C", "D", "F")
_GRADE_RANK: dict[str, int] = {g: i for i, g in enumerate(GRADE_ORDER)}

# Health status tiers map 1:1 onto the five grades
STATUS_BY_GRADE: dict[str, str] = {
    "A": "Excellent",
    "B": "Good",
    "C": "Fair",
    "D": "Poor",
    "F": "Failed",
}


def worst_grade(*grades: str) -> str:
    """Return the worst (lowest) of the given letter grades."""
    return max(grades, key=lambda g: _GRADE_RANK.get(g, 0))


@dataclass
class ScoreDeduction:
    """Represents a deduction from the health score."""

    reason: str
    points: int
    severity: str  # "info", "warning", "critical"
    field: str = None
    value: Any = None
    threshold: Any = None
    # Graduated per-attribute band grade (Revert Standard §6–§10). When set,
    # this deduction represents an attribute graded B or worse and the display
    # shows the band grade instead of a raw point value.
    attribute_grade: str = None

    def __str__(self) -> str:
        if self.attribute_grade is not None:
            prefix = f"{self.reason}: {self.value}" if self.value is not None else self.reason
            return f"{prefix} [grade {self.attribute_grade}]"
        if self.threshold is not None:
            return f"{self.reason}: {self.value} (threshold: {self.threshold}) [-{self.points}]"
        return f"{self.reason} [-{self.points}]"


@dataclass
class HealthScore:
    """Complete health score with breakdown (Revert Standard three-stage pipeline)."""

    score: int
    grade: str
    status: str
    deductions: list[ScoreDeduction]
    is_certified: bool
    # Tri-state certification per §12.7 / #118: "true" (A/B/C), "Advisory" (D), "false" (F)
    certification: str = "false"
    # Human-readable certification rationale (§12.7 / #118)
    certification_rationale: str = ""
    # Drive class used for age-cap table selection (§5): "consumer" | "enterprise"
    drive_class: str = "consumer"
    drive_class_reason: str = ""
    firmware_advisories: list[dict] = dataclass_field(default_factory=list)
    # Stage 2 age-cap grade (§5 / #115); "A" means no cap applied
    age_cap_grade: str = "A"
    # Stage 3 defect-only grade after worst-attribute-wins + multi-factor (§12.4/§12.5)
    defect_grade: str = "A"
    # Per-attribute band grades: field -> {"value": ..., "grade": ...} (§13 attribute_grades)
    attribute_grades: dict = dataclass_field(default_factory=dict)
    # Whether §12.5 multi-factor degradation escalated the defect grade
    multi_factor_applied: bool = False
    # Stage 1 fail-gate reasons (empty when no universal fail-gate fired)
    fail_gates: list = dataclass_field(default_factory=list)
    # Active grading profile used to produce this score (#115 / #125)
    grading_profile: str = GRADING_PROFILE_ABCDF

    # Score before unbanded warning deductions, including any grade cap.
    base_score: int | None = None

    @property
    def revert_certified(self) -> str:
        """Alias for ``certification`` so revert schema wiring can getattr it."""
        return self.certification

    def to_dict(self) -> dict:
        """Convert to dictionary."""
        return {
            "health_score": self.score,
            "health_grade": self.grade,
            "health_status": self.status,
            "is_certified": self.is_certified,
            "certification": self.certification,
            "certification_rationale": self.certification_rationale,
            "revert_certified": self.certification,
            "drive_class": self.drive_class,
            "drive_class_reason": self.drive_class_reason,
            "firmware_advisories": self.firmware_advisories,
            "age_cap_grade": self.age_cap_grade,
            "defect_grade": self.defect_grade,
            "attribute_grades": {k: dict(v) for k, v in self.attribute_grades.items()},
            "multi_factor_applied": self.multi_factor_applied,
            "fail_gates": list(self.fail_gates),
            "grading_profile": self.grading_profile,
            "deductions": [
                {
                    "reason": d.reason,
                    "points": d.points,
                    "severity": d.severity,
                    "field": d.field,
                    "value": d.value,
                    "threshold": d.threshold,
                    "attribute_grade": d.attribute_grade,
                }
                for d in self.deductions
            ],
        }


class HealthScoreCalculator:
    """
    Calculate graduated health grades/scores from device metrics.

    Pipeline (Revert Standard v2.0):
    - Stage 1 fail-gates: SMART status failed, failed operational state,
      NVMe critical warnings/media errors, per-attribute F bands, critical
      temperature — Grade F / score 0.
    - Stage 2 age cap: POH caps the maximum achievable grade per drive class.
    - Stage 3 graduated defect scoring: per-attribute band grades with
      worst-attribute-wins, multi-factor degradation, and
      final grade = worse(age_cap_grade, defect_grade).
    """

    # Score to Grade mapping (defaults; overridden from config when present)
    DEFAULT_GRADE_THRESHOLDS = [
        (90, "A", "Excellent"),
        (75, "B", "Good"),
        (60, "C", "Fair"),
        (40, "D", "Poor"),
        (0, "F", "Failed"),
    ]

    # Representative band base score for each final grade
    DEFAULT_GRADE_BAND_BASE_SCORES = {"A": 100, "B": 85, "C": 70, "D": 50, "F": 0}

    # Points deductions (defaults; overridden from config when present)
    DEFAULT_SMART_FAILURE_DEDUCTION = 50
    DEFAULT_PER_SECTOR_DEDUCTION = 5
    DEFAULT_THRESHOLD_EXCEEDED_DEDUCTION = 25
    DEFAULT_TEMP_WARNING_DEDUCTION = 5
    DEFAULT_TEMP_CRITICAL_DEDUCTION = 15

    def __init__(self, config: ThresholdConfig | None = None):
        """Initialize the health score calculator."""
        self.config = config if config is not None else get_config()
        self.GRADE_THRESHOLDS = self._load_grade_thresholds()
        self.SMART_FAILURE_DEDUCTION = self.config.smart_failure_deduction
        self.PER_SECTOR_DEDUCTION = self.config.per_sector_deduction
        self.THRESHOLD_EXCEEDED_DEDUCTION = self.config.threshold_exceeded_deduction
        self.TEMP_WARNING_DEDUCTION = self.config.temp_warning_deduction
        self.TEMP_CRITICAL_DEDUCTION = self.config.temp_critical_deduction

    def _load_grade_thresholds(self) -> list[tuple[int, str, str]]:
        """Build grade bands from config, falling back to CDI defaults."""
        bands = self.config.grade_score_bands
        if not bands:
            return list(self.DEFAULT_GRADE_THRESHOLDS)
        status_map = {"A": "Excellent", "B": "Good", "C": "Fair", "D": "Poor", "F": "Failed"}
        ordered = []
        for grade in ("A", "B", "C", "D", "F"):
            if grade in bands:
                ordered.append((int(bands[grade]), grade, status_map.get(grade, "")))
        return ordered or list(self.DEFAULT_GRADE_THRESHOLDS)

    def calculate(self, device: dict) -> HealthScore:
        """
        Calculate health score for a device using the active grading profile.

        Dispatches to ``_calculate_binary`` or ``_calculate_abcdf`` based on
        ``grading.profile`` (#115 / #125).
        """
        drive_class, reason = drive_classification(device)
        if self.config.grading_profile == GRADING_PROFILE_BINARY:
            result = self._calculate_binary(device, drive_class)
        else:
            result = self._calculate_abcdf(device, drive_class)
        result.drive_class_reason = reason
        result.firmware_advisories = matched_advisories(device, self.config.get("firmware_advisories"))
        return result

    def _calculate_binary(self, device: dict, drive_class: str) -> HealthScore:
        """
        CDI v0.11.0-compatible binary/numeric scoring (profile=binary).

        Critical fail-gates and any failed self-test → Grade F / score 0.
        Otherwise start at 100, subtract point deductions, map to A–F.
        No age cap. Certification is true/false (A/B only).
        """
        score = 100
        deductions: list[ScoreDeduction] = []
        protocol = str(device.get("transport_protocol") or "").strip().upper()

        state_deductions = self._check_operational_state(device)
        deductions.extend(state_deductions)
        score -= sum(d.points for d in state_deductions)

        smart_deductions = self._check_smart_status(device)
        deductions.extend(smart_deductions)
        score -= sum(d.points for d in smart_deductions)

        if protocol == "ATA":
            ata_deductions = self._check_ata_metrics_binary(device)
            deductions.extend(ata_deductions)
            score -= sum(d.points for d in ata_deductions)
        elif protocol == "NVME":
            nvme_deductions = self._check_nvme_metrics(device)
            deductions.extend(nvme_deductions)
            score -= sum(d.points for d in nvme_deductions)
            st = self._check_nvme_selftest(device)
            deductions.extend(st)
            score -= sum(d.points for d in st)
        elif protocol == "SCSI":
            scsi_deductions = self._check_scsi_metrics_binary(device)
            deductions.extend(scsi_deductions)
            score -= sum(d.points for d in scsi_deductions)

        temp_deductions = self._check_temperature(device)
        deductions.extend(temp_deductions)
        score -= sum(d.points for d in temp_deductions)

        # Missing critical defect data caps the grade (#134)
        missing_deductions = self._check_missing_defect_data(device, None)
        deductions.extend(missing_deductions)
        score -= sum(d.points for d in missing_deductions)

        score = max(0, min(100, score))

        has_failed_selftest = any("failed" in d.reason.lower() and "self-test" in d.reason.lower() for d in deductions)
        has_hard_failure = any(d.severity == "critical" for d in deductions)
        fail_gates = [d.reason for d in deductions if d.severity == "critical"]

        if has_failed_selftest or has_hard_failure:
            grade = "F"
            status = "Failed"
            score = 0
        else:
            grade = self.get_grade(score)
            status = self.get_status_text(score)

        is_certified = (
            grade in ("A", "B")
            and not any(d.severity == "critical" for d in deductions)
            and not has_failed_selftest
            and not has_hard_failure
        )
        certification = "true" if is_certified else "false"
        if is_certified:
            rationale = f"Grade {grade}: certified under binary (CDI) profile."
        elif grade == "F":
            detail = "; ".join(fail_gates) if fail_gates else "critical health condition"
            rationale = f"Grade F: not certified (binary profile). {detail}"
        else:
            rationale = f"Grade {grade}: not certified under binary profile (requires A or B)."

        return HealthScore(
            score=score,
            grade=grade,
            status=status,
            deductions=deductions,
            is_certified=is_certified,
            certification=certification,
            certification_rationale=rationale,
            grading_profile=GRADING_PROFILE_BINARY,
            base_score=0 if has_hard_failure or has_failed_selftest else 100,
            drive_class=drive_class,
            age_cap_grade="A",
            defect_grade=grade,
            attribute_grades={},
            multi_factor_applied=False,
            fail_gates=fail_gates,
        )

    def _calculate_abcdf(self, device: dict, drive_class: str) -> HealthScore:
        """Revert Standard v2.0 graduated pipeline (profile=abcdf)."""
        deductions: list[ScoreDeduction] = []
        attribute_grades: dict[str, dict] = {}

        # Get device protocol type and drive class (§5 age-cap table selection)
        protocol = str(device.get("transport_protocol") or "").strip().upper()

        # ---- Stage 1: universal fail-gates (§4) ----
        deductions.extend(self._check_operational_state(device))
        deductions.extend(self._check_smart_status(device))

        # ---- Stage 3 data collection: per-attribute graduated grading ----
        if protocol == "ATA":
            deductions.extend(self._check_ata_metrics(device, attribute_grades))
        elif protocol == "NVME":
            deductions.extend(self._check_nvme_metrics(device, attribute_grades))
        elif protocol == "SCSI":
            deductions.extend(self._check_scsi_metrics(device, attribute_grades))

        # Self-test history (§10) — graduated and recency-weighted, cross-protocol
        if protocol in ("ATA", "NVME", "SCSI"):
            deductions.extend(self._check_selftest_history(device, protocol, attribute_grades))

        # Missing critical defect data caps the grade (#134)
        deductions.extend(self._check_missing_defect_data(device, attribute_grades))

        # Temperature (§11)
        deductions.extend(self._check_temperature(device))

        # ---- Stage 2: age cap (§5) ----
        age_cap_grade = self._age_cap_grade(device, drive_class) if self.config.age_cap_enabled else "A"

        self._apply_endurance_escalation(deductions, attribute_grades)

        # ---- Stage 3: worst-attribute-wins (§12.4) ----
        defect_grade = "A"
        for info in attribute_grades.values():
            defect_grade = worst_grade(defect_grade, info["grade"])

        # §12.5 multi-factor degradation: escalate one grade level only when
        # 3+ attributes are independently C-or-worse.
        multi_factor_applied = False
        c_or_worse = sum(1 for info in attribute_grades.values() if _GRADE_RANK[info["grade"]] >= _GRADE_RANK["C"])
        if c_or_worse >= 3 and defect_grade != "F":
            defect_grade = GRADE_ORDER[_GRADE_RANK[defect_grade] + 1]
            multi_factor_applied = True

        # ---- Stage 1 fail-gates override everything ----
        fail_gates = [d.reason for d in deductions if d.severity == "critical"]

        if fail_gates:
            grade = "F"
            score = 0
        else:
            # §12.6 final grade = min(age_cap_grade, defect_grade), i.e. the worse of the two
            grade = worst_grade(defect_grade, age_cap_grade)
            score = self._score_for_grade(grade, deductions)

        status = STATUS_BY_GRADE[grade]

        # §12.7 tri-state certification: A/B/C certified, D Advisory, F not certified (#118)
        if grade in ("A", "B", "C"):
            certification = "true"
            rationale = f"Grade {grade}: certified for reuse under Revert Standard §12.7 (abcdf profile; issues #118)."
        elif grade == "D":
            certification = "Advisory"
            rationale = "Grade D: Advisory tier — limited reuse, not fully certified (§12.7 / #118)."
        else:
            certification = "false"
            detail = "; ".join(fail_gates) if fail_gates else f"defect={defect_grade}, age_cap={age_cap_grade}"
            rationale = f"Grade F: not certified (§12.7 / #118). {detail}"

        return HealthScore(
            score=score,
            grade=grade,
            status=status,
            deductions=deductions,
            is_certified=certification == "true",
            certification=certification,
            certification_rationale=rationale,
            grading_profile=GRADING_PROFILE_ABCDF,
            base_score=0 if grade == "F" else self._band_base_score(grade),
            drive_class=drive_class,
            age_cap_grade=age_cap_grade,
            defect_grade=defect_grade,
            attribute_grades=attribute_grades,
            multi_factor_applied=multi_factor_applied,
            fail_gates=fail_gates,
        )

    # ------------------------------------------------------------------
    # Shared helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _coerce_int(value) -> int | None:
        """Coerce a numeric field to int; None when missing/non-numeric."""
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            return int(value)
        if isinstance(value, str):
            s = value.strip().replace(",", "")
            if s.lstrip("-").isdigit():
                return int(s)
        return None

    @classmethod
    def _defect_value(cls, device: dict, *keys: str) -> int | None:
        """
        First usable value among ``keys`` (canonical name, then legacy aliases).

        Returns None when a key is present but unreported (None / negative
        sentinel) so missing data is never graded as a healthy 0 (#134);
        records carrying none of the keys (hand-built dicts) read as 0.
        """
        present = False
        for key in keys:
            if key not in device:
                continue
            present = True
            value = cls._coerce_int(device.get(key))
            if value is not None and value >= 0:
                return value
        return None if present else 0

    def _check_missing_defect_data(self, device: dict, attribute_grades: dict | None) -> list[ScoreDeduction]:
        """
        Cap drives that did not report critical defect/health counters (#134).

        The cap grade comes from ``grading.missing_defect_data_grade_cap``
        (default B), so such a drive can never certify as A. Under abcdf it is
        recorded in ``attribute_grades`` (worst-attribute-wins); under binary
        it is a warning deduction that lowers the score into the cap band.
        """
        missing = missing_defect_data(device)
        if not missing:
            return []
        cap = self.config.missing_defect_data_grade_cap
        cap_score = self._band_base_score(cap)
        if attribute_grades is None:
            # Binary grades come from the final score. A custom grade floor
            # can put the representative score in a better band than the cap.
            for minimum, grade, _ in self.GRADE_THRESHOLDS:
                if _GRADE_RANK[grade] < _GRADE_RANK[cap]:
                    cap_score = min(cap_score, minimum - 1)
        if attribute_grades is not None:
            attribute_grades["missing_defect_data"] = {"value": list(missing), "grade": cap}
        return [
            ScoreDeduction(
                reason="Critical defect data not reported (" + ", ".join(missing) + ")",
                points=100 - cap_score,
                severity="warning",
                field="missing_defect_data",
                value=list(missing),
                attribute_grade=cap if attribute_grades is not None else None,
            )
        ]

    def _band_base_score(self, grade: str) -> int:
        """Representative 0-100 score for a final letter grade band."""
        scores = self.config.grade_band_base_scores
        if grade in scores:
            return int(scores[grade])
        return self.DEFAULT_GRADE_BAND_BASE_SCORES.get(grade, 0)

    def _grade_floor(self, grade: str) -> int:
        """Minimum score (inclusive) for a letter grade band."""
        for threshold, g, _ in self.GRADE_THRESHOLDS:
            if g == grade:
                return threshold
        return 0

    def _score_for_grade(self, grade: str, deductions: list[ScoreDeduction]) -> int:
        """
        Graduated 0-100 score consistent with the final grade band.

        Starts from the grade's base band score and subtracts minor
        non-graduated warnings (temperature warning, wear tiers, ...),
        clamped so the score stays within the grade's band.
        """
        if grade == "F":
            return 0
        base = self._band_base_score(grade)
        minor = sum(d.points for d in deductions if d.attribute_grade is None and d.severity in ("info", "warning"))
        floor = self._grade_floor(grade)
        return max(floor, min(100, base - minor))

    @staticmethod
    def _band_grade(value: int, bands: dict) -> str:
        """
        Grade a raw attribute count against per-grade maximums.

        ``bands`` maps grade -> maximum value for that grade (e.g. grown
        defects: {"A": 0, "B": 9, "C": 50, "D": 100}); values above the D
        maximum are Grade F.
        """
        for grade in ("A", "B", "C", "D"):
            limit = bands.get(grade)
            if limit is not None and value <= int(limit):
                return grade
        return "F"

    def _grade_attribute(
        self,
        *,
        field_name: str,
        value,
        bands: dict,
        reason: str,
        attribute_grades: dict,
    ) -> ScoreDeduction | None:
        """
        Grade one attribute against its graduated bands and record the result.

        Returns a deduction when the attribute grades B or worse. The F band
        is a protocol-specific fail-gate (§4) and is marked critical.
        """
        count = self._coerce_int(value)
        if count is None or count < 0:
            return None
        grade = self._band_grade(count, bands)
        attribute_grades[field_name] = {"value": count, "grade": grade}
        if grade == "A":
            return None
        points = 100 - self._band_base_score(grade)
        if grade == "F":
            severity = "critical"
        elif grade == "B":
            severity = "info"
        else:
            severity = "warning"
        return ScoreDeduction(
            reason=reason,
            points=points,
            severity=severity,
            field=field_name,
            value=count,
            threshold=bands.get("D"),
            attribute_grade=grade,
        )

    def _age_cap_grade(self, device: dict, drive_class: str) -> str:
        """
        Stage 2 age cap (§5): maximum achievable grade from power-on hours.

        Returns "A" when no cap applies (low POH or POH unknown).
        """
        poh = self._coerce_int(device.get("power_on_hours"))
        if poh is None or poh < 0:
            return "A"
        table = self.config.age_cap_table(drive_class)
        cap = "A"
        for grade in ("B", "C", "D", "F"):
            threshold = table.get(grade)
            if threshold is not None and poh > int(threshold):
                cap = worst_grade(cap, grade)
        return cap

    @classmethod
    def _first_value(cls, device: dict, *keys: str) -> int | None:
        """First non-negative integer value among ``keys`` (None when absent)."""
        for key in keys:
            value = cls._coerce_int(device.get(key))
            if value is not None and value >= 0:
                return value
        return None

    def _check_ssd_wear(
        self,
        pct_used: int | None,
        *,
        field: str,
        label: str,
        attribute_grades: dict | None = None,
    ) -> list[ScoreDeduction]:
        """
        SSD wear (NVMe percentage used, ATA/SAS SSD endurance) per #133.

        Below 100% wear never drives the letter grade: under the moderate
        tier there is no effect; at/above the moderate / high tiers a minor
        point deduction applies (attribute_grade=None, so under abcdf it only
        lowers the score within the band).

        At/above ``maximum_percentage_used`` (past rated endurance):
        - abcdf (``attribute_grades`` given): graded attribute ``endurance`` at
          ``endurance_exceeded_grade`` (default C; escalated to D when the drive
          has other warnings, see ``_apply_endurance_escalation``). Setting the
          grade to F restores the F-ENDURANCE fail-gate.
        - binary: above the maximum remains a critical fail-gate (F-ENDURANCE).
        """
        if pct_used is None or pct_used < 0:
            return []
        threshold = self.config.maximum_ssd_percentage_used
        exceeded_grade = self.config.endurance_exceeded_grade
        if attribute_grades is not None and pct_used >= threshold and exceeded_grade != "F":
            attribute_grades["endurance"] = {
                "value": pct_used,
                "grade": exceeded_grade,
                "threshold": threshold,
                "field": field,
            }
            return [
                ScoreDeduction(
                    reason=f"{label[0].upper()}{label[1:]} at or past rated endurance",
                    points=0,
                    severity="warning",
                    field=field,
                    value=pct_used,
                    threshold=threshold,
                    attribute_grade=exceeded_grade,
                )
            ]
        if pct_used > threshold or (attribute_grades is not None and pct_used >= threshold and exceeded_grade == "F"):
            return [
                ScoreDeduction(
                    reason=f"{label[0].upper()}{label[1:]} exceeds threshold",
                    points=self.THRESHOLD_EXCEEDED_DEDUCTION,
                    severity="critical",
                    field=field,
                    value=pct_used,
                    threshold=threshold,
                )
            ]
        if pct_used >= self.config.ssd_wear_warning_high:
            return [
                ScoreDeduction(
                    reason=f"High {label}",
                    points=self.config.ssd_wear_high_deduction,
                    severity="warning",
                    field=field,
                    value=pct_used,
                    threshold=self.config.ssd_wear_warning_high,
                )
            ]
        if pct_used >= self.config.ssd_wear_warning_moderate:
            return [
                ScoreDeduction(
                    reason=f"Moderate {label}",
                    points=self.config.ssd_wear_moderate_deduction,
                    severity="info",
                    field=field,
                    value=pct_used,
                    threshold=self.config.ssd_wear_warning_moderate,
                )
            ]
        return []

    @staticmethod
    def _apply_endurance_escalation(deductions: list[ScoreDeduction], attribute_grades: dict) -> None:
        """
        A drive past rated endurance grades C only when it has no other
        warnings; any other attribute graded below A or any other warning /
        critical deduction escalates the endurance attribute to D (#133).
        """
        endurance = attribute_grades.get("endurance")
        if not endurance or _GRADE_RANK[endurance["grade"]] >= _GRADE_RANK["D"]:
            return
        endurance_field = endurance.get("field")
        other_attribute = any(
            name != "endurance" and _GRADE_RANK[info["grade"]] > _GRADE_RANK["A"]
            for name, info in attribute_grades.items()
        )
        other_warning = any(d.severity in ("warning", "critical") and d.field != endurance_field for d in deductions)
        if not (other_attribute or other_warning):
            return
        endurance["grade"] = "D"
        endurance["escalated"] = "other warnings present"
        for d in deductions:
            if d.field == endurance_field and d.attribute_grade is not None:
                d.attribute_grade = "D"
                d.reason += " with other warnings"

    def _spare_band_grade(self, value: int) -> str:
        """Grade A-D for a spare percentage from minimum-spare bands (#133)."""
        bands = self.config.available_spare_bands
        for grade in ("A", "B", "C"):
            minimum = bands.get(grade)
            if minimum is not None and value >= minimum:
                return grade
        return "D"

    def _grade_spare(
        self,
        value: int,
        *,
        floor: int,
        failed: bool,
        field: str,
        label: str,
        attribute_grades: dict | None,
    ) -> list[ScoreDeduction]:
        """
        Grade remaining spare capacity (#133).

        ``failed`` (spare below the drive threshold) keeps the critical
        fail-gate (F-SPARE-BLOCKS). Otherwise ``nvme.available_spare_bands``
        (minimum % per grade) give A/B/C and anything below C's minimum is D.
        Under abcdf (``attribute_grades`` given) the band grade is recorded
        for worst-attribute-wins / multi-factor; under binary only the D
        range adds a warning deduction.
        """
        if failed:
            if attribute_grades is not None:
                attribute_grades[field] = {"value": value, "grade": "F", "threshold": floor}
            return [
                ScoreDeduction(
                    reason=f"{label} below threshold",
                    points=self.THRESHOLD_EXCEEDED_DEDUCTION,
                    severity="critical",
                    field=field,
                    value=value,
                    threshold=floor,
                )
            ]

        grade = self._spare_band_grade(value)
        if attribute_grades is None:
            if grade != "D":
                return []
            return [
                ScoreDeduction(
                    reason=f"Low {label.lower()} (above drive threshold)",
                    points=self.config.available_spare_low_deduction,
                    severity="warning",
                    field=field,
                    value=value,
                    threshold=floor,
                )
            ]

        attribute_grades[field] = {"value": value, "grade": grade, "threshold": floor}
        if grade == "A":
            return []
        return [
            ScoreDeduction(
                reason=f"Low {label.lower()}",
                points=100 - self._band_base_score(grade),
                severity="info" if grade == "B" else "warning",
                field=field,
                value=value,
                threshold=floor,
                attribute_grade=grade,
            )
        ]

    def _check_ata_reserved_space(self, device: dict, attribute_grades: dict | None) -> list[ScoreDeduction]:
        """
        ATA SSD attribute 232 Available_Reservd_Space (normalized) graded with
        the same spare bands as NVMe (#133). The attribute's own threshold is
        the fail floor (ATA semantics: failed when value <= thresh, thresh > 0).
        Optional attribute: absence is not flagged.
        """
        value = self._coerce_int(device.get("available_reserved_space"))
        if value is None or value < 0:
            return []
        thresh = self._coerce_int(device.get("available_reserved_space_threshold")) or 0
        return self._grade_spare(
            value,
            floor=thresh,
            failed=thresh > 0 and value <= thresh,
            field="available_reserved_space",
            label="Available reserved space",
            attribute_grades=attribute_grades,
        )

    # ------------------------------------------------------------------
    # Binary-profile helpers (CDI v0.11.0 path)
    # ------------------------------------------------------------------

    @staticmethod
    def _rotation_rpm(device: dict) -> int | None:
        """Parse rotation_rate from device dict; None if unknown."""
        rr = device.get("rotation_rate")
        if isinstance(rr, int):
            return rr
        if isinstance(rr, str):
            s = rr.strip().upper()
            if s in ("", "NOT REPORTED", "NONE"):
                return None
            if s.isdigit():
                return int(s)
        return None

    @classmethod
    def _use_hdd_sector_defect_curve(cls, device: dict) -> bool:
        """True for rotating HDDs; False for SSDs (per CDI spec HDD sector curve scope)."""
        mt = str(device.get("media_type") or "").strip().upper()
        if mt == "SSD":
            return False
        if mt == "HDD":
            return True
        rpm = cls._rotation_rpm(device)
        if rpm is not None:
            return rpm > 0
        proto = str(device.get("transport_protocol") or "").strip().upper()
        if proto == "ATA":
            return True
        if proto in ("SCSI", "SAS"):
            return True
        return True

    def _deduction_ssd_style_defect_count(
        self,
        count: int,
        *,
        threshold: int,
        reason: str,
        field: str,
    ) -> ScoreDeduction | None:
        """ATA SSD reallocated/pending: same per-sector model as offline uncorrectable (spec)."""
        if count <= 0:
            return None
        points = min(count * self.PER_SECTOR_DEDUCTION, 50)
        if count > threshold:
            points += self.THRESHOLD_EXCEEDED_DEDUCTION
            severity = "critical"
        else:
            severity = "warning"
        return ScoreDeduction(
            reason=reason,
            points=points,
            severity=severity,
            field=field,
            value=count,
            threshold=threshold,
        )

    def _deduction_hdd_sector_defect(
        self,
        count: int,
        *,
        failure_threshold: int,
        reason: str,
        field: str,
    ) -> ScoreDeduction | None:
        """
        SATA/SAS HDD-style defect counts: no deduction at or below concern threshold;
        linear scale to max deduction points at failure threshold; beyond F, extra capped deduction.
        """
        concern = self.config.hdd_sector_concern_threshold
        max_pt = self.config.hdd_sector_defect_max_deduction_points
        per_excess = self.config.hdd_sector_excess_points_per_sector
        excess_cap = self.config.hdd_sector_excess_cap
        if count <= concern:
            return None
        span = failure_threshold - concern
        if span < 1:
            span = 1
        if count >= failure_threshold:
            excess = count - failure_threshold
            extra = min(excess_cap, excess * per_excess)
            points = min(50, max_pt + extra)
            return ScoreDeduction(
                reason=reason,
                points=points,
                severity="critical",
                field=field,
                value=count,
                threshold=failure_threshold,
            )
        raw_pts = int(round((count - concern) / span * max_pt))
        points = max(1, min(max_pt - 1, raw_pts))
        return ScoreDeduction(
            reason=reason,
            points=points,
            severity="warning",
            field=field,
            value=count,
            threshold=failure_threshold,
        )

    def _check_nvme_selftest(self, device: dict) -> list[ScoreDeduction]:
        """Check NVMe self-test results."""
        deductions = []

        # Check for self-test log data
        self_test_log = device.get("nvme_self_test_log")
        if (device.get("nvme_self_test_failed_count") or 0) > 0:
            deductions.append(
                ScoreDeduction(
                    reason="Failed NVMe self-test - Drive is failing",
                    points=self.SMART_FAILURE_DEDUCTION,
                    severity="critical",
                    field="nvme_self_test",
                    value="Failed",
                )
            )
            return deductions

        if not self_test_log:
            # Absence of self-test history is reported elsewhere; it is not a POH-based score deduction.
            return deductions

        # Check current operation
        current_op = self_test_log.get("current_self_test_operation", {})
        op_value = current_op.get("value", 0)

        # Check for failed tests in history
        entries = self_test_log.get("entries")
        if not isinstance(entries, list):
            entries = self_test_log.get("table")
        if not isinstance(entries, list):
            entries = []
        if entries:
            # Check most recent entries for failures
            recent_failures = []
            for entry in entries[:5]:  # Check last 5 tests
                if self._nvme_selftest_entry_failed(entry):
                    recent_failures.append(entry)

            if recent_failures:
                # FAILED SELF-TEST = CRITICAL FAILURE
                # This should result in Grade F, similar to SMART failure
                # Use maximum deduction to ensure Grade F
                for failure in recent_failures:
                    test_type = failure.get("type", 0)
                    if test_type == 2:  # Extended test failure
                        deductions.append(
                            ScoreDeduction(
                                reason="Failed extended self-test - Drive is failing",
                                points=self.SMART_FAILURE_DEDUCTION,  # -50 points (same as SMART failure)
                                severity="critical",
                                field="nvme_self_test",
                                value="Failed",
                            )
                        )
                    else:  # Short test failure
                        # Short test failure is also critical - if short test fails, drive is bad
                        deductions.append(
                            ScoreDeduction(
                                reason="Failed short self-test - Drive is failing",
                                points=self.SMART_FAILURE_DEDUCTION,  # -50 points (same as SMART failure)
                                severity="critical",
                                field="nvme_self_test",
                                value="Failed",
                            )
                        )

        return deductions

    def _check_ata_scsi_selftest(self, device: dict, *, protocol_label: str) -> list[ScoreDeduction]:
        """
        Deduct for failed ATA/SCSI SMART self-tests in recent history.

        Uses the same critical deduction as NVMe so a failed self-test is Grade F.
        Only the most recent 5 entries are considered (aligns with NVMe policy).
        """
        entries = device.get("smart_self_tests")
        if not isinstance(entries, list) or not entries:
            return []

        for entry in entries[:5]:
            if not isinstance(entry, dict):
                continue
            if self._ata_scsi_selftest_entry_failed(entry):
                return [
                    ScoreDeduction(
                        reason=f"Failed {protocol_label} self-test - Drive is failing",
                        points=self.SMART_FAILURE_DEDUCTION,
                        severity="critical",
                        field="smart_self_tests",
                        value="Failed",
                    )
                ]
        return []

    def _check_ata_metrics_binary(self, device: dict) -> list[ScoreDeduction]:
        """Check ATA-specific metrics."""
        deductions = []

        use_hdd_curve = self._use_hdd_sector_defect_curve(device)

        # Reallocated sectors
        reallocated = int(device.get("reallocated_sectors", 0) or 0)
        if use_hdd_curve:
            d = self._deduction_hdd_sector_defect(
                reallocated,
                failure_threshold=self.config.maximum_reallocated_sectors,
                reason="Reallocated sectors",
                field="reallocated_sectors",
            )
        else:
            d = self._deduction_ssd_style_defect_count(
                reallocated,
                threshold=self.config.maximum_reallocated_sectors,
                reason="Reallocated sectors",
                field="reallocated_sectors",
            )
        if d:
            deductions.append(d)

        # Pending sectors
        pending_raw = device.get("pending_sectors")
        if pending_raw is None:
            pending_raw = device.get("pending_reallocated_sectors")
        pending = int(pending_raw or 0)
        if use_hdd_curve:
            d = self._deduction_hdd_sector_defect(
                pending,
                failure_threshold=self.config.maximum_pending_sectors,
                reason="Pending sectors",
                field="pending_sectors",
            )
        else:
            d = self._deduction_ssd_style_defect_count(
                pending,
                threshold=self.config.maximum_pending_sectors,
                reason="Pending sectors",
                field="pending_sectors",
            )
        if d:
            deductions.append(d)

        # Uncorrectable / offline uncorrectable (canonical + legacy alias; score once)
        uncorrectable_raw = device.get("uncorrectable_errors")
        if uncorrectable_raw is None:
            uncorrectable_raw = device.get("offline_uncorrectable_sectors")
        uncorrectable = int(uncorrectable_raw or 0)
        if uncorrectable > 0:
            threshold = self.config.maximum_uncorrectable_errors
            points = min(uncorrectable * self.PER_SECTOR_DEDUCTION, 50)

            if uncorrectable > threshold:
                points += self.THRESHOLD_EXCEEDED_DEDUCTION
                severity = "critical"
            else:
                severity = "warning"

            deductions.append(
                ScoreDeduction(
                    reason="Uncorrectable errors",
                    points=points,
                    severity=severity,
                    field="uncorrectable_errors",
                    value=uncorrectable,
                    threshold=threshold,
                )
            )

        # SSD wear (ATA SSDs): minor point tiers only below 100% used (#133)
        deductions.extend(
            self._check_ssd_wear(
                self._first_value(device, "ssd_percentage_used_endurance", "percentage_used"),
                field="ssd_percentage_used_endurance",
                label="SSD percentage used",
            )
        )

        # Available reserved space (ATA SSD attribute 232), same bands as NVMe spare (#133)
        deductions.extend(self._check_ata_reserved_space(device, None))

        # ATA SMART self-test history (same critical fail-gate as NVMe)
        deductions.extend(self._check_ata_scsi_selftest(device, protocol_label="ATA"))

        return deductions

    def _check_scsi_metrics_binary(self, device: dict) -> list[ScoreDeduction]:
        """Check SCSI-specific metrics."""
        deductions = []

        # Grown defects (SAS — same scaling as SATA reallocated/pending)
        grown_raw = device.get("grown_defects")
        if grown_raw is None:
            grown_raw = device.get("reallocated_sectors")
        grown_defects = int(grown_raw or 0)
        if self._use_hdd_sector_defect_curve(device):
            d = self._deduction_hdd_sector_defect(
                grown_defects,
                failure_threshold=self.config.maximum_grown_defects,
                reason="Grown defects",
                field="grown_defects",
            )
        else:
            d = self._deduction_ssd_style_defect_count(
                grown_defects,
                threshold=self.config.maximum_grown_defects,
                reason="Grown defects",
                field="grown_defects",
            )
        if d:
            deductions.append(d)

        # Uncorrected errors (canonical uncorrectable_errors + legacy aliases)
        uncorrected = device.get("uncorrected_errors")
        if uncorrected is None:
            uncorrected = device.get("uncorrectable_errors")
        if uncorrected is None:
            uncorrected = device.get("offline_uncorrectable_sectors")
        uncorrected = uncorrected or 0
        if uncorrected > 0:
            threshold = self.config.maximum_scsi_uncorrected_errors
            points = min(uncorrected * self.PER_SECTOR_DEDUCTION, 50)

            if uncorrected > threshold:
                points += self.THRESHOLD_EXCEEDED_DEDUCTION
                severity = "critical"
            else:
                severity = "warning"

            deductions.append(
                ScoreDeduction(
                    reason="Uncorrected read/write errors",
                    points=points,
                    severity=severity,
                    field="uncorrected_errors",
                    value=uncorrected,
                    threshold=threshold,
                )
            )

        # SAS SSD wear (#133): same minor tiers as ATA/NVMe
        deductions.extend(
            self._check_ssd_wear(
                self._first_value(device, "ssd_percentage_used_endurance", "percentage_used"),
                field="ssd_percentage_used_endurance",
                label="SSD percentage used",
            )
        )

        # SCSI self-test history (same critical fail-gate as NVMe/ATA)
        deductions.extend(self._check_ata_scsi_selftest(device, protocol_label="SCSI"))

        return deductions

    # ------------------------------------------------------------------
    # Stage 1 universal fail-gates
    # ------------------------------------------------------------------

    def _check_operational_state(self, device: dict) -> list[ScoreDeduction]:
        """
        Check top-level operational state / TUR readiness (#123).

        ``Fail`` and TUR ``Not Ready`` are Stage 1 fail-gates (F-NO-RESPONSE).
        Wired here because ``state`` is never set to the literal "fail" after
        commit 3537842 — live scans report Ready / Not Ready from sg_turs.

        #128: ``Unknown`` (TUR tool missing / errored / timed out) is not a
        fail-gate, and an ATA/NVMe TUR Not Ready is waived when the drive
        returned valid SMART/health data; both surface as warning flags.
        """
        state = device.get("state") or device.get("State")
        if state is None:
            return []
        state_norm = str(state).strip().lower().replace("_", " ")
        if state_norm == "fail":
            reason = "Device operational state failed"
        elif state_norm in ("not ready", "notready"):
            if tur_not_ready_waived(device):
                return []
            reason = "Device not ready (TUR / F-NO-RESPONSE)"
        else:
            return []

        return [
            ScoreDeduction(
                reason=reason,
                points=self.SMART_FAILURE_DEDUCTION,
                severity="critical",
                field="state",
                value=state,
            )
        ]

    def _check_smart_status(self, device: dict) -> list[ScoreDeduction]:
        """Check SMART overall health status (§4.1 F-SMART-FAIL)."""
        deductions = []

        smart_status = device.get("smart_status", "")

        # Handle boolean values
        if isinstance(smart_status, bool):
            if not smart_status:
                deductions.append(
                    ScoreDeduction(
                        reason="SMART status failed",
                        points=self.SMART_FAILURE_DEDUCTION,
                        severity="critical",
                        field="smart_status",
                        value="Failed",
                    )
                )
            return deductions

        # Handle string values
        if smart_status:
            smart_status_lower = str(smart_status).lower()
            if smart_status_lower in ("fail", "failed", "false", "bad"):
                deductions.append(
                    ScoreDeduction(
                        reason="SMART status failed",
                        points=self.SMART_FAILURE_DEDUCTION,
                        severity="critical",
                        field="smart_status",
                        value=smart_status,
                    )
                )

        return deductions

    # ------------------------------------------------------------------
    # ATA graduated attribute grading (§6/§7)
    # ------------------------------------------------------------------

    def _check_ata_metrics(self, device: dict, attribute_grades: dict) -> list[ScoreDeduction]:
        """Check ATA-specific metrics with graduated per-attribute bands."""
        deductions = []

        # Reallocated sectors (graduated bands, worst-attribute-wins)
        d = self._grade_attribute(
            field_name="reallocated_sectors",
            value=self._defect_value(device, "reallocated_sectors"),
            bands=self.config.ata_reallocated_sectors_bands,
            reason="Reallocated sectors",
            attribute_grades=attribute_grades,
        )
        if d:
            deductions.append(d)

        # Pending sectors
        d = self._grade_attribute(
            field_name="pending_sectors",
            value=self._defect_value(device, "pending_sectors", "pending_reallocated_sectors"),
            bands=self.config.ata_pending_sectors_bands,
            reason="Pending sectors",
            attribute_grades=attribute_grades,
        )
        if d:
            deductions.append(d)

        # Uncorrectable / offline uncorrectable (canonical + legacy alias; grade once)
        d = self._grade_attribute(
            field_name="uncorrectable_errors",
            value=self._defect_value(device, "uncorrectable_errors", "offline_uncorrectable_sectors"),
            bands=self.config.ata_uncorrectable_errors_bands,
            reason="Uncorrectable errors",
            attribute_grades=attribute_grades,
        )
        if d:
            deductions.append(d)

        # SSD wear (ATA SSDs): minor point tiers only below 100% used (#133)
        deductions.extend(
            self._check_ssd_wear(
                self._first_value(device, "ssd_percentage_used_endurance", "percentage_used"),
                field="ssd_percentage_used_endurance",
                label="SSD percentage used",
                attribute_grades=attribute_grades,
            )
        )

        # Available reserved space (ATA SSD attribute 232), same bands as NVMe spare (#133)
        deductions.extend(self._check_ata_reserved_space(device, attribute_grades))

        return deductions

    # ------------------------------------------------------------------
    # SCSI/SAS graduated attribute grading (§8)
    # ------------------------------------------------------------------

    def _check_scsi_metrics(self, device: dict, attribute_grades: dict) -> list[ScoreDeduction]:
        """Check SCSI-specific metrics with graduated per-attribute bands (§8)."""
        deductions = []

        # Grown defects: A=0, B=1-9, C=10-50, D=51-100, F>100
        d = self._grade_attribute(
            field_name="grown_defects",
            value=self._defect_value(device, "grown_defects", "reallocated_sectors"),
            bands=self.config.scsi_grown_defects_bands,
            reason="Grown defects",
            attribute_grades=attribute_grades,
        )
        if d:
            deductions.append(d)

        # Uncorrected read/write errors: A=0, B=1-5, C=6-25, D=26-100, F>100
        d = self._grade_attribute(
            field_name="uncorrected_errors",
            value=self._defect_value(
                device, "uncorrected_errors", "uncorrectable_errors", "offline_uncorrectable_sectors"
            ),
            bands=self.config.scsi_uncorrected_errors_bands,
            reason="Uncorrected read/write errors",
            attribute_grades=attribute_grades,
        )
        if d:
            deductions.append(d)

        # SAS SSD wear (#133): same minor tiers as ATA/NVMe
        deductions.extend(
            self._check_ssd_wear(
                self._first_value(device, "ssd_percentage_used_endurance", "percentage_used"),
                field="ssd_percentage_used_endurance",
                label="SSD percentage used",
                attribute_grades=attribute_grades,
            )
        )

        return deductions

    # ------------------------------------------------------------------
    # Self-test history (§10) — graduated, recency-weighted, cross-protocol
    # ------------------------------------------------------------------

    def _check_selftest_history(self, device: dict, protocol: str, attribute_grades: dict) -> list[ScoreDeduction]:
        """
        Grade self-test history per §10:

        - A: no failures
        - C: one old failure
        - D: 2+ old failures, or 1 recent failure
        - F: 2+ recent failures

        "Recent" means within ``selftest_recent_poh_window`` power-on hours
        of the drive's current POH; failures with unknown timing are treated
        as recent (conservative).
        """
        recent, old, has_history = self._selftest_failures(device, protocol)
        if not has_history:
            return []

        total = recent + old
        if recent >= 2:
            grade = "F"
        elif recent == 1 or old >= 2:
            grade = "D"
        elif old == 1:
            grade = "C"
        else:
            grade = "A"

        attribute_grades["self_test_history"] = {
            "value": total,
            "grade": grade,
            "recent_failures": recent,
            "old_failures": old,
        }

        if grade == "A":
            return []

        points = 100 - self._band_base_score(grade)
        severity = "critical" if grade == "F" else "warning"
        label = "NVMe" if protocol == "NVME" else protocol
        return [
            ScoreDeduction(
                reason=f"Failed {label} self-test history ({recent} recent, {old} older)",
                points=points,
                severity=severity,
                field="self_test_history",
                value=total,
                attribute_grade=grade,
            )
        ]

    def _selftest_failures(self, device: dict, protocol: str) -> tuple[int, int, bool]:
        """
        Count recent and old self-test failures for a device.

        :return: (recent_failures, old_failures, has_history)
        """
        current_poh = self._coerce_int(device.get("power_on_hours"))
        window = self.config.selftest_recent_poh_window

        failed_entries: list[dict] = []
        has_history = False

        if protocol == "NVME":
            self_test_log = device.get("nvme_self_test_log")
            entries = []
            if isinstance(self_test_log, dict):
                entries = self_test_log.get("entries")
                if not isinstance(entries, list):
                    entries = self_test_log.get("table")
                if not isinstance(entries, list):
                    entries = []
            if entries:
                has_history = True
                failed_entries = [e for e in entries if isinstance(e, dict) and self._nvme_selftest_entry_failed(e)]
            else:
                # Device parsing can precompute a failed count from alternate log shapes;
                # per-entry timing is unavailable so failures count as recent.
                failed_count = self._coerce_int(device.get("nvme_self_test_failed_count")) or 0
                if failed_count > 0:
                    return failed_count, 0, True
        else:
            entries = device.get("smart_self_tests")
            if isinstance(entries, list) and entries:
                has_history = True
                failed_entries = [e for e in entries if isinstance(e, dict) and self._ata_scsi_selftest_entry_failed(e)]

        recent = 0
        old = 0
        for entry in failed_entries:
            age = self._selftest_entry_age(self._selftest_entry_hours(entry), current_poh, protocol)
            if age is None or age <= window:
                recent += 1
            else:
                old += 1
        return recent, old, has_history

    # ATA and SCSI self-test logs record the power-on hour in a 16-bit field.
    SELFTEST_HOURS_LIMIT = 0x10000

    @classmethod
    def _selftest_entry_age(cls, hours: int | None, current_poh: int | None, protocol: str) -> int | None:
        """
        Power-on hours since a self-test entry was logged; None when unknown.

        An unknown age counts as recent, so a failure is never aged out by
        missing data. Past 65,535 power-on hours (about 7.5 years) the 16-bit
        log field can no longer hold the real hour:

        - ATA wraps, so a failure at hour 65,900 is logged as 364. The age is
          taken modulo 65,536, which is exact for any failure in the last 7.5
          years and never makes an older one look newer than it could be.
        - SCSI saturates at FFFFh, so that value only means "65,535 or later".
        """
        if hours is None or current_poh is None:
            return None
        if protocol != "NVME" and current_poh >= cls.SELFTEST_HOURS_LIMIT and hours < cls.SELFTEST_HOURS_LIMIT:
            if protocol == "SCSI":
                if hours == cls.SELFTEST_HOURS_LIMIT - 1:
                    return None
            else:
                return (current_poh - hours) % cls.SELFTEST_HOURS_LIMIT
        return current_poh - hours

    @staticmethod
    def _selftest_entry_hours(entry: dict) -> int | None:
        """Power-on hours at which a self-test log entry was recorded."""
        for key in ("lifetime_hours", "power_on_hours", "accumulated_power_on_hours"):
            value = HealthScoreCalculator._coerce_int(entry.get(key))
            if value is not None:
                return value
        power_on_time = entry.get("power_on_time")
        if isinstance(power_on_time, dict):
            # ATA/NVMe use hours; SCSI smartctl JSON uses aggregate (#121)
            for key in ("hours", "aggregate"):
                value = HealthScoreCalculator._coerce_int(power_on_time.get(key))
                if value is not None:
                    return value
        return None

    @staticmethod
    def _nvme_selftest_entry_failed(entry: dict) -> bool:
        """Return True when smartctl/nvme-cli reports a failed NVMe self-test entry."""
        result = entry.get("self_test_result")
        if isinstance(result, dict) and "value" in result:
            return HealthScoreCalculator._nvme_selftest_result_code_failed(result.get("value"))
        if "result" in entry:
            return HealthScoreCalculator._nvme_selftest_result_code_failed(entry.get("result"))
        result_string = str(entry.get("result_string") or entry.get("self_test_result_string") or "").lower()
        return "fail" in result_string

    @staticmethod
    def _nvme_selftest_result_code_failed(value: object) -> bool:
        """NVMe Log Page 06h result nibble: 5-7 are failures, 1-4/8/9 are aborts (#130)."""
        try:
            return classify_result(int(value or 0)) == "failed"
        except (TypeError, ValueError):
            return "fail" in str(value).lower()

    @staticmethod
    def _ata_scsi_selftest_entry_failed(entry: dict) -> bool:
        """True when an ATA/SCSI self-test entry reports a completed failure."""
        if entry.get("self_test_in_progress"):
            return False
        for key in ("status", "result", "self_test_result", "result_string"):
            value = entry.get(key)
            if value is None:
                continue
            if isinstance(value, bool):
                return not value
            info = value if isinstance(value, dict) else {}
            text = str(info.get("string") if info else value).lower()
            if any(x in text for x in ("in progress", "aborted", "interrupted", "without error", "without failure")):
                return False
            if isinstance(info.get("passed"), bool):
                return not info["passed"]
            raw = info.get("value", value)
            if type(raw) is int:
                if key == "status":
                    return 3 <= (raw >> 4) <= 8
                return 3 <= raw <= 7
            if "fail" in text or "error" in text:
                return True
        return False

    # ------------------------------------------------------------------
    # NVMe metrics
    # ------------------------------------------------------------------

    def _check_nvme_metrics(self, device: dict, attribute_grades: dict | None = None) -> list[ScoreDeduction]:
        """
        Check NVMe-specific metrics.

        ``attribute_grades`` is passed by the abcdf profile so available
        spare feeds worst-attribute-wins (#133); binary passes None.
        """
        deductions = []

        # Percentage used: minor point tiers below 100%; > maximum is F (#133)
        deductions.extend(
            self._check_ssd_wear(
                self._coerce_int(device.get("percentage_used")),
                field="percentage_used",
                label="percentage used",
                attribute_grades=attribute_grades,
            )
        )

        # Available spare: graduated bands above the drive AVSPT (#133).
        # Missing spare is unknown, never assumed 100% (#134): no band is
        # recorded and _check_missing_defect_data caps the grade.
        spare = self._coerce_int(device.get("available_spare"))
        if spare is not None:
            avspt = self._coerce_int(device.get("available_spare_threshold"))
            if avspt is None:
                avspt = self.config.minimum_ssd_available_spare
            deductions.extend(
                self._grade_spare(
                    spare,
                    floor=avspt,
                    failed=spare < avspt,
                    field="available_spare",
                    label="Available spare",
                    attribute_grades=attribute_grades,
                )
            )

        # Critical Warning (NVMe Base Spec 2.4 §5.2.13.1.3) — decode bits
        deductions.extend(self._check_nvme_critical_warning(device))

        # Endurance Group Critical Warning Summary (EGCWS)
        deductions.extend(self._check_nvme_egcws(device))

        # Lifetime composite-temp exposure (WCTT / CCTT)
        deductions.extend(self._check_nvme_temp_time(device, attribute_grades))

        # Media errors
        media_errors = device.get("media_errors", 0) or 0
        if media_errors > 0:
            deductions.append(
                ScoreDeduction(
                    reason="Media errors detected",
                    points=self.SMART_FAILURE_DEDUCTION,
                    severity="critical",
                    field="media_errors",
                    value=media_errors,
                )
            )

        # OCP C0h predictive-fail (skipped when log absent or disabled)
        deductions.extend(self._check_ocp_smart(device))

        return deductions

    # NVMe Critical Warning bit labels (Base Spec 2.4 Figure 213)
    _NVME_CW_BITS: dict[int, str] = {
        0: "Available Spare Below Threshold (ASCBT)",
        1: "Temperature Threshold Condition (TTC)",
        2: "NVM Subsystem Degraded Reliability (NDR)",
        3: "All Media Read-Only (AMRO)",
        4: "Volatile Memory Backup Failed (VMBF)",
        5: "Persistent Memory Region Read-Only (PMRRO)",
        6: "Indeterminate Personality State (IPS)",
    }

    _NVME_EGCWS_BITS: dict[int, str] = {
        0: "Endurance Group Available Spare Below Threshold",
        2: "Endurance Group Degraded Reliability",
        3: "Endurance Group Read-Only",
    }

    def _check_nvme_critical_warning(self, device: dict) -> list[ScoreDeduction]:
        """Grade F on any Critical Warning bit; label which bits are set."""
        critical_warning = device.get("critical_warning", 0) or 0
        try:
            cw = int(critical_warning)
        except (TypeError, ValueError):
            return []
        if cw <= 0:
            return []

        labels = [name for bit, name in self._NVME_CW_BITS.items() if cw & (1 << bit)]
        unknown = cw & ~sum(1 << b for b in self._NVME_CW_BITS)
        if unknown:
            labels.append(f"reserved/unknown bits 0x{unknown:02x}")
        reason = "NVMe critical warning: " + (", ".join(labels) if labels else f"0x{cw:02x}")
        return [
            ScoreDeduction(
                reason=reason,
                points=self.SMART_FAILURE_DEDUCTION,
                severity="critical",
                field="critical_warning",
                value=cw,
            )
        ]

    def _check_nvme_egcws(self, device: dict) -> list[ScoreDeduction]:
        """Grade F when Endurance Group Critical Warning Summary has any bit set."""
        raw = device.get("endurance_group_critical_warning_summary")
        if raw is None:
            return []
        try:
            egcws = int(raw)
        except (TypeError, ValueError):
            return []
        if egcws <= 0:
            return []

        labels = [name for bit, name in self._NVME_EGCWS_BITS.items() if egcws & (1 << bit)]
        reason = "NVMe endurance group critical warning: " + (", ".join(labels) if labels else f"0x{egcws:02x}")
        return [
            ScoreDeduction(
                reason=reason,
                points=self.SMART_FAILURE_DEDUCTION,
                severity="critical",
                field="endurance_group_critical_warning_summary",
                value=egcws,
            )
        ]

    def _check_nvme_temp_time(self, device: dict, attribute_grades: dict | None = None) -> list[ScoreDeduction]:
        """Score lifetime WCTT / CCTT minutes from SMART health log."""
        deductions: list[ScoreDeduction] = []

        minutes = self._coerce_int(device.get("critical_comp_time"))
        limit = self.config.nvme_cctt_critical_minutes
        if minutes is not None and limit is not None and minutes > limit:
            deductions.append(
                ScoreDeduction(
                    reason="Critical composite temperature time (CCTT) exceeds configured limit",
                    points=self.TEMP_CRITICAL_DEDUCTION,
                    severity="critical",
                    field="critical_comp_time",
                    value=minutes,
                    threshold=limit,
                )
            )
        elif minutes is not None and minutes > 0:
            bands = self.config.get("nvme", "cctt_bands")
            for grade, points in (("D", 30), ("C", 20), ("B", 10)):
                if minutes < bands[grade]:
                    continue
                if attribute_grades is not None:
                    attribute_grades["critical_comp_time"] = {
                        "value": minutes,
                        "grade": grade,
                        "threshold": bands[grade],
                    }
                else:
                    # Binary uses numeric scores. Ensure the result cannot cross back into a better grade.
                    previous = GRADE_ORDER[_GRADE_RANK[grade] - 1]
                    points = max(points, 101 - self._grade_floor(previous))
                deductions.append(
                    ScoreDeduction(
                        reason=f"Lifetime critical temperature exposure (CCTT), maximum grade {grade}",
                        points=points,
                        severity="warning",
                        field="critical_comp_time",
                        value=minutes,
                        threshold=bands[grade],
                        attribute_grade=grade if attribute_grades is not None else None,
                    )
                )
                break

        wctt = device.get("warning_temp_time")
        try:
            wctt_i = int(wctt) if wctt is not None else None
        except (TypeError, ValueError):
            wctt_i = None
        if wctt_i is not None and wctt_i > self.config.nvme_wctt_warning_minutes:
            deductions.append(
                ScoreDeduction(
                    reason="Warning composite temperature time (WCTT) elevated",
                    points=self.TEMP_WARNING_DEDUCTION,
                    severity="warning",
                    field="warning_temp_time",
                    value=wctt_i,
                    threshold=self.config.nvme_wctt_warning_minutes,
                )
            )

        return deductions

    def _check_ocp_smart(self, device: dict) -> list[ScoreDeduction]:
        """
        OCP C0h predictive-fail algorithm (v1, DSSD v2.7 field semantics).

        See docs/NVME_HEALTH_POLICY.md. Skipped when C0h is absent or disabled.
        """
        if not self.config.ocp_scoring_enabled:
            return []

        ocp = device.get("ocp_smart_log")
        if not isinstance(ocp, dict) or not ocp:
            return []

        from cdi_health.classes.ocp_smart import ocp_get

        deductions: list[ScoreDeduction] = []

        # Capacitor Health (SMART-19): FFFFh = no PLP; 100 = factory pass margin
        cap = ocp_get(ocp, "Capacitor health", "capacitor_health")
        if cap is not None and cap != 0xFFFF and cap < self.config.ocp_capacitor_health_min:
            deductions.append(
                ScoreDeduction(
                    reason="OCP capacitor health below factory pass margin",
                    points=self.SMART_FAILURE_DEDUCTION,
                    severity="critical",
                    field="ocp_capacitor_health",
                    value=cap,
                    threshold=self.config.ocp_capacitor_health_min,
                )
            )

        # Uncorrectable read errors (SMART-6)
        unc = ocp_get(ocp, "Uncorrectable read error count", "uncorrectable_read_error_count")
        if unc is not None and unc > 0:
            deductions.append(
                ScoreDeduction(
                    reason="OCP uncorrectable read errors detected",
                    points=self.SMART_FAILURE_DEDUCTION,
                    severity="critical",
                    field="ocp_uncorrectable_read_error_count",
                    value=unc,
                    threshold=0,
                )
            )

        # End-to-end: uncorrected = detected - corrected (SMART-8)
        e2e_det = ocp_get(ocp, "End to end detected errors", "end_to_end_detected_errors")
        e2e_cor = ocp_get(ocp, "End to end corrected errors", "end_to_end_corrected_errors") or 0
        if e2e_det is not None and e2e_det > e2e_cor:
            deductions.append(
                ScoreDeduction(
                    reason="OCP end-to-end uncorrected errors",
                    points=self.SMART_FAILURE_DEDUCTION,
                    severity="critical",
                    field="ocp_end_to_end_errors",
                    value=e2e_det - e2e_cor,
                    threshold=0,
                )
            )

        # Bad user NAND normalized (SMART-3); factory start = 100; 0xFFFF = invalid
        bad_norm = ocp_get(ocp, "Bad user nand blocks - Normalized", "bad_user_nand_blocks_normalized")
        if bad_norm is not None and bad_norm != 0xFFFF:
            if bad_norm < self.config.ocp_bad_user_nand_critical:
                deductions.append(
                    ScoreDeduction(
                        reason="OCP bad user NAND normalized critically low",
                        points=self.THRESHOLD_EXCEEDED_DEDUCTION,
                        severity="critical",
                        field="ocp_bad_user_nand_normalized",
                        value=bad_norm,
                        threshold=self.config.ocp_bad_user_nand_critical,
                    )
                )
            elif bad_norm < self.config.ocp_bad_user_nand_warning:
                deductions.append(
                    ScoreDeduction(
                        reason="OCP bad user NAND normalized low",
                        points=self.TEMP_WARNING_DEDUCTION,
                        severity="warning",
                        field="ocp_bad_user_nand_normalized",
                        value=bad_norm,
                        threshold=self.config.ocp_bad_user_nand_warning,
                    )
                )

        # System data % used (SMART-9): 100 = may no longer function reliably
        sys_used = ocp_get(ocp, "System data percent used", "system_data_percent_used")
        if sys_used is not None:
            if sys_used >= 100:
                deductions.append(
                    ScoreDeduction(
                        reason="OCP system data percent used at/above 100",
                        points=self.THRESHOLD_EXCEEDED_DEDUCTION,
                        severity="critical",
                        field="ocp_system_data_percent_used",
                        value=sys_used,
                        threshold=100,
                    )
                )
            elif sys_used >= self.config.ocp_system_data_used_warning:
                deductions.append(
                    ScoreDeduction(
                        reason="OCP system data percent used elevated",
                        points=self.TEMP_WARNING_DEDUCTION,
                        severity="warning",
                        field="ocp_system_data_percent_used",
                        value=sys_used,
                        threshold=self.config.ocp_system_data_used_warning,
                    )
                )

        # Incomplete shutdowns (SMART-15) — warning tier
        incomplete = ocp_get(ocp, "Incomplete shutdowns", "incomplete_shutdowns")
        if incomplete is not None and incomplete >= self.config.ocp_incomplete_shutdowns_warning:
            deductions.append(
                ScoreDeduction(
                    reason="OCP incomplete shutdowns elevated",
                    points=self.TEMP_WARNING_DEDUCTION,
                    severity="warning",
                    field="ocp_incomplete_shutdowns",
                    value=incomplete,
                    threshold=self.config.ocp_incomplete_shutdowns_warning,
                )
            )

        # Thermal throttling (SMART-12) — warning only
        throttle_events = ocp_get(ocp, "Number of Thermal throttling events", "number_of_thermal_throttling_events")
        throttle_status = ocp_get(ocp, "Current throttling status", "current_throttling_status")
        if throttle_status is not None and throttle_status >= 2:
            deductions.append(
                ScoreDeduction(
                    reason="OCP thermal throttling active (level ≥ 2)",
                    points=self.TEMP_WARNING_DEDUCTION,
                    severity="warning",
                    field="ocp_current_throttling_status",
                    value=throttle_status,
                    threshold=2,
                )
            )
        elif throttle_events is not None and throttle_events >= self.config.ocp_thermal_throttle_events_warning:
            deductions.append(
                ScoreDeduction(
                    reason="OCP thermal throttling events elevated",
                    points=self.TEMP_WARNING_DEDUCTION,
                    severity="warning",
                    field="ocp_thermal_throttling_events",
                    value=throttle_events,
                    threshold=self.config.ocp_thermal_throttle_events_warning,
                )
            )

        return deductions

    # ------------------------------------------------------------------
    # Temperature (§11)
    # ------------------------------------------------------------------

    @staticmethod
    def _coerce_temp_celsius(value) -> int | None:
        """Coerce a temperature field to int °C; None when missing/non-numeric."""
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            return int(value)
        if isinstance(value, str) and value.strip().lstrip("-").isdigit():
            return int(value.strip())
        return None

    def _resolve_temperature_thresholds(self, device: dict) -> tuple[int | None, int | None]:
        """
        Resolve warning / critical °C thresholds for current-temp scoring.

        Prefer drive-reported limits (NVMe WCTEMP/CCTEMP, ATA specified max,
        SCSI drive_trip). YAML 55/60 is an ATA/SCSI fallback only.

        NVMe never uses the YAML ceiling (docs/NVME_HEALTH_POLICY.md). A
        threshold the drive does not report (WCTEMP or CCTEMP of 0) is
        returned as None and that band is simply not evaluated. Critical
        Warning bit 1 remains; WCTT/CCTT do not, because the drive holds them
        at 0 when the matching threshold is 0 (NVMe Base 2.4, Figure 213).
        """
        drive_warning = self._coerce_temp_celsius(device.get("warning_temperature"))
        drive_max = self._coerce_temp_celsius(device.get("maximum_temperature"))
        protocol = str(device.get("transport_protocol", "")).upper()

        if protocol == "NVME":
            if drive_warning is not None and drive_warning <= 0:
                drive_warning = None
            if drive_max is not None and drive_max <= 0:
                drive_max = None
            if drive_warning is not None and drive_max is not None and drive_warning >= drive_max:
                drive_warning = max(drive_max - 5, 0)
            return drive_warning, drive_max

        warning_temp = drive_warning if drive_warning is not None else self.config.warning_temperature
        max_temp = drive_max if drive_max is not None else self.config.maximum_operating_temperature
        if warning_temp >= max_temp:
            # Mixed sources (e.g. drive critical only) — keep a warning band below critical.
            warning_temp = max(max_temp - 5, 0)
        return warning_temp, max_temp

    def _check_temperature(self, device: dict) -> list[ScoreDeduction]:
        """Check temperature metrics."""
        deductions = []

        # Coerce to int; skip scoring for missing or non-numeric values
        # (collection/mock data may carry strings like "Not Reported").
        temp = self._coerce_temp_celsius(device.get("current_temperature"))
        if temp is None:
            # Still evaluate historical excursion if present
            pass
        else:
            warning_temp, max_temp = self._resolve_temperature_thresholds(device)
            # NVMe thresholds are inclusive: the drive raises its own warning
            # at >= WCTEMP / CCTEMP. ATA/SCSI fail above the operating maximum.
            inclusive = str(device.get("transport_protocol", "")).upper() == "NVME"

            def _over(limit: int | None) -> bool:
                return limit is not None and (temp >= limit if inclusive else temp > limit)

            if _over(max_temp):
                deductions.append(
                    ScoreDeduction(
                        reason="Temperature critical",
                        points=self.TEMP_CRITICAL_DEDUCTION,
                        severity="critical",
                        field="current_temperature",
                        value=temp,
                        threshold=max_temp,
                    )
                )
            elif _over(warning_temp):
                deductions.append(
                    ScoreDeduction(
                        reason="Temperature warning",
                        points=self.TEMP_WARNING_DEDUCTION,
                        severity="warning",
                        field="current_temperature",
                        value=temp,
                        threshold=warning_temp,
                    )
                )

        # Historical excursion beyond the drive's own specified maximum
        # operating temperature (previously a scan-time hard fail-gate in the
        # protocol handlers; kept critical here to preserve that behavior).
        highest = self._coerce_temp_celsius(device.get("highest_temperature"))
        spec_max = self._coerce_temp_celsius(device.get("maximum_temperature"))
        if highest is not None and spec_max is not None and spec_max > 0 and highest > spec_max:
            deductions.append(
                ScoreDeduction(
                    reason="Highest recorded temperature exceeded specified maximum",
                    points=self.TEMP_CRITICAL_DEDUCTION,
                    severity="critical",
                    field="highest_temperature",
                    value=highest,
                    threshold=spec_max,
                )
            )

        return deductions

    # ------------------------------------------------------------------
    # Score/grade helpers
    # ------------------------------------------------------------------

    def get_grade(self, score: int) -> str:
        """
        Get letter grade from numeric score.

        :param score: Numeric score 0-100
        :return: Letter grade (A, B, C, D, F)
        """
        for threshold, grade, _ in self.GRADE_THRESHOLDS:
            if score >= threshold:
                return grade
        return "F"

    def get_status_text(self, score: int) -> str:
        """
        Get status text from numeric score.

        :param score: Numeric score 0-100
        :return: Status text (Excellent, Good, Fair, Poor, Failed)
        """
        for threshold, _, status in self.GRADE_THRESHOLDS:
            if score >= threshold:
                return status
        return "Failed"


def calculate_health_score(device: dict) -> HealthScore:
    """
    Convenience function to calculate health score for a device.

    :param device: Device dictionary with metrics
    :return: HealthScore object
    """
    calculator = HealthScoreCalculator()
    return calculator.calculate(device)
