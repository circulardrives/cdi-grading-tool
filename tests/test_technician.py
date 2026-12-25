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


from __future__ import annotations

import asyncio
import hmac
import json
import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from pydantic import ValidationError

from cdi_health import cli
from cdi_health.api import services
from cdi_health.api.app import create_app
from cdi_health.api.events import Events, monitor_disks, post_signed
from cdi_health.api.schemas import SelfTestStartRequest
from cdi_health.classes.exceptions import CommandException
from cdi_health.classes.smart_selftest import SmartSelfTest, decode_smart_log


@pytest.mark.parametrize(("policy", "rc"), [(None, 0), ("any", 2), ("F", 2), ("ungraded", 3)])
def test_scan_exit_policy_preserves_output(policy, rc, capsys, monkeypatch):
    devs = [{"security_locked": True, "final_grade": "F"}, {"final_grade": "F"}]
    monkeypatch.setattr(cli, "scan_devices_mock", lambda *a, **k: devs)
    monkeypatch.setattr(cli, "get_formatter", lambda *a, **k: SimpleNamespace(format=json.dumps))
    args = cli.create_parser().parse_args(
        ["scan", "--mock-data", "sample", "-o", "json"] + (["--fail-on", policy] if policy else [])
    )
    assert cli.cmd_scan(args) == rc
    assert json.loads(capsys.readouterr().out) == devs
    assert cli.scan_exit_code(devs[:1], "F") == 0
    assert cli.scan_exit_code(devs[:1], "any") == 3
    assert cli.scan_exit_code([{"final_grade": "A"}], "any") == 0


def ata(status=0, execution=0):
    return {
        "ata_smart_data": {"self_test": {"status": {"value": execution, "remaining_percent": 80}}},
        "ata_smart_self_test_log": {
            "standard": {"table": [{"type": {"value": 1}, "status": {"value": status}, "lifetime_hours": 5}]}
        },
    }


@pytest.mark.parametrize(("raw", "result"), [(0, 0), (16, 1), (32, 1), (112, 7), (144, None)])
def test_ata_results(raw, result):
    status = decode_smart_log(ata(raw, 248))
    assert status["in_progress"] and status["percent"] == 20
    assert status["entries"][0]["result"] == result


def test_sas_result_and_active():
    data = {
        "scsi_self_test_0": {"code": {"value": 2}, "result": {"value": 15}},
        "scsi_self_test_1": {"code": {"value": 5}, "result": {"value": 7}, "power_on_time": {"hours": 416}},
    }
    status = decode_smart_log(data)
    assert status["in_progress"]
    assert status["entries"][0]["power_on_hours"] == 416
    assert status["entries"][0]["result"] == 7


@pytest.mark.parametrize("path", ["/dev/sda1", "/dev/sda;id", "/dev/../sda", "/dev/sg1", "/dev/sda\n"])
def test_smart_refuses_unsafe_targets(path):
    with pytest.raises(ValidationError):
        SelfTestStartRequest(device=path)
    with pytest.raises(ValueError):
        SmartSelfTest(path)


def test_smart_start_abort_and_no_implicit_batch(monkeypatch):
    commands = []

    def execute(cmd):
        commands.append(cmd.command)
        cmd.output = json.dumps(ata()).encode()
        cmd.return_code = 64

    monkeypatch.setattr("cdi_health.classes.smart_selftest.Command.run", execute)
    monkeypatch.setattr(services, "_supported_nvme_targets", lambda device: [])
    monkeypatch.setattr(SmartSelfTest, "discover", lambda: ["/dev/sdb"])
    assert not services.run_selftest_start(SelfTestStartRequest())["devices"]
    assert not commands
    rows = services.get_selftest_status()["devices"]
    assert rows[0]["device"] == "/dev/sdb" and rows[0]["passed"]
    start = services.run_selftest_start(SelfTestStartRequest(device="/dev/sdb", test_type="extended"))
    assert start["summary"]["started"] == 1
    assert services.abort_selftest("/dev/sdb")["aborted"]
    assert any("-t long /dev/sdb" in cmd for cmd in commands)
    assert commands[-1].endswith("-X /dev/sdb")
    args = cli.create_parser().parse_args(["selftest", "--device", "/dev/sdb", "--wait"])
    with patch("time.sleep"):
        assert cli.cmd_selftest(args) == 1  # unchanged success is historical
    assert any("-t short /dev/sdb" in cmd for cmd in commands)
    monkeypatch.setattr(SmartSelfTest, "_read", lambda _: ata(execution=248))
    with pytest.raises(CommandException):
        SmartSelfTest("/dev/sdb").execute_short()


def header(name):
    return {"X-API-Token": name * 32}


