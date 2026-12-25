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

"""Inventory integration checks using synthetic, isolated scan history."""

from __future__ import annotations

import csv
import io
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cdi_health.api.history import ScanHistoryStore
from cdi_health.api.inventory import router

URL = "/api/v1/inventory"


def drive(serial: str, **values: object) -> dict:
    return {
        "serial_number": serial,
        "model_number": "Model X",
        "vendor": "Example",
        "health_grade": "A",
        "health_score": 95,
        "dut": "/dev/sda",
        "power_on_hours": "800",
        "reallocated_sectors": 0,
        **values,
    }


def scan(*devices: dict, at: str = "2026-11-10T12:00:00Z") -> dict:
    return {"scanned_at": at, "devices": list(devices), "grading_profile": "abcdf"}


@pytest.fixture
def store(tmp_path: Path) -> ScanHistoryStore:
    return ScanHistoryStore(tmp_path)


@pytest.fixture
def client(store: ScanHistoryStore, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.delenv("CDI_HEALTH_API_TOKEN", raising=False)
    monkeypatch.delenv("CDI_HEALTH_API_NO_AUTH", raising=False)
    app = FastAPI()
    app.state.runtime = SimpleNamespace(history_store=store, events=Mock(), users={})
    app.include_router(router)
    return TestClient(app)


def test_legacy_import_retry_and_downgrade_safety(tmp_path: Path) -> None:
    directory = tmp_path / "scan-history"
    directory.mkdir()
    legacy_id = "20261110-120000-12345678"
    original = directory / f"{legacy_id}.json"
    payload = scan(drive("A"))
    payload.pop("grading_profile")
    payload["machine_id"] = "bench"
    payload["summary"] = {"total": 1, "healthy": 1}
    original.write_text(json.dumps(payload))
    (directory / "20261110-120000-12345679.json").write_text("corrupt")
    (directory / "20261110-120000-12345680.json").symlink_to(original)
    (directory / "20261110-120000-12345681.json").write_text(json.dumps({"scanned_at": "invalid"}))

    store = ScanHistoryStore(tmp_path)
    assert original.exists()
    assert store.db_path.stat().st_mode & 0o077 == 0
    assert store.list_scans(machine_id="bench")[0]["id"] == legacy_id
    assert store.list_scans()[0]["summary"]["ungraded"] == 0
    original.write_text("original files are not read twice")
    restarted = ScanHistoryStore(tmp_path)
    assert len(restarted.list_scans()) == 1
    assert restarted.get_scan(legacy_id)["devices"] == [drive("A")]
    assert restarted.delete_scan(legacy_id)
    assert not original.exists()
    assert not ScanHistoryStore(tmp_path).list_scans()

    with store.connection(write=True) as db:
        db.execute("PRAGMA user_version = 9")
    with pytest.raises(RuntimeError, match="Unsupported"):
        ScanHistoryStore(tmp_path)


def test_race_free_updates_and_timestamp_order(store: ScanHistoryStore) -> None:
    with ThreadPoolExecutor(max_workers=6) as pool:
        ids = list(pool.map(lambda i: store.record_scan(scan(drive(str(i))))["id"], range(24)))
    assert len(set(ids)) == len(store.list_scans()) == 24
    local = store.record_scan(scan(drive("A"), at="2026-12-25T12:30:00+02:00"))
    utc = store.record_scan(scan(drive("B"), at="2026-12-25T11:00:00+00:00"))
    assert store.list_scans(limit=1)[0]["id"] == utc["id"]
    assert store.list_scans(limit=1, offset=1)[0]["id"] == local["id"]


def test_partial_index_is_rolled_back(store: ScanHistoryStore) -> None:
    with store.connection(write=True) as db:
        db.execute("""CREATE TRIGGER stop_insert BEFORE INSERT ON drive_results WHEN NEW.ordinal = 1
                    BEGIN SELECT RAISE(ABORT, 'simulated failure'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="simulated failure"):
        store.record_scan(scan(drive("A"), drive("B")))
    assert not store.list_scans()
    with store.connection() as db:
        assert not db.execute("SELECT * FROM drive_results").fetchall()


def test_timeline_and_search(client: TestClient, store: ScanHistoryStore) -> None:
    older = store.record_scan(scan(drive("ABC-123", percentage_used=0)), machine_id="old")
    store.record_scan(scan(drive("ABC-123")), mock=True)
    latest = store.record_scan(
        scan(
            drive(
                "ABC-123",
                final_grade="D",
                health_grade="C",
                health_score=46,
                power_on_hours="820",
                reallocated_sectors=4,
                ssd_percentage_used_endurance=7,
            ),
            drive("XY-321"),
            drive("Not Reported"),
            at="2026-12-12T13:56:08Z",
        ),
        machine_id="new",
    )
    assert len(client.get(URL).json()) == 2
    (row,) = client.get(URL, params={"q": "bc-1"}).json()
    assert row["scan_id"] == latest["id"]
    assert row["grade"] == "D"
    assert row["profile"] == "abcdf"
    assert row["defects"] == 4
    assert row["temperature"] is None
    assert not row["ambiguous"]
    assert len(client.get(URL, params={"q": "Model X", "limit": 1, "offset": 1}).json()) == 1
    assert not client.get(URL, params={"q": "%' OR 1=1"}).json()
    timeline = client.get(URL + "/timeline", params={"serial": "ABC-123"}).json()
    assert [r["scan_id"] for r in timeline] == [latest["id"], older["id"]]
    assert [r["machine_id"] for r in timeline] == ["new", "old"]
    assert [r["wear"] for r in timeline] == [7, 0]
    assert [r["power_on_hours"] for r in timeline] == [820, 800]
    assert not client.get(URL + "/timeline", params={"serial": "ABC"}).json()
    assert len(client.get(URL + "/timeline", params={"serial": "ABC-123", "mock": True}).json()) == 1


def test_patch_atomic_and_preserves_snapshots(client: TestClient, store: ScanHistoryStore) -> None:
    entry = store.record_scan(scan(drive("A"), drive("B")))
    store.record_scan(scan(drive("A")), mock=True)
    body = {
        "serials": ["A", "B"],
        "operator": "Lee",
        "workflow": "review",
        "disposition": "hold",
        "note": "Check SMART",
        "location": "Row 12",
    }
    result = client.patch(URL, json=body)
    assert result.status_code == 200
    assert {row["serial"] for row in result.json()} == {"A", "B"}
    assert {row["operator"] for row in result.json()} == {"Lee"}
    assert all(row["updated_at"] for row in result.json())
    client.app.state.runtime.events.publish.assert_called_once()
    assert client.app.state.runtime.events.publish.call_args.args[0] == "disposition.changed"
    assert client.get(URL + "?mock=true").json()[0]["disposition"] is None
    assert len(client.get(URL, params={"q": "row 12", "workflow": "review", "disposition": "hold"}).json()) == 2
    assert client.patch(URL, json={**body, "serials": ["A", "no-such"], "workflow": "testing"}).status_code == 404
    assert not client.get(URL + "?workflow=testing").json()
    assert (
        client.patch(URL, json={"serials": ["B"], "operator": "Bo", "asset_tag": "100", "note": None}).status_code
        == 200
    )
    assert client.patch(URL, json={"serials": ["A"], "operator": "Bo", "asset_tag": "100"}).status_code == 409
    client.app.state.runtime.history_store = ScanHistoryStore(store.data_dir)
    second = store.record_scan(scan(drive("B", health_grade="B"), at="2026-11-11T12:00:00Z"))
    (row,) = client.get(URL, params={"q": "100"}).json()
    assert row["scan_id"] == second["id"]
    assert row["note"] is None
    assert row["disposition"] == "hold"
    assert row["operator"] == "Bo"
    assert store.get_scan(entry["id"]) == entry
    assert store.delete_scan(second["id"])
    assert len(client.get(URL + "?q=100").json()) == 1
    assert store.delete_scan(entry["id"])
    assert not client.get(URL).json()
    store.record_scan(scan(drive("B")))
    assert not client.get(URL + "?q=100").json()
    assert store.clear_scans() == 2
    assert not client.get(URL + "?mock=true").json()


@pytest.mark.parametrize(
    "change",
    [
        {"serials": ["A", "A"]},
        {"serials": []},
        {"serials": ["  "]},
        {"operator": " "},
        {"note": "A" * 2001},
        {"serials": ["A", "B"], "asset_tag": "xyz"},
        {"disposition": "regrade"},
        {"workflow": "bad"},
        {"grade": "A"},
    ],
)
def test_invalid_changes(change: dict, client: TestClient) -> None:
    body = {"serials": ["A"], "operator": "Enna", "workflow": "intake", **change}
    assert client.patch(URL, json=body).status_code == 422
    client.app.state.runtime.events.publish.assert_not_called()


def test_duplicate_serial_protection(client: TestClient, store: ScanHistoryStore) -> None:
    store.record_scan(scan(drive("A"), drive("B"), drive("B", dut="/dev/sdb"), drive("C")))
    store.record_scan(scan(drive("C", model_number="Different"), at="2026-12-10T10:00:00Z"))
    for serial in ["B", "C"]:
        assert all(r["ambiguous"] for r in client.get(URL + "/timeline", params={"serial": serial}).json())
        assert (
            client.patch(URL, json={"serials": ["A", serial], "operator": "Lee", "workflow": "review"}).status_code
            == 409
        )
    assert not client.get(URL + "?workflow=review").json()


def test_observation_analytics(client: TestClient, store: ScanHistoryStore) -> None:
    store.record_scan(
        scan(drive("A", health_grade="F", fail_gates=["THERMAL", "X"]), drive("", health_grade="UNGRADED"), drive("C"))
    )
    store.record_scan(scan(drive("A", health_grade="F", deductions=[{"field": "SMART"}]), at="2026-11-11T12:00:00Z"))
    store.record_scan(scan(drive("A")), mock=True)
    stats = client.get(URL + "/analytics").json()
    assert stats["total"] == 4
    assert stats["failures"] == {"THERMAL": 1, "SMART": 1}
    assert stats["grades"] == {"A": 1, "F": 2, "UNGRADED": 1}
    assert stats["trend"] == [
        {"date": "2026-11-10", "total": 3, "failed": 1},
        {"date": "2026-11-11", "total": 1, "failed": 1},
    ]
    assert stats["models"][0] == {"model": "Model X", "vendor": "Example", "grade": "F", "total": 2}
    assert client.get(URL + "/analytics?mock=true").json()["total"] == 1


def test_export_safe_and_filtered(client: TestClient, store: ScanHistoryStore) -> None:
    store.record_scan(scan(drive("=formula"), drive("S")))
    assert client.patch(
        URL, json={"serials": ["=formula"], "operator": "T", "note": " @evil", "workflow": "intake"}
    ).is_success
    response = client.get(URL + "/export?workflow=intake")
    assert response.headers["content-type"].startswith("text/csv")
    (row,) = csv.DictReader(io.StringIO(response.text))
    assert row["serial"] == "'=formula"
    assert row["note"] == "'@evil"
    assert row["operator"] == "T"


def test_auth_protects_inventory_endpoints(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CDI_HEALTH_API_TOKEN", "unit-tests")
    for suffix in ("", "/export", "/analytics", "/timeline?serial=A"):
        assert client.get(URL + suffix).status_code == 401
        assert client.get(URL + suffix, headers={"X-API-Token": "unit-tests"}).status_code == 200
    assert client.patch(URL, json={"serials": ["A"], "operator": "T", "workflow": "review"}).status_code == 401


def test_retention_is_scoped_and_opt_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CDI_HEALTH_HISTORY_MAX_SCANS", raising=False)
    store = ScanHistoryStore(tmp_path)
    entries = [store.record_scan(scan(drive("A")), machine_id="one") for _ in range(5)]
    monkeypatch.setenv("CDI_HEALTH_HISTORY_MAX_SCANS", "-1")
    with pytest.raises(ValueError, match="HISTORY_MAX_SCANS"):
        ScanHistoryStore(tmp_path)
    monkeypatch.setenv("CDI_HEALTH_HISTORY_MAX_SCANS", "1")
    store = ScanHistoryStore(tmp_path)
    assert len(store.list_scans()) == 5
    fake = store.record_scan({**scan(drive("A")), "mock": True}, machine_id="one")
    other = store.record_scan(scan(drive("B")), machine_id="two")
    latest = store.record_scan(scan(drive("C")), machine_id="one")
    assert all(store.get_scan(entry["id"]) is None for entry in entries)
    assert {s["id"] for s in store.list_scans()} == {fake["id"], other["id"], latest["id"]}


def test_identity_never_crosses_models_or_modes(client: TestClient, store: ScanHistoryStore) -> None:
    first = store.record_scan(scan(drive("X")))
    client.app.state.runtime.users = {"test-token": ("actual", "technician")}
    client.headers["X-API-Token"] = "test-token"
    result = client.patch(URL, json={"serials": ["X"], "operator": "forged", "note": "private note", "asset_tag": "1"})
    assert result.json()[0]["operator"] == "actual"
    store.record_scan(
        {**scan(drive("X"), drive("Not Reported"), drive("A\x00B"), drive("unknown"), drive("redacted")), "mock": True}
    )
    (exported,) = csv.DictReader(io.StringIO(client.get(URL + "/export?mock=true").text))
    assert exported["serial"] == "X" and exported["note"] == ""
    assert exported["mock"] == "true"
    assert client.get(URL + "/analytics?mock=true").json()["total"] == 5
    store.record_scan(scan(drive("X", model_number="Other")))
    assert client.get(URL).json()[0]["note"] is None
    assert store.delete_scan(first["id"])
    (row,) = client.get(URL).json()
    assert row["model"] == "Other"
    assert row["asset_tag"] is None and row["note"] is None


def test_snapshot_retains_provenance(store: ScanHistoryStore) -> None:
    fields = {"thresholds_sha256": "a" * 64, "tool_version": "0.1"}
    entry = store.record_scan({**scan(drive("A")), **fields})
    saved = store.get_scan(entry["id"])
    assert all(saved[key] == value for key, value in fields.items())
