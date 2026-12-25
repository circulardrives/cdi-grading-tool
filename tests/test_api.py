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

"""FastAPI endpoint tests (mock data; no real hardware)."""

from __future__ import annotations

import os
import re
import socket
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cdi_health.cli import __version__ as PACKAGE_VERSION

REPO_ROOT = Path(__file__).resolve().parents[1]
MOCK_DATA_PATH = REPO_ROOT / "src" / "cdi_health" / "mock_data"
MOCK_NVME_FILE = MOCK_DATA_PATH / "nvme" / "SSDPEK1A118GA_healthy.json"


@pytest.fixture
def api_client(tmp_path: Path) -> TestClient:
    """API allows non-root in tests; default mock data enabled."""
    os.environ["CDI_HEALTH_API_ALLOW_NON_ROOT"] = "1"
    os.environ["CDI_HEALTH_API_MOCK_DATA"] = str(MOCK_DATA_PATH)
    os.environ["CDI_HEALTH_DATA_DIR"] = str(tmp_path / "api-data")
    os.environ.pop("CDI_HEALTH_API_TOKEN", None)
    os.environ.pop("CDI_HEALTH_API_BIND_HOST", None)

    from cdi_health.api.app import create_app

    return TestClient(create_app())


@pytest.fixture
def token_client(tmp_path: Path) -> TestClient:
    """API client with token auth enabled."""
    os.environ["CDI_HEALTH_API_ALLOW_NON_ROOT"] = "1"
    os.environ["CDI_HEALTH_API_MOCK_DATA"] = str(MOCK_DATA_PATH)
    os.environ["CDI_HEALTH_DATA_DIR"] = str(tmp_path / "api-data-token")
    os.environ["CDI_HEALTH_API_TOKEN"] = "test-token"
    os.environ.pop("CDI_HEALTH_API_BIND_HOST", None)

    from cdi_health.api.app import create_app

    return TestClient(create_app())


