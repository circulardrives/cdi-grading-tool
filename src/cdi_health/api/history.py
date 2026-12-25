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

"""Versioned SQLite history with immutable snapshots and a queryable drive index."""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import uuid
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cdi_health.api.machines import resolve_data_dir, utc_now_iso
from cdi_health.classes.revert import FLAG_DUPLICATE_SERIAL, _usable_serial

logger = logging.getLogger(__name__)

HISTORY_ID_PATTERN = re.compile(
    r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{8}$",
    re.IGNORECASE,
)


def _safe_history_id(scan_id: str) -> str | None:
    """Return a validated history id, or None if unsafe/invalid."""
    if not scan_id or "/" in scan_id or "\\" in scan_id or ".." in scan_id:
        return None
    if not HISTORY_ID_PATTERN.fullmatch(scan_id):
        return None
    return scan_id


def _summary_counts(summary: dict[str, Any], devices: list[dict[str, Any]]) -> dict[str, int]:
    return {
        "total": int(summary.get("total", len(devices))),
        "healthy": int(summary.get("healthy", 0)),
        "warning": int(summary.get("warning", 0)),
        "failed": int(summary.get("failed", 0)),
        "ungraded": int(summary.get("ungraded", 0)),
    }


def _grade_counts(devices: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for device in devices:
        grade = str(device.get("health_grade") or "?").upper()
        counts[grade] = counts.get(grade, 0) + 1
    return dict(sorted(counts.items()))


# Schema changes and the first import share one transaction. user_version is the
# SQLite application-controlled schema version, independent of the CDI release.
_SCHEMA = (
    """CREATE TABLE scans (
         id TEXT PRIMARY KEY, scanned_at TEXT NOT NULL, moment TEXT NOT NULL,
         machine_id TEXT, mock INTEGER NOT NULL, profile TEXT, header TEXT NOT NULL,
         snapshot TEXT NOT NULL
    )""",
    "CREATE INDEX scans_by_date ON scans(moment DESC, id DESC)",
    "CREATE INDEX scans_by_host ON scans(machine_id, moment DESC, id DESC)",
    """CREATE TABLE drive_results (
         scan_id TEXT NOT NULL REFERENCES scans(id) ON DELETE CASCADE,
         ordinal INTEGER NOT NULL, serial TEXT, model TEXT NOT NULL, vendor TEXT NOT NULL,
         grade TEXT NOT NULL, failure TEXT, duplicate INTEGER NOT NULL, metrics TEXT NOT NULL,
         PRIMARY KEY (scan_id, ordinal)
    )""",
    "CREATE INDEX results_by_serial ON drive_results(serial, scan_id)",
    """CREATE TABLE inventory (
         mock INTEGER NOT NULL, serial TEXT NOT NULL, model TEXT NOT NULL, workflow TEXT, disposition TEXT,
         operator TEXT NOT NULL, note TEXT, asset_tag TEXT, location TEXT, updated_at TEXT NOT NULL,
         PRIMARY KEY(mock, serial), UNIQUE(mock, asset_tag)
    )""",
)


def _moment(timestamp: str) -> str:
    """Normalize offsets for ordering without changing the original scan timestamp."""
    stamp = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _number(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _metrics(device: dict[str, Any]) -> dict[str, Any]:
    """Index only reported measurements. Missing evidence must never become zero."""
    return {
        "device": str(device.get("dut") or ""),
        "score": _number(device.get("health_score")),
        "power_on_hours": _number(device.get("power_on_hours")),
        "defects": _number(device.get("reallocated_sectors", device.get("grown_defects"))),
        "pending": _number(device.get("pending_sectors")),
        "media_errors": _number(device.get("media_errors")),
        "temperature": _number(device.get("current_temperature")),
        "wear": _number(
            device.get("percentage_used")
            if device.get("percentage_used") is not None
            else device.get("ssd_percentage_used_endurance")
        ),
        "capacity_bytes": _number(device.get("bytes")),
    }


def _failure_reason(device: dict[str, Any]) -> str:
    """One primary reason per failed observation, so totals reconcile."""
    for key in ("fail_reason_codes", "fail_gates"):
        reasons = device.get(key)
        if isinstance(reasons, list) and reasons:
            return str(reasons[0])
    deductions = device.get("deductions") or device.get("health_deductions")
    if isinstance(deductions, list):
        for item in deductions:
            if isinstance(item, dict) and (item.get("field") or item.get("reason")):
                return str(item.get("field") or item.get("reason"))
    return "Unspecified"


def _serial(device: dict[str, Any]) -> str | None:
    if not isinstance(device.get("serial_number"), (str, int)) or isinstance(device.get("serial_number"), bool):
        return None
    serial = _usable_serial(device)
    if not serial or serial.casefold() in {"n/a", "none", "redacted"} or len(serial) > 256:
        return None
    return serial if serial.isprintable() else None


def _index_scan(db: sqlite3.Connection, entry: dict[str, Any]) -> None:
    header = {k: v for k, v in entry.items() if k != "devices"}
    db.execute(
        "INSERT INTO scans(id, scanned_at, moment, machine_id, mock, profile, header, snapshot) VALUES (?,?,?,?,?,?,?,?)",
        (
            entry["id"],
            entry["scanned_at"],
            _moment(entry["scanned_at"]),
            entry["machine_id"],
            entry["mock"],
            entry["grading_profile"],
            json.dumps(header),
            json.dumps(entry),
        ),
    )
    counts = Counter(_serial(device) for device in entry["devices"])
    for i, device in enumerate(entry["devices"]):
        serial = _serial(device)
        flags = device.get("warning_flags")
        duplicate = counts[serial] > 1 or (isinstance(flags, list) and FLAG_DUPLICATE_SERIAL in flags)
        grade = str(device.get("final_grade") or device.get("health_grade") or "UNGRADED").upper()
        if device.get("grading_status") == "UNGRADED" or grade in ("U", "?"):
            grade = "UNGRADED"
        db.execute(
            """INSERT INTO drive_results(scan_id,ordinal,serial,model,vendor,grade,failure,duplicate,metrics)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                entry["id"],
                i,
                serial,
                str(device.get("model_number") or device.get("model_name") or ""),
                str(device.get("vendor") or ""),
                grade,
                _failure_reason(device) if grade == "F" else None,
                duplicate,
                json.dumps(_metrics(device)),
            ),
        )


class ScanHistoryStore:
    """Open short-lived connections so API requests can run in different threads."""

    def __init__(self, data_dir: Path | None = None) -> None:
        retention = os.getenv("CDI_HEALTH_HISTORY_MAX_SCANS", "0").strip()
        if not re.fullmatch("[0-9]{1,9}", retention):
            raise ValueError("CDI_HEALTH_HISTORY_MAX_SCANS must be 0 (unlimited) or a positive integer up to 999999999")
        self.max_scans = int(retention)
        self.data_dir = (data_dir or resolve_data_dir()).resolve()
        self.history_dir = self.data_dir / "scan-history"
        if self.history_dir.is_symlink():
            raise ValueError("Scan history directory cannot be a symlink")
        self.history_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db_path = self.history_dir / "history.sqlite3"
        if self.db_path.is_symlink():
            raise ValueError("Scan history database cannot be a symlink")
        self.db_path.touch(mode=0o600, exist_ok=True)
        with self.connection(write=True) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                for statement in _SCHEMA:
                    db.execute(statement)
                self._import_legacy(db)
                db.execute("PRAGMA user_version = 1")
            elif version != 1:
                raise RuntimeError(f"Unsupported scan history database version {version}")

    @contextmanager
    def connection(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        """Use a coherent read snapshot and serialize read-modify-write transactions."""
        db = sqlite3.connect(self.db_path, timeout=20)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys = ON")
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
        finally:
            db.close()

    def _import_legacy(self, db: sqlite3.Connection) -> None:
        """Import safe JSON files once. Keep originals available for rollback."""
        for path in sorted(self.history_dir.glob("*.json")):
            if not _safe_history_id(path.stem) or path.is_symlink() or not path.is_file():
                continue
            try:
                entry = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(entry, dict) or not isinstance(entry.get("scanned_at"), str):
                    raise ValueError("Invalid snapshot")
                _moment(entry["scanned_at"])
                devices = entry.get("devices") or []
                if not isinstance(devices, list) or any(not isinstance(d, dict) for d in devices):
                    raise ValueError("Invalid devices")
                summary = entry.get("summary") or {}
                if not isinstance(summary, dict):
                    raise ValueError("Invalid summary")
                entry.update(
                    id=path.stem,
                    devices=devices,
                    device_count=len(devices),
                    created_at=entry.get("created_at") or entry["scanned_at"],
                    machine_id=entry.get("machine_id"),
                    mock=bool(entry.get("mock", False)),
                    grading_profile=entry.get("grading_profile"),
                    summary=_summary_counts(summary, devices),
                    grades=_grade_counts(devices),
                )
                if any(
                    entry[key] is not None and not isinstance(entry[key], str)
                    for key in ("machine_id", "grading_profile")
                ):
                    raise ValueError("Invalid attributes")
            except (TypeError, ValueError, OverflowError):
                logger.warning("Skipping malformed legacy scan %s", path.name)
                continue
            _index_scan(db, entry)

    def record_scan(
        self,
        scan_result: dict[str, Any],
        *,
        machine_id: str | None = None,
        mock: bool = False,
    ) -> dict[str, Any]:
        """Persist a successful scan and its searchable results atomically."""
        summary = scan_result.get("summary") or {}
        devices = scan_result.get("devices") or []
        if not isinstance(devices, list):
            devices = []
        scanned_at = str(scan_result.get("scanned_at") or utc_now_iso())
        stamp = _moment(scanned_at).replace("-", "").replace(":", "").replace("T", "-")[:15]
        scan_id = f"{stamp}-{uuid.uuid4().hex[:8]}"
        entry = {
            "id": scan_id,
            "scanned_at": scanned_at,
            "created_at": utc_now_iso(),
            "machine_id": machine_id,
            "mock": bool(mock or scan_result.get("mock")),
            "device_count": len(devices),
            "grading_profile": scan_result.get("grading_profile"),
            "summary": _summary_counts(summary, devices),
            "grades": _grade_counts(devices),
            "devices": devices,
        }
        for key in ("thresholds_sha256", "tool_version"):
            if scan_result.get(key) is not None:
                entry[key] = scan_result[key]
        with self.connection(write=True) as db:
            _index_scan(db, entry)
            if self.max_scans:
                # Keep the just-written entry even if the bench clock moved backward.
                expired = db.execute(
                    """SELECT id FROM scans WHERE machine_id IS ? AND mock = ? AND id <> ?
                       ORDER BY moment DESC, id DESC LIMIT -1 OFFSET ?""",
                    (machine_id, entry["mock"], scan_id, self.max_scans - 1),
                ).fetchall()
                if expired:
                    self._remove(db, [row["id"] for row in expired])
        return entry

    def list_scans(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        machine_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Read only the requested page of summaries, never the device payloads."""
        sql = "SELECT header FROM scans"
        args: list[Any] = []
        if machine_id is not None:
            sql += " WHERE machine_id = ?"
            args.append(machine_id)
        sql += " ORDER BY moment DESC, id DESC LIMIT ? OFFSET ?"
        with self.connection() as db:
            return [json.loads(row[0]) for row in db.execute(sql, [*args, limit, offset])]

    def get_scan(self, scan_id: str) -> dict[str, Any] | None:
        """Load a full scan snapshot by id."""
        if not _safe_history_id(scan_id):
            return None
        with self.connection() as db:
            row = db.execute("SELECT snapshot FROM scans WHERE id = ?", (scan_id,)).fetchone()
            return json.loads(row[0]) if row else None

    def _remove(self, db: sqlite3.Connection, ids: list[str]) -> bool:
        deleted = db.executemany("DELETE FROM scans WHERE id = ?", ((i,) for i in ids)).rowcount
        if not deleted:
            return False
        # A conflicting model still using this serial must not inherit an old drive's disposition.
        db.execute("""DELETE FROM inventory WHERE NOT EXISTS (
                SELECT 1 FROM drive_results d JOIN scans s ON d.scan_id = s.id
                WHERE d.serial = inventory.serial AND s.mock = inventory.mock
                AND d.model = inventory.model COLLATE NOCASE)""")
        for scan_id in ids:
            if _safe_history_id(scan_id):
                (self.history_dir / f"{scan_id}.json").unlink(missing_ok=True)
        return True

    def delete_scan(self, scan_id: str) -> bool:
        """Remove one snapshot and retire metadata only for its last known serial."""
        if not _safe_history_id(scan_id):
            return False
        with self.connection(write=True) as db:
            return self._remove(db, [scan_id])

    def clear_scans(self) -> int:
        """Erase all retained snapshots, associated inventory and legacy copies."""
        with self.connection(write=True) as db:
            count = db.execute("DELETE FROM scans").rowcount
            db.execute("DELETE FROM inventory")
            for path in self.history_dir.iterdir():
                if _safe_history_id(path.stem) and path.suffix in {".json", ".tmp"} and path.is_file():
                    path.unlink()
            return count
