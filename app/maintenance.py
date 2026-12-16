"""Trash, clean-up and backups.

Everything here works on ids, timestamps and file names only, using plain SQL
deletes, so it never decrypts anything and runs even while the server is
locked.

- Deleting a chat or character moves it to the Trash (deleted_at is set).
- Trash older than TRASH_DAYS is purged for good: rows, memories, summaries,
  and image files.
- Orphan sweep: removes image files with no database row (and rows whose
  file is gone), so nothing is left behind.
- SQLite runs with secure_delete, and the database is compacted after purges
  so deleted (already encrypted) text doesn't linger in free pages.
- Daily backup: a consistent copy of the database, the image files and the
  key-check file into backups/YYYY-MM-DD/, keeping BACKUP_KEEP days. Backups
  are exactly as encrypted as the live data; restoring needs the passphrase.
"""

import asyncio
import logging
import shutil
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from .config import get_settings
from .db import SessionLocal
from .models import Character, Chat, ChatParticipant, Media, utcnow

log = logging.getLogger("aic.maintenance")
TRASH_DAYS = 30


def _media_dir() -> Path:
    d = get_settings().data_dir / "media"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _unlink_media(db: Session, media_ids: list[str]) -> None:
    for mid in media_ids:
        p = _media_dir() / f"{mid}.bin"
        if p.exists():
            p.unlink()
    if media_ids:
        db.execute(delete(Media).where(Media.id.in_(media_ids)))


def purge_chats(db: Session, chat_ids: list[int]) -> int:
    """Permanently delete chats with everything attached to them."""
    if not chat_ids:
        return 0
    mids = list(db.scalars(select(Media.id).where(Media.chat_id.in_(chat_ids))).all())
    _unlink_media(db, mids)
    # messages, summaries, memories and participants go via ON DELETE CASCADE
    db.execute(delete(Chat).where(Chat.id.in_(chat_ids)))
    db.commit()
    from . import engine

    for cid in chat_ids:
        engine._locks.pop(cid, None)
    return len(chat_ids)


def chats_with_character(db: Session, character_id: int) -> list[int]:
    return list(db.scalars(select(ChatParticipant.chat_id).where(ChatParticipant.character_id == character_id)).all())


def purge_characters(db: Session, character_ids: list[int]) -> int:
    if not character_ids:
        return 0
    chat_ids = list(db.scalars(select(ChatParticipant.chat_id).where(ChatParticipant.character_id.in_(character_ids))).all())
    purge_chats(db, sorted(set(chat_ids)))
    avatars = [a for a in db.scalars(select(Character.avatar_media_id).where(Character.id.in_(character_ids))).all() if a]
    _unlink_media(db, avatars)
    db.execute(delete(Character).where(Character.id.in_(character_ids)))
    db.commit()
    return len(character_ids)


def purge_expired(db: Session, days: int = TRASH_DAYS) -> int:
    cutoff = utcnow() - timedelta(days=days)
    chars = list(db.scalars(select(Character.id).where(Character.deleted_at.is_not(None), Character.deleted_at < cutoff)).all())
    chats = list(db.scalars(select(Chat.id).where(Chat.deleted_at.is_not(None), Chat.deleted_at < cutoff)).all())
    n = purge_characters(db, chars) + purge_chats(db, chats)
    if n:
        log.info("purged %d expired trash item(s)", n)
    return n


def sweep_orphans(db: Session) -> int:
    """Remove image files without a row, rows without a file, and avatars no character uses."""
    removed = 0
    known = set(db.scalars(select(Media.id)).all())
    for f in _media_dir().glob("*.bin"):
        if f.stem not in known:
            f.unlink()
            removed += 1
    missing = [m for m in known if not (_media_dir() / f"{m}.bin").exists()]
    used_avatars = set(a for a in db.scalars(select(Character.avatar_media_id)).all() if a)
    stale_avatars = list(db.scalars(select(Media.id).where(Media.kind == "avatar")).all())
    stale_avatars = [m for m in stale_avatars if m not in used_avatars]
    _unlink_media(db, sorted(set(missing) | set(stale_avatars)))
    db.commit()
    removed += len(set(missing) | set(stale_avatars))
    for tmp in _media_dir().glob("*.tmp"):
        tmp.unlink()
    if removed:
        log.info("orphan sweep removed %d item(s)", removed)
    return removed


def compact(db: Session) -> None:
    db.execute(text("PRAGMA wal_checkpoint(TRUNCATE)"))
    db.commit()
    with db.get_bind().connect() as conn:
        conn = conn.execution_options(isolation_level="AUTOCOMMIT")
        conn.execute(text("VACUUM"))


# --- Backups --------------------------------------------------------------------

def backup_dir() -> Path:
    s = get_settings()
    d = s.backup_dir or (s.data_dir / "backups")
    d.mkdir(parents=True, exist_ok=True)
    return d


def backup_now(today: date | None = None) -> Path | None:
    """Write today's backup if it doesn't exist yet. Returns its folder."""
    s = get_settings()
    if not s.db_path.exists():
        return None
    today = today or datetime.now(timezone.utc).date()
    target = backup_dir() / today.isoformat()
    if target.exists():
        return None
    tmp = target.with_name(target.name + ".partial")
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)
    src = sqlite3.connect(s.db_path)
    dst = sqlite3.connect(tmp / "companion.db")
    try:
        src.backup(dst)  # consistent snapshot even while the app is writing
    finally:
        dst.close()
        src.close()
    key = s.data_dir / "keycheck.json"
    if key.exists():
        shutil.copy2(key, tmp / "keycheck.json")
    media = s.data_dir / "media"
    if media.exists():
        shutil.copytree(media, tmp / "media")
    tmp.rename(target)
    prune_backups()
    log.info("backup written: %s", target.name)
    return target


def prune_backups() -> None:
    keep = get_settings().backup_keep
    days = sorted(p for p in backup_dir().iterdir() if p.is_dir() and not p.name.endswith(".partial"))
    for old in days[:-keep] if keep > 0 else days:
        shutil.rmtree(old, ignore_errors=True)


def run_all() -> None:
    db = SessionLocal()
    try:
        purged = purge_expired(db)
        swept = sweep_orphans(db)
        if purged or swept:
            compact(db)
    finally:
        db.close()
    if get_settings().backup_enabled:
        backup_now()


async def maintenance_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(run_all)
        except Exception:  # noqa: BLE001
            log.exception("maintenance failed")
        await asyncio.sleep(6 * 3600)  # backups are once per day; the rest is cheap
