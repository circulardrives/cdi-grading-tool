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

"""Read-only hardware evidence, transport selection and identification policy."""

from __future__ import annotations

import json
import re
from pathlib import Path
from shlex import join
from urllib.parse import urlsplit

from cdi_health.classes.exceptions import CommandException
from cdi_health.classes.tools import Command, resolve_tool_path

# Full-match only. Controller slot numbers must stay attached to their bus.
_RAID = re.compile(
    r"(?:sat\+)?(?:(?:megaraid|cciss|3ware),[0-9]+|areca,[0-9]+(?:/[0-9]+)?|aacraid,[0-9]+,[0-9]+,[0-9]+)"
)
_BRIDGE = re.compile(
    r"(?:sat(?:,auto)?(?:,12|,16)?|usb(?:jmicron|prolific|sunplus|cypress)|snt(?:asmedia|jmicron|realtek))(?:,[0-9]+)?"
)
_DIRECT_DEVICE = re.compile(r"/dev/(?:sd[a-z]+|nvme\d+(?:n\d+)?)")
_ENTERPRISE_ATA = re.compile(
    r"\b(?:INTEL\s+(?:SSD\s+)?DC\s+S\d{4}|SSDSC2(?:BA|BB|BX|KB|KG|KI|LH|KA)\d+"
    r"|(?:SAMSUNG\s+)?(?:PM|SM)8\d\d[A-Z]?\b|MICRON[ _]+5[1-4]00\b"
    r"|KINGSTON\s+(?:SE)?DC[0-9]|NYTRO\b|EXOS\b|ULTRASTAR\b|HUS\d{3}"
    r"|WD (?:GOLD|RE[2-4]?)\b|(?:TOSHIBA[ _]+)?MG\d{2}[AS])",
    re.I,
)
# WD's published SMR SKU list, with exact model boundaries. Do not generalize to other capacities.
_WD_SMR = re.compile(r"\bWD(?:20|30|40|60)EFAX(?:-|\b)|\bWD(?:10|20)SPZX(?:-|\b)", re.I)


def is_raid(transport: str | None) -> bool:
    return isinstance(transport, str) and bool(_RAID.fullmatch(transport))


def megaraid_buses(devices: list[dict]) -> set[str]:
    """Only buses for which smartctl exposed physical disks with a usable slot."""
    buses = set()
    for device in devices:
        bus = re.fullmatch(r"/dev/bus/([0-9]+)", str(device.get("name", "")))
        if bus and "open_error" not in device and re.fullmatch(r"(?:sat\+)?megaraid,[0-9]+", str(device.get("type"))):
            buses.add(bus[1])
    return buses


def is_megaraid_volume(device: dict, buses: set[str], sys_class: Path = Path("/sys/class")) -> bool:
    """Avoid counting the RAID volume as another disk alongside its physical targets."""
    if not buses or device.get("type") != "scsi" or device.get("protocol") != "SCSI":
        return False
    path = str(device.get("name", ""))
    if not re.fullmatch(r"/dev/sd[a-z]+", path):
        return False
    try:
        # Linux megaraid_sas.h defines two physical channels (0, 1) and two
        # logical channels (2, 3). Validate the driver and the same SCSI host.
        address = (sys_class / "block" / Path(path).name / "device").resolve(strict=True).name
        logical = re.fullmatch(r"([0-9]+):[23]:[0-9]+:[0-9]+", address)
        if not logical or logical[1] not in buses:
            return False
        driver = sys_class / "scsi_host" / f"host{logical[1]}" / "proc_name"
        return driver.read_text(encoding="ascii").strip() == "megaraid_sas"
    except (OSError, RuntimeError, UnicodeError):
        # Keep the original device if the driver or topology cannot be confirmed.
        return False


def raid_target(path: str, transport: object) -> bool:
    """Identify controller addresses even when a slot is missing or malformed."""
    marker = str(transport or "").lower().removeprefix("sat+").partition(",")[0]
    return path.startswith("/dev/bus/") or marker in {"megaraid", "cciss", "areca", "3ware", "aacraid"}


