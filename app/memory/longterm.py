"""Long-term memory: durable facts extracted from the chat, retrieved by relevance.

Uses embeddings when an embedding endpoint is configured; otherwise falls back
to keyword overlap, which is weaker but needs nothing extra running.
"""

import logging
import math
import re
from collections import Counter

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import llm, tokens
from ..config import get_settings
from ..models import Chat, MemoryItem, Message, utcnow
from . import prompts

log = logging.getLogger("aic.memory")

_WORD = re.compile(r"[a-z0-9']+")
_STOP = set(
    "a an the and or but if of to in on at for with by from as is are was were be been being i you he she they we it "
    "me him her them us my your his their our its this that these those do does did have has had not no so just very "
    "what who when where why how can could would should will shall may might must about into out up down over then".split()
)


def _terms(text: str) -> list[str]:
    return [w for w in _WORD.findall(text.lower()) if w not in _STOP and len(w) > 1]


def _vec(b: bytes | None) -> np.ndarray | None:
    if not b:
        return None
    return np.frombuffer(b, dtype=np.float32)


def _to_bytes(v: list[float]) -> bytes:
    a = np.asarray(v, dtype=np.float32)
    n = np.linalg.norm(a)
    return (a / n if n else a).astype(np.float32).tobytes()


def _lexical_scores(query: str, docs: list[str]) -> list[float]:
    q = Counter(_terms(query))
    if not q:
        return [0.0] * len(docs)
    df = Counter()
    doc_terms = [set(_terms(d)) for d in docs]
    for t in doc_terms:
        df.update(t)
    n = len(docs) or 1
    out = []
    for t in doc_terms:
        s = sum(math.log(1 + n / df[w]) for w in q if w in t)
        out.append(s / (1 + math.log(1 + len(t))))
    m = max(out) if out else 0
    return [x / m if m else 0.0 for x in out]


async def retrieve(db: Session, chat: Chat, query: str, budget_tokens: int) -> list[MemoryItem]:
    """Pinned memories first, then the most relevant ones, within the token budget."""
    s = get_settings()
    items = db.scalars(select(MemoryItem).where(MemoryItem.chat_id == chat.id)).all()
    if not items:
        return []
    pinned = [m for m in items if m.pinned]
    rest = [m for m in items if not m.pinned]

    scores: list[float] = []
    if rest:
        qv = None
        if s.embed_base_url:
            got = await llm.embed([query])
            if got:
                qv = np.asarray(got[0], dtype=np.float32)
                qv /= np.linalg.norm(qv) or 1
        if qv is not None:
            # Backfill memories saved before embeddings were switched on.
            missing = [m for m in rest if not m.embedding][:64]
            if missing:
                got = await llm.embed([m.content for m in missing])
                if got:
                    for m, v in zip(missing, got):
                        m.embedding = _to_bytes(v)
                    db.commit()
        if qv is not None and all(m.embedding for m in rest):
            sims = [float(np.dot(qv, _vec(m.embedding))) if len(_vec(m.embedding)) == len(qv) else 0.0 for m in rest]
        else:
            sims = _lexical_scores(query, [m.content for m in rest])
        scores = [sim + 0.2 * m.importance for sim, m in zip(sims, rest)]

    ranked = [m for _, m in sorted(zip(scores, rest), key=lambda x: -x[0])][: s.memory_top_k]
    chosen, used = [], 0
    for m in pinned + ranked:
        t = tokens.count(m.content) + 2
        if used + t > budget_tokens:
            continue
        chosen.append(m)
        used += t
    now = utcnow()
    for m in chosen:
        m.last_used_at = now
    db.commit()
    return chosen


def _near_duplicate(a: str, b: str) -> bool:
    ta, tb = set(_terms(a)), set(_terms(b))
    if not ta or not tb:
        return a.strip().lower() == b.strip().lower()
    return len(ta & tb) / len(ta | tb) > 0.75


async def add_memory(db: Session, chat: Chat, content: str, kind="fact", importance=0.5, pinned=False, source_message_id=None) -> MemoryItem | None:
    existing = db.scalars(select(MemoryItem).where(MemoryItem.chat_id == chat.id)).all()
    if any(_near_duplicate(content, m.content) for m in existing):
        return None
    emb = await llm.embed([content])
    if emb and existing and any(m.embedding for m in existing):
        v = np.frombuffer(_to_bytes(emb[0]), dtype=np.float32)
        for m in existing:
            mv = _vec(m.embedding)
            if mv is not None and len(mv) == len(v) and float(np.dot(v, mv)) > 0.93:
                return None
    item = MemoryItem(
        chat_id=chat.id, owner_id=chat.owner_id, content=content.strip(), kind=kind,
        importance=max(0.0, min(1.0, float(importance))), pinned=pinned, source_message_id=source_message_id,
        embedding=_to_bytes(emb[0]) if emb else None,
    )
    db.add(item)
    db.commit()
    return item


async def extract_facts(db: Session, chat: Chat, user_name: str, char_names: list[str], recent: list[Message], speaker_name) -> int:
    """Ask the model for new durable facts from the recent messages. Returns how many were stored."""
    if not recent:
        return 0
    known = db.scalars(
        select(MemoryItem.content).where(MemoryItem.chat_id == chat.id).order_by(MemoryItem.id.desc()).limit(40)
    ).all()
    transcript = "\n".join(f"{speaker_name(m)}: {m.content}" for m in recent)
    prompt = prompts.EXTRACT_FACTS.format(
        user=user_name, chars=", ".join(char_names), known="\n".join(f"- {k}" for k in known) or "(none)",
        transcript=tokens.trim_to(transcript, 3000),
    )
    try:
        raw = await llm.complete([{"role": "user", "content": prompt}], max_tokens=800, temperature=0.2, json_mode=True)
    except llm.LLMError as e:
        log.warning("fact extraction failed: %s", e)
        return 0
    data = llm.parse_json(raw)
    facts = data.get("facts", []) if isinstance(data, dict) else data if isinstance(data, list) else []
    n = 0
    for f in facts[:10]:
        if isinstance(f, str):
            f = {"content": f}
        if not isinstance(f, dict) or not str(f.get("content", "")).strip():
            continue
        kind = f.get("kind") if f.get("kind") in {"fact", "preference", "event", "relationship", "promise"} else "fact"
        try:
            imp = float(f.get("importance", 0.5))
        except (TypeError, ValueError):
            imp = 0.5
        if await add_memory(db, chat, str(f["content"])[:500], kind, imp, source_message_id=recent[-1].id):
            n += 1
    log.info("chat %s: stored %d new memories", chat.id, n)
    return n
