"""One Dhan token for every Kryllix app on this PC.

Dhan cancels an account's token when a new one is made, and makes only one every 2 minutes. So the apps
that use the same Dhan login share the current token: whichever app needs one first makes it, the others
read it. It is kept per Dhan client ID in %LOCALAPPDATA%\\KryllixShared, encrypted for this Windows user
(DPAPI). Kryllix-Intra and Kryllix Trade carry an identical copy of this file; change both together.

Every failure is silent: without the shared token an app simply makes its own.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import sys
import uuid
from contextlib import contextmanager
from pathlib import Path

ENABLED = True          # tests switch this off so they never touch the real shared folder


def _on() -> bool:
    return ENABLED and sys.platform == "win32"


def _name(client_id: str) -> str:
    return hashlib.sha256(str(client_id).encode("utf-8")).hexdigest()[:24]


def _folder() -> Path:
    base = os.environ.get("KRYLLIX_SHARED_DIR")
    return Path(base) if base else Path(os.environ["LOCALAPPDATA"]) / "KryllixShared"


def _dpapi(data: bytes, protect: bool) -> bytes:
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    buffer = ctypes.create_string_buffer(data, len(data))
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    result = Blob()
    call = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
    if not call(ctypes.byref(source), None, None, None, None, 0x1, ctypes.byref(result)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.windll.kernel32.LocalFree(result.data)


def load(client_id: str) -> dict | None:
    """{"token": str, "expires": unix seconds} last made by any app for this Dhan client, or None."""
    if not _on():
        return None
    try:
        raw = (_folder() / f"{_name(client_id)}.bin").read_bytes()
        d = json.loads(_dpapi(raw, protect=False))
        return {"token": str(d["token"]), "expires": float(d["expires"])} if d.get("token") else None
    except Exception:
        return None


def save(client_id: str, token: str, expires: float) -> None:
    if not _on() or not token:
        return
    try:
        folder = _folder()
        folder.mkdir(parents=True, exist_ok=True)
        blob = _dpapi(json.dumps({"token": token, "expires": float(expires)}).encode("utf-8"), protect=True)
        staged = folder / f".{uuid.uuid4().hex}.tmp"
        staged.write_bytes(blob)
        os.replace(staged, folder / f"{_name(client_id)}.bin")   # readers never see half a file
    except Exception:
        pass


@contextmanager
def lock(client_id: str):
    """Only one app at a time makes a token for this Dhan client (a Windows named mutex)."""
    handle = None
    owned = False
    if _on():
        try:
            k = ctypes.WinDLL("kernel32")
            k.CreateMutexW.restype = ctypes.c_void_p
            k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            k.ReleaseMutex.argtypes = k.CloseHandle.argtypes = [ctypes.c_void_p]
            handle = k.CreateMutexW(None, False, f"Local\\KryllixDhan-{_name(client_id)}")
            owned = bool(handle) and k.WaitForSingleObject(handle, 90_000) in (0, 0x80)
        except Exception:
            handle = None
    try:
        yield
    finally:
        if handle:
            if owned:
                k.ReleaseMutex(handle)
            k.CloseHandle(handle)