def passthrough_type(value: object) -> str | None:
    if isinstance(value, str) and (_BRIDGE.fullmatch(value) or is_raid(value)):
        return value
    return None


def drive_classification(device: dict) -> tuple[str, str]:
    """Return the class and its evidence for §5. Preserve explicit overrides."""
    explicit = str(device.get("drive_class") or "").lower().strip()
    if explicit in ("consumer", "enterprise"):
        return explicit, device.get("drive_class_reason") or "explicit drive class"
    protocol = str(device.get("transport_protocol") or "").strip().upper()
    if protocol in ("SCSI", "SAS", "NVME"):
        return "enterprise", f"{protocol} protocol"
    if protocol in ("ATA", "SATA"):
        raw = device.get("smartctl_json")
        raw = raw if isinstance(raw, dict) else {}
        for model in (
            device.get("model_number"),
            raw.get("model_name"),
            device.get("model_family"),
            raw.get("model_family"),
        ):
            if _ENTERPRISE_ATA.search(str(model or "")):
                return "enterprise", "enterprise ATA model family"
        attr_log = raw.get("ata_smart_attributes")
        attrs = attr_log.get("table") if isinstance(attr_log, dict) else device.get("smart_attributes")
        for item in attrs if isinstance(attrs, list) else []:
            if (
                isinstance(item, dict)
                and item.get("id") == 175
                and re.fullmatch("power_loss_cap_test|power_loss_protection", str(item.get("name")), re.I)
            ):
                return "enterprise", "ATA 175 power-loss protection"
    return "consumer", "default class"


def advisory_errors(rules: object) -> list[str]:
    if not isinstance(rules, list):
        return ["firmware_advisories must be a list"]
    errors = []
    for i, rule in enumerate(rules):
        prefix = f"firmware_advisories[{i}]"
        if not isinstance(rule, dict) or set(rule) != {"vendor", "model", "versions", "severity", "url"}:
            errors.append(f"{prefix} requires vendor, model, versions, severity and url")
            continue
        for key in ("vendor", "model"):
            try:
                if not isinstance(rule[key], str) or not rule[key].strip():
                    raise ValueError
                re.compile(rule[key], re.I)
            except (ValueError, re.error, OverflowError):
                errors.append(f"{prefix}.{key} must be a valid regular expression")
        versions = rule["versions"]
        if (
            not isinstance(versions, list)
            or not versions
            or not all(isinstance(x, str) and x.strip() for x in versions)
        ):
            errors.append(f"{prefix}.versions must list exact firmware strings")
        if rule["severity"] not in ("warning", "critical"):
            errors.append(f"{prefix}.severity must be warning or critical")
        url = rule["url"]
        try:
            parsed = urlsplit(str(url))
            if parsed.scheme != "https" or not parsed.hostname or parsed.username or not isinstance(url, str):
                raise ValueError
        except ValueError:
            errors.append(f"{prefix}.url must be an HTTPS advisory")
    return errors


def matched_advisories(device: dict, rules: list[dict]) -> list[dict[str, str]]:
    """Match complete model and vendor names and exact revision, never download rules."""
    vendor = str(device.get("vendor") or "").strip()
    model = str(device.get("model_number") or "").strip()
    revision = str(device.get("firmware_revision") or "").strip()
    if any(x.casefold() in ("", "not reported", "unknown") for x in (vendor, model, revision)):
        return []
    return [
        {"severity": rule["severity"], "url": rule["url"]}
        for rule in rules
        if revision in rule["versions"]
        and re.fullmatch(rule["vendor"], vendor, re.I)
        and re.fullmatch(rule["model"], model, re.I)
    ]


