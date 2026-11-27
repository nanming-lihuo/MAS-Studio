"""Local credentials and path boundaries. Windows secrets use per-user DPAPI."""

import base64
import ctypes
import hashlib
import os
import re
from pathlib import Path

from .config import DATA, DomainError


def protect(text):
    if os.name == "nt":
        return "dpapi:" + base64.b64encode(_dpapi(text.encode(), False)).decode()
    from cryptography.fernet import Fernet

    path = DATA / ".vault-key"
    if not path.exists():
        with os.fdopen(
            os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
        ) as f:
            f.write(Fernet.generate_key())
    return "fernet:" + Fernet(path.read_bytes()).encrypt(text.encode()).decode()


def reveal(value):
    if not value:
        return ""
    if value.startswith("dpapi:"):
        return _dpapi(base64.b64decode(value[6:]), True).decode()
    from cryptography.fernet import Fernet

    return (
        Fernet((DATA / ".vault-key").read_bytes()).decrypt(value[7:].encode()).decode()
    )


def _dpapi(value, decrypt):
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    buffer = (ctypes.c_ubyte * len(value)).from_buffer_copy(value)
    incoming = Blob(len(value), buffer)
    outgoing = Blob()
    crypt = ctypes.windll.crypt32
    if decrypt:
        ok = crypt.CryptUnprotectData(
            ctypes.byref(incoming), None, None, None, None, 0, ctypes.byref(outgoing)
        )
    else:
        ok = crypt.CryptProtectData(
            ctypes.byref(incoming),
            "MAS Studio",
            None,
            None,
            None,
            0,
            ctypes.byref(outgoing),
        )
    if not ok:
        raise DomainError("系统凭据加密失败", 500)
    try:
        return ctypes.string_at(outgoing.data, outgoing.size)
    finally:
        free = ctypes.windll.kernel32.LocalFree
        free.argtypes = [ctypes.c_void_p]
        free(ctypes.cast(outgoing.data, ctypes.c_void_p))


def safe_path(root, name):
    root = Path(root).resolve()
    if not isinstance(name, str) or not name or "\\" in name or ":" in name:
        raise DomainError("需要工作区相对路径")
    parts = Path(name).parts
    if any(
        p in ("..", ".")
        or p.startswith(".")
        or p.lower() in ("node_modules", "__pycache__")
        for p in parts
    ):
        raise DomainError("隐藏配置、缓存和越界路径不可访问")
    target = (root / name).resolve()
    if not target.is_relative_to(root):
        raise DomainError("文件超出工作区")
    return target


def digest(text):
    return hashlib.sha256(
        text if isinstance(text, bytes) else text.encode("utf-8")
    ).hexdigest()


def redact(text, secrets=()):
    for secret in secrets:
        if secret and len(secret) > 5:
            text = text.replace(secret, "[已脱敏]")
    return re.sub(r"(?i)(Bearer\s+)[A-Za-z0-9._-]{12,}", r"\1[已脱敏]", text)
