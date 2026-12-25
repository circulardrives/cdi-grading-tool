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
Circular Drive Initiative - Devices Class
"""

from __future__ import annotations

# Modules
import json
import os
import re

# Concurrent Futures
from concurrent.futures import ThreadPoolExecutor

# Data Classes
from dataclasses import dataclass

# Timestamps
from datetime import datetime, timezone

# Exceptions
from cdi_health.classes.evidence import (
    collect_evidence,
    is_megaraid_volume,
    is_raid,
    megaraid_buses,
    passthrough_type,
    raid_target,
)
from cdi_health.classes.exceptions import CommandException, DevicesException

# Helpers
from cdi_health.classes.helpers import clean_string
from cdi_health.classes.nvme_selftest import classify_result

# Tools
from cdi_health.classes.tools import Command, SG3Utils, Smartctl, resolve_tool_path

# Logging
from cdi_health.logger import get_logger

logger = get_logger(__name__)


def int_or_none(value) -> int | None:
    """
    Coerce a numeric JSON value to int; None for missing/non-numeric values
    (e.g. "Not Reported"), so numeric comparisons never see strings.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.lstrip("-").isdigit():
            return int(stripped)
    return None


def kelvin_to_celsius(value) -> int | None:
    """
    Convert NVMe Identify Controller temperature (Kelvin) to Celsius.
    NVMe uses 0 to mean the threshold is not reported.
    """
    kelvin = int_or_none(value)
    if kelvin is None or kelvin == 0:
        return None
    return kelvin - 273


# smartctl --json=ov text lines (spacing varies slightly by version)
_NVME_WARNING_COMP_TEMP_RE = re.compile(
    r"Warning\s+Comp\.\s+Temp(?:erature)?\.?\s+Threshold:\s+(\d+)\s*Celsius",
    re.IGNORECASE,
)
_NVME_CRITICAL_COMP_TEMP_RE = re.compile(
    r"Critical\s+Comp\.\s+Temp(?:erature)?\.?\s+Threshold:\s+(\d+)\s*Celsius",
    re.IGNORECASE,
)


def parse_nvme_composite_temp_thresholds(smartctl: dict) -> tuple[int | None, int | None]:
    """
    Extract NVMe Warning/Critical Composite Temperature thresholds (°C).

    Prefer smartctl text output (always present with ``--json=ov``), then fall
    back to ``nvme_cli.id_ctrl`` wctemp/cctemp (Kelvin) from mock/export bundles.
    """
    warning_c: int | None = None
    critical_c: int | None = None

    smartctl_meta = smartctl.get("smartctl")
    output_lines = smartctl_meta.get("output") if isinstance(smartctl_meta, dict) else None
    if isinstance(output_lines, list):
        for line in output_lines:
            if not isinstance(line, str):
                continue
            if warning_c is None:
                match = _NVME_WARNING_COMP_TEMP_RE.search(line)
                if match:
                    warning_c = int(match.group(1))
            if critical_c is None:
                match = _NVME_CRITICAL_COMP_TEMP_RE.search(line)
                if match:
                    critical_c = int(match.group(1))
            if warning_c is not None and critical_c is not None:
                break

    if warning_c is None or critical_c is None:
        nvme_cli = smartctl.get("nvme_cli")
        id_ctrl = nvme_cli.get("id_ctrl") if isinstance(nvme_cli, dict) else None
        if isinstance(id_ctrl, dict):
            if warning_c is None:
                warning_c = kelvin_to_celsius(id_ctrl.get("wctemp"))
            if critical_c is None:
                critical_c = kelvin_to_celsius(id_ctrl.get("cctemp"))

    return warning_c, critical_c


# Brand tokens searched for in model strings (single list; #135).
KNOWN_BRANDS: tuple[str, ...] = (
    "SAMSUNG",
    "SEAGATE",
    "WESTERN",
    "TOSHIBA",
    "HITACHI",
    "HGST",
    "INTEL",
    "MICRON",
    "CRUCIAL",
    "KINGSTON",
    "SANDISK",
    "WD",
    "WDC",
)

# ATA SSD wear-attribute semantics (#135).
#
# Vendors disagree on what attributes 202 / 230 / 231 mean. Resolution order:
#   1. smartctl drivedb attribute ``name`` (most reliable signal),
#   2. per-vendor rule matched on vendor / model string,
#   3. otherwise the attribute is ignored (unknown semantics are not guessed).
#
# ``semantics``: "used" (value is percent of rated life consumed) or
# "remaining" (value is percent of rated life left; used = 100 - value).
# ``source``: "normalized" (the 0-100 ``value`` field) or "raw" (``raw.value``).
WEAR_USED = "used"
WEAR_REMAINING = "remaining"


@dataclass(frozen=True)
class WearAttributeRule:
    """One per-vendor ATA SSD wear-attribute interpretation."""

    vendor: str  # human label for docs/tests
    model_pattern: str  # regex matched (case-insensitive) against vendor + model
    attribute_id: int
    semantics: str
    source: str


ATA_SSD_WEAR_VENDOR_RULES: tuple[WearAttributeRule, ...] = (
    # Crucial / Micron: 202 Percent_Lifetime_Remain (normalized = life remaining)
    WearAttributeRule("Micron/Crucial", r"CRUCIAL|MICRON|(^|[\s_])(CT\d{3,}|MTFD)", 202, WEAR_REMAINING, "normalized"),
    # Kingston / SandForce-family: 231 SSD_Life_Left (normalized = life remaining)
    WearAttributeRule(
        "Kingston/SandForce",
        r"KINGSTON|(^|[\s_])(SV300|SKC|SUV|SA400|SEDC|SHFS|SNS|SH10)|SANDFORCE|OCZ|CORSAIR",
        231,
        WEAR_REMAINING,
        "normalized",
    ),
)


def wear_semantics_from_name(name: str | None) -> tuple[str, str] | None:
    """
    Wear semantics from a smartctl attribute name, or None when the name
    carries no reliable meaning (e.g. ``Unknown_SSD_Attribute``).
    """
    text = str(name or "").strip().lower()
    if not text or text.startswith("unknown"):
        return None
    if "remain" in text or "life_left" in text or "wearout" in text:
        return WEAR_REMAINING, "normalized"
    if "used" in text and "unused" not in text:
        return WEAR_USED, "raw"
    return None


def resolve_wear_semantics(attribute: dict, model: str | None, vendor: str | None = None) -> tuple[str, str] | None:
    """Resolve (semantics, source) for an ATA SSD wear attribute (#135)."""
    by_name = wear_semantics_from_name(attribute.get("name"))
    if by_name is not None:
        return by_name
    haystack = f"{vendor or ''} {model or ''}".strip()
    for rule in ATA_SSD_WEAR_VENDOR_RULES:
        if rule.attribute_id == attribute.get("id") and re.search(rule.model_pattern, haystack, re.IGNORECASE):
            return rule.semantics, rule.source
    return None


def ata_wear_percent_used(attribute: dict, model: str | None, vendor: str | None = None) -> int | None:
    """
    Percent of rated life used from an ATA SSD wear attribute, or None when
    the attribute's semantics are unknown or its value is out of range.
    """
    semantics = resolve_wear_semantics(attribute, model, vendor)
    if semantics is None:
        return None
    meaning, source = semantics
    if source == "raw":
        raw = attribute.get("raw")
        value = int_or_none(raw.get("value")) if isinstance(raw, dict) else None
    else:
        value = int_or_none(attribute.get("value"))
    if value is None or value < 0:
        return None
    if meaning == WEAR_REMAINING:
        return max(0, 100 - value) if value <= 100 else None
    return value if value <= 255 else None


def power_on_hours_from_smartctl(smartctl: dict) -> int | str:
    """
    Power-on hours from smartctl JSON, or "Not Reported" when absent (#129).

    Unknown POH must never be reported as 0: a fake 0 defeats the §5 age cap
    and trips the §15.1 SMART-reset heuristic.
    """
    power_on_time = smartctl.get("power_on_time") if isinstance(smartctl, dict) else None
    if isinstance(power_on_time, dict):
        hours = int_or_none(power_on_time.get("hours"))
        if hours is not None and hours >= 0:
            return hours
    return "Not Reported"


