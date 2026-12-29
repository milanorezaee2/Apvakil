"""Encryption at rest for document text and vault files (Fernet/AES).

Honest scope: protects document text/files if the DB or vault file alone
is copied. The Fernet key is itself protected:
- Windows: wrapped with DPAPI (bound to the Windows user), stored in
  `.vaultkey.dpapi`. Copying the data folder to another PC or another
  Windows account makes the key unrecoverable there - the copy is useless.
- Elsewhere (or OFFICE_VAULT_KEY env): legacy `.vaultkey` next to the data
  (development fallback only).
A legacy plaintext `.vaultkey` is migrated to DPAPI on first load.
This does not protect against malware already running as the same
Windows user; combine with the app password and BitLocker for that.
Legacy plaintext values keep working: only ENC:-prefixed values decrypt.
"""
from __future__ import annotations

import base64
import os
import sys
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


def _dpapi(data: bytes, protect: bool) -> bytes | None:
    """Windows DPAPI (user scope). None anywhere else / on failure."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        import ctypes.wintypes as wt

        class Blob(ctypes.Structure):
            _fields_ = [("cbData", wt.DWORD),
                        ("pbData", ctypes.POINTER(ctypes.c_char))]

        buf = ctypes.create_string_buffer(data, len(data))
        blob_in = Blob(len(data),
                       ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        blob_out = Blob()
        fn = (ctypes.windll.crypt32.CryptProtectData if protect
              else ctypes.windll.crypt32.CryptUnprotectData)
        ok = fn(ctypes.byref(blob_in), None, None, None, None,
                0x01,  # CRYPTPROTECT_UI_FORBIDDEN
                ctypes.byref(blob_out))
        if not ok:
            return None
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            ctypes.windll.kernel32.LocalFree(blob_out.pbData)
    except Exception:
        return None


def _wrap_key(key_text: str) -> str | None:
    raw = _dpapi(key_text.encode("utf-8"), protect=True)
    return base64.b64encode(raw).decode() if raw else None


def _unwrap_key(wrapped_b64: str) -> str | None:
    try:
        raw = _dpapi(base64.b64decode(wrapped_b64), protect=False)
        return raw.decode("utf-8") if raw else None
    except Exception:
        return None


def _load_key(data_dir: Path) -> str:
    env = os.environ.get("OFFICE_VAULT_KEY")
    if env:
        return env
    wrapped = data_dir / ".vaultkey.dpapi"
    legacy = data_dir / ".vaultkey"
    if wrapped.exists():
        key = _unwrap_key(wrapped.read_text(encoding="utf-8").strip())
        if key:
            return key
        # DPAPI blob from another user/machine: do NOT silently mint a
        # new key (old data would become unreadable without a trace).
        raise RuntimeError(
            "Vault key cannot be opened by this Windows user. "
            "Restore with the same Windows account, or set OFFICE_VAULT_KEY.")
    if legacy.exists():
        key = legacy.read_text(encoding="utf-8").strip()
        wrapped_text = _wrap_key(key)
        if wrapped_text and _unwrap_key(wrapped_text) == key:
            wrapped.write_text(wrapped_text, encoding="utf-8")
            try:
                legacy.unlink()
            except OSError:
                pass
        return key
    from cryptography.fernet import Fernet
    key = Fernet.generate_key().decode()
    wrapped_text = _wrap_key(key)
    if wrapped_text:
        wrapped.write_text(wrapped_text, encoding="utf-8")
    else:
        legacy.write_text(key, encoding="utf-8")
    return key


def _load(data_dir: Path | None = None):
    global _fernet
    if _fernet is not None:
        return _fernet
    data_dir = data_dir or default_data_dir()
    try:
        from cryptography.fernet import Fernet
    except ImportError:
        return None
    key = _load_key(data_dir)
    _fernet = Fernet(key.encode() if isinstance(key, str) else key)
    return _fernet


def encrypt_text(data_dir: Path | None, text: str) -> str:
    f = _load(data_dir)
    if f is None or not text or text.startswith(_PREFIX):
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
