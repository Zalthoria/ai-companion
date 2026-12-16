"""Rolling summaries: compress the oldest unsummarised messages before they
would fall out of the context window, and merge old summaries when the
summary budget fills up (a simple two-level hierarchy)."""

import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import llm, tokens
from ..config import get_settings
from ..models import Message, Summary
from . import prompts
from .context import ChatCast, summarized_upto

log = logging.getLogger("aic.summary")


def effective_trigger() -> int:
    """Summarise well before history would overflow, even if the configured
    trigger is too high for a small context (e.g. 8k on Ollama)."""
    s = get_settings()
    # Rough room left for verbatim history after the fixed parts (~1500 for sheet + scene).
    room = s.context_size - s.max_reply_tokens - s.budget_summaries - s.budget_memories - 1500
    return max(500, min(s.summarize_trigger_tokens, int(room * 0.7)))


async def maybe_summarize(db: Session, cast: ChatCast, keep_recent: int | None = None) -> bool:
    """Summarise one chunk if unsummarised history is over the trigger. Returns True if it did."""
    s = get_settings()
    keep_recent = s.min_recent_messages if keep_recent is None else keep_recent
    chat = cast.chat
    after = summarized_upto(db, chat.id)
    pending = db.scalars(
        select(Message).where(Message.chat_id == chat.id, Message.id > after, Message.role != "system").order_by(Message.id)
    ).all()
    pending_tokens = sum(m.token_count or tokens.count(m.content) for m in pending)
    if pending_tokens <= effective_trigger() or len(pending) <= keep_recent:
        return False

    chunk = pending[: min(s.summarize_chunk_messages, len(pending) - keep_recent)]
    if not chunk:
        return False
    prev = db.scalars(select(Summary).where(Summary.chat_id == chat.id).order_by(Summary.to_message_id.desc()).limit(1)).first()
    prev_ctx = f"WHAT HAPPENED JUST BEFORE (for context only, don't repeat it):\n{prev.content}\n\n" if prev else ""
    transcript = "\n".join(f"{cast.speaker(m)}: {m.content}" for m in chunk)
    prompt = prompts.SUMMARIZE.format(
        user=cast.user_name, chars=", ".join(cast.char_names), words=220,
        previous_context=prev_ctx, transcript=tokens.trim_to(transcript, 6000),
    )
    try:
        text = (await llm.complete([{"role": "user", "content": prompt}], max_tokens=450, temperature=0.2)).strip()
    except llm.LLMError as e:
        log.warning("summary failed: %s", e)
        return False
    if not text:
        return False
    db.add(Summary(chat_id=chat.id, from_message_id=chunk[0].id, to_message_id=chunk[-1].id, content=text, token_count=tokens.count(text)))
    db.commit()
    log.info("chat %s: summarised messages %s-%s", chat.id, chunk[0].id, chunk[-1].id)
    await maybe_consolidate(db, cast)
    return True


async def maybe_consolidate(db: Session, cast: ChatCast) -> bool:
    """When summaries exceed their budget, merge the oldest half into one."""
    s = get_settings()
    sums = db.scalars(select(Summary).where(Summary.chat_id == cast.chat.id).order_by(Summary.to_message_id)).all()
    if sum(x.token_count for x in sums) <= s.budget_summaries or len(sums) < 3:
        return False
    old = sums[: len(sums) // 2 + 1]
    prompt = prompts.CONSOLIDATE.format(words=300, summaries="\n\n".join(x.content for x in old))
    try:
        text = (await llm.complete([{"role": "user", "content": prompt}], max_tokens=550, temperature=0.2)).strip()
    except llm.LLMError as e:
        log.warning("consolidation failed: %s", e)
        return False
    if not text:
        return False
    merged = Summary(
        chat_id=cast.chat.id, from_message_id=old[0].from_message_id, to_message_id=old[-1].to_message_id,
        level=max(x.level for x in old) + 1, content=text, token_count=tokens.count(text),
    )
    for x in old:
        db.delete(x)
    db.add(merged)
    db.commit()
    return True


def invalidate_from(db: Session, chat_id: int, message_id: int) -> None:
    """A message was edited/deleted: drop summaries that cover it or anything after."""
    for sm in db.scalars(select(Summary).where(Summary.chat_id == chat_id, Summary.to_message_id >= message_id)).all():
        db.delete(sm)
    db.commit()