def test_api_health_ok(api_client: TestClient) -> None:
    response = api_client.get("/api/v1/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["version"] == PACKAGE_VERSION
    assert body["allow_non_root_mode"] is True
    assert "weasyprint_available" in body
    assert isinstance(body["weasyprint_available"], bool)
    # The bench's own name, which dashboards show instead of its IP.
    assert body["hostname"] == socket.gethostname().strip()


def test_api_scan_mock_data(api_client: TestClient) -> None:
    response = api_client.post(
        "/api/v1/scan",
        json={"mock_data": "src/cdi_health/mock_data"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["summary"]["total"] > 0
    device = body["devices"][0]
    assert "health_score" in device
    assert "health_grade" in device
    assert "report_category" in device
    assert device["report_category"] in {
        "SATA HDD",
        "SAS HDD",
        "SATA SSD",
        "SAS SSD",
        "NVMe SSD",
        "Other",
    }


def test_api_devices_uses_default_mock_when_cache_empty(api_client: TestClient) -> None:
    response = api_client.get("/api/v1/devices")
    assert response.status_code == 200
    body = response.json()
    assert body["summary"]["total"] > 0


def test_api_devices_returns_cached_scan(api_client: TestClient) -> None:
    first = api_client.post(
        "/api/v1/scan",
        json={"mock_data": str(MOCK_DATA_PATH), "ignore_nvme": True},
    )
    assert first.status_code == 200
    first_body = first.json()

    cached = api_client.get("/api/v1/devices")
    assert cached.status_code == 200
    cached_body = cached.json()
    assert cached_body["scanned_at"] == first_body["scanned_at"]
    assert cached_body["summary"] == first_body["summary"]

    refreshed = api_client.get("/api/v1/devices?refresh=true")
    assert refreshed.status_code == 200
    refreshed_body = refreshed.json()

    full_scan = api_client.post(
        "/api/v1/scan",
        json={"mock_data": str(MOCK_DATA_PATH)},
    )
    assert full_scan.status_code == 200
    assert refreshed_body["summary"]["total"] == full_scan.json()["summary"]["total"]


def test_api_scan_device_filter_nvme_alias(api_client: TestClient) -> None:
    response = api_client.post(
        "/api/v1/scan",
        json={
            "mock_file": str(MOCK_NVME_FILE),
            "device": "/dev/nvme1n1",
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["summary"]["total"] == 1
    assert body["devices"][0]["dut"] == "/dev/nvme1"


def test_api_report_html(api_client: TestClient) -> None:
    response = api_client.post(
        "/api/v1/reports",
        json={
            "format": "html",
            "mock_data": str(MOCK_DATA_PATH),
            "output_file": "report.html",
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["format"] == "html"
    assert body["devices_count"] > 0
    assert Path(body["output_file"]).is_file()
    assert body["filename"] == "report.html"
    assert "reports" in Path(body["output_file"]).parts


def test_api_report_download(api_client: TestClient) -> None:
    generated = api_client.post(
        "/api/v1/reports",
        json={
            "format": "html",
            "mock_data": str(MOCK_DATA_PATH),
            "output_file": "cdi-report-test.html",
        },
    )
    assert generated.status_code == 200
    filename = generated.json()["filename"]

    inline = api_client.get(f"/api/v1/reports/{filename}")
    assert inline.status_code == 200
    assert "text/html" in inline.headers["content-type"]
    assert b"<!DOCTYPE html>" in inline.content or b"<html" in inline.content.lower()

    attachment = api_client.get(f"/api/v1/reports/{filename}?download=true")
    assert attachment.status_code == 200
    assert "attachment" in attachment.headers["content-disposition"]


def test_api_report_download_rejects_unsafe_filename(api_client: TestClient) -> None:
    response = api_client.get("/api/v1/reports/../secrets.txt")
    assert response.status_code == 404

    invalid = api_client.get("/api/v1/reports/not-a-report.exe")
    assert invalid.status_code == 400


def test_api_report_rejects_path_outside_reports_dir(api_client: TestClient, tmp_path: Path) -> None:
    outside = tmp_path / "escape.html"
    response = api_client.post(
        "/api/v1/reports",
        json={
            "format": "html",
            "mock_data": str(MOCK_DATA_PATH),
            "output_file": str(outside),
        },
    )
    assert response.status_code == 400
    assert "reports" in response.json()["detail"].lower()
    assert not outside.exists()


def test_api_report_download_requires_token(token_client: TestClient) -> None:
    generated = token_client.post(
        "/api/v1/reports",
        json={
            "format": "html",
            "mock_data": str(MOCK_DATA_PATH),
            "output_file": "cdi-report-token.html",
        },
        headers={"X-API-Token": "test-token"},
    )
    assert generated.status_code == 200
    filename = generated.json()["filename"]

    denied = token_client.get(f"/api/v1/reports/{filename}")
    assert denied.status_code == 401

    allowed = token_client.get(
        f"/api/v1/reports/{filename}",
        headers={"X-API-Token": "test-token"},
    )
    assert allowed.status_code == 200


def test_api_report_csv(api_client: TestClient) -> None:
    response = api_client.post(
        "/api/v1/reports",
        json={
            "format": "csv",
            "mock_data": str(MOCK_DATA_PATH),
            "output_file": "report.csv",
        },
    )
    assert response.status_code == 200
    assert Path(response.json()["output_file"]).is_file()


def test_api_token_required(token_client: TestClient) -> None:
    denied = token_client.post("/api/v1/scan", json={})
    assert denied.status_code == 401

    allowed = token_client.post(
        "/api/v1/scan",
        json={},
        headers={"X-API-Token": "test-token"},
    )
    assert allowed.status_code == 200


def test_api_health_loopback_full_with_token(
    token_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Loopback clients get full health detail even without a token header."""
    from cdi_health.api import app as app_module

    monkeypatch.setattr(app_module, "client_is_loopback", lambda _request: True)

    response = token_client.get("/api/v1/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["version"] == PACKAGE_VERSION
    assert body["api_token_enabled"] is True
    assert "missing_required_tools" in body


def test_api_health_minimal_when_unauthenticated_non_loopback(
    token_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cdi_health.api import app as app_module

    monkeypatch.setattr(app_module, "client_is_loopback", lambda _request: False)
    monkeypatch.setattr(app_module.socket, "gethostname", lambda: "bench-01")

    response = token_client.get("/api/v1/health")
    assert response.status_code == 200
    body = response.json()
    # auth_mode tells discovering clients a token is needed and the hostname
    # (not sensitive) names the bench, without leaking anything else. The
    # random instance_id lets a dashboard recognise itself among benches.
    assert re.fullmatch(r"[0-9a-f]{32}", body.pop("instance_id"))
    assert body == {
        "status": "ok",
        "version": PACKAGE_VERSION,
        "auth_mode": "token",
        "hostname": "bench-01",
    }


def test_api_health_full_with_valid_token_non_loopback(
    token_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cdi_health.api import app as app_module

    monkeypatch.setattr(app_module, "client_is_loopback", lambda _request: False)

    response = token_client.get("/api/v1/health", headers={"X-API-Token": "test-token"})
    assert response.status_code == 200
    body = response.json()
    assert body["api_token_enabled"] is True
    assert "missing_required_tools" in body


def test_non_loopback_bind_requires_token() -> None:
    from cdi_health.api.security import assert_token_required_for_bind

    os.environ.pop("CDI_HEALTH_API_TOKEN", None)
    with pytest.raises(RuntimeError, match="CDI_HEALTH_API_TOKEN"):
        assert_token_required_for_bind("0.0.0.0")

    assert_token_required_for_bind("127.0.0.1")

    os.environ["CDI_HEALTH_API_TOKEN"] = "lab-token"
    try:
        assert_token_required_for_bind("0.0.0.0")
    finally:
        os.environ.pop("CDI_HEALTH_API_TOKEN", None)


def test_api_rejects_nvme_device_injection(api_client: TestClient) -> None:
    injected = "/dev/nvme0 --self-test-code=2 /dev/nvme1"
    response = api_client.post(
        "/api/v1/selftests",
        json={"device": injected, "wait": False},
    )
    assert response.status_code == 422

    abort = api_client.post(
        "/api/v1/selftests/abort",
        json={"device": injected},
    )
    assert abort.status_code == 422

    status = api_client.get("/api/v1/selftests/status", params={"device": injected})
    assert status.status_code == 400


def test_api_rejects_path_traversal_in_scan(api_client: TestClient) -> None:
    response = api_client.post(
        "/api/v1/scan",
        json={"mock_data": "../../etc/passwd"},
    )
    assert response.status_code == 422


def test_api_selftest_job_lifecycle(live_api_client: TestClient) -> None:
    api_client = live_api_client
    status = api_client.get("/api/v1/selftests/status")
    assert status.status_code == 200
    assert "devices" in status.json()

    started = api_client.post(
        "/api/v1/selftests",
        json={"test_type": "short", "wait": False},
    )
    assert started.status_code == 200
    job_id = started.json()["job_id"]

    completed = None
    for _ in range(20):
        job = api_client.get(f"/api/v1/jobs/{job_id}")
        assert job.status_code == 200
        payload = job.json()
        if payload["status"] in {"completed", "failed"}:
            completed = payload
            break
        time.sleep(0.05)

    assert completed is not None
    assert completed["status"] == "completed"
    assert completed["result"] is not None

    jobs = api_client.get("/api/v1/jobs")
    assert jobs.status_code == 200
    assert any(job["job_id"] == job_id for job in jobs.json())


def test_api_selftest_status_includes_result_details(live_api_client: TestClient) -> None:
    api_client = live_api_client
    response = api_client.get("/api/v1/selftests/status")
    assert response.status_code == 200
    body = response.json()
    assert "devices" in body
    assert isinstance(body["devices"], list)

    for device in body["devices"]:
        assert "recent_results" in device
        assert "logs_message" in device
        assert isinstance(device["recent_results"], list)
        if not device.get("supported", True):
            continue
        assert "latest_result" in device
        if device.get("latest_result"):
            assert "result_code" in device["latest_result"]
            assert "result" in device["latest_result"]
            assert "test_type" in device["latest_result"]


def test_api_selftest_abort_requires_whole_disk(api_client: TestClient) -> None:
    response = api_client.post(
        "/api/v1/selftests/abort",
        json={"device": "/dev/sda1"},
    )
    assert response.status_code == 422


def test_api_machines_crud(api_client: TestClient) -> None:
    created = api_client.post(
        "/api/v1/machines",
        json={
            "name": "Lab Rack A",
            "hostname": "grading-01.local",
            "address": "10.0.0.12:8844",
            "location": "Row 3",
            "notes": "8-bay NVMe",
        },
    )
    assert created.status_code == 200
    body = created.json()
    machine_id = body["id"]
    assert body["name"] == "Lab Rack A"
    assert body["hostname"] == "grading-01.local"
    assert body["status"] == "unknown"
    assert body["last_scan_at"] is None

    listed = api_client.get("/api/v1/machines")
    assert listed.status_code == 200
    assert len(listed.json()) == 1

    detail = api_client.get(f"/api/v1/machines/{machine_id}")
    assert detail.status_code == 200
    assert detail.json()["address"] == "10.0.0.12:8844"

    updated = api_client.patch(
        f"/api/v1/machines/{machine_id}",
        json={"location": "Row 4", "status": "reachable"},
    )
    assert updated.status_code == 200
    assert updated.json()["location"] == "Row 4"
    assert updated.json()["status"] == "reachable"

    deleted = api_client.delete(f"/api/v1/machines/{machine_id}")
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] is True

    missing = api_client.get(f"/api/v1/machines/{machine_id}")
    assert missing.status_code == 404


def test_api_machines_and_jobs_pagination(live_api_client: TestClient) -> None:
    api_client = live_api_client
    for index in range(3):
        created = api_client.post(
            "/api/v1/machines",
            json={"name": f"Host {index}", "hostname": f"host-{index}"},
        )
        assert created.status_code == 200

    page = api_client.get("/api/v1/machines?limit=2&offset=0")
    assert page.status_code == 200
    assert len(page.json()) == 2

    page2 = api_client.get("/api/v1/machines?limit=2&offset=2")
    assert page2.status_code == 200
    assert len(page2.json()) == 1

    started = api_client.post("/api/v1/selftests", json={"wait": False})
    assert started.status_code == 200
    jobs = api_client.get("/api/v1/jobs?limit=1&offset=0")
    assert jobs.status_code == 200
    assert len(jobs.json()) == 1


def test_api_scan_associates_with_machine(api_client: TestClient) -> None:
    created = api_client.post(
        "/api/v1/machines",
        json={"name": "Bench Host", "hostname": "bench-01"},
    )
    machine_id = created.json()["id"]

    scan = api_client.post(
        "/api/v1/scan",
        json={"mock_data": str(MOCK_DATA_PATH), "machine_id": machine_id},
    )
    assert scan.status_code == 200
    scan_body = scan.json()
    assert scan_body["summary"]["total"] > 0

    machine = api_client.get(f"/api/v1/machines/{machine_id}")
    assert machine.status_code == 200
    machine_body = machine.json()
    assert machine_body["last_scan_status"] == "success"
    assert machine_body["last_scan_summary"]["total"] == scan_body["summary"]["total"]
    assert machine_body["status"] == "reachable"

    cached = api_client.get(f"/api/v1/devices?machine_id={machine_id}")
    assert cached.status_code == 200
    assert cached.json()["scanned_at"] == scan_body["scanned_at"]

    missing = api_client.get("/api/v1/devices?machine_id=not-a-host")
    assert missing.status_code == 404


def test_api_scan_unknown_machine_returns_404(api_client: TestClient) -> None:
    response = api_client.post(
        "/api/v1/scan",
        json={"machine_id": "missing-host-id"},
    )
    assert response.status_code == 404


def test_api_scan_history_persists_and_lists(api_client: TestClient) -> None:
    empty = api_client.get("/api/v1/history")
    assert empty.status_code == 200
    assert empty.json() == []

    fake_scan = {
        "scanned_at": "2026-07-19T15:00:00+00:00",
        "summary": {"total": 2, "healthy": 1, "warning": 1, "failed": 0},
        "devices": [
            {"serial_number": "AAA", "health_grade": "A", "health_score": 95},
            {"serial_number": "BBB", "health_grade": "C", "health_score": 55},
        ],
    }

    from unittest.mock import patch

    with patch("cdi_health.api.app.run_scan", return_value=fake_scan):
        scan = api_client.post("/api/v1/scan", json={})
    assert scan.status_code == 200
    scan_body = scan.json()
    assert scan_body["summary"]["total"] == 2

    listed = api_client.get("/api/v1/history")
    assert listed.status_code == 200
    entries = listed.json()
    assert len(entries) == 1
    entry = entries[0]
    assert entry["device_count"] == 2
    assert entry["summary"]["total"] == 2
    assert entry["grades"] == {"A": 1, "C": 1}
    assert "devices" not in entry

    detail = api_client.get(f"/api/v1/history/{entry['id']}")
    assert detail.status_code == 200
    detail_body = detail.json()
    assert detail_body["id"] == entry["id"]
    assert len(detail_body["devices"]) == 2

    history_dir = Path(os.environ["CDI_HEALTH_DATA_DIR"]) / "scan-history"
    assert history_dir.is_dir()
    assert (history_dir / "history.sqlite3").is_file()

    deleted = api_client.delete(f"/api/v1/history/{entry['id']}")
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True, "id": entry["id"]}
    assert api_client.get(f"/api/v1/history/{entry['id']}").status_code == 404
    assert api_client.get("/api/v1/history").json() == []


def test_api_history_clear_all(api_client: TestClient) -> None:
    fake_scan = {
        "scanned_at": "2026-07-19T16:00:00+00:00",
        "summary": {"total": 1, "healthy": 1, "warning": 0, "failed": 0},
        "devices": [{"serial_number": "CCC", "health_grade": "A", "health_score": 100}],
    }
    from unittest.mock import patch

    with patch("cdi_health.api.app.run_scan", return_value=fake_scan):
        assert api_client.post("/api/v1/scan", json={}).status_code == 200
        assert api_client.post("/api/v1/scan", json={}).status_code == 200

    listed = api_client.get("/api/v1/history")
    assert listed.status_code == 200
    assert len(listed.json()) == 2

    cleared = api_client.delete("/api/v1/history")
    assert cleared.status_code == 200
    assert cleared.json()["deleted"] == 2
    assert api_client.get("/api/v1/history").json() == []


def test_api_history_missing_and_invalid_ids(api_client: TestClient) -> None:
    missing = api_client.get("/api/v1/history/20260101-000000-deadbeef")
    assert missing.status_code == 404

    invalid = api_client.get("/api/v1/history/../etc/passwd")
    assert invalid.status_code == 404

    delete_missing = api_client.delete("/api/v1/history/20260101-000000-deadbeef")
    assert delete_missing.status_code == 404


def test_api_history_requires_token(token_client: TestClient) -> None:
    denied = token_client.get("/api/v1/history")
    assert denied.status_code == 401

    allowed = token_client.get(
        "/api/v1/history",
        headers={"X-API-Token": "test-token"},
    )
    assert allowed.status_code == 200


def test_api_machines_require_token(token_client: TestClient) -> None:
    denied = token_client.get("/api/v1/machines")
    assert denied.status_code == 401

    allowed = token_client.get(
        "/api/v1/machines",
        headers={"X-API-Token": "test-token"},
    )
    assert allowed.status_code == 200


def test_discovery_rejects_oversized_subnet(api_client: TestClient) -> None:
    response = api_client.post(
        "/api/v1/discover",
        json={"subnet": "10.0.0.0/8"},
    )
    assert response.status_code == 400
    assert "too large" in response.json()["detail"].lower()


def test_discovery_requires_token(token_client: TestClient) -> None:
    denied = token_client.post("/api/v1/discover", json={"subnet": "192.168.0.0/24"})
    assert denied.status_code == 401

    allowed = token_client.post(
        "/api/v1/discover",
        json={"subnet": "192.168.0.0/24"},
        headers={"X-API-Token": "test-token"},
    )
    assert allowed.status_code in {200, 400}


def test_discovery_get_returns_cached_only(api_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from cdi_health.api import discovery

    empty = api_client.get("/api/v1/discover")
    assert empty.status_code == 404

    monkeypatch.setattr(discovery, "resolve_subnets", lambda subnet, subnets: ["192.168.9.0/30"])
    monkeypatch.setattr(discovery, "is_port_open", lambda ip, port, timeout_seconds: False)

    scanned = api_client.post(
        "/api/v1/discover",
        json={"subnet": "192.168.9.0/30", "timeout_seconds": 0.5},
    )
    assert scanned.status_code == 200

    cached = api_client.get("/api/v1/discover")
    assert cached.status_code == 200
    assert cached.json()["scanned_subnets"] == scanned.json()["scanned_subnets"]


def test_discovery_finds_mocked_api(api_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from cdi_health.api import discovery

    def fake_is_port_open(ip: str, port: int, timeout_seconds: float) -> bool:
        return ip == "192.168.0.1" and port == 8844

    def fake_probe_cdi_health(
        ip: str,
        port: int,
        *,
        probe_token: str | None,
        timeout_seconds: float,
    ) -> dict:
        if ip == "192.168.0.1":
            return {"status": "ok", "is_root": True, "api_token_enabled": False}
        return None

    monkeypatch.setattr(discovery, "is_port_open", fake_is_port_open)
    monkeypatch.setattr(discovery, "probe_cdi_health", fake_probe_cdi_health)
    monkeypatch.setattr(discovery, "reverse_hostname", lambda ip: "grading-01.local")

    response = api_client.post(
        "/api/v1/discover",
        json={"subnet": "192.168.0.0/30", "timeout_seconds": 0.5},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["scanned_subnets"] == ["192.168.0.0/30"]
    assert body["found"]
    host = body["found"][0]
    assert host["address"] == "192.168.0.1:8844"
    assert host["hostname"] == "grading-01.local"
    assert host["cdi_api"] is True
    assert host["already_registered"] is False


def test_discovery_marks_registered_hosts(api_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from cdi_health.api import discovery

    created = api_client.post(
        "/api/v1/machines",
        json={
            "name": "Existing Host",
            "hostname": "192.168.1.1",
            "address": "192.168.1.1:8844",
        },
    )
    assert created.status_code == 200

    monkeypatch.setattr(
        discovery,
        "is_port_open",
        lambda ip, port, timeout_seconds: ip == "192.168.1.1",
    )
    monkeypatch.setattr(
        discovery,
        "probe_cdi_health",
        lambda ip, port, *, probe_token, timeout_seconds: {"status": "ok", "is_root": True},
    )

    response = api_client.post(
        "/api/v1/discover",
        json={"subnet": "192.168.1.0/30", "timeout_seconds": 0.5},
    )
    assert response.status_code == 200
    matches = [item for item in response.json()["found"] if item["ip"] == "192.168.1.1"]
    assert matches
    assert matches[0]["already_registered"] is True


def test_discovery_rate_limited(api_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from cdi_health.api import discovery

    monkeypatch.setattr(discovery, "resolve_subnets", lambda subnet, subnets: ["192.168.2.0/30"])
    monkeypatch.setattr(discovery, "parse_subnet", discovery.parse_subnet)
    monkeypatch.setattr(discovery, "is_port_open", lambda ip, port, timeout_seconds: False)

    first = api_client.post(
        "/api/v1/discover",
        json={"subnet": "192.168.2.0/30", "timeout_seconds": 0.5},
    )
    assert first.status_code == 200

    second = api_client.post(
        "/api/v1/discover",
        json={"subnet": "192.168.2.0/30", "timeout_seconds": 0.5},
    )
    assert second.status_code == 429


CONTAINER_DETAIL = (
    "This dashboard runs in Docker, so it can't see your network on its own. "
    "Enter your network, for example 192.168.0.0/24."
)


def test_discovery_in_container_without_subnet_asks_for_network(
    api_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cdi_health.api import app as app_module
    from cdi_health.api import discovery

    monkeypatch.setattr(app_module, "running_in_container", lambda: True)
    monkeypatch.setattr(discovery, "is_port_open", lambda ip, port, timeout_seconds: False)

    for body in ({}, {"subnet": "  "}, {"subnets": ["", " "]}):
        response = api_client.post("/api/v1/discover", json={**body, "timeout_seconds": 0.5})
        assert response.status_code == 400
        assert response.json()["detail"] == CONTAINER_DETAIL

    # Not rate limited by the refusals: a named network works straight away.
    response = api_client.post("/api/v1/discover", json={"subnet": "192.168.0.0/30", "timeout_seconds": 0.5})
    assert response.status_code == 200

    assert api_client.get("/api/v1/health").json()["running_in_container"] is True


def test_discovery_outside_container_uses_local_subnet(api_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from cdi_health.api import app as app_module
    from cdi_health.api import discovery

    monkeypatch.setattr(app_module, "running_in_container", lambda: False)
    monkeypatch.setattr(discovery, "derive_local_subnets", lambda prefix_len=24: ["192.168.7.0/30"])
    monkeypatch.setattr(discovery, "is_port_open", lambda ip, port, timeout_seconds: False)

    response = api_client.post("/api/v1/discover", json={"timeout_seconds": 0.5})
    assert response.status_code == 200
    assert response.json()["scanned_subnets"] == ["192.168.7.0/30"]
    assert api_client.get("/api/v1/health").json()["running_in_container"] is False


def test_running_in_container_detection(tmp_path: Path) -> None:
    from cdi_health.api.discovery import running_in_container

    assert running_in_container(str(tmp_path)) is False

    (tmp_path / "proc" / "1").mkdir(parents=True)
    (tmp_path / "proc" / "1" / "cgroup").write_text("0::/init.scope\n")
    assert running_in_container(str(tmp_path)) is False
    (tmp_path / "proc" / "1" / "cgroup").write_text("12:pids:/docker/0123abcd\n")
    assert running_in_container(str(tmp_path)) is True

    docker_root = tmp_path / "docker-root"
    docker_root.mkdir()
    (docker_root / ".dockerenv").touch()
    assert running_in_container(str(docker_root)) is True


def test_discovery_unit_helpers() -> None:
    from cdi_health.api.discovery import (
        is_already_registered,
        iter_host_addresses,
        parse_subnet,
    )

    network = parse_subnet("192.168.0.0/30")
    hosts = iter_host_addresses(network)
    assert "192.168.0.1" in hosts
    assert "192.168.0.2" in hosts

    machines = [{"address": "192.168.0.5:8844", "hostname": "rack-a"}]
    assert is_already_registered("192.168.0.5", 8844, machines) is True
    assert is_already_registered("192.168.0.6", 8844, machines) is False


def test_job_store_eviction() -> None:
    from datetime import timedelta

    from cdi_health.api.jobs import JobStore, utc_now

    store = JobStore(ttl_seconds=1, max_jobs=2)
    first = store.create("selftest", {})
    second = store.create("selftest", {})
    store.complete(first.job_id, {"ok": True})
    store.complete(second.job_id, {"ok": True})

    # Force TTL expiry
    with store._lock:
        store._jobs[first.job_id].completed_at = utc_now() - timedelta(seconds=10)
        store._evict_locked()

    assert store.get(first.job_id) is None
    assert store.get(second.job_id) is not None

    third = store.create("selftest", {})
    store.complete(third.job_id, {"ok": True})
    fourth = store.create("selftest", {})
    store.complete(fourth.job_id, {"ok": True})
    # max_jobs=2 should keep the newest terminal jobs
    listed = store.list()
    assert len(listed) <= 2


@pytest.mark.parametrize("target", [None, "remote"])
def test_mock_api_does_not_touch_local_or_forwarded_selftests(api_client, target, monkeypatch):
    from cdi_health.api import services

    def forbidden(*args, **kwargs):
        pytest.fail("Mock server attempted device discovery")

    monkeypatch.setattr(services, "_supported_nvme_targets", forbidden)
    params = {"machine_id": target} if target else {}
    assert api_client.post("/api/v1/selftests", json=params).status_code == 403
    assert api_client.post("/api/v1/selftests/abort", json={**params, "device": "/dev/nvme0"}).status_code == 403
    assert api_client.get("/api/v1/selftests/status", params=params).status_code == 403
