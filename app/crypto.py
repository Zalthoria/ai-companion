"""Encryption at rest.

Private content (messages, summaries, memories, scene state, character
sheets, personas, images) is encrypted with AES-256-GCM before it touches the
database or disk. The key is derived from a passphrase with Argon2id and lives
only in this process's memory. It is never written to disk, logs or env files.

Consequences, by design:
- The server starts LOCKED. Until someone enters the passphrase (console
  prompt or the unlock page), no private data can be read, by the app or by
  anything else on the PC, including an AI assistant with file access.
- If the passphrase is lost, the data is unrecoverable. There is no reset.

Not encrypted: usernames, password hashes, ids, timestamps, row counts and
chat mode. Those reveal that chats exist and when, not what is in them.
"""

import base64
import json
import os
import secrets
import threading

from argon2.low_level import Type, hash_secret_raw
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .config import get_settings

_PREFIX = "enc1:"
_CHECK_PLAINTEXT = b"ai-companion key check v1"
# Argon2id parameters: ~0.5-1s on a desktop CPU, 256 MiB. Stored in the
# keyfile so they can be raised later without breaking old data.
_KDF = {"time_cost": 3, "memory_cost": 256 * 1024, "parallelism": 4}

_lock = threading.Lock()
_key: bytes | None = None


class Locked(RuntimeError):
    """Raised when private data is touched before the passphrase is entered."""


class WrongPassphrase(ValueError):
    pass


def _keyfile():
    return get_settings().data_dir / "keycheck.json"


def is_initialised() -> bool:
    return _keyfile().exists()


def is_unlocked() -> bool:
    return _key is not None


def _derive(passphrase: str, salt: bytes, params: dict) -> bytes:
    return hash_secret_raw(
        passphrase.encode("utf-8"), salt, hash_len=32, type=Type.ID,
        time_cost=params["time_cost"], memory_cost=params["memory_cost"], parallelism=params["parallelism"],
    )


def setup(passphrase: str) -> None:
    """First run: choose the passphrase. Stores only salt, KDF params and a check value."""
    global _key
    if len(passphrase) < 12:
        raise ValueError("Use at least 12 characters. A few random words works well.")
    with _lock:
        if is_initialised():
            raise RuntimeError("Already initialised; unlock instead.")
        salt = secrets.token_bytes(16)
        key = _derive(passphrase, salt, _KDF)
        check = _seal(key, _CHECK_PLAINTEXT)
        tmp = _keyfile().with_suffix(".tmp")
        tmp.write_text(json.dumps({"v": 1, "salt": base64.b64encode(salt).decode(), "kdf": _KDF, "check": check}))
        os.replace(tmp, _keyfile())
        _key = key


def unlock(passphrase: str) -> None:
    global _key
    meta = json.loads(_keyfile().read_text())
    key = _derive(passphrase, base64.b64decode(meta["salt"]), meta["kdf"])
    try:
        if _open(key, meta["check"]) != _CHECK_PLAINTEXT:
            raise WrongPassphrase()
    except InvalidTag:
        raise WrongPassphrase() from None
    with _lock:
        _key = key


def lock() -> None:
    global _key
    with _lock:
        _key = None


def _require_key() -> bytes:
    if _key is None:
        raise Locked("Data is locked. Enter the passphrase first.")
    return _key


def _seal(key: bytes, data: bytes) -> str:
    nonce = secrets.token_bytes(12)
    return _PREFIX + base64.b64encode(nonce + AESGCM(key).encrypt(nonce, data, None)).decode()


def _open(key: bytes, token: str) -> bytes:
    raw = base64.b64decode(token[len(_PREFIX):])
    return AESGCM(key).decrypt(raw[:12], raw[12:], None)


def encrypt_bytes(data: bytes) -> bytes:
    key = _require_key()
    nonce = secrets.token_bytes(12)
    return b"AIC1" + nonce + AESGCM(key).encrypt(nonce, data, None)


def decrypt_bytes(blob: bytes) -> bytes:
    key = _require_key()
    if not blob.startswith(b"AIC1"):
        raise ValueError("Not an encrypted blob")
    return AESGCM(key).decrypt(blob[4:16], blob[16:], None)


def encrypt_str(text: str) -> str:
    return _seal(_require_key(), text.encode("utf-8"))


def decrypt_str(token: str) -> str:
    if not token.startswith(_PREFIX):
        return token  # legacy/plain value
    return _open(_require_key(), token).decode("utf-8")
