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


"""Sign immutable, recorded batch results. The verifier supplies its own trust anchor."""

from __future__ import annotations

import base64
import json
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey


def canonical(record: dict) -> bytes:
    return json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def issue(entry: dict, key: Path, station: str, operator: str, timestamp: str) -> dict:
    if key.stat().st_mode & 0o077:
        raise ValueError("Signing key must be private")
    private = serialization.load_pem_private_key(key.read_bytes(), password=None)
    if not isinstance(private, Ed25519PrivateKey):
        raise ValueError("Expected Ed25519 key")
    payload = {
        "schema": "cdi-health/scan/v1",
        "station": station,
        "issued_by": operator,
        "issued_at": timestamp,
        "scan": entry,
    }
    return {"payload": payload, "signature": base64.b64encode(private.sign(canonical(payload))).decode()}


def verify(document: dict, key: Path) -> dict:
    public = serialization.load_pem_public_key(key.read_bytes())
    if not isinstance(public, Ed25519PublicKey):
        raise ValueError("Expected Ed25519 public key")
    if not isinstance(document, dict) or set(document) != {"payload", "signature"}:
        raise ValueError("Malformed certificate")
    payload = document["payload"]
    if not isinstance(payload, dict) or payload.get("schema") != "cdi-health/scan/v1":
        raise ValueError("Unknown schema")
    try:
        public.verify(base64.b64decode(document["signature"], validate=True), canonical(payload))
    except InvalidSignature as exc:
        raise ValueError("Invalid signature") from exc
    return payload