class Device:
    """
    Device Class
    """

    # Protocol Map (values reachable via smartctl --scan-open)
    protocol_map = {
        "ATA": "ATA",
        "NVMe": "NVMe",
        "SCSI": "SCSI",
    }

    def __init__(
        self,
        device_id: str = None,
        smartctl_provider=None,
        sg3utils_provider=None,
        smartctl_device_type: str | None = None,
    ):
        """
        Constructor
        :param device_id: Device ID ("/dev/sda")
        :param smartctl_provider: Optional Smartctl instance (for testing/mocking)
        :param sg3utils_provider: Optional SG3Utils instance (for testing/mocking)
        :param smartctl_device_type: Optional smartctl ``-d`` type (e.g. "sat"
            for Synology DSM /dev/sataN disks). When set, smartctl is opened on
            the block device path itself rather than the sg-mapped node.
        """

        # Properties
        self.dut: str = device_id

        # Use provided SG3Utils or create a single instance (tool paths are
        # class-cached; reuse the same object when the mapped path matches).
        if is_raid(smartctl_device_type):
            # An HBA path is shared across slots. TUR on it cannot identify this disk.
            self.dut_sg = self.dut
            self.state = "Unknown"
        elif sg3utils_provider:
            sg_mapped = sg3utils_provider.sg_map26()
            self.dut_sg: str = sg_mapped if sg_mapped else self.dut
            self.state: str = sg3utils_provider.test_unit_ready() or "Unknown"
        else:
            sg3 = SG3Utils(self.dut)
            sg_mapped = sg3.sg_map26()
            if not sg_mapped:
                # Mapping can fail for devices without an sg node (e.g. behind
                # some USB bridges); fall back to the block device path rather
                # than propagating False into tool commands.
                logger.warning("sg_map26 failed for %s; falling back to block device path", self.dut)
            self.dut_sg: str = sg_mapped if sg_mapped else self.dut
            if self.dut_sg != self.dut:
                sg3 = SG3Utils(self.dut_sg)
            self.state: str = sg3.test_unit_ready() or "Unknown"

        # Store providers for later use
        self._smartctl_provider = smartctl_provider
        self._sg3utils_provider = sg3utils_provider
        self.vendor: str = "Not Reported"
        self.model_number: str = "Not Reported"
        self.serial_number: str = "Not Reported"
        self.firmware_revision: str = "Not Reported"
        self.media_type: str = "Not Reported"
        self.interface_link: str = "Not Reported"
        self.transport_protocol: str = "Not Reported"
        self.transport_version: str = "Not Reported"
        self.transport_revision: str = "Not Reported"
        self.rotation_rate: str = "Not Reported"
        self.form_factor: str = "Not Reported"
        self.power_on_hours: str = "Not Reported"
        self.size: int = 0
        self.bytes: int = 0
        self.kilobytes: float = 0.0
        self.megabytes: float = 0.0
        self.gigabytes: float = 0.0
        self.terabytes: float = 0.0
        self.kibibytes: float = 0.0
        self.mebibytes: float = 0.0
        self.gibibytes: float = 0.0
        self.tebibytes: float = 0.0
        self.sectors: int = 0
        self.logical_sector_size: int = 0
        self.physical_sector_size: int = 0

        # NVMe Namespaces
        self.nvme_namespaces = None

        # NVMe OCP SMART Additional Log (log page C0h), from nvme-cli when supported
        self.ocp_smart_log: dict | None = None

        # Full NVMe Health Information Log (smartctl JSON) — for reports / tooling
        self.nvme_smart_health_information_log: dict | None = None

        # NVMe Error Information Log (smartctl JSON, log page 01h) — for reports / tooling
        self.nvme_error_information_log: dict | None = None

        # NVMe Self-Test
        self.nvme_self_test_log = None
        self.nvme_self_test_current_status = None
        self.nvme_self_test_history = []
        self.nvme_self_test_failed_count = 0

        # S.M.A.R.T
        self.smart_supported: bool = False
        self.smart_enabled: bool = False
        self.smart_status: bool = False
        self.smart_attributes: bool = None
        self.smart_self_tests: bool = None
        self.smart_self_tests_supported: bool = False
        self.smart_self_tests_conveyance_supported: bool = False
        self.smart_self_tests_selective_supported: bool = False
        self.smart_short_self_test_duration: str = None
        self.smart_long_self_test_duration: str = None
        self.smart_conveyance_self_test_duration: str = None

        # CDI Grading
        self.cdi_eligible = False  # Defaults to False until eligible
        self.cdi_certified = False  # Defaults to False until certified
        self.cdi_grade = "U"  # Defaults to "U" which means "Ungraded"

        # Generic Attributes
        self.pending_sectors = None
        self.reallocated_sectors = None
        self.uncorrectable_errors = None

        # Counters
        self.start_stop_count = None
        self.power_cycle_count = None
        self.load_cycle_count = None

        # SSD Attributes
        self.ssd_percentage_used_endurance = None
        self.ssd_media_wearout_indicator = None

        # NVMe-specific attributes
        self.percentage_used = None
        self.available_spare = None
        self.available_spare_threshold = None
        self.critical_warning = None
        self.endurance_group_critical_warning_summary = None
        self.media_errors = None
        self.data_written_bytes = None
        self.data_written_tb = None
        self.warning_temp_time = None  # WCTT minutes
        self.critical_comp_time = None  # CCTT minutes

        # SCSI/SAS supplemental counters
        self.non_medium_errors = None

        # Temperatures
        self.current_temperature = None
        self.warning_temperature = None  # drive-reported (e.g. NVMe WCTEMP)
        self.maximum_temperature = None  # drive-reported (e.g. NVMe CCTEMP / ATA spec max)
        self.minimum_temperature = None
        self.highest_temperature = None
        self.lowest_temperature = None
        self.average_short_temperature = None
        self.average_long_temperature = None
        self.highest_average_short_temperature = None
        self.lowest_average_short_temperature = None
        self.highest_average_long_temperature = None
        self.lowest_average_long_temperature = None

        # Tools - use provided providers or create new instances
        if self._smartctl_provider:
            self.smartctl = self._smartctl_provider
        elif smartctl_device_type:
            self.smartctl = Smartctl(device_id=self.dut, device_type=smartctl_device_type)
        else:
            self.smartctl = Smartctl(device_id=self.dut_sg)

        # Outputs
        self.smartctl_json = None

        # Initialize Device
        self.initialize()

    def to_dict(self, redacted=False, pop=False):
        """
        To Dictionary
        @return:
        """

        # Attributes to Modify
        attributes_to_modify = [
            "smartctl",
        ]

        # Object Copy
        obj_dict = self.__dict__.copy()

        # Modify Attributes
        if redacted:
            # For Attribute in Attributes to Modify
            for attr in attributes_to_modify:
                # If Attribute in Dict
                if attr in obj_dict:
                    # Amend to Redacted
                    obj_dict[attr] = "<redacted>"

            # Return Copy
            return obj_dict

        # If Pop Attribute
        if pop:
            # For Attribute in Attributes to Modify
            for attr in attributes_to_modify:
                # If Attribute in Dict
                if attr in obj_dict:
                    # Amend to Popped
                    del obj_dict[attr]

            # Return Copy
            return obj_dict

        return obj_dict

    def initialize(self) -> None:
        """
        Initialize the Device
        :return: None
        """

        # Per-drive scan timestamp (Revert Standard §13) + §15 edge-case state.
        # Set here (not only in __init__) so mock devices that bypass
        # __init__ still carry the fields.
        self.scan_timestamp: str = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.grading_status: str = "GRADED"
        self.ungraded_reasons: list[str] = []
        self.warning_flags: list[str] = []
        self.security_locked: bool = False
        self.smart_data_readable: bool = True

        # Collect Smartctl Information as JSON
        self.smartctl_json = self.smartctl.get_all_as_json()

        self.transport = passthrough_type(getattr(self.smartctl, "device_type", None)) or passthrough_type(
            (self.smartctl_json.get("device") or {}).get("type")
        )
        evidence = collect_evidence(
            self.smartctl_json,
            self.dut,
            live=not _uses_offline_data(self) and self.transport in (None, "sat"),
        )
        self.__dict__.update(evidence)
        if self.recording_type in ("device-managed", "drive-managed SMR"):
            self.warning_flags.append("SMR_DRIVE")
        elif self.recording_type != "unknown":
            self.warning_flags.append("ZONED_DRIVE")

        # Check Transport Protocol - ! MUST BE BEFORE MEDIA !
        self.transport_protocol = self.determine_transport_protocol

        # Check Media Type - ! MUST BE AFTER TRANSPORT !
        self.media_type = self.determine_media_type

        # If ATA
        if self.is_ata:
            # Collect ATA Information
            ATAProtocol(device=self, smartctl=self.smartctl_json)

        # If NVMe
        if self.is_nvme:
            # Collect NVMe Information
            NVMeProtocol(device=self, smartctl=self.smartctl_json)

        # If SCSI
        if self.is_scsi:
            # Collect SCSI Information
            SCSIProtocol(device=self, smartctl=self.smartctl_json)

        # Revert Standard §15: detect states that must block grading so a
        # security-locked or unreadable drive never silently receives a grade.
        self.detect_ungradeable_states()

        # Grade the Device - UNGRADED drives and protocols we cannot collect
        # metrics for stay "U"
        if self.grading_status != "UNGRADED" and (self.is_ata or self.is_nvme or self.is_scsi):
            self.apply_health_grade()

    def detect_ungradeable_states(self) -> None:
        """
        Revert Standard §15 edge cases: security-locked drives (§4.1) and
        drives whose SMART data could not be read must be UNGRADED, not
        graded from missing/defaulted data.
        """

        self.security_locked = self._detect_security_locked() or getattr(self, "sed_locked", None) is True
        self.smart_data_readable = self._detect_smart_data_readable()

        if getattr(self, "transport", None):
            from cdi_health.classes.revert import missing_defect_data

            status = self.smartctl_json.get("smart_status") or {}
            if not isinstance(status.get("passed"), bool):
                # Absent overall SMART status through a bridge cannot establish a failure or a pass.
                self.smart_data_readable = False
            if not self.smart_data_readable or missing_defect_data(self.to_dict(pop=True)):
                self.warning_flags.append("PASSTHROUGH_INCOMPLETE")

        if self.security_locked:
            self._mark_ungraded("SECURITY_LOCKED")

        if not self.smart_data_readable and (self.is_ata or self.is_nvme or self.is_scsi):
            self._mark_ungraded("SMART_UNREADABLE")

        if not (self.is_ata or self.is_nvme or self.is_scsi):
            self._mark_ungraded("UNSUPPORTED_PROTOCOL")

    def _mark_ungraded(self, reason: str) -> None:
        """Record an UNGRADED state (grade stays "U", never a letter grade)."""
        self.grading_status = "UNGRADED"
        if reason not in self.ungraded_reasons:
            self.ungraded_reasons.append(reason)
        self.cdi_grade = "U"
        self.cdi_certified = False
        self.cdi_eligible = False

    def _detect_security_locked(self) -> bool:
        """True when the drive reports an active ATA security lock."""
        security = self.smartctl_json.get("ata_security") if isinstance(self.smartctl_json, dict) else None
        if not isinstance(security, dict):
            return False
        if security.get("locked") is True:
            return True
        # Older smartctl builds only carry the summary string, e.g.
        # "ENABLED, PW level HIGH, **LOCKED** [SEC4]".
        return "**locked**" in str(security.get("string") or "").lower()

    def _detect_smart_data_readable(self) -> bool:
        """
        True when smartctl returned usable SMART/health data. Without this,
        the scoring engine would see a defaulted smart_status=False and fail
        the drive instead of marking it UNGRADED.
        """
        data = self.smartctl_json if isinstance(self.smartctl_json, dict) else {}
        if isinstance(data.get("smart_status"), dict):
            return True

        ata_attributes = data.get("ata_smart_attributes")
        if isinstance(ata_attributes, dict) and ata_attributes.get("table"):
            return True

        if isinstance(data.get("scsi_error_counter_log"), dict):
            return True

        nvme_health = data.get("nvme_smart_health_information_log")
        return isinstance(nvme_health, dict) and bool(nvme_health)

    def apply_health_grade(self) -> None:
        """
        Derive CDI grading from the health score calculator so cdi_grade /
        cdi_certified can never disagree with health_grade / is_certified.
        The protocol handlers only collect metrics; this is the single
        grading source of truth.
        """

        # Revert Standard §15: UNGRADED drives never receive a letter grade.
        if self.grading_status == "UNGRADED":
            self.cdi_grade = "U"
            self.cdi_certified = False
            self.cdi_eligible = False
            return

        # Local import: scoring is a leaf module, but importing lazily keeps
        # module import order flexible for future refactors
        from cdi_health.classes.scoring import calculate_health_score

        # Calculate Health Score
        health = calculate_health_score(self.to_dict(pop=True))

        # Apply CDI Grading
        self.cdi_grade = health.grade
        self.cdi_certified = health.is_certified
        self.cdi_eligible = health.grade != "F"

    """ Helpers """

    @staticmethod
    def determine_brand_by_model_number(model: str) -> str | None:
        """
        Check Brand on Model
        :param model: the model number of the device
        :return: a brand if it exists
        """

        # Compare case-insensitively: model strings arrive in mixed case
        # (e.g. "Samsung SSD 870 EVO 500GB", "Micron_5300_...").
        model_upper = (model or "").upper()

        # Loop Brands
        for brand in KNOWN_BRANDS:
            # If Brand equals Model
            if brand.upper() in model_upper:
                # Return Brand
                return brand

        # Return
        return None

    @staticmethod
    def determine_brand_by_model_number_starts_with(model) -> str | None:
        """
        Check Brand on Model Starts with
        :param model: the model number of the device
        :return: a brand if it exists
        Todo - Add more known Model Numbers that start with XXX - helps with ATA devices that don't share a Vendor in the Model Number
        """

        # Compare case-insensitively against upper-cased prefixes.
        model_upper = (model or "").upper()

        """
        HPE Devices
        """

        # HPE List
        hpe_list = [
            "MB",
            "MK",
            "MM",
        ]

        # Loop HPE prefixes
        for prefix in hpe_list:
            # If Starts with Prefix and has 3 Digits after the first two letters...
            if model_upper.startswith(prefix.upper()) and len(model_upper) >= 5 and model_upper[2:5].isdigit():
                # Return HPE
                return "HPE"

        """
        HGST/Hitachi Devices
        """

        # HGST List
        hgst_devices = [
            "HUS",
        ]

        for prefix in hgst_devices:
            if model_upper.startswith(prefix.upper()):
                return "HGST"

        """
        Intel Devices
        """

        # Intel List
        intel_devices = [
            "SSDS",
        ]

        # Loop
        for prefix in intel_devices:
            if model_upper.startswith(prefix.upper()):
                return "Intel"

        """
        Samsung Devices
        """

        # Samsung List
        samsung_devices = [
            "MZ-",
            "MZ7",
            "MZ7K",
        ]

        # Loop
        for prefix in samsung_devices:
            if model_upper.startswith(prefix.upper()):
                return "Samsung"

        """
        Seagate Devices
        """

        # Seagate List
        seagate_devices = [
            "ST",
            "ST500",
        ]

        # Loop
        for prefix in seagate_devices:
            if model_upper.startswith(prefix.upper()):
                return "Seagate"

        """
        Toshiba Devices
        """

        # Toshiba List
        toshiba_devices = [
            "THN",
        ]

        for prefix in toshiba_devices:
            if model_upper.startswith(prefix.upper()):
                return "Toshiba"

        """
        Western Digital Devices
        """

        # Western Digital List
        wdc_devices = [
            "WDC-",
        ]

        for prefix in wdc_devices:
            if model_upper.startswith(prefix.upper()):
                return "Western Digital"

        # No match, return None
        return None

    @staticmethod
    def determine_model_by_model_number(model) -> str:
        """
        Check Model on Model
        :param model: the model number of the device
        :return: a model number stripped of its brand if it exists
        """

        # Loop Brands
        for brand in KNOWN_BRANDS:
            # If Brand in Model Number
            if brand in model:
                # Return Model Number with the Brand removed
                return model.replace(f"{brand} ", "")

        # Return Model as is
        return model

    """ Type Properties """

    @property
    def determine_media_type(self) -> str:
        """
        Determine the Media Type
        :return: Media Type
        """

        # Rotation rate is authoritative when reported: 0 = solid state, >0 = rpm
        rotation_rate = self.smartctl_json.get("rotation_rate")
        if isinstance(rotation_rate, int) and not isinstance(rotation_rate, bool):
            return "SSD" if rotation_rate == 0 else "HDD"

        # NVMe is always solid state
        if self.transport_protocol == "NVMe":
            return "SSD"

        # ATA without rotation_rate: look for SSD evidence before assuming HDD,
        # otherwise SATA SSDs get graded on the HDD sector-defect curve
        if self.transport_protocol == "ATA":
            return "SSD" if self.has_ata_ssd_indicators else "HDD"

        return "Not Reported"

    @property
    def has_ata_ssd_indicators(self) -> bool:
        """
        SSD evidence for ATA devices that do not report rotation_rate.
        :return: True if SMART data indicates solid state media
        """

        # Wear/endurance SMART attributes that only exist on SSDs. IDs 202/231
        # are excluded because they mean different things on some HDDs.
        ssd_attribute_ids = {169, 177, 230, 232, 233}
        ssd_name_tokens = ("wear", "ssd", "nand", "percent_lifetime", "lifetime_remain")

        for attribute in self.smartctl_json.get("ata_smart_attributes", {}).get("table", []) or []:
            if attribute.get("id") in ssd_attribute_ids:
                return True
            if any(token in str(attribute.get("name", "")).lower() for token in ssd_name_tokens):
                return True

        # ATA Device Statistics log page 7 only exists on solid state devices
        for page in self.smartctl_json.get("ata_device_statistics", {}).get("pages", []) or []:
            if page.get("name") == "Solid State Device Statistics":
                return True

        # SSD-only form factors
        form_factor = str(self.smartctl_json.get("form_factor", {}).get("name", "")).lower()
        return any(token in form_factor for token in ("m.2", "msata"))

    @property
    def determine_transport_protocol(self) -> str:
        """
        Determine the Transport Protocol
        :return: the Transport Protocol
        """

        # Return Transport Protocol
        return self.protocol_map.get(
            # Get Transport Protocol
            self.smartctl_json["device"]["protocol"],
            # Fallback
            "Unknown",
        )

    """ Is Properties"""

    @property
    def is_ready(self) -> bool:
        """
        Determines if Device is Ready via Test Unit Ready Command
        :return: True if ready, False otherwise
        """

        return self.state == "Ready"

    @property
    def is_hdd(self) -> bool:
        """
        Determines if Device is HDD
        :return: True if HDD, False otherwise
        """

        # If Media Type is HDD
        if self.media_type == "HDD":
            # Return True
            return True

        # Return False
        return False

    @property
    def is_ssd(self) -> bool:
        """
        Determines if Device is SSD
        :return:
        """

        # If Media Type is SSD
        if self.media_type == "SSD":
            # Return True
            return True

        # Return False
        return False

    @property
    def is_ata(self) -> bool:
        """
        Determines if Device is ATA
        :return:
        """

        # If Transport Protocol is ATA
        if self.transport_protocol == "ATA":
            # Return True
            return True

        # Return False
        return False

    @property
    def is_nvme(self) -> bool:
        """
        Determines if Device is NVMe
        :return:
        """

        # If Transport Protocol is NVMe
        if self.transport_protocol == "NVMe":
            # Return True
            return True

        # Return False
        return False

    @property
    def is_scsi(self) -> bool:
        """
        Determines if Device is SCSI
        :return:
        """

        # If Transport Protocol is SCSI
        if self.transport_protocol == "SCSI":
            # Return True
            return True

        # Return False
        return False


