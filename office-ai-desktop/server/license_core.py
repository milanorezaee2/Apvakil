"""Activation-key core for the seller server.

IMPORTANT: this is a verbatim copy of the v2 key logic in
backend/license.py (make_key / verify). If the key format ever changes,
change BOTH places, or server-issued keys stop working in the app.

Secret resolution: env SANADYAR_LICENSE_SECRET -> admin-panel setting ->
clearly-marked development default (approvals are blocked while the
default is in use, so the seller cannot issue dead keys by accident).
"""
from __future__ import annotations

import base64
import hmac
import hashlib
from datetime import date, timedelta

_EPOCH = date(2024, 1, 1)
_PLANS = {"standard": 0, "pro": 1}
_DEFAULT_SECRET = "CHANGE-ME-before-selling-7f3a9c51"


def make_key(machine: str, plan: str = "standard",
             days: int | None = None, secret: bytes = b"") -> str:
    machine_bytes = bytes.fromhex(machine.replace("-", "").strip().upper())
    if len(machine_bytes) != 8:
        raise ValueError("machine code must be 16 hex chars")
    expiry_days = 0xFFFF if not days else (date.today() - _EPOCH).days + days
    payload = bytes([0x02]) + machine_bytes \
        + expiry_days.to_bytes(2, "big") \
        + bytes([_PLANS.get(plan, 0)])
    sig = hmac.new(secret, payload, hashlib.sha256).digest()[:10]
    token = base64.b32encode(payload + sig).decode().rstrip("=")
    grouped = "-".join(token[i:i + 5] for i in range(0, len(token), 5))
    return f"OA2-{grouped}"


def verify_key(key: str, machine: str | None = None,
               secret: bytes = b"") -> dict | None:
    compact = key.replace("-", "").replace(" ", "").strip().upper()
    if not compact.startswith("OA2"):
        return None
    try:
        raw = base64.b32decode(compact[3:] + "=" * (-len(compact[3:]) % 8))
        payload, sig = raw[:12], raw[12:]
        expected = hmac.new(secret, payload, hashlib.sha256).digest()[:10]
        if not hmac.compare_digest(sig, expected):
            return None
        machine_hex = payload[1:9].hex().upper()
        expiry_days = int.from_bytes(payload[9:11], "big")
        plan = {v: k for k, v in _PLANS.items()}.get(payload[11], "standard")
    except Exception:
        return None
    if machine and machine_hex != machine.replace("-", "").upper():
        return None
    expiry = None
    if expiry_days != 0xFFFF:
        expiry = (_EPOCH + timedelta(days=expiry_days)).isoformat()
        if date.today().isoformat() > expiry:
            return None
    return {"m": machine_hex, "p": plan, "e": expiry}
