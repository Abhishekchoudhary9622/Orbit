"""Windows Credential Manager secret storage via native Win32 Advapi32 (zero external deps)."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from typing import Any

CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2
TARGET_PREFIX = "ORBIT_AI:"


class _CREDENTIALW(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_byte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


def store_secret(name: str, value: str) -> bool:
    if os.name != "nt" or not name or not value:
        return False
    try:
        target = f"{TARGET_PREFIX}{name}"
        blob = value.encode("utf-16-le")
        blob_buf = (ctypes.c_byte * len(blob)).from_buffer_copy(blob)
        cred = _CREDENTIALW()
        cred.Type = CRED_TYPE_GENERIC
        cred.TargetName = target
        cred.CredentialBlobSize = len(blob)
        cred.CredentialBlob = ctypes.cast(blob_buf, ctypes.POINTER(ctypes.c_byte))
        cred.Persist = CRED_PERSIST_LOCAL_MACHINE
        cred.UserName = "orbit-local"
        return bool(ctypes.windll.advapi32.CredWriteW(ctypes.byref(cred), 0))
    except Exception:
        return False


def read_secret(name: str) -> str | None:
    if os.name != "nt" or not name:
        return None
    try:
        target = f"{TARGET_PREFIX}{name}"
        p_cred = ctypes.POINTER(_CREDENTIALW)()
        ok = ctypes.windll.advapi32.CredReadW(target, CRED_TYPE_GENERIC, 0, ctypes.byref(p_cred))
        if not ok or not p_cred:
            return None
        try:
            cred = p_cred.contents
            size = cred.CredentialBlobSize
            raw = ctypes.string_at(cred.CredentialBlob, size)
            return raw.decode("utf-16-le")
        finally:
            ctypes.windll.advapi32.CredFree(p_cred)
    except Exception:
        return None


def delete_secret(name: str) -> bool:
    if os.name != "nt" or not name:
        return False
    try:
        target = f"{TARGET_PREFIX}{name}"
        return bool(ctypes.windll.advapi32.CredDeleteW(target, CRED_TYPE_GENERIC, 0))
    except Exception:
        return False


def secret_source_status(name: str, env_value: str) -> dict[str, Any]:
    """Return where a secret lives WITHOUT ever returning the secret value."""
    if read_secret(name):
        return {"name": name, "configured": True, "storage": "windows_credential_manager"}
    if (env_value or "").strip():
        return {"name": name, "configured": True, "storage": "backend_env"}
    return {"name": name, "configured": False, "storage": "none"}