class Devices:
    """
    Devices Class
    """

    # Synology DSM 7.x exposes internal SATA disks only as /dev/sata1..N (no
    # /dev/sdX) and `smartctl --scan-open` does not list them. Whole disks
    # match /dev/sata<N>; partitions are /dev/sata<N>p<M>.
    SYNOLOGY_SATA_RE = re.compile(r"^sata[0-9]+$")
    SYNOLOGY_SATA_DEVICE_TYPE = "sat"

    def __init__(
        self,
        ignore_ata: bool = False,
        ignore_nvme: bool = False,
        ignore_scsi: bool = False,
        dev_root: str = "/dev",
    ):
        """
        Constructor
        :param dev_root: directory searched for Synology /dev/sataN disks
            (injectable for tests)
        """

        # Lists
        self.dev_root: str = dev_root
        self.scanned: list = list()
        self.devices: list = list()
        self.failures: list = list()

        # Protocols
        self.ata_devices: list = list()
        self.nvme_devices: list = list()
        self.scsi_devices: list = list()

        # Resolve smartctl once for the scan command
        smartctl_path = Smartctl().get_smartctl_path()
        self.scan_devices_command = f"sudo {smartctl_path} --scan-open -j"

        # Prepare Command
        self.scan_command = Command(command=self.scan_devices_command)

        # Try
        try:
            # Determine Ignorance
            self.ignore_ata: bool = ignore_ata
            self.ignore_nvme: bool = ignore_nvme
            self.ignore_scsi: bool = ignore_scsi

            # Scan Devices
            self.scan_devices()

            # Analyse Devices
            self.analyse_devices()

        # If Exception
        except CommandException as exception:
            # Raise Device Exception
            raise DevicesException(f"An error occurred initializing Devices: Command Exception = {exception}")

    def __repr__(self):
        """
        Representation String
        :return:
        """

        # Return
        return f"Devices({self.devices})"

    def scan_devices(self) -> bool:
        """
        Scan for Devices
        :return: bool
        """

        # Run Command
        self.scan_command.run()

        # If Return Code is not 0
        if self.scan_command.get_return_code() != 0:
            # If Command has Errors
            if self.scan_command.has_errors():
                # Raise Exception
                raise CommandException(self.scan_command)

            # Raise Exception
            raise CommandException(self.scan_command)

        # Decode JSON
        output = self.scan_command.get_output()
        if isinstance(output, bytes):
            output = output.decode("utf-8")
        output = output.strip()

        if not output:
            raise CommandException("smartctl scan returned empty output")

        try:
            json_output = json.loads(output)
        except json.JSONDecodeError as e:
            raise CommandException(f"Failed to parse smartctl JSON: {e}. Output: {output[:200]}")

        # Loop Devices — smartctl omits "devices" entirely when none are visible
        # (e.g. an API container without /dev access); that is zero drives, not an error.
        discovered = json_output.get("devices") or []
        buses = megaraid_buses(discovered)
        for device in discovered:
            # If Open Error in Drive
            if "open_error" in device:
                # Append to Failure List
                self.failures.append(device)

                # Continue
                continue

            if is_megaraid_volume(device, buses):
                logger.info("Skipping MegaRAID logical volume %s alongside physical targets", device["name"])
                continue

            # Only a concrete, recognized slot may address an individual RAID disk.
            if raid_target(device["name"], device.get("type")) and not is_raid(device.get("type")):
                failure = dict(device)
                failure["error"] = "RAID controller passthrough not supported"
                self.failures.append(failure)
                continue

            # Get Type
            device_type = device.get("protocol")

            # If Device Type is ATA and Ignore is True, skip the device
            if device_type == "ATA" and self.ignore_ata:
                continue

            # If Device Type is NVMe and Ignore is True, skip the device
            elif device_type == "NVMe" and self.ignore_nvme:
                continue

            # If Device Type is SCSI and Ignore is True, skip the device
            elif device_type == "SCSI" and self.ignore_scsi:
                continue

            # If ATA
            if device_type == "ATA":
                # Append ATA Device
                self.ata_devices.append(device)

            # If NVMe
            elif device_type == "NVMe":
                # Append NVMe Device
                self.nvme_devices.append(device)

            # If SCSI
            elif device_type == "SCSI":
                # Append SCSI device
                self.scsi_devices.append(device)

            # Append Scanned Device
            self.scanned.append(device)

        # Synology DSM: add /dev/sataN disks smartctl's scan cannot see
        self._add_synology_sata_devices()

        # Return
        return True

    def _add_synology_sata_devices(self) -> None:
        """
        Add Synology DSM /dev/sataN whole disks missing from the smartctl scan.

        They are opened as ATA with ``-d sat``. Partitions (/dev/sataNpM) are
        skipped, as is any path the scan already reported.
        """
        if self.ignore_ata:
            return

        try:
            entries = os.listdir(self.dev_root)
        except OSError:
            return

        known = {device.get("name") for device in self.scanned}
        known.update(failure.get("name") for failure in self.failures)

        def _disk_number(entry: str) -> int:
            return int(entry[len("sata") :])

        for entry in sorted((e for e in entries if self.SYNOLOGY_SATA_RE.match(e)), key=_disk_number):
            path = os.path.join(self.dev_root, entry)
            if path in known:
                continue
            device = {
                "name": path,
                "info_name": f"{path} [SAT]",
                "type": self.SYNOLOGY_SATA_DEVICE_TYPE,
                "protocol": "ATA",
            }
            self.ata_devices.append(device)
            self.scanned.append(device)

    def analyse_devices(self) -> bool:
        """
        Analyse Devices
        :return: bool
        """

        # Reset Devices
        self.devices = list()

        # Create Threads and Analyse Devices. Cap concurrency: each worker runs
        # several privileged subprocesses, and unbounded parallelism overwhelms
        # USB bridges and expander backplanes on high-drive-count benches.
        with ThreadPoolExecutor(max_workers=min(4, max(1, len(self.scanned)))) as analysis:
            # Devices List
            devices_list = list(
                # Map List Comprehension
                analysis.map(
                    self.analyse_device,
                    [drive["name"] for drive in self.scanned],
                    [self._explicit_device_type(drive) for drive in self.scanned],
                )
            )
            # Filter out False values (failed device analyses)
            self.devices = [device for device in devices_list if device is not False]

        # Revert Standard §15.5/§15.6: drives that could not be opened or
        # analysed (USB/RAID passthrough failures, open errors) must appear
        # in the output as UNGRADED records, never silently disappear.
        self.devices.extend(self._ungraded_placeholder(failure) for failure in self.failures)

        # Return
        return True

    def _explicit_device_type(self, drive: dict) -> str | None:
        """
        smartctl ``-d`` type to force for a scanned drive.

        Keep the reported bridge/controller slot for passthrough devices.
        Standard direct-access drives continue to use smartctl autodetection.
        """
        name = str(drive.get("name") or "")
        in_dev_root = os.path.dirname(name) == os.path.normpath(self.dev_root)
        if in_dev_root and self.SYNOLOGY_SATA_RE.match(os.path.basename(name)):
            return self.SYNOLOGY_SATA_DEVICE_TYPE
        return passthrough_type(drive.get("type"))

    @staticmethod
    def _ungraded_placeholder(failure: dict) -> dict:
        """Minimal UNGRADED device record for a drive that could not be analysed."""
        name = failure.get("name", "unknown")
        device_type = str(failure.get("type") or "").lower()
        error = str(failure.get("error") or failure.get("open_error") or "Device could not be opened")
        error_l = error.lower()

        if raid_target(str(name), device_type):
            reason = "RAID_PASSTHROUGH_FAILURE"
        elif device_type.startswith(("usb", "snt", "sat")) or "usb" in error_l:
            reason = "USB_PASSTHROUGH_FAILURE"
        elif "raid" in device_type:
            reason = "RAID_PASSTHROUGH_FAILURE"
        elif "timed out" in error_l or "timeout" in error_l:
            reason = "DEVICE_TIMEOUT"
        else:
            reason = "DEVICE_OPEN_FAILURE"

        # Preserve identity when smartctl/open_error payloads carry it (#122).
        serial = failure.get("serial_number") or failure.get("serial")
        if serial is None and isinstance(failure.get("device"), dict):
            serial = failure["device"].get("serial_number") or failure["device"].get("serial")
        serial = str(serial).strip() if serial else ""
        if not serial or serial.lower() in ("not reported", "unknown", "-", "—"):
            serial = "Not Reported"

        model = failure.get("model_number") or failure.get("model_name") or "Not Reported"
        vendor = failure.get("vendor") or "Not Reported"

        return {
            "dut": name,
            "state": "Not Ready",
            "vendor": vendor,
            "model_number": model,
            "serial_number": serial,
            "firmware_revision": "Not Reported",
            "transport_protocol": failure.get("protocol", "Unknown"),
            "transport": passthrough_type(device_type),
            "media_type": "Not Reported",
            "smart_status": None,
            "power_on_hours": None,
            "grading_status": "UNGRADED",
            "ungraded_reasons": [reason],
            "ungraded_detail": error,
            "warning_flags": [],
            "security_locked": False,
            "smart_data_readable": False,
            "cdi_grade": "U",
            "cdi_certified": False,
            "cdi_eligible": False,
            "scan_timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }

    def analyse_device(self, device_id: str, device_type: str | None = None):
        """
        Analyse Device
        :param device_id: Device ID
        :param device_type: optional smartctl ``-d`` type to force
        :return: a Device dictionary | False on failure (recorded in self.failures)
        """

        # Try
        try:
            # Get Device
            device = Device(device_id=device_id, smartctl_device_type=device_type).to_dict(pop=True)

        # If CommandException
        except CommandException as exception:
            # Record and surface the failure instead of silently dropping the drive
            logger.warning("Device analysis failed for %s: %s", device_id, exception)
            self.failures.append({"name": device_id, "type": device_type, "error": str(exception)})
            return False

        # If unexpected Exception (e.g. malformed smartctl JSON structure)
        except Exception as exception:
            # One bad drive must not kill the whole scan
            logger.warning("Unexpected error analysing %s: %s", device_id, exception, exc_info=True)
            self.failures.append(
                {"name": device_id, "type": device_type, "error": f"{type(exception).__name__}: {exception}"}
            )
            return False

        # Get Drive
        return device

    @property
    def get_total_devices(self):
        """
        Get USB Devices
        :return: total count of Devices
        """

        # Return Devices
        return len(self.devices)

    @property
    def are_ready(self) -> bool:
        """
        Checks to see if all Devices in Device List are Ready
        :return bool:
        """

        # analyse_devices() stores dicts (to_dict), not Device objects
        if not self.devices:
            return True

        def _device_ready(device) -> bool:
            if isinstance(device, dict):
                return device.get("state") == "Ready"
            return bool(getattr(device, "is_ready", False))

        return all(_device_ready(device) for device in self.devices)


@dataclass
class ATAProtocol:
    """
    ATA Protocol
    """

    def __init__(self, device: Device, smartctl: dict):
        """
        Initialize ATA Protocol Collection
        :param device: Device instance
        :param smartctl: Smartctl dictionary
        """

        # Identifiers
        model_name: str = smartctl.get("model_name", "Not Reported")
        device.vendor: str = str(device.determine_brand_by_model_number(model_name)).upper()

        # If Vendor is None
        if device.vendor is None or device.vendor == "NONE":
            # Determine Vendor
            brand = device.determine_brand_by_model_number_starts_with(model_name)
            if brand is not None:
                device.vendor = clean_string(brand.upper())
            else:
                device.vendor = "UNKNOWN"  # or set to some default value

        # Identifiers
        device.model_number: str = clean_string(device.determine_model_by_model_number(model_name).upper())
        device.serial_number: str = smartctl.get("serial_number", "Not Reported")
        device.firmware_revision: str = smartctl.get("firmware_version", "Not Reported")
        device.transport_revision: str = smartctl.get("ata_version", dict()).get("string", "Not Reported")
        device.transport_version: str = smartctl.get("sata_version", dict()).get("string", "Not Reported")
        device.rotation_rate: str = smartctl.get("rotation_rate", "Not Reported")
        device.form_factor: str = smartctl.get("form_factor", dict()).get("name", "Not Reported")
        # Always read POH from SMART; never fake 0 when TUR is not Ready (#129)
        device.power_on_hours = power_on_hours_from_smartctl(smartctl)

        device.interface_link = "SATA"

        # Capacity
        capacity_info = smartctl.get("user_capacity", dict())
        capacity_in_bytes: int = int(capacity_info.get("bytes", 0))
        device.size: int = round(capacity_in_bytes / (1000**3))
        device.bytes: int = capacity_in_bytes
        device.kilobytes: float = capacity_in_bytes / 1000
        device.megabytes: float = capacity_in_bytes / (1000**2)
        device.gigabytes: float = capacity_in_bytes / (1000**3)
        device.terabytes: float = capacity_in_bytes / (1000**4)
        device.kibibytes: float = capacity_in_bytes / 1024
        device.mebibytes: float = capacity_in_bytes / (1024**2)
        device.gibibytes: float = capacity_in_bytes / (1024**3)
        device.tebibytes: float = capacity_in_bytes / (1024**4)
        device.sectors: int = int(smartctl.get("user_capacity", dict()).get("blocks", 0))
        device.logical_sector_size: int = int(smartctl.get("logical_block_size", 0))
        device.physical_sector_size: int = int(smartctl.get("physical_block_size", 0))

        # S.M.A.R.T
        device.smart_supported: bool = smartctl.get("smart_support", dict()).get("available", False)
        device.smart_enabled: bool = smartctl.get("smart_support", dict()).get("enabled", False)
        device.smart_status: bool = smartctl.get("smart_status", dict()).get("passed", False)
        device.smart_attributes: list = smartctl.get("ata_smart_attributes", dict()).get("table", [])

        # If Self Test Supported
        if "ata_smart_data" in smartctl:
            # Set ATA SMART Data
            ata_smart_data = smartctl["ata_smart_data"]

            # If Capabilities
            if "capabilities" in ata_smart_data:
                # Get Capabilities
                capabilities = ata_smart_data["capabilities"]

                # Standard Self Tests
                standard = "self_tests_supported"
                selective = "selective_self_test_supported"
                conveyance = "conveyance_self_test_supported"

                # Set Supported Self Tests
                device.smart_self_tests_supported = capabilities.get(standard, False)
                device.smart_self_tests_selective_supported = capabilities.get(selective, False)
                device.smart_self_tests_conveyance_supported = capabilities.get(conveyance, False)

            # Else
            else:
                # Set to False
                device.smart_self_tests_supported = False
                device.smart_self_tests_conveyance_supported = False
                device.smart_self_tests_selective_supported = False

        # Else
        else:
            # Set to False
            device.smart_self_tests_supported = False
            device.smart_self_tests_conveyance_supported = False
            device.smart_self_tests_selective_supported = False

        # Check ATA Self Test Log
        if "ata_smart_self_test_log" in smartctl:
            # Set Smartctl S.M.A.R.T Self Test Log
            self_test_log = smartctl.get("ata_smart_self_test_log")

            # Self Test Tables
            table = "table"
            standard = "standard"
            extended = "extended"

            # If Extended S.M.A.R.T Self Test Log
            if extended in self_test_log and table in self_test_log.get(extended):
                # Set Self Tests
                self_tests = list(self_test_log[extended][table])

            # If Standard S.M.A.R.T Self Test Log
            elif standard in self_test_log and table in self_test_log.get(standard):
                # Set Self Tests
                self_tests = list(self_test_log[standard][table])

            # Else
            else:
                # No Tests Logged
                self_tests = "No Self Tests Logged"

        # Else
        else:
            # Not Supported
            self_tests = "Not Supported"

        # S.M.A.R.T Self Tests
        device.smart_self_tests = self_tests

        # Defect counters stay None when the attribute is absent: missing data
        # must never read as a healthy 0 (#134).
        # Get Reallocated Sectors
        device.reallocated_sectors = self.get_smart_attribute_by_id(
            attribute_id=5, attributes=device.smart_attributes, default=None
        )

        # Get Pending Sectors (canonical name; keep legacy alias for consumers)
        device.pending_sectors = self.get_smart_attribute_by_id(
            attribute_id=197,
            attributes=device.smart_attributes,
            default=None,
        )
        device.pending_reallocated_sectors = device.pending_sectors

        # Get Offline Uncorrectable / Uncorrectable Errors (canonical + alias)
        device.uncorrectable_errors = self.get_smart_attribute_by_id(
            attribute_id=198,
            attributes=device.smart_attributes,
            default=None,
        )
        device.offline_uncorrectable_sectors = device.uncorrectable_errors

        # Get Device Start/Stop Count
        device.start_stop_count = self.get_smart_attribute_by_id(attribute_id=4, attributes=device.smart_attributes)

        # Get Device Power Cycle Count
        device.power_cycle_count = self.get_smart_attribute_by_id(attribute_id=12, attributes=device.smart_attributes)

        # Get Device Load Cycle Count
        device.load_cycle_count = self.get_smart_attribute_by_id(attribute_id=193, attributes=device.smart_attributes)

        # Extract SSD Percentage Used and Endurance (vendor-specific)
        # Leverage smartctl's database interpretations and Device Statistics Log
        if device.is_ssd:
            # Priority 1: Device Statistics Log - "Percentage Used Endurance Indicator" (most reliable)
            # This is from the ATA Device Statistics Log, page 7 (Solid State Device Statistics)
            device_statistics_pages = smartctl.get("ata_device_statistics", {}).get("pages", [])
            for page in device_statistics_pages:
                if page.get("name") == "Solid State Device Statistics":
                    table = page.get("table", [])
                    for entry in table:
                        if entry.get("name") == "Percentage Used Endurance Indicator":
                            pct_used_value = entry.get("value")
                            if pct_used_value is not None and pct_used_value >= 0:
                                device.ssd_percentage_used_endurance = pct_used_value
                                break

            # Priority 2: Attribute 233 - Media_Wearout_Indicator (common across vendors)
            # Normalized value typically represents remaining life (100 = 0% used, 0 = 100% used)
            # Some vendors use raw value differently, but normalized is more standardized
            if device.ssd_percentage_used_endurance is None:
                attr_233 = self.get_smart_attribute_by_id(attribute_id=233, attributes=device.smart_attributes)
                if attr_233 is not None:
                    # Get normalized value (more reliable than raw for this attribute)
                    attr_233_obj = next((a for a in device.smart_attributes if a.get("id") == 233), None)
                    if attr_233_obj:
                        normalized_value = attr_233_obj.get("value")
                        if normalized_value is not None:
                            # Normalized value is remaining life percentage (100 = 0% used)
                            device.ssd_media_wearout_indicator = normalized_value
                            device.ssd_percentage_used_endurance = 100 - normalized_value

            # Priority 3/4: Attributes 230 / 231 — per-vendor semantics (#135)
            for wear_id in (230, 231):
                if device.ssd_percentage_used_endurance is not None:
                    break
                wear_attr = next((a for a in device.smart_attributes if a.get("id") == wear_id), None)
                if wear_attr:
                    device.ssd_percentage_used_endurance = ata_wear_percent_used(wear_attr, model_name, device.vendor)

            # Priority 5: Attribute 177 - Wear Leveling Count (Samsung) - value is remaining life
            if device.ssd_percentage_used_endurance is None:
                samsung_wear = self.get_smart_attribute_by_id(
                    attribute_id=177, attributes=device.smart_attributes, default=0
                )
                if samsung_wear and samsung_wear != 0:
                    attr_177_obj = next((a for a in device.smart_attributes if a.get("id") == 177), None)
                    if attr_177_obj:
                        normalized_value = attr_177_obj.get("value")
                        if normalized_value is not None and 0 <= normalized_value <= 100:
                            # Samsung reports remaining life (0-100), calculate used percentage
                            device.ssd_percentage_used_endurance = 100 - normalized_value

            # Priority 6: Attribute 169 - Remaining Life (some vendors)
            if device.ssd_percentage_used_endurance is None:
                remaining_life = self.get_smart_attribute_by_id(
                    attribute_id=169, attributes=device.smart_attributes, default=0
                )
                if remaining_life and remaining_life != 0:
                    attr_169_obj = next((a for a in device.smart_attributes if a.get("id") == 169), None)
                    if attr_169_obj:
                        normalized_value = attr_169_obj.get("value")
                        if normalized_value is not None and 0 <= normalized_value <= 100:
                            device.ssd_percentage_used_endurance = 100 - normalized_value

            # Priority 7: Attribute 202 — per-vendor semantics (#135); e.g.
            # Micron/Crucial Percent_Lifetime_Remain is life *remaining*
            if device.ssd_percentage_used_endurance is None:
                attr_202_obj = next((a for a in device.smart_attributes if a.get("id") == 202), None)
                if attr_202_obj:
                    device.ssd_percentage_used_endurance = ata_wear_percent_used(
                        attr_202_obj, model_name, device.vendor
                    )

            # Priority 8: Attribute 232 - Available Reserved Space (Intel) - can indicate wear
            # Lower normalized value indicates more wear (100 = 100% reserved = 0% used)
            if device.ssd_percentage_used_endurance is None:
                intel_reserved = self.get_smart_attribute_by_id(
                    attribute_id=232, attributes=device.smart_attributes, default=0
                )
                if intel_reserved and intel_reserved != 0:
                    attr_232_obj = next((a for a in device.smart_attributes if a.get("id") == 232), None)
                    if attr_232_obj:
                        normalized_value = attr_232_obj.get("value")
                        if normalized_value is not None and 0 <= normalized_value <= 100:
                            # Reserved space remaining, so used = 100 - reserved
                            device.ssd_percentage_used_endurance = 100 - normalized_value

        # Available reserved space (SSD attribute 232 Available_Reservd_Space),
        # graded with the NVMe spare bands (#133). Only trusted when smartctl
        # names it as reserved space; 232 means other things on some drives.
        device.available_reserved_space = None
        device.available_reserved_space_threshold = None
        if device.is_ssd:
            attr_232 = next((a for a in device.smart_attributes if a.get("id") == 232), None)
            if attr_232 and "reserv" in str(attr_232.get("name", "")).lower():
                device.available_reserved_space = int_or_none(attr_232.get("value"))
                device.available_reserved_space_threshold = int_or_none(attr_232.get("thresh"))

        # Get ATA Device Statistics Pages
        device_statistics_pages = smartctl.get("ata_device_statistics", {}).get("pages", [])

        # Iterate Device Statistics Logs Pages
        for page in device_statistics_pages:
            # Rotating Media Statistics Page
            if page.get("name") == "Rotating Media Statistics":
                # Get Page Information
                device.rotating_media_statistics = page

            # Temperature Statistics
            if page.get("name") == "Temperature Statistics":
                # Extract Table
                temperature_table = page.get("table", [])

                # Statistic Name to Device Attribute Map
                temperature_attribute_map = {
                    "Specified Maximum Operating Temperature": "maximum_temperature",
                    "Specified Minimum Operating Temperature": "minimum_temperature",
                    "Current Temperature": "current_temperature",
                    "Highest Temperature": "highest_temperature",
                    "Lowest Temperature": "lowest_temperature",
                    "Average Short Term Temperature": "average_short_temperature",
                    "Average Long Term Temperature": "average_long_temperature",
                    "Highest Average Short Term Temperature": "highest_average_short_temperature",
                    "Lowest Average Short Term Temperature": "lowest_average_short_temperature",
                    "Highest Average Long Term Temperature": "highest_average_long_temperature",
                    "Lowest Average Long Term Temperature": "lowest_average_long_temperature",
                }

                # Iterate Table - coerce to int | None so comparisons never see strings
                for temperature in temperature_table:
                    attribute = temperature_attribute_map.get(temperature.get("name"))
                    if attribute:
                        setattr(device, attribute, int_or_none(temperature.get("value")))

        # Grading is applied centrally via Device.apply_health_grade() so the
        # scan-time grade can never disagree with the health score.

    @staticmethod
    def get_smart_attribute_by_id(
        attributes,
        attribute_id=5,
        actual_value=False,
        worst_value=False,
        threshold=False,
        flags=False,
        default=0,
    ):
        """
        Get ATA S.M.A.R.T. Attribute by ID
        @param attributes: S.M.A.R.T Attributes Object
        @param attribute_id: S.M.A.R.T Attribute ID - Defaults to 5 - Reallocated Sectors Count
        @param actual_value: True if user wants the actual value, otherwise false
        @param worst_value: True if user wants the worst value, otherwise false
        @param threshold: True if user wants the threshold value, otherwise false
        @param flags: True if user wants the flags value, otherwise false
        @param default: Default value to return if attribute not found
        @return: S.M.A.R.T Attribute Value as selected
        """

        # If Reported
        if not attributes == "Not Reported":
            # Loop
            for att in attributes:
                # If ID is found
                if att["id"] == attribute_id:
                    # If Actual
                    if actual_value:
                        # Return Actual Value
                        return att["value"]

                    # If Worst
                    if worst_value:
                        # Return Worst Value
                        return att["worst"]

                    # If Threshold
                    if threshold:
                        # Return Threshold Value
                        return att["threshold"]

                    # If Flags
                    if flags:
                        # Return Flags
                        return att["flags"]

                    # Else return Attribute Raw Value
                    return att["raw"]["value"]

            # If attribute is not found, return default value
            return default

        else:
            # Return Not Reported
            return default


@dataclass
class NVMeProtocol:
    @staticmethod
    def nvme_namespace_block_path(dut: str) -> str:
        """Resolve block device path for nvme-cli (e.g. /dev/nvme0 -> /dev/nvme0n1)."""
        if re.match(r"^/dev/nvme\d+n\d+$", dut):
            return dut
        m = re.match(r"^(/dev/nvme\d+)$", dut)
        if m:
            return f"{m.group(1)}n1"
        return dut

    def __init__(self, device: Device, smartctl: dict):
        # Initialize
        super().__init__()

        device.interface_link = "NVMe"

        # Set Properties
        model_name = smartctl.get("model_name", "Not Reported")

        # Vendor
        device.vendor = str(device.determine_brand_by_model_number(model_name)).upper()

        # If Vendor is None
        if device.vendor is None or device.vendor == "NONE":
            # Determine Vendor
            brand = device.determine_brand_by_model_number_starts_with(model_name)
            if brand is not None:
                device.vendor = clean_string(brand.upper())
            else:
                device.vendor = "UNKNOWN"  # or set to some default value

        # Model Number
        device.model_number = clean_string(device.determine_model_by_model_number(model_name).upper())

        # Serial Number
        device.serial_number = smartctl.get("serial_number", "Not Reported")

        # Firmware Revision
        device.firmware_revision = smartctl.get("firmware_version", "Not Reported")

        # Transport Revision
        device.transport_revision = smartctl.get("ata_version", dict()).get("string", "Not Reported")

        # Transport Version
        device.transport_version = smartctl.get("sata_version", dict()).get("string", "Not Reported")

        # Rotation Rate
        device.rotation_rate = smartctl.get("rotation_rate", "Not Reported")

        # Form Factor
        device.form_factor = smartctl.get("form_factor", dict()).get("name", "Not Reported")

        # Power On Hours
        # Always read POH from SMART; never fake 0 when TUR is not Ready (#129)
        device.power_on_hours = power_on_hours_from_smartctl(smartctl)

        # Get Capacity Information
        capacity_info = smartctl.get("user_capacity")
        if not isinstance(capacity_info, dict):
            capacity_info = {}

        # Get Capacity in Bytes
        try:
            capacity_in_bytes = int(capacity_info.get("bytes") or 0)
        except (TypeError, ValueError):
            capacity_in_bytes = 0

        # smartctl NVMe JSON often exposes total size as nvme_total_capacity only
        if capacity_in_bytes == 0:
            tc = smartctl.get("nvme_total_capacity")
            if tc is not None:
                try:
                    capacity_in_bytes = int(tc)
                except (TypeError, ValueError):
                    capacity_in_bytes = 0

        # If Capacity in Bytes
        if capacity_in_bytes != 0:
            # Capacity in Bytes
            device.bytes = capacity_in_bytes

            # Capacity in Kilobytes, Megabytes, Gigabytes, and Terabytes
            device.kilobytes = capacity_in_bytes / 1000
            device.megabytes = capacity_in_bytes / (1000**2)
            device.gigabytes = capacity_in_bytes / (1000**3)
            device.terabytes = capacity_in_bytes / (1000**4)

            # Capacity in Kibibytes, Mebibytes, Gibibytes, and Tebibytes
            device.kibibytes = capacity_in_bytes / 1024
            device.mebibytes = capacity_in_bytes / (1024**2)
            device.gibibytes = capacity_in_bytes / (1024**3)
            device.tebibytes = capacity_in_bytes / (1024**4)

            # Sectors and Sector Sizes
            device.sectors = int(smartctl.get("user_capacity", {}).get("blocks", 0))
            device.logical_sector_size = int(smartctl.get("logical_block_size", 0))
            device.physical_sector_size = int(smartctl.get("physical_block_size", 0))

        # Offline and bridged NVMe drives have no local NVMe controller to query.
        elif _uses_offline_data(device) or device.transport:
            pass

        # Else
        else:
            # Prepare Command (PATH-resolved tools; bare sudo strips when root)
            nvme_path = resolve_tool_path("nvme", fallback="/usr/sbin/nvme")
            nvme_list = Command(f"sudo {nvme_path} list -o json {device.dut}")
            output, errors, return_code = nvme_list.execute()

            if not output or return_code != 0:
                raise CommandException(f"nvme list failed: return_code={return_code}, errors={errors}")

            try:
                output = json.loads(output)
            except json.JSONDecodeError as e:
                raise CommandException(f"Failed to parse nvme list JSON: {e}. Output: {output[:200]}")

            # Match controller (/dev/nvme1) to namespace (/dev/nvme1n1) without
            # matching /dev/nvme10n1; prefer serial when smartctl reported one.
            device_info = None
            serial = smartctl.get("serial_number")
            dut_ns_re = re.compile(rf"^{re.escape(device.dut)}n\d+$")
            for dev in output.get("Devices", []):
                dev_path = dev.get("DevicePath", "")
                if serial and dev.get("SerialNumber") == serial:
                    device_info = dev
                    break
                if dut_ns_re.match(dev_path) or dev_path == device.dut:
                    device_info = dev
                    break

            if device_info is None:
                raise CommandException(f"Device {device.dut} not found in nvme list output")

            # Get Capacities
            capacity_in_bytes = device_info.get("PhysicalSize", 0)

            # Capacity in Bytes
            device.bytes = capacity_in_bytes

            # Set Bytes
            capacity_in_bytes = int(capacity_in_bytes)

            # Capacity in Kilobytes, Megabytes, Gigabytes, and Terabytes
            device.kilobytes = capacity_in_bytes / 1000
            device.megabytes = capacity_in_bytes / (1000**2)
            device.gigabytes = capacity_in_bytes / (1000**3)
            device.terabytes = capacity_in_bytes / (1000**4)

            # Capacity in Kibibytes, Mebibytes, Gibibytes, and Tebibytes
            device.kibibytes = capacity_in_bytes / 1024
            device.mebibytes = capacity_in_bytes / (1024**2)
            device.gibibytes = capacity_in_bytes / (1024**3)
            device.tebibytes = capacity_in_bytes / (1024**4)

            # Sectors and Sector Sizes
            device.sectors = int(device_info.get("MaximumLBA", 0))
            device.logical_sector_size = int(device_info.get("SectorSize", 0))
            device.physical_sector_size = 0

        # Get All Namespace Capacities
        device.nvme_namespaces = smartctl.get("nvme_namespaces", 0)

        # If Namespaces are 0
        if device.nvme_namespaces == 0:
            # Exports / some JSON only have nvme_number_of_namespaces; avoid extra smartctl call
            if smartctl.get("nvme_number_of_namespaces") or _uses_offline_data(device) or device.transport:
                device.nvme_namespaces = {}
            else:
                # Get Namespaces
                smartctl_path = Smartctl().get_smartctl_path()
                get_namespaces = Command(f"sudo {smartctl_path} -x -j {device.dut}n1")

                # Execute
                output, errors, return_code = get_namespaces.execute()

                # Decode JSON Output
                if not output or return_code != 0:
                    # Skip namespace detection if command fails
                    device.nvme_namespaces = {}
                else:
                    try:
                        output = json.loads(output)
                    except json.JSONDecodeError:
                        device.nvme_namespaces = {}
                        output = {}

                # If Namespaces
                if "nvme_namespaces" in output:
                    # Get All Namespace Capacities
                    device.nvme_namespaces = output.get("nvme_namespaces", 0)

                else:
                    # Get All Namespace Capacities
                    device.nvme_namespaces = {}

        # Extract NVMe Health Information Log data
        nvme_health = smartctl.get("nvme_smart_health_information_log", {})
        device.nvme_smart_health_information_log = nvme_health if nvme_health else None
        if nvme_health:
            # Percentage Used (endurance indicator)
            device.percentage_used = nvme_health.get("percentage_used")
            # Spare fields from NVMe SMART / Health Information log page 02h.
            device.available_spare = nvme_health.get("available_spare")
            device.available_spare_threshold = nvme_health.get("available_spare_threshold")
            # Critical Warning (byte) + Endurance Group Critical Warning Summary
            device.critical_warning = nvme_health.get("critical_warning", 0)
            device.endurance_group_critical_warning_summary = nvme_health.get(
                "endurance_group_critical_warning_summary",
                nvme_health.get("endurance_group_critical_warning_summary_raw"),
            )
            # Media Errors
            device.media_errors = nvme_health.get("media_errors", 0)
            # Composite temperature (Celsius in smartctl JSON)
            device.current_temperature = int_or_none(nvme_health.get("temperature"))
            # Lifetime minutes at/above WCTEMP / CCTEMP (NVMe Base Spec WCTT / CCTT)
            device.warning_temp_time = int_or_none(nvme_health.get("warning_temp_time"))
            device.critical_comp_time = int_or_none(nvme_health.get("critical_comp_time"))
            # Data Units Written (for data written calculation)
            data_units_written = nvme_health.get("data_units_written", 0)
            if data_units_written:
                # Convert from 512-byte data units to bytes, then to TB
                device.data_written_bytes = data_units_written * 512 * 1000  # 1000 = multiplier in smartctl
                device.data_written_tb = device.data_written_bytes / (1000**4)

        # Top-level temperature dict may carry warning/critical thresholds
        temp_info = smartctl.get("temperature")
        if isinstance(temp_info, dict):
            if device.current_temperature is None:
                device.current_temperature = int_or_none(temp_info.get("current"))
            if device.maximum_temperature is None:
                device.maximum_temperature = int_or_none(
                    temp_info.get("sensor_critical") or temp_info.get("drive_trip")
                )

        # Prefer manufacturer WCTEMP / CCTEMP over CDI YAML fallbacks.
        # Real over-temp faults also set critical_warning and accumulate
        # Warning/Critical Comp. Temperature Time — not a fixed 60 °C trip.
        warning_c, critical_c = parse_nvme_composite_temp_thresholds(smartctl)
        if warning_c is not None:
            device.warning_temperature = warning_c
        if critical_c is not None:
            device.maximum_temperature = critical_c

        nvme_err = smartctl.get("nvme_error_information_log")
        device.nvme_error_information_log = nvme_err if isinstance(nvme_err, dict) and nvme_err else None

        # S.M.A.R.T Support / Status — normalize to bool | None (not "Not Reported")
        smart_support = smartctl.get("smart_support") or {}
        device.smart_supported = smart_support.get("available")
        if device.smart_supported is not None:
            device.smart_supported = bool(device.smart_supported)
        device.smart_enabled = smart_support.get("enabled")
        if device.smart_enabled is not None:
            device.smart_enabled = bool(device.smart_enabled)

        smart_status = smartctl.get("smart_status") or {}
        if "passed" in smart_status:
            device.smart_status = bool(smart_status.get("passed"))
        else:
            device.smart_status = None

        # Extract NVMe Self-Test Log (Log Page 0x06)
        nvme_self_test_log = smartctl.get("nvme_self_test_log", {})
        if nvme_self_test_log:
            # Store self-test log data for scoring
            device.nvme_self_test_log = nvme_self_test_log

            # Extract current operation status
            current_op = nvme_self_test_log.get("current_self_test_operation", {})
            device.nvme_self_test_current_status = current_op.get("string", "No self-test in progress")

            # Extract entries (self-test history); smartctl JSON uses "table" or "entries"
            hist = nvme_self_test_log.get("entries")
            if not isinstance(hist, list):
                hist = nvme_self_test_log.get("table")
            device.nvme_self_test_history = hist if isinstance(hist, list) else []

            # Count failed tests (smartctl uses self_test_result.value; some dumps use result)
            def _entry_failed(e: dict) -> bool:
                r = e.get("self_test_result")
                if isinstance(r, dict) and "value" in r:
                    value = r.get("value")
                else:
                    value = e.get("result")
                try:
                    # Results 5-7 are failures; 1-4, 8 and 9 are aborts (#130).
                    return classify_result(int(value or 0)) == "failed"
                except (TypeError, ValueError):
                    return "fail" in str(value).lower()

            failed_count = sum(
                1 for entry in device.nvme_self_test_history if isinstance(entry, dict) and _entry_failed(entry)
            )
            device.nvme_self_test_failed_count = failed_count
        else:
            device.nvme_self_test_log = None
            device.nvme_self_test_current_status = None
            device.nvme_self_test_history = []
            device.nvme_self_test_failed_count = 0

        # OCP SMART Additional Log (NVMe log page C0h) — optional; mock JSON may embed it
        device.ocp_smart_log = None
        ocp_embedded = smartctl.get("ocp_smart_log")
        if isinstance(ocp_embedded, dict) and ocp_embedded:
            device.ocp_smart_log = ocp_embedded
        elif not _uses_offline_data(device) and not device.transport:
            try:
                ns_path = NVMeProtocol.nvme_namespace_block_path(device.dut)
                nvme_path = resolve_tool_path("nvme", fallback="/usr/sbin/nvme")
                ocp_cmd = Command(f"sudo {nvme_path} ocp smart-add-log {ns_path} -o json")
                ocp_out, _ocp_err, ocp_rc = ocp_cmd.execute()
                if ocp_out and ocp_rc == 0:
                    try:
                        parsed = json.loads(ocp_out)
                        if isinstance(parsed, dict) and parsed:
                            device.ocp_smart_log = parsed
                    except json.JSONDecodeError:
                        pass
            except CommandException:
                pass

        # Grading is applied centrally via Device.apply_health_grade() so the
        # scan-time grade can never disagree with the health score.


def _uses_offline_data(device: Device) -> bool:
    """
    True when the device was built from injected (mock / exported) smartctl data.

    Such scans must never run real ``sudo nvme ...`` commands: on a dev laptop
    that pops a sudo password / Touch ID prompt and blocks tests and agents.
    """
    return getattr(device, "_smartctl_provider", None) is not None


@dataclass
class SCSIProtocol:
    """
    SCSI Protocol
    """

    def __init__(self, device: Device, smartctl: dict):
        """
        Constructor
        :param device:
        :param smartctl:
        """

        # Initialize
        super().__init__()

        # Device
        self.device = device
        self.smartctl = smartctl

        def _first(*keys: str):
            """First of ``keys`` that smartctl reported with a value."""
            for key in keys:
                value = smartctl.get(key)
                if value not in (None, ""):
                    return value
            return "Not Reported"

        # Identifiers. smartctl 7.3 renamed the SCSI identity keys with a
        # "scsi_" prefix; 7.2 (Ubuntu 22.04) emits the bare names.
        device.vendor: str = _first("scsi_vendor", "vendor")
        device.model_number: str = str(
            device.determine_model_by_model_number(_first("scsi_model_name", "model_name", "scsi_product", "product"))
        ).upper()
        device.serial_number: str = smartctl.get("serial_number", "Not Reported")
        device.firmware_revision: str = _first("scsi_revision", "revision")
        device.transport_revision: str = smartctl.get("scsi_version", "Not Reported")
        # {"name": "SAS (SPL-4)", "value": 6} on current smartctl, a plain string on some dumps.
        _tp = _first("scsi_transport_protocol", "transport_protocol")
        if isinstance(_tp, dict):
            _tp = str(_tp.get("name") or "Not Reported").strip()
        device.transport_version: str = str(_tp)
        device.interface_link = str(_tp)
        device.form_factor: str = smartctl.get("form_factor", {}).get("name", "Not Reported")
        device.rotation_rate: str = smartctl.get("rotation_rate", "Not Reported")
        # SAS SSD endurance indicator (percentage used), scored with the SSD
        # wear tiers (#133)
        if device.media_type != "HDD":
            device.ssd_percentage_used_endurance = int_or_none(smartctl.get("scsi_percentage_used_endurance_indicator"))
        # Unknown POH stays "Not Reported" rather than 0 (#129)
        device.power_on_hours = power_on_hours_from_smartctl(smartctl)

        # Get Capacities
        capacity_info = smartctl.get("user_capacity", {})
        capacity_in_bytes: int = capacity_info.get("bytes", 0)

        # Check if not Integer
        if not isinstance(capacity_in_bytes, int):
            # If is String and is Digit
            if isinstance(capacity_in_bytes, str) and capacity_in_bytes.isdigit():
                # Set Bytes
                capacity_in_bytes = int(capacity_in_bytes)

            # Else
            else:
                # Set 0
                capacity_in_bytes = 0

        # Set Capacity
        device.bytes: int = capacity_in_bytes
        device.kilobytes: int = capacity_in_bytes / 1000
        device.megabytes: int = capacity_in_bytes / (1000**2)
        device.gigabytes: int = capacity_in_bytes / (1000**3)
        device.terabytes: int = capacity_in_bytes / (1000**4)
        device.kibibytes: int = capacity_in_bytes / 1024
        device.mebibytes: int = capacity_in_bytes / (1024**2)
        device.gibibytes: int = capacity_in_bytes / (1024**3)
        device.tebibytes: int = capacity_in_bytes / (1024**4)
        device.sectors: int = int(smartctl.get("user_capacity", dict()).get("blocks", 0))
        device.logical_sector_size: int = int(smartctl.get("logical_block_size", 0))
        device.physical_sector_size: int = int(smartctl.get("physical_block_size", 0))

        # Set S.M.A.R.T
        device.smart_supported: bool = smartctl.get("smart_support", dict()).get("available", False)
        device.smart_enabled: bool = smartctl.get("smart_support", dict()).get("enabled", False)
        device.smart_status: bool = smartctl.get("smart_status", dict()).get("passed", False)
        device.smart_attributes: list = smartctl.get("scsi_error_counter_log", [])

        # S.M.A.R.T Self-Tests
        self_tests: list = []

        # Loop Key, Values
        for key, value in smartctl.items():
            # If not Self Test
            if "scsi_self_test_" not in key:
                # Skip
                continue

            # smartctl may return separate numbered entries or one nested table.
            if isinstance(value, dict) and isinstance(value.get("table"), list):
                self_tests.extend(value["table"])
            else:
                self_tests.append(value)

        # Set Self Tests
        device.smart_self_tests: list = self_tests

        # Get Grown Defects - None (not -1) when unreported so it is never
        # silently skipped and graded A (#134)
        grown_defects = int_or_none(smartctl.get("scsi_grown_defect_list"))
        if grown_defects is not None and grown_defects < 0:
            grown_defects = None

        # Set Grown Defects
        device.reallocated_sectors = grown_defects
        device.non_medium_errors = smartctl.get("non_medium_error_count")

        # Check for Error Counter Log
        if "scsi_error_counter_log" in smartctl:
            # If Read Errors in Log
            if "read" in smartctl["scsi_error_counter_log"]:
                # Set Read Errors
                read_errors: int = smartctl["scsi_error_counter_log"]["read"]["total_uncorrected_errors"]

            # Else
            else:
                # Set Read Errors to Zero
                read_errors: int = 0

            # If Write Errors in Log
            if "write" in smartctl["scsi_error_counter_log"]:
                # Set Write Errors
                write_errors: int = smartctl["scsi_error_counter_log"]["write"]["total_uncorrected_errors"]

            # Else
            else:
                # Set Write Errors to Zero
                write_errors: int = 0

            # If Verify Errors in Log
            if "verify" in smartctl["scsi_error_counter_log"]:
                # Set Verify Errors
                verify_errors: int = smartctl["scsi_error_counter_log"]["verify"]["total_uncorrected_errors"]

            # Else
            else:
                # Set Verify Errors to Zero
                verify_errors: int = 0

            # If Verify Errors
            if verify_errors:
                # Count Total including Verify Errors
                uncorrectable_errors: int = int(read_errors) + int(write_errors) + int(verify_errors)

            # Else
            else:
                # Count Total excluding Verify Errors
                uncorrectable_errors: int = int(read_errors) + int(write_errors)

        # Else
        else:
            # Not reported (#134): None, never a -1 sentinel
            uncorrectable_errors = None

        # Convert Uncorrectable Errors (canonical + legacy alias for scoring)
        device.uncorrectable_errors = int(uncorrectable_errors) if uncorrectable_errors is not None else None
        device.offline_uncorrectable_sectors: int = device.uncorrectable_errors

        # Grading is applied centrally via Device.apply_health_grade() so the
        # scan-time grade can never disagree with the health score.
