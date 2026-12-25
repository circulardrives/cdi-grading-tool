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


"""Bounded live notifications, signed exports and opt-in Linux disk monitoring."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import queue
import re
import threading
import time
import urllib.request
from collections import deque
from collections.abc import Callable
from contextlib import contextmanager
from urllib.parse import urlsplit
from uuid import uuid4

from cdi_health.api.machines import utc_now_iso

logger = logging.getLogger(__name__)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def post_signed(url: str, secret: bytes, body: bytes) -> None:
    digest = hmac.digest(secret, body, "sha256").hex()
    request = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json", "X-CDI-Signature": "sha256=" + digest}
    )
    with urllib.request.build_opener(_NoRedirect).open(request, timeout=5) as response:
        if not 200 <= response.status < 300:
            raise ValueError("Webhook refused")


class Events:
    """Never block a hardware scan on a remote receiver or slow browser."""

    def __init__(self):
        self.url = os.getenv("CDI_HEALTH_WEBHOOK_URL")
        self.secret = os.getenv("CDI_HEALTH_WEBHOOK_SECRET", "").encode()
        if self.url:
            url = urlsplit(self.url)
            if url.scheme != "https" or not url.hostname or url.username is not None or len(self.secret) < 32:
                raise ValueError("Webhook requires HTTPS and a secret of at least 32 bytes")
        self.pending: queue.Queue[bytes] = queue.Queue(maxsize=512)
        self.recent: deque[tuple[int, str, str]] = deque(maxlen=256)
        self.lock = threading.Lock()
        self.seq = 0

    def publish(self, event: str, data: dict) -> None:
        if event in ("scan.completed", "removed", "scan.started", "disposition.changed"):
            name = "scan" if event == "scan.completed" else event
            with self.lock:
                self.seq += 1
                self.recent.append((self.seq, name, json.dumps(data)))
        if self.url and not data.get("mock") and event in ("scan.completed", "drive.graded", "disposition.changed"):
            body = json.dumps(
                {"id": uuid4().hex, "at": utc_now_iso(), "event": event, "data": data}, allow_nan=False
            ).encode()
            try:
                self.pending.put_nowait(body)
            except queue.Full:
                logger.warning("Webhook queue full, event dropped")

    def recorded(self, entry: dict) -> None:
        info = {"scan_id": entry["id"], "machine_id": entry.get("machine_id"), "mock": entry.get("mock", False)}
        self.publish("scan.completed", {**info, "summary": entry.get("summary")})
        if self.url:
            for drive in entry.get("devices", []):
                self.publish(
                    "drive.graded",
                    {
                        **info,
                        "serial": drive.get("serial_number") or drive.get("serial"),
                        "grade": drive.get("final_grade") or drive.get("cdi_grade") or drive.get("health_grade"),
                        "status": drive.get("grading_status"),
                    },
                )

    def deliver(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                body = self.pending.get(timeout=0.5)
            except queue.Empty:
                continue
            for delay in (0, 1, 3):
                if stop.wait(delay):
                    return
                try:
                    post_signed(self.url, self.secret, body)
                    break
                except (OSError, ValueError):
                    logger.warning("Webhook delivery failed")
            self.pending.task_done()

    async def stream(self):
        cursor = self.seq
        yield ": connected\n\n"
        last = time.monotonic()
        while True:
            with self.lock:
                messages = [item for item in self.recent if item[0] > cursor]
            for cursor, name, data in messages:
                yield f"event: {name}\ndata: {data}\n\n"
            if time.monotonic() - last > 15:
                yield ": heartbeat\n\n"
                last = time.monotonic()
            await asyncio.sleep(0.5)


def monitor_disks(monitor, stop: threading.Event, refresh: Callable[[], bool], events: Events) -> None:
    """Debounce disk bursts into a single full snapshot so removals clear stale rows."""
    due = None
    while not stop.is_set():
        disk = monitor.poll(timeout=0.5)
        if (
            disk is not None
            and disk.action in ("add", "remove")
            and re.fullmatch(r"(sd[a-z]+|nvme[0-9]+n[0-9]+)", disk.sys_name)
        ):
            if disk.action == "remove":
                events.publish("removed", {"device": "/dev/" + disk.sys_name})
            due = time.monotonic() + 1
        if due is not None and time.monotonic() >= due:
            try:
                due = None if refresh() else time.monotonic() + 2
            except Exception:
                logger.exception("Hot-plug refresh failed")
                due = None


@contextmanager
def background_workers(events: Events, refresh: Callable[[], bool]):
    stop = threading.Event()
    threads = []
    if events.url:
        threads.append(threading.Thread(target=events.deliver, args=(stop,), daemon=True))
    if os.getenv("CDI_HEALTH_HOTPLUG") == "1" and not os.getenv("CDI_HEALTH_API_MOCK_DATA"):
        import pyudev

        monitor = pyudev.Monitor.from_netlink(pyudev.Context())
        monitor.filter_by("block", device_type="disk")
        monitor.start()
        threads.append(threading.Thread(target=monitor_disks, args=(monitor, stop, refresh, events), daemon=True))
    try:
        for worker in threads:
            worker.start()
        yield
    finally:
        stop.set()
        for worker in threads:
            worker.join(timeout=6)
