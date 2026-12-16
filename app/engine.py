"""One chat turn: build prompt -> stream reply -> save -> background bookkeeping.

Bookkeeping (scene update, fact extraction, summaries) runs after the reply
has streamed, under a per-chat lock, so the next turn always sees fresh state.
On a single GPU these calls queue behind generation; each can be switched off
in settings.
"""

import asyncio
import logging
import re
from collections import defaultdict
from collections.abc import AsyncIterator
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import llm, tokens
from .config import get_settings
from .db import SessionLocal
from .memory import context, longterm, scene, summarizer
from .models import Chat, MemoryItem, Message, User, utcnow

log = logging.getLogger("aic.engine")
_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
_bg_tasks: set[asyncio.Task] = set()


def chat_lock(chat_id: int) -> asyncio.Lock:
    return _locks[chat_id]


def _stop_strings(cast: context.ChatCast) -> list[str]:
    # Stop if the model starts writing the user's turn.
    return [f"\n{cast.user_name}:", f"\n**{cast.user_name}:**"]


_SENT_END = re.compile(r'[.!?\u2026"\u201d*\n)]')
_ANY_PUNCT = re.compile(r'[,;:\u2014\u2013]|^-+$')
_WORD = re.compile(r"[A-Za-z\u00C0-\u024F']+")


def degenerate_at(text: str, max_bare: int = 45, max_sentence: int = 110, window: int = 160, min_unique: float = 0.18) -> int | None:
    """If the reply has gone off the rails, return where to cut it; else None.

    Two failure shapes from small local models: a run-on list of words with no
    punctuation at all (over-penalised sampling), and a loop of the same few
    words (under-penalised). Real prose and dialogue hit a comma or full stop
    long before 45 words, and a full stop long before 110.
    """
    bare = sent = 0
    last_end = 0
    for m in re.finditer(r"\S+", text):
        tok = m.group()
        bare += 1
        sent += 1
        if _SENT_END.search(tok):
            bare = sent = 0
            last_end = m.end()
        elif _ANY_PUNCT.search(tok):
            bare = 0
        if bare > max_bare or sent > max_sentence:
            return last_end
    words = _WORD.findall(text.lower())
    if len(words) >= window:
        tail = words[-window:]
        if len(set(tail)) / window < min_unique:
            # Cut back to the last sentence end before the looping tail began.
            approx = len(text) * (len(words) - window) // len(words)
            cut = max((m.end() for m in _SENT_END.finditer(text, 0, approx)), default=0)
            return cut
    return None


def _clean_reply(text: str, cast: context.ChatCast) -> str:
    text = text.strip()
    prefixes = [f"{cast.lead.name}:", f"**{cast.lead.name}:**"] if cast.chat.mode == "companion" else ["Narrator:", "**Narrator:**"]
    for prefix in prefixes:
        if text.startswith(prefix):
            text = text[len(prefix):].lstrip()
            break
    return text



FACT_WINDOW = 8  # post_turn extracts facts from the last 8 messages


def forget_message(db: Session, chat: Chat, message_id: int, *, delete: bool) -> None:
    """A message is being deleted, edited or regenerated: take back what memory
    learned from it, so a bad reply can't live on in summaries, facts or scene.

    - summaries covering it or anything later are dropped (rebuilt later);
    - unpinned facts extracted from a window that contained it are dropped;
    - if it is the latest message, the scene rolls back to the one before it.
    Commits. If `delete`, also deletes the message itself.
    """
    window_ids = db.scalars(
        select(Message.id).where(Message.chat_id == chat.id, Message.id >= message_id).order_by(Message.id).limit(FACT_WINDOW)
    ).all()
    if window_ids:
        for mem in db.scalars(
            select(MemoryItem).where(
                MemoryItem.chat_id == chat.id, MemoryItem.pinned.is_(False), MemoryItem.source_message_id.in_(window_ids)
            )
        ).all():
            db.delete(mem)
    latest = db.scalars(select(Message.id).where(Message.chat_id == chat.id).order_by(Message.id.desc()).limit(1)).first()
    if latest == message_id:
        prev = db.scalars(
            select(Message).where(Message.chat_id == chat.id, Message.id < message_id).order_by(Message.id.desc()).limit(1)
        ).first()
        if prev is not None and prev.scene_snapshot:
            chat.scene = dict(prev.scene_snapshot)
    if delete:
        m = db.get(Message, message_id)
        if m is not None:
            db.delete(m)
    db.commit()
    summarizer.invalidate_from(db, chat.id, message_id)

