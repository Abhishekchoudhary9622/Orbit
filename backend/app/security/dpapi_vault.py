"""Windows DPAPI-encrypted multi-key secret vault (zero external dependencies).

Stores secrets encrypted with the current Windows user's DPAPI key (crypt32.dll
CryptProtectData / CryptUnprotectData) inside backend/data/gemini_keys.dpapi.
Plaintext API keys are never written to disk, frontend code, localStorage, or logs.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import threading
import time
from typing import Any
import uuid

from app.config import settings

CRYPTPROTECT_UI_FORBIDDEN = 0x1


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def mask_secret(value: str) -> str:
    """Return a safe masked preview (never exposes full or middle secret)."""
    cleaned = (value or "").strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 8:
        return "*" * len(cleaned)
    return f"{cleaned[:4]}…{cleaned[-4:]}"


def dpapi_encrypt(plaintext: bytes) -> bytes:
    if os.name != "nt":
        raise RuntimeError("Windows DPAPI is only available on Windows.")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    in_buf = ctypes.create_string_buffer(plaintext, len(plaintext))
    blob_in = _DATA_BLOB(len(plaintext), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = _DATA_BLOB()
    ok = crypt32.CryptProtectData(
        ctypes.byref(blob_in),
        "ORBIT_AI_KEY_VAULT",
        None,
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(blob_out),
    )
    if not ok:
        raise RuntimeError("DPAPI CryptProtectData failed.")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def dpapi_decrypt(ciphertext: bytes) -> bytes:
    if os.name != "nt":
        raise RuntimeError("Windows DPAPI is only available on Windows.")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    in_buf = ctypes.create_string_buffer(ciphertext, len(ciphertext))
    blob_in = _DATA_BLOB(len(ciphertext), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = _DATA_BLOB()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(blob_in),
        None,
        None,
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(blob_out),
    )
    if not ok:
        raise RuntimeError("DPAPI CryptUnprotectData failed (wrong Windows user or corrupted vault).")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


class DPAPIKeyVault:
    """Thread-safe DPAPI-backed store for multiple Gemini API keys."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (Path(settings.data_dir) / "gemini_keys.dpapi")
        self._lock = threading.Lock()
        self._in_memory_fallback: list[dict[str, Any]] | None = None if os.name == "nt" else []

    def storage_kind(self) -> str:
        return "windows_dpapi" if os.name == "nt" else "memory_only"

    def _read_locked(self) -> list[dict[str, Any]]:
        if self._in_memory_fallback is not None:
            return [dict(item) for item in self._in_memory_fallback]
        if not self.path.exists():
            return []
        try:
            encrypted = self.path.read_bytes()
            if not encrypted:
                return []
            raw = dpapi_decrypt(encrypted).decode("utf-8")
            data = json.loads(raw)
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _write_locked(self, items: list[dict[str, Any]]) -> None:
        if self._in_memory_fallback is not None:
            self._in_memory_fallback = [dict(item) for item in items]
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(items).encode("utf-8")
        encrypted = dpapi_encrypt(payload)
        tmp = self.path.with_suffix(".dpapi.tmp")
        tmp.write_bytes(encrypted)
        tmp.replace(self.path)

    def load_all(self) -> list[dict[str, Any]]:
        with self._lock:
            return self._read_locked()

    def add(self, label: str, secret: str, enabled: bool = True) -> dict[str, Any]:
        cleaned_secret = (secret or "").strip()
        if len(cleaned_secret) < 12:
            raise ValueError("API key is too short.")
        cleaned_label = " ".join((label or "").strip().split())[:60] or f"Gemini Key ({mask_secret(cleaned_secret)})"
        with self._lock:
            items = self._read_locked()
            # Prevent storing exact duplicate secrets.
            for existing in items:
                if existing.get("secret") == cleaned_secret:
                    raise ValueError("This API key is already configured.")
            record = {
                "key_id": f"gk-{uuid.uuid4().hex[:8]}",
                "label": cleaned_label,
                "secret": cleaned_secret,
                "enabled": bool(enabled),
                "created_at": time.time(),
            }
            items.append(record)
            self._write_locked(items)
            return dict(record)

    def update(self, key_id: str, label: str | None = None, enabled: bool | None = None) -> dict[str, Any] | None:
        with self._lock:
            items = self._read_locked()
            for item in items:
                if item.get("key_id") == key_id:
                    if label is not None:
                        cleaned = " ".join(label.strip().split())[:60]
                        if cleaned:
                            item["label"] = cleaned
                    if enabled is not None:
                        item["enabled"] = bool(enabled)
                    self._write_locked(items)
                    return dict(item)
            return None

    def remove(self, key_id: str) -> bool:
        with self._lock:
            items = self._read_locked()
            remaining = [i for i in items if i.get("key_id") != key_id]
            if len(remaining) == len(items):
                return False
            self._write_locked(remaining)
            return True
