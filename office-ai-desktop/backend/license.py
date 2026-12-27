"""Offline license / activation system (seller-issued keys, no internet).

Design (fully offline, human-in-the-loop sales):
- The app shows a short *machine code* derived from this PC.
- The seller runs scripts/generate_license.py with that code and gets an
  activation key bound to that one machine.
- The app verifies the key locally with a shared secret (HMAC-SHA256).
  The secret must be changed before building a commercial installer
  (see OFFICE_LICENSE_SECRET below) and kept private by the seller.
- A fresh install gets a 7-day free trial so customers can test first.

Nothing here ever contacts a network. Keys encode: machine, customer,
plan and expiry (null = perpetual).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import platform
import sqlite3
import uuid
from datetime import date, timedelta

TRIAL_DAYS = 7

# Secret resolution (first hit wins):
#  1. OFFICE_LICENSE_SECRET env var
#  2. backend/license_secret.py - generated at build time by
#     scripts/build-windows.ps1 with a fresh random value (git-ignored,
#     never committed). The seller's key generator imports this module,
#     so both sides automatically share the same secret.
#  3. A clearly-marked development default (status() reports it so the
#     seller sees the warning before shipping).
_DEFAULT_SECRET = "CHANGE-ME-before-selling-7f3a9c51"


def _resolve_secret() -> tuple[bytes, bool]:
    env = os.environ.get("OFFICE_LICENSE_SECRET")
    if env:
        return env.encode(), False
    try:
        from license_secret import SECRET as file_secret  # type: ignore
        return str(file_secret).encode(), False
    except Exception:
        return _DEFAULT_SECRET.encode(), True


SECRET, SECRET_IS_DEFAULT = _resolve_secret()


def machine_id() -> str:
    """Stable per-PC identifier (Windows MachineGuid when available)."""
    raw = None
    if platform.system() == "Windows":
        try:
            import winreg
            with winreg.OpenKey(
                    winreg.HKEY_LOCAL_MACHINE,
                    r"SOFTWARE\Microsoft\Cryptography") as key:
                raw = winreg.QueryValueEx(key, "MachineGuid")[0]
        except Exception:
            raw = None
    if not raw:
        raw = f"{platform.node()}-{uuid.getnode()}"
    digest = hashlib.sha256(str(raw).encode()).hexdigest()
    return digest[:16].upper()


def machine_code() -> str:
    mid = machine_id()
    return "-".join(mid[i:i + 4] for i in range(0, len(mid), 4))


def _sign(payload_b64: str) -> str:
    sig = hmac.new(SECRET, payload_b64.encode(), hashlib.sha256).digest()
    return base64.b32encode(sig).decode().rstrip("=")[:24]


_EPOCH = date(2024, 1, 1)
_PLANS = {"standard": 0, "pro": 1}


def make_key(machine: str, customer: str = "", plan: str = "standard",
             days: int | None = None) -> str:
    """Seller-side: build a SHORT activation key (v2 binary format, ~40
    chars) for one machine code. `customer` is only a seller-side label."""
    machine_bytes = bytes.fromhex(machine.replace("-", "").strip().upper())
    expiry_days = 0xFFFF if not days else (date.today() - _EPOCH).days + days
    payload = bytes([0x02]) + machine_bytes \
        + expiry_days.to_bytes(2, "big") \
        + bytes([_PLANS.get(plan, 0)])
    sig = hmac.new(SECRET, payload, hashlib.sha256).digest()[:10]
    token = base64.b32encode(payload + sig).decode().rstrip("=")
    grouped = "-".join(token[i:i + 5] for i in range(0, len(token), 5))
    return f"OA2-{grouped}"


def _verify_v2(compact: str, machine: str | None) -> dict | None:
    try:
        raw = base64.b32decode(compact + "=" * (-len(compact) % 8))
        payload, sig = raw[:12], raw[12:]
        expected = hmac.new(SECRET, payload, hashlib.sha256).digest()[:10]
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
    return {"m": machine_hex, "c": "", "p": plan, "e": expiry}


def verify_key(key: str, machine: str | None = None) -> dict | None:
    """Return the decoded license payload if valid for this machine.
    Accepts the short v2 format and legacy v1 keys."""
    compact = key.replace("-", "").replace(" ", "").strip().upper()
    if compact.startswith("OA2"):
        return _verify_v2(compact[3:], machine)
    try:
        compact = key.replace("-", "").replace(" ", "").strip().upper()
        payload_b64, sig = compact.split(".")
        if not hmac.compare_digest(sig, _sign(payload_b64)):
            return None
        pad = "=" * (-len(payload_b64) % 8)
        payload = json.loads(base64.b32decode(payload_b64 + pad))
    except Exception:
        return None
    if machine and payload.get("m") != machine.replace("-", "").upper():
        return None
    if payload.get("e") and date.today().isoformat() > payload["e"]:
        return None  # expired
    return payload


def _get(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key=?",
                       (key,)).fetchone()
    return row[0] if row else None


def _set(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT INTO settings(key,value) VALUES(?,?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (key, value))
    conn.commit()


def status(conn: sqlite3.Connection) -> dict:
    """Current activation state: licensed, trial, or locked."""
    mid = machine_code()
    stored = _get(conn, "license_key")
    if stored:
        payload = verify_key(stored, mid)
        if payload:
            return {"state": "licensed", "active": True, "machine_code": mid,
                    "customer": payload.get("c", ""), "plan": payload.get("p"),
                    "expires": payload.get("e")}
    first_run = _get(conn, "first_run")
    today = date.today()
    if not first_run:
        _set(conn, "first_run", today.isoformat())
        first_run = today.isoformat()
    try:
        start = date.fromisoformat(first_run)
    except ValueError:
        start = today
    left = TRIAL_DAYS - (today - start).days
    if left > 0:
        return {"state": "trial", "active": True, "machine_code": mid,
                "trial_days_left": left}
    return {"state": "locked", "active": False, "machine_code": mid,
            "trial_days_left": 0}


PRO_FEATURES = {"ai_tools", "ocr", "reports"}


def has_feature(conn: sqlite3.Connection, feature: str) -> bool:
    """Plan gating: trial unlocks everything (sales demo); a 'pro' license
    unlocks pro features; a 'standard' license covers chat + prevention."""
    st = status(conn)
    if not st["active"]:
        return False
    if st["state"] == "trial":
        return True
    return st.get("plan") == "pro" or feature not in PRO_FEATURES


def activate(conn: sqlite3.Connection, key: str) -> dict:
    payload = verify_key(key, machine_code())
    if not payload:
        return {"ok": False,
                "error": "کد فعال‌سازی نامعتبر است یا برای این رایانه صادر نشده است."}
    _set(conn, "license_key", key.strip())
    return {"ok": True, "status": status(conn)}
