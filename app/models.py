"""Database tables.

Private columns use Encrypted* types (see app/crypto.py): they are stored as
AES-GCM ciphertext and only readable while the server is unlocked.

Every user-owned row carries `owner_id` so the app is multi-user from day one.
Admins can read any chat (an explicit product decision for now); a future
public release would revisit this, e.g. with per-user encryption.
"""

from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base
from .enctypes import EncryptedBytes, EncryptedJSON, EncryptedText


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuthSession(Base):
    __tablename__ = "auth_sessions"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # sha256 of the cookie token
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Persona(Base):
    """Who the user is in the story. Pinned into every prompt."""

    __tablename__ = "personas"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(EncryptedText)
    description: Mapped[str] = mapped_column(EncryptedText, default="")
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Character(Base):
    __tablename__ = "characters"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(EncryptedText)
    age: Mapped[int] = mapped_column(Integer)  # validated >= 18 everywhere it is written
    gender: Mapped[str] = mapped_column(EncryptedText, default="")
    tagline: Mapped[str] = mapped_column(EncryptedText, default="")
    personality: Mapped[str] = mapped_column(EncryptedText, default="")
    backstory: Mapped[str] = mapped_column(EncryptedText, default="")
    speech_style: Mapped[str] = mapped_column(EncryptedText, default="")
    example_dialogue: Mapped[str] = mapped_column(EncryptedText, default="")
    first_message: Mapped[str] = mapped_column(EncryptedText, default="")
    # Companion-mode "own life"
    occupation: Mapped[str] = mapped_column(EncryptedText, default="")
    daily_routine: Mapped[str] = mapped_column(EncryptedText, default="")  # free text, e.g. "07:00 gym, 09:00-18:00 work..."
    interests: Mapped[str] = mapped_column(EncryptedText, default="")
    relationship_to_user: Mapped[str] = mapped_column(EncryptedText, default="")
    # Structured appearance: drives image prompts later. Keys are free-form but
    # the UI offers hair, eyes, body, height, skin, style, features, other.
    appearance: Mapped[dict] = mapped_column(EncryptedJSON, default=dict)
    avatar_media_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tags: Mapped[list] = mapped_column(EncryptedJSON, default=list)
    # Anything from imported cards we don't model yet (round-trip safety)
    extensions: Mapped[dict] = mapped_column(EncryptedJSON, default=dict)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)  # in Trash
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Chat(Base):
    __tablename__ = "chats"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(EncryptedText, default="")
    mode: Mapped[str] = mapped_column(String(20), default="companion")  # companion | scenario
    persona_id: Mapped[int | None] = mapped_column(ForeignKey("personas.id", ondelete="SET NULL"), nullable=True)
    # Scenario mode
    premise: Mapped[str] = mapped_column(EncryptedText, default="")
    narrator_style: Mapped[str] = mapped_column(EncryptedText, default="")
    # Structured scene state, updated after every turn (see memory/scene.py).
    scene: Mapped[dict] = mapped_column(EncryptedJSON, default=dict)
    # Per-chat extra instructions ("author's note"), injected near the end.
    author_note: Mapped[str] = mapped_column(EncryptedText, default="")
    proactive: Mapped[bool] = mapped_column(Boolean, default=False)
    reply_length: Mapped[str | None] = mapped_column(String(10), nullable=True, default="medium")  # short | medium | long
    user_turns: Mapped[int] = mapped_column(Integer, default=0)
    last_context: Mapped[dict] = mapped_column(EncryptedJSON, default=dict)  # token breakdown of the last prompt
    last_user_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)  # in Trash
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    participants: Mapped[list["ChatParticipant"]] = relationship(
        back_populates="chat", cascade="all, delete-orphan", order_by="ChatParticipant.position"
    )


class ChatParticipant(Base):
    __tablename__ = "chat_participants"
    id: Mapped[int] = mapped_column(primary_key=True)
    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"), index=True)
    character_id: Mapped[int] = mapped_column(ForeignKey("characters.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer, default=0)
    chat: Mapped[Chat] = relationship(back_populates="participants")
    character: Mapped[Character] = relationship()


class Message(Base):
    __tablename__ = "messages"
    # Never reuse ids: summaries refer to message id ranges.
    __table_args__ = {"sqlite_autoincrement": True}
    id: Mapped[int] = mapped_column(primary_key=True)
    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(20))  # user | assistant | system
    content: Mapped[str] = mapped_column(EncryptedText)
    # Which character spoke (companion mode) or null for narrator/user.
    character_id: Mapped[int | None] = mapped_column(ForeignKey("characters.id", ondelete="SET NULL"), nullable=True)
    proactive: Mapped[bool] = mapped_column(Boolean, default=False)
    truncated: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)  # hit the length cap
    # Snapshot of what the character "saw" when writing this message. This is
    # the seam for scene-aware image generation later.
    scene_snapshot: Mapped[dict] = mapped_column(EncryptedJSON, default=dict)
    token_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Summary(Base):
    """Rolling summary of a contiguous range of messages."""

    __tablename__ = "summaries"
    id: Mapped[int] = mapped_column(primary_key=True)
    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"), index=True)
    from_message_id: Mapped[int] = mapped_column(Integer)
    to_message_id: Mapped[int] = mapped_column(Integer)
    level: Mapped[int] = mapped_column(Integer, default=0)  # 0 = chunk summary, 1+ = summary of summaries
    content: Mapped[str] = mapped_column(EncryptedText)
    token_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MemoryItem(Base):
    """A durable fact for long-term retrieval."""

    __tablename__ = "memory_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"), index=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    content: Mapped[str] = mapped_column(EncryptedText)
    kind: Mapped[str] = mapped_column(String(30), default="fact")  # fact | event | preference | relationship | promise
    importance: Mapped[float] = mapped_column(Float, default=0.5)
    pinned: Mapped[bool] = mapped_column(Boolean, default=False)  # always included
    source_message_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    embedding: Mapped[bytes | None] = mapped_column(EncryptedBytes, nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Media(Base):
    """An image (avatar now, generated images later).

    The file is stored encrypted at <data_dir>/media/<id>.bin and only served
    through an authenticated route to its owner or an admin. Ids are random,
    so they can't be guessed, and there is no public URL.
    """

    __tablename__ = "media"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    chat_id: Mapped[int | None] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"), nullable=True, index=True)
    message_id: Mapped[int | None] = mapped_column(ForeignKey("messages.id", ondelete="SET NULL"), nullable=True)
    kind: Mapped[str] = mapped_column(String(20), default="avatar")  # avatar | reference | generated
    mime: Mapped[str] = mapped_column(String(50), default="image/png")
    # Prompt/scene used to generate it (encrypted). Empty for uploads.
    meta: Mapped[dict] = mapped_column(EncryptedJSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
