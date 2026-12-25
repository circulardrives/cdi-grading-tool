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

"""Serial-indexed inventory and immutable scan observations."""

from __future__ import annotations

import csv
import json
import sqlite3
from collections.abc import Iterator
from tempfile import SpooledTemporaryFile
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from starlette.background import BackgroundTask

from cdi_health.api.machines import utc_now_iso
from cdi_health.api.security import verify_api_token
from cdi_health.classes.revert import csv_cell

router = APIRouter(prefix="/api/v1/inventory", tags=["inventory"], dependencies=[Depends(verify_api_token)])

Disposition = Literal["resale", "redeploy", "recycle", "destroy", "hold"]
Workflow = Literal["intake", "testing", "review", "certified", "parts-only", "recycle"]
Serial = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]


class InventoryChange(BaseModel):
    """All-or-none edits. Omitting a field preserves it, null explicitly clears it."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    serials: list[Serial] = Field(min_length=1, max_length=200)
    mock: bool = False
    operator: str = Field(min_length=1, max_length=100)
    workflow: Workflow | None = None
    disposition: Disposition | None = None
    note: str | None = Field(default=None, max_length=2000)
    asset_tag: str | None = Field(default=None, max_length=128)
    location: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def validate_edit(self) -> InventoryChange:
        if len(set(self.serials)) != len(self.serials):
            raise ValueError("Duplicate serial in request")
        if self.asset_tag and len(self.serials) != 1:
            raise ValueError("Assign one asset tag to one serial at a time")
        if not self.model_fields_set.intersection(_EDITABLE):
            raise ValueError("Supply at least one field to update")
        return self


_EDITABLE = ("workflow", "disposition", "note", "asset_tag", "location")
_CSV_COLUMNS = (
    "serial",
    "model",
    "vendor",
    "asset_tag",
    "location",
    "workflow",
    "disposition",
    "operator",
    "note",
    "updated_at",
    "ambiguous",
    "mock",
    "machine_id",
    "scan_id",
    "scanned_at",
    "profile",
    "device",
    "capacity_bytes",
    "grade",
    "score",
    "power_on_hours",
    "defects",
    "pending",
    "media_errors",
    "temperature",
    "wear",
)


def _rows(
    db: sqlite3.Connection,
    *,
    mock: bool,
    q: str = "",
    disposition: Disposition | None = None,
    workflow: Workflow | None = None,
    serials: list[str] | None = None,
    timeline: bool = False,
    limit: int = -1,
    offset: int = 0,
) -> Iterator[dict[str, Any]]:
    """Rank scans before filtering. Never attach workflow data to a conflicting identity."""
    params: list[Any] = [mock]
    matching = "s.mock = ? AND d.serial IS NOT NULL"
    if serials:
        matching += " AND d.serial IN (" + ",".join("?" for _ in serials) + ")"
        params.extend(serials)
    where = ["1" if timeline else "position = 1"]
    if disposition:
        where.append("i.disposition = ?")
        params.append(disposition)
    if workflow:
        where.append("i.workflow = ?")
        params.append(workflow)
    if q.strip():
        fields = ("r.serial", "r.model", "i.asset_tag", "i.location", "i.operator")
        where.append("(" + " OR ".join(f"instr(lower({field}), lower(?)) > 0" for field in fields) + ")")
        params.extend([q.strip()] * len(fields))
    sql = f"""
        WITH ranked AS (
            SELECT d.*, s.scanned_at, s.moment, s.machine_id, s.profile, s.mock,
                ROW_NUMBER() OVER (PARTITION BY serial ORDER BY moment DESC, scan_id DESC, ordinal) AS position,
                MAX(duplicate) OVER identity OR
                    MIN(upper(model)) OVER identity <> MAX(upper(model)) OVER identity AS ambiguous
            FROM drive_results d JOIN scans s ON d.scan_id = s.id
            WHERE {matching}
            WINDOW identity AS (PARTITION BY serial)
        )
        SELECT r.scan_id, r.scanned_at, r.machine_id, r.profile, r.mock, r.ambiguous, r.serial, r.model,
               r.vendor, r.grade, r.metrics, i.workflow, i.disposition, i.operator, i.note, i.asset_tag,
               i.location, i.updated_at
        FROM ranked r LEFT JOIN inventory i ON i.serial = r.serial AND i.mock = r.mock
            AND i.model = r.model COLLATE NOCASE AND NOT r.ambiguous
        WHERE {" AND ".join(where)}
        ORDER BY r.moment DESC, r.scan_id DESC, r.ordinal
        LIMIT ? OFFSET ?
    """
    for result in db.execute(sql, [*params, limit, offset]):
        row = dict(result)
        row.update(json.loads(row.pop("metrics")))
        row["ambiguous"] = bool(row["ambiguous"])
        row["mock"] = bool(row["mock"])
        yield row


@router.get("")
def inventory(
    request: Request,
    mock: bool = False,
    q: str = Query(default="", max_length=256),
    disposition: Disposition | None = None,
    workflow: Workflow | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[dict[str, Any]]:
    """List the newest observation and current workflow fields for each usable serial."""
    with request.app.state.runtime.history_store.connection() as db:
        return list(_rows(db, mock=mock, q=q, disposition=disposition, workflow=workflow, limit=limit, offset=offset))


@router.get("/timeline")
def timeline(
    request: Request,
    serial: Serial,
    mock: bool = False,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[dict[str, Any]]:
    """Retrieve this serial's observations, newest first. An unknown serial returns an empty list."""
    with request.app.state.runtime.history_store.connection() as db:
        return list(_rows(db, mock=mock, serials=[serial], timeline=True, limit=limit, offset=offset))


