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


"""Optional named bearer tokens and a local audit trail for a multi-bench controller."""

from __future__ import annotations

import hmac
import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from fastapi import HTTPException, Request

from cdi_health.api.machines import utc_now_iso

USERS_ENV = "CDI_HEALTH_USERS_FILE"


def load_users() -> dict[str, tuple[str, str]]:
    filename = os.getenv(USERS_ENV)
    if filename is None:
        return {}
    path = Path(filename)
    if path.stat().st_mode & 0o077:
        raise ValueError("User file must be private (mode 0600)")
    data = json.loads(path.read_text())
    if not isinstance(data, dict) or not data:
        raise ValueError("Expected a nonempty user mapping")
    users = {}
    for name, record in data.items():
        token, role = record["token"], record["role"]
        if not re.fullmatch(r"[\w.@-]{1,80}", name) or role not in ("technician", "supervisor", "admin"):
            raise ValueError("Invalid operator or role")
        if not isinstance(token, str) or not re.fullmatch(r"[!-~]{32,256}", token) or token in users:
            raise ValueError("Each operator needs a distinct token of at least 32 printable ASCII characters")
        users[token] = (name, role)
    return users


def identify(request: Request, token: str | None) -> tuple[str, str] | None:
    for expected, user in request.app.state.runtime.users.items():
        if token and hmac.compare_digest(expected.encode(), token.encode()):
            return user
    return None


def authorize(request: Request, user: tuple[str, str]) -> None:
    name, role = user
    request.state.actor = name
    request.state.role = role
    route = request.scope["route"].path
    if role == "admin":
        return
    if request.method == "DELETE" or (route.startswith("/api/v1/machines") and request.method != "GET"):
        raise HTTPException(403, "Administrator access required")
    if role != "supervisor" and (
        route.endswith("/certificate") or route == "/api/v1/audit" or route.startswith("/api/v1/discover")
    ):
        raise HTTPException(403, "Supervisor access required")


class Audit:
    def __init__(self, directory: Path):
        self.path = directory / "audit.sqlite3"
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS actions (id INTEGER PRIMARY KEY, at TEXT, actor TEXT, method TEXT, route TEXT, target TEXT, status INTEGER)"
            )
        self.path.chmod(0o600)

    def append(self, request: Request, status: int) -> None:
        target = next(iter(request.path_params.values()), "") or getattr(request.state, "target", "")
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute(
                "INSERT INTO actions(at,actor,method,route,target,status) VALUES(?,?,?,?,?,?)",
                (
                    utc_now_iso(),
                    request.state.actor,
                    request.method,
                    request.scope["route"].path,
                    str(target)[:256],
                    status,
                ),
            )

    def recent(self, limit: int) -> list[dict]:
        with closing(sqlite3.connect(self.path)) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute("SELECT * FROM actions ORDER BY id DESC LIMIT ?", (limit,))]