def _query(tool: str, *args: str) -> str:
    """Run a short optional read-only probe. Inconclusive probes return no evidence."""
    path = resolve_tool_path(tool, fallback="")
    if not path:
        return ""
    command = Command(join(["sudo", path, *args]), timeout=5)
    try:
        command.run()
        if command.get_return_code() != 0:
            return ""
        output = command.get_output()
        return output.decode("utf-8", errors="replace") if isinstance(output, bytes) else output or ""
    except (CommandException, OSError):
        return ""


def _sed_flag(output: str, key: str) -> bool | None:
    match = re.search(rf"\b{key}\s*(?:=|:)\s*(Y|N|yes|no|true|false|0|1)\b", output, re.I)
    return match.group(1).lower() in ("y", "yes", "true", "1") if match else None


def _sanitize_state(log: dict) -> tuple[str, bool | None]:
    """SSTAT bits 2:0 describe status. Bit 8 is the controller's Global Data Erased indication."""
    # nvme-cli 2.x wraps the decoded status in a single per-controller object.
    if len(log) == 1 and "sstat" not in log and "sanitize_status" not in log:
        nested = next(iter(log.values()))
        if isinstance(nested, dict):
            log = nested
    value = log.get("sstat", log.get("sanitize_status"))
    if isinstance(value, dict) and "value" not in value:
        match = re.match(r"^\(([0-7])\)", str(value.get("status") or ""))
        if not match:
            return "unknown", None
        sstat = int(match.group(1))
        flag = value.get("global_erased")
        erased = bool(flag) if flag in (0, 1) else None
    else:
        if isinstance(value, dict):
            value = value.get("value")
        try:
            sstat = int(str(value), 0)
        except ValueError:
            return "unknown", None
        if not 0 <= sstat <= 0xFFFF:
            return "unknown", None
        erased = bool(sstat & 0x100)
    status = {0: "never", 1: "completed", 2: "in progress", 3: "failed", 4: "completed without deallocation"}.get(
        sstat & 7, "unknown"
    )
    return status, (erased if sstat & 7 in (1, 4) else None)


def _recording_type(data: dict, zoned: str) -> str:
    if zoned in ("host-aware", "host-managed"):
        return zoned
    zone = data.get("zoned_device", data.get("zoned_device_information"))
    if isinstance(zone, dict):
        zone = zone.get("capabilities") or zone.get("string") or zone.get("device_type")
    text = str(zone or "").lower().replace(" ", "-").replace("_", "-")
    for mode in ("host-managed", "host-aware", "device-managed"):
        if text == mode or text == mode + "-zones":
            return mode
    if _WD_SMR.search(str(data.get("model_name") or "")):
        return "drive-managed SMR"
    return "unknown"


def collect_evidence(data: dict, path: str, *, live: bool) -> dict:
    """Keep hardware access out of mock scans and away from ambiguous controller targets."""
    sed = str(data.get("sedutil_query") or "")
    nvme = data.get("nvme_cli") or {}
    log = nvme.get("sanitize_log") if isinstance(nvme, dict) else None
    zoned = ""
    if live and _DIRECT_DEVICE.fullmatch(path):
        sed = _query("sedutil-cli", "--query", path)
        controller = re.match(r"^/dev/nvme\d+", path)
        if controller:
            try:
                log = json.loads(_query("nvme", "sanitize-log", controller.group(), "-o", "json"))
            except ValueError:
                log = {}
        try:
            zoned = (Path("/sys/class/block") / Path(path).name / "queue/zoned").read_text().strip()
        except OSError:
            pass
    status, verified = _sanitize_state(log if isinstance(log, dict) else {})
    for key in ("ata_sanitize_status", "scsi_sanitize_status"):
        value = data.get(key)
        if isinstance(value, dict):
            value = value.get("string")
        if isinstance(value, str) and value.strip():
            status = value.strip()
            verified = None
    return {
        "sed_locking_enabled": _sed_flag(sed, "LockingEnabled"),
        "sed_locked": _sed_flag(sed, "Locked"),
        "sanitize_status": status,
        "erase_verified": verified,
        "recording_type": _recording_type(data, zoned),
    }
