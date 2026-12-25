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
Configuration Management for CDI Health

Provides configurable thresholds loaded from YAML files.
"""

from __future__ import annotations

import os
from copy import deepcopy
from pathlib import Path
from typing import Any

# Try to import yaml, fall back to None if not available
try:
    import yaml

    YAML_AVAILABLE = True
except ImportError:
    YAML_AVAILABLE = False
    yaml = None

# Default thresholds (fallback if no config file or yaml unavailable)
DEFAULT_THRESHOLDS = {
    "firmware_advisories": [
        {
            "vendor": "HPE?",
            "model": "MO(?:0400JFFCF|0800JFFCH|1600JFFCK|3200JFFCL)",
            "versions": [f"HPD{n}" for n in range(1, 8)],
            "severity": "critical",
            "url": "https://support.hpe.com/connect/s/softwaredetails?language=en_US&softwareId=MTX-c3ef73c05b084156ac0d872892&tab=releaseNotes",
        }
    ],
    "smart": {
        "expected_result": "Pass",
        "expected_self_test_result": "Pass",
    },
    "ata": {
        "maximum_reallocated_sectors": 10,
        "maximum_pending_sectors": 10,
        "maximum_uncorrectable_errors": 10,
        # Graduated per-attribute bands (grade -> maximum value; above D max = F).
        # Reconstructed from Revert Standard §8 SCSI tables; ATA §6/§7 tables were
        # not independently verifiable, so the SCSI bands are reused (assumption).
        "reallocated_sectors_bands": {"A": 0, "B": 9, "C": 50, "D": 100},
        "pending_sectors_bands": {"A": 0, "B": 9, "C": 50, "D": 100},
        "uncorrectable_errors_bands": {"A": 0, "B": 5, "C": 25, "D": 100},
    },
    "nvme": {
        "maximum_percentage_used": 100,
        # Grade for SSDs at/past rated endurance (percentage used >= maximum)
        # under abcdf: C, or D when the drive has other warnings. F restores
        # the F-ENDURANCE fail-gate (#133).
        "endurance_exceeded_grade": "C",
        "minimum_available_spare": 10,
        # Available spare bands (#133): minimum spare % for each grade. Below
        # C's minimum but >= the drive AVSPT (fallback minimum_available_spare)
        # is D; below AVSPT is the F-SPARE-BLOCKS fail-gate. Also applied to
        # ATA SSD attribute 232 (Available_Reservd_Space) normalized values.
        "available_spare_bands": {"A": 80, "B": 60, "C": 40},
        # Binary profile: warning deduction when spare is in the D range.
        "available_spare_low_deduction": 10,
        # Wear warning tiers (percentage used); critical still uses maximum_percentage_used
        "wear_warning_moderate": 80,
        "wear_warning_high": 90,
        "wear_moderate_deduction": 5,
        "wear_high_deduction": 10,
        "wctt_warning_minutes": 0,
        "cctt_critical_minutes": None,
        "cctt_bands": {"B": 1, "C": 60, "D": 600},
        "ocp": {
            "enabled": True,
            "capacitor_health_min": 100,
            "bad_user_nand_warning": 90,
            "bad_user_nand_critical": 50,
            "system_data_used_warning": 90,
            "incomplete_shutdowns_warning": 10,
            "thermal_throttle_events_warning": 20,
        },
    },
    "scsi": {
        "maximum_grown_defects": 10,
        "maximum_uncorrected_errors": 10,
        # Graduated per-attribute bands (Revert Standard §8 / #116):
        # grown defects A=0, B=1-9, C=10-50, D=51-100, F>100
        # uncorrected errors A=0, B=1-5, C=6-25, D=26-100, F>100
        "grown_defects_bands": {"A": 0, "B": 9, "C": 50, "D": 100},
        "uncorrected_errors_bands": {"A": 0, "B": 5, "C": 25, "D": 100},
    },
    "temperature": {
        "maximum_operating": 60,
        "warning": 55,
    },
    "grading": {
        # Selectable grading profile (#115 / #125):
        #   binary — CDI v0.11.0-compatible fail-gate + numeric deduction model
        #   abcdf  — Revert Drive Grading Standard v2.0 (age cap, graduated bands)
        # Aliases: passfail→binary; revert/graduated→abcdf.
        # Default abcdf: in-progress Revert work; use binary for v0.11.0 BC.
        "profile": "abcdf",
        "hdd_sector_concern_threshold": 2,
        "hdd_sector_defect_max_deduction_points": 10,
        "hdd_sector_excess_points_per_sector": 1,
        "hdd_sector_excess_cap": 40,
        # Numeric score → letter grade bands (minimum score inclusive)
        "grade_bands": {
            "A": 90,
            "B": 75,
            "C": 60,
            "D": 40,
            "F": 0,
        },
        # Representative 0-100 score for each final grade band (abcdf profile)
        "grade_band_base_scores": {
            "A": 100,
            "B": 85,
            "C": 70,
            "D": 50,
            "F": 0,
        },
        # Stage 2 age cap — applied only in the abcdf profile (§5 / #115 / #125).
        "age_cap": {
            "enabled": True,
            "enterprise": {"B": 40000, "C": 60000},
            "consumer": {"B": 20000, "D": 60000},
        },
        # Self-test recency window (§10 / #121) — abcdf profile only.
        "selftest_recent_poh_window": 1000,
        # Best grade a drive can receive when it does not report a critical
        # defect/health counter (ATA 5/197, SCSI grown defects / uncorrected
        # errors, NVMe available spare) (#134).
        "missing_defect_data_grade_cap": "B",
        "deductions": {
            "smart_failure": 50,
            "per_sector": 5,
            "threshold_exceeded": 25,
            "temp_warning": 5,
            "temp_critical": 15,
        },
    },
}

# Canonical grading profile names and accepted aliases (#115 / #125).
GRADING_PROFILE_BINARY = "binary"
GRADING_PROFILE_ABCDF = "abcdf"
_GRADING_PROFILE_ALIASES = {
    "binary": GRADING_PROFILE_BINARY,
    "passfail": GRADING_PROFILE_BINARY,
    "pass-fail": GRADING_PROFILE_BINARY,
    "pass_fail": GRADING_PROFILE_BINARY,
    "cdi": GRADING_PROFILE_BINARY,
    "abcdf": GRADING_PROFILE_ABCDF,
    "revert": GRADING_PROFILE_ABCDF,
    "graduated": GRADING_PROFILE_ABCDF,
    "standard": GRADING_PROFILE_ABCDF,
}


class ConfigError(ValueError):
    """
    Raised when an explicitly supplied thresholds config cannot be loaded or
    fails schema validation (#137). Grading with a silently wrong policy is
    worse than failing, so callers must surface this (CLI exits non-zero).
    """


_GRADE_KEYS = ("A", "B", "C", "D", "F")

# Grade-keyed maps whose keys may be any subset of A-F (value = numeric limit).
# Paths are relative to the config root.
_GRADE_MAP_PATHS = {
    ("nvme", "available_spare_bands"),
    ("ata", "reallocated_sectors_bands"),
    ("ata", "pending_sectors_bands"),
    ("ata", "uncorrectable_errors_bands"),
    ("scsi", "grown_defects_bands"),
    ("scsi", "uncorrected_errors_bands"),
    ("grading", "grade_bands"),
    ("grading", "grade_band_base_scores"),
    ("grading", "age_cap", "enterprise"),
    ("grading", "age_cap", "consumer"),
}

# Grade maps whose limits must rise from A towards F (defect-count maximums,
# age-cap POH thresholds) or fall (minimum score per grade).
_ASCENDING_GRADE_MAPS = {
    ("ata", "reallocated_sectors_bands"),
    ("ata", "pending_sectors_bands"),
    ("ata", "uncorrectable_errors_bands"),
    ("scsi", "grown_defects_bands"),
    ("scsi", "uncorrected_errors_bands"),
    ("grading", "age_cap", "enterprise"),
    ("grading", "age_cap", "consumer"),
}
_DESCENDING_GRADE_MAPS = {
    ("nvme", "available_spare_bands"),
    ("grading", "grade_bands"),
    ("grading", "grade_band_base_scores"),
}


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _type_name(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if _is_number(value):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, dict):
        return "mapping"
    if isinstance(value, list):
        return "list"
    return type(value).__name__


def validate_thresholds(config: Any, schema: dict | None = None) -> list[str]:
    """
    Validate a (partial) thresholds mapping against the DEFAULT_THRESHOLDS
    schema (#137): unknown keys, wrong value types, invalid grade-map keys,
    non-monotonic bands, unknown grading profile / grade cap.

    :return: list of human-readable problems (empty when valid)
    """
    if schema is None:
        schema = DEFAULT_THRESHOLDS
    errors: list[str] = []
    if not isinstance(config, dict):
        return [f"top level must be a mapping, got {_type_name(config)}"]
    _validate_node(config, schema, (), errors)

    if "firmware_advisories" in config:
        from cdi_health.classes.evidence import advisory_errors

        errors.extend(advisory_errors(config["firmware_advisories"]))

    grading = config.get("grading")
    if isinstance(grading, dict):
        profile = grading.get("profile")
        if isinstance(profile, str) and profile.strip().lower() not in _GRADING_PROFILE_ALIASES:
            errors.append(
                f"grading.profile: unknown profile {profile!r} "
                f"(expected one of: {', '.join(sorted(_GRADING_PROFILE_ALIASES))})"
            )
        cap = grading.get("missing_defect_data_grade_cap")
        if isinstance(cap, str) and cap.strip().upper() not in _GRADE_KEYS:
            errors.append(f"grading.missing_defect_data_grade_cap: must be one of A-F, got {cap!r}")

    nvme = config.get("nvme")
    if isinstance(nvme, dict):
        limit = nvme.get("cctt_critical_minutes")
        if limit is not None and (type(limit) is not int or limit < 0):
            errors.append("nvme.cctt_critical_minutes must be null or a non-negative integer")
        bands = nvme.get("cctt_bands")
        if isinstance(bands, dict):
            merged = {**DEFAULT_THRESHOLDS["nvme"]["cctt_bands"], **bands}
            if not all(type(v) is int for v in merged.values()) or not 0 < merged["B"] < merged["C"] < merged["D"]:
                errors.append("nvme.cctt_bands must be strictly increasing positive integer minutes (B < C < D)")
        # Checked here, not when it is first read: a typo used to surface in
        # the middle of a scan and drop every SSD from the results.
        exceeded = nvme.get("endurance_exceeded_grade")
        if isinstance(exceeded, str) and exceeded.strip().upper() not in ("C", "D", "F"):
            errors.append(f"nvme.endurance_exceeded_grade: must be C, D or F, got {exceeded!r}")

    if not errors:
        errors.extend(_merged_grade_map_errors(config, schema))
    return errors


def _lookup(tree: Any, path: tuple[str, ...]) -> Any:
    for key in path:
        if not isinstance(tree, dict) or key not in tree:
            return None
        tree = tree[key]
    return tree


def _merged_grade_map_errors(config: dict, schema: dict) -> list[str]:
    """
    Check each overridden band table as it will actually be used.

    An override is merged key by key over the defaults, so a partial table
    such as ``reallocated_sectors_bands: {D: 20}`` keeps the default A/B/C
    limits and ends up as A 0, B 9, C 50, D 20: valid on its own, nonsense
    once merged (21-50 would still grade C). Reject it instead of guessing.
    """
    errors: list[str] = []
    for key_path in sorted(_GRADE_MAP_PATHS):
        override = _lookup(config, key_path)
        default = _lookup(schema, key_path)
        if not isinstance(override, dict) or not isinstance(default, dict):
            continue
        merged = {**default, **override}
        problem = _grade_map_order_problem(merged, key_path)
        if problem:
            left_out = ", ".join(g for g in _GRADE_KEYS if g in default and g not in override)
            errors.append(
                f"{'.'.join(key_path)}: {problem} once the default limits for {left_out} are filled in; "
                "set every grade in this table"
            )
    return errors


def _validate_node(node: dict, schema: dict, path: tuple[str, ...], errors: list[str]) -> None:
    for key, value in node.items():
        key_path = path + (str(key),)
        dotted = ".".join(key_path)
        if key not in schema:
            errors.append(f"{dotted}: unknown key")
            continue
        expected = schema[key]
        if key_path in _GRADE_MAP_PATHS:
            _validate_grade_map(value, key_path, errors)
            continue
        if isinstance(expected, dict):
            if not isinstance(value, dict):
                errors.append(f"{dotted}: expected a mapping, got {_type_name(value)}")
                continue
            _validate_node(value, expected, key_path, errors)
        elif isinstance(expected, bool):
            if not isinstance(value, bool):
                errors.append(f"{dotted}: expected a boolean, got {_type_name(value)}")
        elif _is_number(expected):
            if not _is_number(value):
                errors.append(f"{dotted}: expected a number, got {_type_name(value)}")
        elif isinstance(expected, str):
            if not isinstance(value, str):
                errors.append(f"{dotted}: expected a string, got {_type_name(value)}")


def _validate_grade_map(value: Any, key_path: tuple[str, ...], errors: list[str]) -> None:
    dotted = ".".join(key_path)
    if not isinstance(value, dict):
        errors.append(f"{dotted}: expected a mapping of grade -> number, got {_type_name(value)}")
        return
    ok = True
    for grade, limit in value.items():
        if str(grade) not in _GRADE_KEYS:
            errors.append(f"{dotted}.{grade}: unknown grade (expected A-F)")
            ok = False
        elif not _is_number(limit):
            errors.append(f"{dotted}.{grade}: expected a number, got {_type_name(limit)}")
            ok = False
    if not ok:
        return
    problem = _grade_map_order_problem(value, key_path)
    if problem:
        errors.append(f"{dotted}: {problem}")


def _grade_map_order_problem(value: dict, key_path: tuple[str, ...]) -> str | None:
    """First place where a band table's limits run the wrong way, if any."""
    ordered = [(g, value[g]) for g in _GRADE_KEYS if g in value]
    for (g1, v1), (g2, v2) in zip(ordered, ordered[1:]):
        if key_path in _ASCENDING_GRADE_MAPS and v2 < v1:
            return f"non-monotonic bands ({g2}={v2} is below {g1}={v1})"
        if key_path in _DESCENDING_GRADE_MAPS and v2 > v1:
            return f"non-monotonic bands ({g2}={v2} is above {g1}={v1})"
    return None


def normalize_grading_profile(profile: str | None) -> str:
    """
    Normalize a grading-profile name to ``binary`` or ``abcdf``.

    Unknown values fall back to ``abcdf`` (Revert-standard default).
    """
    if profile is None:
        return GRADING_PROFILE_ABCDF
    key = str(profile).strip().lower()
    if not key:
        return GRADING_PROFILE_ABCDF
    return _GRADING_PROFILE_ALIASES.get(key, GRADING_PROFILE_ABCDF)


class ThresholdConfig:
    """
    Configuration class for CDI Health thresholds.

    Supports loading from YAML files and provides easy access to threshold values.
    """

    _instance: ThresholdConfig = None

    def __init__(self, config_path: str | Path = None):
        """
        Initialize threshold configuration.

        :param config_path: Optional path to YAML config file
        """
        self._config: dict = {}
        self._config_path: Path | None = None

        # Start with defaults
        self._config = self._deep_copy(DEFAULT_THRESHOLDS)

        # Load from file if provided
        if config_path:
            self.load_from_file(config_path)

    @classmethod
    def get_instance(cls) -> ThresholdConfig:
        """
        Get the singleton instance.

        :return: ThresholdConfig instance
        """
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        """Reset the singleton instance (useful for testing)."""
        cls._instance = None

    @classmethod
    def configure(cls, config_path: str | Path = None) -> ThresholdConfig:
        """
        Configure the global instance with a config file.

        :param config_path: Path to YAML config file
        :return: Configured ThresholdConfig instance
        """
        cls._instance = cls(config_path)
        return cls._instance

    def load_from_file(self, path: str | Path) -> bool:
        """
        Load configuration from a YAML file.

        An explicitly provided file that is missing, unreadable, unparseable
        or fails schema validation raises ``ConfigError`` instead of falling
        back to defaults (#137).

        :param path: Path to YAML file
        :return: True when loaded
        :raises ConfigError: on any load or validation failure
        """
        path = Path(path)

        if not YAML_AVAILABLE:
            raise ConfigError(f"Cannot load config file {path}: PyYAML is not installed")

        if not path.is_file():
            raise ConfigError(f"Config file not found: {path}")

        try:
            with open(path, encoding="utf-8") as f:
                loaded_config = yaml.safe_load(f)
        except yaml.YAMLError as e:
            raise ConfigError(f"Failed to parse config file {path}: {e}") from e
        except OSError as e:
            raise ConfigError(f"Cannot read config file {path}: {e}") from e

        # An empty file overrides nothing; the defaults apply explicitly.
        if loaded_config is None:
            loaded_config = {}

        problems = validate_thresholds(loaded_config)
        if problems:
            raise ConfigError(f"Invalid config file {path}:\n  - " + "\n  - ".join(problems))

        self._config = self._merge_dicts(DEFAULT_THRESHOLDS, loaded_config)
        self._config_path = path
        return True

    def load_from_dict(self, config: dict) -> None:
        """
        Load configuration from a dictionary.

        :param config: Configuration dictionary
        :raises ConfigError: when the mapping fails schema validation (#137)
        """
        problems = validate_thresholds(config)
        if problems:
            raise ConfigError("Invalid config:\n  - " + "\n  - ".join(problems))
        self._config = self._merge_dicts(DEFAULT_THRESHOLDS, config)

    def _merge_dicts(self, base: dict, override: dict) -> dict:
        """
        Deep merge two dictionaries.

        :param base: Base dictionary
        :param override: Dictionary with override values
        :return: Merged dictionary
        """
        result = self._deep_copy(base)

        for key, value in override.items():
            if key in result and isinstance(result[key], dict) and isinstance(value, dict):
                result[key] = self._merge_dicts(result[key], value)
            else:
                result[key] = deepcopy(value)

        return result

    def _deep_copy(self, d: dict) -> dict:
        """Deep copy a dictionary."""
        result = {}
        for key, value in d.items():
            if isinstance(value, dict):
                result[key] = self._deep_copy(value)
            else:
                result[key] = deepcopy(value)
        return result

    def get(self, *keys: str, default: Any = None) -> Any:
        """
        Get a nested configuration value.

        :param keys: Path to the value (e.g., "ata", "maximum_reallocated_sectors")
        :param default: Default value if not found
        :return: Configuration value
        """
        value = self._config
        for key in keys:
            if isinstance(value, dict) and key in value:
                value = value[key]
            else:
                return default
        return value

    # SMART thresholds
    @property
    def expected_smart_result(self) -> str:
        """Expected SMART status result."""
        return self.get("smart", "expected_result", default="Pass")

    @property
    def expected_smart_self_test_result(self) -> str:
        """Expected SMART self-test result."""
        return self.get("smart", "expected_self_test_result", default="Pass")

    # ATA thresholds
    @property
    def maximum_reallocated_sectors(self) -> int:
        """Maximum reallocated sectors for ATA devices."""
        return self.get("ata", "maximum_reallocated_sectors", default=10)

    @property
    def maximum_pending_sectors(self) -> int:
        """Maximum pending sectors for ATA devices."""
        return self.get("ata", "maximum_pending_sectors", default=10)

    @property
    def maximum_uncorrectable_errors(self) -> int:
        """Maximum uncorrectable errors for ATA devices."""
        return self.get("ata", "maximum_uncorrectable_errors", default=10)

    # NVMe thresholds
    @property
    def maximum_ssd_percentage_used(self) -> int:
        """Maximum percentage used for NVMe SSDs."""
        return self.get("nvme", "maximum_percentage_used", default=100)

    @property
    def minimum_ssd_available_spare(self) -> int:
        """Fallback AVSPT (%) when the drive omits available_spare_threshold."""
        return self.get("nvme", "minimum_available_spare", default=10)

    @property
    def endurance_exceeded_grade(self) -> str:
        """Grade for SSDs at/past rated endurance under abcdf (C, D or F; #133)."""
        grade = str(self.get("nvme", "endurance_exceeded_grade", default="C")).strip().upper()
        if grade not in ("C", "D", "F"):
            raise ConfigError(f"nvme.endurance_exceeded_grade must be C, D or F (got {grade!r})")
        return grade

    @property
    def available_spare_bands(self) -> dict:
        """Minimum available-spare % per grade (A/B/C); below C (>= AVSPT) is D (#133)."""
        return self._bands("nvme", "available_spare_bands", {"A": 80, "B": 60, "C": 40})

    @property
    def available_spare_low_deduction(self) -> int:
        """Binary-profile points deducted when spare is in the D band (#133)."""
        return self.get("nvme", "available_spare_low_deduction", default=10)

    @property
    def ssd_wear_warning_moderate(self) -> int:
        """SSD/NVMe percentage-used moderate warning tier."""
        return self.get("nvme", "wear_warning_moderate", default=80)

    @property
    def ssd_wear_warning_high(self) -> int:
        """SSD/NVMe percentage-used high warning tier."""
        return self.get("nvme", "wear_warning_high", default=90)

    @property
    def ssd_wear_moderate_deduction(self) -> int:
        """Points deducted at the moderate wear tier."""
        return self.get("nvme", "wear_moderate_deduction", default=5)

    @property
    def ssd_wear_high_deduction(self) -> int:
        """Points deducted at the high wear tier."""
        return self.get("nvme", "wear_high_deduction", default=10)

    @property
    def nvme_wctt_warning_minutes(self) -> int:
        """Warning Composite Temperature Time (minutes) at or above which to warn."""
        return self.get("nvme", "wctt_warning_minutes", default=0)

    @property
    def nvme_cctt_critical_minutes(self) -> int | None:
        """Critical Composite Temperature Time (minutes) above which to hard-fail."""
        return self.get("nvme", "cctt_critical_minutes")

    @property
    def ocp_scoring_enabled(self) -> bool:
        """Whether OCP C0h predictive-fail scoring is enabled."""
        return bool(self.get("nvme", "ocp", "enabled", default=True))

    @property
    def ocp_capacitor_health_min(self) -> int:
        """Minimum Capacitor Health (%); below is critical. FFFFh (no PLP) is skipped."""
        return self.get("nvme", "ocp", "capacitor_health_min", default=100)

    @property
    def ocp_bad_user_nand_warning(self) -> int:
        """Bad user NAND normalized warning floor (factory start = 100)."""
        return self.get("nvme", "ocp", "bad_user_nand_warning", default=90)

    @property
    def ocp_bad_user_nand_critical(self) -> int:
        """Bad user NAND normalized critical floor."""
        return self.get("nvme", "ocp", "bad_user_nand_critical", default=50)

    @property
    def ocp_system_data_used_warning(self) -> int:
        """System data % used warning tier (100 = may no longer be reliable)."""
        return self.get("nvme", "ocp", "system_data_used_warning", default=90)

    @property
    def ocp_incomplete_shutdowns_warning(self) -> int:
        """Incomplete shutdowns count at or above which to warn."""
        return self.get("nvme", "ocp", "incomplete_shutdowns_warning", default=10)

    @property
    def ocp_thermal_throttle_events_warning(self) -> int:
        """Thermal throttling event count at or above which to warn."""
        return self.get("nvme", "ocp", "thermal_throttle_events_warning", default=20)

    # SCSI thresholds
    @property
    def maximum_grown_defects(self) -> int:
        """Maximum grown defects for SCSI devices."""
        return self.get("scsi", "maximum_grown_defects", default=10)

    @property
    def maximum_scsi_uncorrected_errors(self) -> int:
        """Maximum uncorrected errors for SCSI devices."""
        return self.get("scsi", "maximum_uncorrected_errors", default=10)

    # Graduated per-attribute bands (Revert Standard §6-§8)
    def _bands(self, section: str, key: str, default: dict) -> dict:
        bands = self.get(section, key, default=None)
        return bands if isinstance(bands, dict) and bands else dict(default)

    @property
    def scsi_grown_defects_bands(self) -> dict:
        """SCSI grown-defect band maximums (grade -> max value; above D max = F)."""
        return self._bands("scsi", "grown_defects_bands", {"A": 0, "B": 9, "C": 50, "D": 100})

    @property
    def scsi_uncorrected_errors_bands(self) -> dict:
        """SCSI uncorrected read/write error band maximums."""
        return self._bands("scsi", "uncorrected_errors_bands", {"A": 0, "B": 5, "C": 25, "D": 100})

    @property
    def ata_reallocated_sectors_bands(self) -> dict:
        """ATA reallocated-sector band maximums."""
        return self._bands("ata", "reallocated_sectors_bands", {"A": 0, "B": 9, "C": 50, "D": 100})

    @property
    def ata_pending_sectors_bands(self) -> dict:
        """ATA pending-sector band maximums."""
        return self._bands("ata", "pending_sectors_bands", {"A": 0, "B": 9, "C": 50, "D": 100})

    @property
    def ata_uncorrectable_errors_bands(self) -> dict:
        """ATA uncorrectable-error band maximums."""
        return self._bands("ata", "uncorrectable_errors_bands", {"A": 0, "B": 5, "C": 25, "D": 100})

    # Grading profile (#115 / #125)
    @property
    def grading_profile(self) -> str:
        """
        Active grading profile: ``binary`` or ``abcdf``.

        - binary: CDI v0.11.0-compatible fail-gates + numeric deductions; no age cap.
        - abcdf: Revert Drive Grading Standard v2.0 (age cap, graduated bands, tri-state cert).
        """
        return normalize_grading_profile(self.get("grading", "profile", default=GRADING_PROFILE_ABCDF))

    @property
    def is_abcdf_profile(self) -> bool:
        """True when the Revert Standard (abcdf) grading profile is active."""
        return self.grading_profile == GRADING_PROFILE_ABCDF

    def set_grading_profile(self, profile: str) -> str:
        """
        Override the grading profile at runtime (e.g. from ``--grading-profile``).

        :return: Canonical profile name that was applied
        """
        canonical = normalize_grading_profile(profile)
        grading = self._config.setdefault("grading", {})
        if not isinstance(grading, dict):
            grading = {}
            self._config["grading"] = grading
        grading["profile"] = canonical
        return canonical

    # Stage 2 age cap (Revert Standard §5 / issues #115, #125) — abcdf only
    @property
    def age_cap_enabled(self) -> bool:
        """
        Whether §5 POH age-cap grading is active within the abcdf profile.

        Ignored when grading.profile is binary (no age cap). Within abcdf,
        defaults True; set grading.age_cap.enabled=false to disable age cap
        while keeping graduated defect bands (#115 / #125).
        """
        if not self.is_abcdf_profile:
            return False
        return bool(self.get("grading", "age_cap", "enabled", default=True))

    def age_cap_table(self, drive_class: str) -> dict:
        """Age-cap table for a drive class: grade -> POH threshold above which the grade caps."""
        table = self.get("grading", "age_cap", str(drive_class), default=None)
        if isinstance(table, dict) and table:
            # Ignore non-threshold keys (e.g. enabled) if nested incorrectly
            return {k: v for k, v in table.items() if k in ("A", "B", "C", "D", "F")}
        defaults = {
            "enterprise": {"B": 40000, "C": 60000},
            "consumer": {"B": 20000, "D": 60000},
        }
        return defaults.get(str(drive_class), defaults["consumer"])

    @property
    def selftest_recent_poh_window(self) -> int:
        """POH window within which a failed self-test counts as 'recent' (§10 / #121)."""
        return int(self.get("grading", "selftest_recent_poh_window", default=1000))

    @property
    def missing_defect_data_grade_cap(self) -> str:
        """Best grade allowed when critical defect data is missing (#134)."""
        cap = str(self.get("grading", "missing_defect_data_grade_cap", default="B") or "B").strip().upper()
        return cap if cap in ("A", "B", "C", "D", "F") else "B"

    @property
    def grade_band_base_scores(self) -> dict:
        """Representative 0-100 score for each final grade band."""
        scores = self.get("grading", "grade_band_base_scores", default=None)
        if isinstance(scores, dict) and scores:
            return scores
        return {"A": 100, "B": 85, "C": 70, "D": 50, "F": 0}

    # Temperature thresholds
    @property
    def maximum_operating_temperature(self) -> int:
        """Fallback max operating °C when the drive does not report its own limit."""
        return self.get("temperature", "maximum_operating", default=60)

    @property
    def warning_temperature(self) -> int:
        """Fallback warning °C when the drive does not report WCTEMP / equivalent."""
        return self.get("temperature", "warning", default=55)

    @property
    def hdd_sector_concern_threshold(self) -> int:
        """Reallocated/pending/grown counts at or below this value incur no score deduction."""
        return self.get("grading", "hdd_sector_concern_threshold", default=2)

    @property
    def hdd_sector_defect_max_deduction_points(self) -> int:
        """Maximum score points deducted per defect type at failure threshold (e.g. 10 sectors)."""
        return self.get("grading", "hdd_sector_defect_max_deduction_points", default=10)

    @property
    def hdd_sector_excess_points_per_sector(self) -> int:
        """Extra points per sector beyond the failure threshold (HDD reallocated/pending/grown)."""
        return self.get("grading", "hdd_sector_excess_points_per_sector", default=1)

    @property
    def hdd_sector_excess_cap(self) -> int:
        """Maximum extra points from excess sectors (on top of M at failure threshold)."""
        return self.get("grading", "hdd_sector_excess_cap", default=40)

    @property
    def grade_score_bands(self) -> dict:
        """Minimum numeric scores for letter grades (A/B/C/D/F)."""
        bands = self.get("grading", "grade_bands", default=None)
        return bands if isinstance(bands, dict) else {}

    @property
    def smart_failure_deduction(self) -> int:
        return self.get("grading", "deductions", "smart_failure", default=50)

    @property
    def per_sector_deduction(self) -> int:
        return self.get("grading", "deductions", "per_sector", default=5)

    @property
    def threshold_exceeded_deduction(self) -> int:
        return self.get("grading", "deductions", "threshold_exceeded", default=25)

    @property
    def temp_warning_deduction(self) -> int:
        return self.get("grading", "deductions", "temp_warning", default=5)

    @property
    def temp_critical_deduction(self) -> int:
        return self.get("grading", "deductions", "temp_critical", default=15)

    def to_dict(self) -> dict:
        """
        Get full configuration as dictionary.

        :return: Configuration dictionary
        """
        return self._deep_copy(self._config)

    def __repr__(self) -> str:
        return f"ThresholdConfig(path={self._config_path})"


# Global configuration access function
def get_config() -> ThresholdConfig:
    """
    Get the global threshold configuration.

    :return: ThresholdConfig instance
    """
    return ThresholdConfig.get_instance()


def configure_thresholds(config_path: str | Path = None) -> ThresholdConfig:
    """
    Configure the global thresholds from a file.

    :param config_path: Path to YAML config file
    :return: ThresholdConfig instance
    """
    return ThresholdConfig.configure(config_path)


def get_default_config_path() -> Path | None:
    """
    Get the default config file path.

    :return: Path to default thresholds.yaml or None if not found
    """
    # Check for config in package directory
    package_dir = Path(__file__).parent.parent
    default_path = package_dir / "config" / "thresholds.yaml"

    if default_path.exists():
        return default_path

    return None