@pytest.fixture
def station(tmp_path, monkeypatch):
    users = tmp_path / "users.json"
    users.write_text(
        json.dumps(
            {
                name: {"token": name * 32, "role": role}
                for name, role in [("t", "technician"), ("s", "supervisor"), ("a", "admin")]
            }
        )
    )
    users.chmod(0o600)
    monkeypatch.setenv("CDI_HEALTH_USERS_FILE", str(users))
    monkeypatch.setenv("CDI_HEALTH_DATA_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("CDI_HEALTH_API_ALLOW_NON_ROOT", "1")
    monkeypatch.setenv("CDI_HEALTH_API_TOKEN", "oldtoken")
    monkeypatch.delenv("CDI_HEALTH_API_NO_AUTH", raising=False)
    monkeypatch.delenv("CDI_HEALTH_API_MOCK_DATA", raising=False)
    monkeypatch.delenv("CDI_HEALTH_HOTPLUG", raising=False)
    monkeypatch.delenv("CDI_HEALTH_WEBHOOK_URL", raising=False)
    with TestClient(create_app()) as client:
        yield client


def test_roles_and_audit(station):
    url = "/api/v1/history"
    assert station.get(url, headers={"X-API-Token": "oldtoken"}).status_code == 401
    assert station.get(url, headers=header("t")).status_code == 200
    assert station.delete(url, headers=header("s")).status_code == 403
    assert station.delete(url, headers=header("a")).status_code == 200
    assert station.get("/api/v1/audit", headers=header("t")).status_code == 403
    audit = station.get("/api/v1/audit", headers=header("s")).json()
    assert [(item["actor"], item["status"]) for item in audit] == [("a", 200), ("s", 403)]
    assert "aaa" not in json.dumps(audit)


def test_signing_and_verification(tmp_path, monkeypatch, station):
    key = Ed25519PrivateKey.generate()
    private = tmp_path / "private.pem"
    public = tmp_path / "public.pem"
    private.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    private.chmod(0o600)
    public.write_bytes(
        key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    )
    monkeypatch.setenv("CDI_HEALTH_SIGNING_KEY", str(private))
    runtime = station.app.state.runtime
    with patch.object(services, "_collect_devices", return_value=[]):
        response = station.post("/api/v1/scan", json={}, headers=header("t"))
    assert response.status_code == 200
    entry = runtime.history_store.list_scans()[0]
    url = f"/api/v1/history/{entry['id']}/certificate"
    assert station.get(url, headers=header("t")).status_code == 403
    doc = station.get(url, headers=header("s"))
    assert doc.status_code == 200, doc.text
    cert = tmp_path / "cert.json"
    cert.write_bytes(doc.content)
    monkeypatch.setattr(sys, "argv", ["cdi-health", "verify", str(cert), "--public-key", str(public)])
    assert cli.main() == 0
    cert.write_bytes(doc.content.replace(b'"issued_by":"s"', b'"issued_by":"a"'))
    assert cli.main() == 1
    demo = runtime.history_store.record_scan(response.json(), mock=True)
    assert station.get(f"/api/v1/history/{demo['id']}/certificate", headers=header("s")).status_code == 409
    private.chmod(0o644)
    assert station.get(url, headers=header("s")).status_code == 503


def test_live_events_and_signed_webhook(monkeypatch):
    monkeypatch.setenv("CDI_HEALTH_WEBHOOK_URL", "https://example.invalid/events")
    monkeypatch.setenv("CDI_HEALTH_WEBHOOK_SECRET", "s" * 32)
    events = Events()
    events.recorded({"id": "m", "mock": True, "devices": [{"serial_number": "demo"}]})
    assert events.pending.empty()

    async def read():
        stream = events.stream()
        await anext(stream)
        events.recorded({"id": "live", "devices": [{"serial_number": "serial", "final_grade": "B", "raw": "excluded"}]})
        message = await anext(stream)
        assert "event: scan" in message and "live" in message
        await stream.aclose()

    asyncio.run(read())
    assert json.loads(events.pending.get_nowait())["event"] == "scan.completed"
    body = events.pending.get_nowait()
    assert b"drive.graded" in body and b"excluded" not in body
    with patch("urllib.request.build_opener") as opener:
        opener.return_value.open.return_value.__enter__.return_value.status = 200
        post_signed(events.url, events.secret, body)
        request = opener.return_value.open.call_args.args[0]
        assert request.get_header("X-cdi-signature") == "sha256=" + hmac.digest(events.secret, body, "sha256").hex()
    monkeypatch.setenv("CDI_HEALTH_WEBHOOK_URL", "http://example.invalid/events")
    with pytest.raises(ValueError):
        Events()


def test_udev_coalesces_disks_ignores_partitions_and_retries_busy(monkeypatch):
    stop = threading.Event()
    monitor = Mock()
    events = Mock()
    refresh = Mock(side_effect=[False, True])
    actions = iter([("add", "sda1"), ("add", "sda"), ("remove", "sdb"), None, None, None])

    def poll(timeout):
        value = next(actions, "stop")
        if value == "stop":
            stop.set()
            return None
        return SimpleNamespace(action=value[0], sys_name=value[1]) if value else None

    monitor.poll = poll
    with patch("cdi_health.api.events.time.monotonic", side_effect=iter(range(20))):
        monitor_disks(monitor, stop, refresh, events)
    assert refresh.call_count == 2
    events.publish.assert_called_once_with("removed", {"device": "/dev/sdb"})