def add_message(db: Session, chat: Chat, role: str, content: str, character_id=None, proactive=False) -> Message:
    m = Message(
        chat_id=chat.id, role=role, content=content, character_id=character_id, proactive=proactive,
        token_count=tokens.count(content), scene_snapshot=dict(chat.scene or {}),
    )
    db.add(m)
    if role == "user":
        chat.user_turns += 1
        chat.last_user_at = utcnow()
    chat.updated_at = utcnow()
    db.commit()
    return m


async def generate_reply(db: Session, chat: Chat, user_fallback_name: str, extra_instruction: str | None = None,
                         proactive: bool = False, continue_message: Message | None = None) -> AsyncIterator[dict]:
    """Stream events: {"delta": str} ... then {"done": message_id, "truncated": bool}.
    With continue_message, the new text is appended to that (cut-off) message.
    Caller must hold chat_lock(chat.id)."""
    from .memory import prompts

    cast = context.load_cast(db, chat, user_fallback_name)
    if continue_message is not None:
        extra_instruction = prompts.CONTINUE
    built = await context.build_prompt(db, cast, extra_instruction)
    keep = {k: v for k, v in (chat.last_context or {}).items() if k == "health"}
    chat.last_context = {**built.stats, **keep}
    db.commit()
    yield {"stats": built.stats}

    parts: list[str] = []
    meta: dict = {}
    guard = get_settings().degeneration_guard
    derailed = False
    seen = 0
    stream = llm.stream_chat(built.messages, stop=_stop_strings(cast), meta=meta, max_tokens=context.reply_tokens(chat))
    try:
        async for delta in stream:
            parts.append(delta)
            yield {"delta": delta}
            seen += len(delta)
            if guard and seen >= 200:  # check every ~200 chars, not every token
                seen = 0
                joined = "".join(parts)
                cut = degenerate_at(joined)
                if cut is not None:
                    parts = [joined[:cut]]
                    derailed = True
                    break
    finally:
        await stream.aclose()  # closes the HTTP stream so the model stops generating
    if not derailed and guard:
        joined = "".join(parts)
        cut = degenerate_at(joined)
        if cut is not None:
            parts = [joined[:cut]]
            derailed = True
    if derailed:
        log.warning("reply derailed (run-on or looping); stopped and trimmed to %d chars", len("".join(parts)))
        yield {"warning": "The reply started rambling, so it was stopped and trimmed. Tap Retry if it reads oddly."}
    truncated = meta.get("finish_reason") == "length" and not derailed
    actual = meta.get("prompt_tokens")
    if actual:
        stats = dict(chat.last_context or {})
        stats["server_prompt_tokens"] = actual
        limit = get_settings().context_size - context.reply_tokens(chat)
        stats["overflow"] = actual > limit
        if actual > limit:
            log.warning("prompt was %d tokens, over the %d budget: the model server may have cut its start", actual, limit)
        chat.last_context = stats
        tokens.calibrate(built.stats.get("total", 0), actual)
    text = _clean_reply("".join(parts), cast)
    if not text:
        yield {"error": "The reply went off the rails before it said anything useful. Tap Retry." if derailed else "The model returned an empty reply."}
        return
    if continue_message is not None:
        prev = continue_message.content
        sep = "" if prev.endswith((" ", "\n")) or text.startswith((" ", ",", ".", "!", "?", ";", ":")) else " "
        continue_message.content = prev + sep + text
        continue_message.token_count = tokens.count(continue_message.content)
        continue_message.truncated = truncated
        db.commit()
        yield {"done": continue_message.id, "truncated": truncated}
        return
    char_id = cast.lead.id if chat.mode == "companion" else None
    msg = add_message(db, chat, "assistant", text, character_id=char_id, proactive=proactive)
    msg.truncated = truncated
    db.commit()
    yield {"done": msg.id, "truncated": truncated}


