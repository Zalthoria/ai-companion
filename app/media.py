"""Encrypted image storage. Files never get a public URL; they're served only
through /api/media/{id} to the owner or an admin."""

import secrets
from pathlib import Path

from sqlalchemy.orm import Session

from . import crypto
from .config import get_settings
from .models import Media

MAX_BYTES = 15 * 1024 * 1024
_MAGIC = {b"\x89PNG\r\n\x1a\n": "image/png", b"\xff\xd8\xff": "image/jpeg", b"RIFF": "image/webp", b"GIF8": "image/gif"}


def sniff_image(data: bytes) -> str | None:
    for magic, mime in _MAGIC.items():
        if data.startswith(magic):
            if mime == "image/webp" and data[8:12] != b"WEBP":
                return None
            return mime
    return None


def _dir() -> Path:
    d = get_settings().data_dir / "media"
    d.mkdir(parents=True, exist_ok=True)
    return d


def save(db: Session, owner_id: int, data: bytes, kind: str = "avatar", chat_id=None, message_id=None, meta=None) -> Media:
    if len(data) > MAX_BYTES:
        raise ValueError("Image is too large (max 15 MB)")
    mime = sniff_image(data)
    if not mime:
        raise ValueError("Unsupported image type (PNG, JPEG, WebP or GIF)")
    mid = secrets.token_urlsafe(24)
    (_dir() / f"{mid}.bin").write_bytes(crypto.encrypt_bytes(data))
    m = Media(id=mid, owner_id=owner_id, chat_id=chat_id, message_id=message_id, kind=kind, mime=mime, meta=meta or {})
    db.add(m)
    db.commit()
    return m


def load(m: Media) -> bytes:
    return crypto.decrypt_bytes((_dir() / f"{m.id}.bin").read_bytes())


def delete(db: Session, m: Media) -> None:
    p = _dir() / f"{m.id}.bin"
    if p.exists():
        p.unlink()
    db.delete(m)
    db.commit()