@router.patch("")
def update_inventory(request: Request, change: InventoryChange) -> list[dict[str, Any]]:
    """Update workflow data without modifying the historical grading evidence."""
    runtime = request.app.state.runtime
    request.state.target = ",".join(change.serials)
    operator = getattr(request.state, "actor", None) or change.operator
    now = utc_now_iso()
    edits = change.model_dump(include=set(_EDITABLE), exclude_unset=True)
    with runtime.history_store.connection(write=True) as db:
        latest = list(_rows(db, mock=change.mock, serials=change.serials))
        if len(latest) != len(change.serials):
            raise HTTPException(404, "One or more serials have no matching saved scan")
        if any(row["ambiguous"] for row in latest):
            raise HTTPException(409, "A serial has duplicate or conflicting records. No changes applied.")
        for row in latest:
            row.update({key: value or None for key, value in edits.items()}, operator=operator, updated_at=now)
            try:
                db.execute(
                    """INSERT INTO inventory(mock,serial,model,workflow,disposition,operator,note,asset_tag,location,updated_at)
                       VALUES (:mock,:serial,:model,:workflow,:disposition,:operator,:note,:asset_tag,:location,:updated_at)
                       ON CONFLICT(mock, serial) DO UPDATE SET model=excluded.model, workflow=excluded.workflow,
                           disposition=excluded.disposition, operator=excluded.operator, note=excluded.note,
                           asset_tag=excluded.asset_tag, location=excluded.location, updated_at=excluded.updated_at""",
                    row,
                )
            except sqlite3.IntegrityError as error:
                raise HTTPException(409, "Asset tag already in use. No changes applied.") from error
    runtime.events.publish(
        "disposition.changed",
        {
            "serials": change.serials,
            "mock": change.mock,
            "operator": operator,
            "updated_at": now,
            **{key: edits[key] for key in ("disposition", "workflow") if key in edits},
        },
    )
    return latest


@router.get("/analytics")
def analytics(request: Request, mock: bool = False) -> dict[str, Any]:
    """Count all observations, including repeat scans, with one main reason per F."""
    source = " FROM drive_results d JOIN scans s ON d.scan_id = s.id WHERE s.mock = ?"
    with request.app.state.runtime.history_store.connection() as db:
        grades = dict(db.execute("SELECT grade, count(*)" + source + " GROUP BY grade", (mock,)))
        failures = dict(
            db.execute(
                "SELECT failure, count(*)"
                + source
                + " AND failure IS NOT NULL GROUP BY failure ORDER BY count(*) DESC, failure",
                (mock,),
            )
        )
        trend = [
            dict(row)
            for row in db.execute(
                "SELECT substr(moment,1,10) AS date, count(*) AS total, sum(grade='F') AS failed"
                + source
                + " GROUP BY date ORDER BY date",
                (mock,),
            )
        ]
        models = [
            dict(row)
            for row in db.execute(
                "SELECT vendor, model, grade, count(*) AS total"
                + source
                + " GROUP BY vendor, model, grade ORDER BY total DESC, vendor, model, grade",
                (mock,),
            )
        ]
    return {"total": sum(grades.values()), "grades": grades, "failures": failures, "trend": trend, "models": models}


@router.get("/export", response_class=StreamingResponse)
def export_inventory(
    request: Request,
    mock: bool = False,
    q: str = Query(default="", max_length=256),
    disposition: Disposition | None = None,
    workflow: Workflow | None = None,
) -> StreamingResponse:
    """Export all filtered serials. Release SQLite before streaming to slow clients."""
    output = SpooledTemporaryFile(max_size=1024 * 1024, mode="w+", encoding="utf-8", newline="")
    try:
        writer = csv.writer(output)
        writer.writerow(_CSV_COLUMNS)
        with request.app.state.runtime.history_store.connection() as db:
            for row in _rows(db, mock=mock, q=q, disposition=disposition, workflow=workflow):
                writer.writerow([csv_cell(row[key]) for key in _CSV_COLUMNS])
        output.seek(0)
    except Exception:
        output.close()
        raise
    return StreamingResponse(
        iter(lambda: output.read(65536), ""),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="inventory.csv"'},
        background=BackgroundTask(output.close),
    )
