"""Encryption at rest for document text and vault files (Fernet/AES).

Honest scope: this protects the data folder if the disk or a copy of the
folder falls into other hands. The key lives in a separate key file in
the data directory (or OFFICE_VAULT_KEY env); it does not protect against
an attacker who already runs code as the same Windows user - for that,
combine with the app password lock and Windows BitLocker.
Legacy plaintext rows (written before encryption) keep working: only
values with the ENC: prefix are decrypted.
"""
from __future__ import annotations

import os
from pathlib import Path

_PREFIX = "ENC:"
_fernet = None


def default_data_dir() -> Path:
    env = os.environ.get("ASSISTANT_DATA_DIR")
    if env:
        return Path(env)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "OfficeAssistant" / "data"
    return Path.home() / ".local" / "share" / "OfficeAssistant" / "data"


def _load(data_dir: Path | None = None):
    global _fernet
    if _fernet is not None:
        return _fernet
    data_dir = data_dir or default_data_dir()
    try:
        from cryptography.fernet import Fernet
    except ImportError:
        return None
    key = os.environ.get("OFFICE_VAULT_KEY")
    if not key:
        key_file = data_dir / ".vaultkey"
        if key_file.exists():
            key = key_file.read_text(encoding="utf-8").strip()
        else:
            key = Fernet.generate_key().decode()
            key_file.write_text(key, encoding="utf-8")
    _fernet = Fernet(key.encode() if isinstance(key, str) else key)
    return _fernet


def encrypt_text(data_dir: Path | None, text: str) -> str:
    f = _load(data_dir)
    if f is None or text.startswith(_PREFIX):
        return text
    return _PREFIX + f.encrypt(text.encode("utf-8")).decode()


def decrypt_text(data_dir: Path | None, text: str) -> str:
    if not text or not text.startswith(_PREFIX):
        return text
    f = _load(data_dir)
    if f is None:
        return text
    try:
        return f.decrypt(text[len(_PREFIX):].encode()).decode("utf-8")
    except Exception:
        return text


def encrypt_bytes(data_dir: Path | None, data: bytes) -> bytes:
    f = _load(data_dir)
    return f.encrypt(data) if f else data


def decrypt_bytes(data_dir: Path | None, data: bytes) -> bytes:
    f = _load(data_dir)
    if f is None:
        return data
    try:
        return f.decrypt(data)
    except Exception:
        return data  # legacy plaintext vault file