async def post_turn(chat_id: int, user_fallback_name: str) -> None:
    """Scene update, fact extraction and summaries. Runs holding the chat lock."""
    s = get_settings()
    async with chat_lock(chat_id):
        db = SessionLocal()
        try:
            chat = db.get(Chat, chat_id)
            if chat is None:
                return
            cast = context.load_cast(db, chat, user_fallback_name)
            recent = db.scalars(
                select(Message).where(Message.chat_id == chat_id, Message.role != "system").order_by(Message.id.desc()).limit(8)
            ).all()[::-1]
            health = dict((chat.last_context or {}).get("health") or {})
            if s.scene_tracking and recent:
                new = await scene.update_scene(cast, recent[-2:])
                if new is not None:
                    chat.scene = new
                    if recent[-1].role == "assistant":
                        recent[-1].scene_snapshot = new  # what the character "saw" for this message
                    health["scene"] = "ok"
                    health["scene_fail_streak"] = 0
                else:
                    health["scene"] = "failed"
                    health["scene_fail_streak"] = int(health.get("scene_fail_streak", 0)) + 1
                db.commit()
            if s.fact_extraction and chat.user_turns % max(1, s.fact_extraction_every) == 0:
                health["facts_added_last"] = await longterm.extract_facts(
                    db, chat, cast.user_name, cast.char_names, recent[-2 * s.fact_extraction_every:], cast.speaker)
            # Catch up if several chunks are pending (e.g. after imports or edits).
            for _ in range(4):
                if not await summarizer.maybe_summarize(db, cast):
                    break
            health["checked_at"] = utcnow().isoformat()
            chat.last_context = {**(chat.last_context or {}), "health": health}
            db.commit()
        except Exception:  # noqa: BLE001 - background work must never crash the server
            log.exception("post-turn bookkeeping failed for chat %s", chat_id)
        finally:
            db.close()


def schedule_post_turn(chat_id: int, user_fallback_name: str) -> None:
    t = asyncio.create_task(post_turn(chat_id, user_fallback_name))
    _bg_tasks.add(t)
    t.add_done_callback(_bg_tasks.discard)


# --- Companion mode: proactive messages ---------------------------------

def _idle_text(delta: timedelta) -> str:
    h = delta.total_seconds() / 3600
    return f"{int(h)} hours" if h >= 2 else f"{int(delta.total_seconds() // 60)} minutes"


async def proactive_tick(min_idle: timedelta = timedelta(hours=3), max_idle: timedelta = timedelta(days=2)) -> int:
    """Send one unprompted message per idle companion chat that opted in.
    Basic version: fixed idle window; one nudge per silence (won't repeat
    until the user writes again)."""
    from .memory import prompts

    sent = 0
    db = SessionLocal()
    try:
        chats = db.scalars(select(Chat).where(Chat.mode == "companion", Chat.proactive.is_(True))).all()
        now = utcnow()
        for chat in chats:
            if not chat.last_user_at:
                continue
            last_user = chat.last_user_at if chat.last_user_at.tzinfo else chat.last_user_at.replace(tzinfo=now.tzinfo)
            idle = now - last_user
            if not (min_idle <= idle <= max_idle):
                continue
            last = db.scalars(select(Message).where(Message.chat_id == chat.id).order_by(Message.id.desc()).limit(1)).first()
            if last and last.proactive:
                continue
            lock = chat_lock(chat.id)
            if lock.locked():
                continue
            async with lock:
                owner = db.get(User, chat.owner_id)
                cast = context.load_cast(db, chat, owner.username if owner else "User")
                instr = prompts.PROACTIVE.format(user=cast.user_name, idle=_idle_text(idle), now=context.now_str())
                async for ev in generate_reply(db, chat, cast.user_name, extra_instruction=instr, proactive=True):
                    if "done" in ev:
                        sent += 1
    finally:
        db.close()
    return sent


async def proactive_loop() -> None:
    s = get_settings()
    from . import crypto

    while True:
        await asyncio.sleep(s.proactive_check_minutes * 60)
        if not crypto.is_unlocked():
            continue
        try:
            n = await proactive_tick()
            if n:
                log.info("sent %d proactive message(s)", n)
        except Exception:  # noqa: BLE001
            log.exception("proactive tick failed")
