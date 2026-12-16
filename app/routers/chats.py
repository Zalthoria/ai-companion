import json
import logging

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import engine, llm
from ..auth import current_user, owned_or_404
from ..cards import apply_macros
from ..db import SessionLocal, get_db
from ..memory import context, longterm, scene, summarizer
from ..models import Character, Chat, ChatParticipant, MemoryItem, Message, Persona, Summary, User, utcnow
from ..schemas import ChatCreate, ChatOut, ChatUpdate, EditMessage, MemoryIn, MemoryOut, MessageOut, SendMessage

router = APIRouter(prefix="/api/chats", tags=["chats"])
log = logging.getLogger("aic.chats")


def _out(chat: Chat) -> ChatOut:
    o = ChatOut.model_validate(chat)
    o.character_ids = [p.character_id for p in chat.participants]
    return o


def _owner_name(db: Session, chat: Chat) -> str:
    u = db.get(User, chat.owner_id)
    return u.username if u else "User"


@router.get("", response_model=list[ChatOut])
def list_chats(all_users: bool = False, user: User = Depends(current_user), db: Session = Depends(get_db)):
    q = select(Chat).where(Chat.deleted_at.is_(None))
    if not (all_users and user.is_admin):
        q = q.where(Chat.owner_id == user.id)
    return [_out(c) for c in db.scalars(q.order_by(Chat.updated_at.desc())).all()]


@router.post("", response_model=ChatOut)
def create_chat(body: ChatCreate, user: User = Depends(current_user), db: Session = Depends(get_db)):
    chars = [owned_or_404(db, Character, cid, user) for cid in body.character_ids]
    persona_id = body.persona_id
    if persona_id:
        owned_or_404(db, Persona, persona_id, user)
    else:
        default = db.scalars(select(Persona).where(Persona.owner_id == user.id, Persona.is_default.is_(True))).first()
        persona_id = default.id if default else None
    title = body.title or (chars[0].name if body.mode == "companion" else "Scenario: " + ", ".join(c.name for c in chars))
    chat = Chat(
        owner_id=user.id, title=title, mode=body.mode, persona_id=persona_id, premise=body.premise,
        narrator_style=body.narrator_style, author_note=body.author_note, proactive=body.proactive,
    )
    chat.participants = [ChatParticipant(character_id=c.id, position=i) for i, c in enumerate(chars)]
    db.add(chat)
    db.commit()
    cast = context.load_cast(db, chat, user.username)
    chat.scene = scene.initial_scene(cast)
    db.commit()
    if body.mode == "companion" and chars[0].first_message.strip():
        engine.add_message(db, chat, "assistant", apply_macros(chars[0].first_message, chars[0].name, cast.user_name), character_id=chars[0].id)
    return _out(chat)


@router.get("/{chat_id}", response_model=ChatOut)
def get_chat(chat_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return _out(owned_or_404(db, Chat, chat_id, user))


@router.patch("/{chat_id}", response_model=ChatOut)
def update_chat(chat_id: int, body: ChatUpdate, user: User = Depends(current_user), db: Session = Depends(get_db)):
    chat = owned_or_404(db, Chat, chat_id, user)
    data = body.model_dump(exclude_unset=True)
    if data.get("persona_id"):
        owned_or_404(db, Persona, data["persona_id"], user)
    for k, v in data.items():
        setattr(chat, k, v)
    db.commit()
    return _out(chat)


@router.delete("/{chat_id}")
def delete_chat(chat_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Moves the chat to the Trash (restorable for 30 days)."""
    chat = owned_or_404(db, Chat, chat_id, user)
    chat.deleted_at = utcnow()
    db.commit()
    return {"ok": True}


@router.get("/{chat_id}/messages", response_model=list[MessageOut])
def list_messages(chat_id: int, before: int | None = None, limit: int = 100, user: User = Depends(current_user), db: Session = Depends(get_db)):
    owned_or_404(db, Chat, chat_id, user)
    q = select(Message).where(Message.chat_id == chat_id, Message.role != "system")
    if before:
        q = q.where(Message.id < before)
    rows = db.scalars(q.order_by(Message.id.desc()).limit(min(limit, 500))).all()
    return rows[::-1]


# --- Streaming turns ----------------------------------------------------------

def _sse(ev: dict) -> str:
    return f"data: {json.dumps(ev, ensure_ascii=False, default=str)}\n\n"


def _stream(chat_id: int, user_text: str | None, regenerate: bool = False, continue_id: int | None = None):
    """SSE generator. Uses its own DB session because it outlives the request scope."""

    async def gen():
        lock = engine.chat_lock(chat_id)
        if lock.locked():
            yield _sse({"status": "Updating memory from the last turn…"})
        async with lock:
            db = SessionLocal()
            try:
                chat = db.get(Chat, chat_id)
                owner = _owner_name(db, chat)
                if regenerate:
                    last = db.scalars(select(Message).where(Message.chat_id == chat_id).order_by(Message.id.desc()).limit(1)).first()
                    if last and last.role == "assistant":
                        summarizer.invalidate_from(db, chat_id, last.id)
                        db.delete(last)
                        db.commit()
                if user_text is not None:
                    m = engine.add_message(db, chat, "user", user_text)
                    yield _sse({"user_message_id": m.id})
                cont = None
                if continue_id is not None:
                    cont = db.get(Message, continue_id)
                    last = db.scalars(select(Message).where(Message.chat_id == chat_id).order_by(Message.id.desc()).limit(1)).first()
                    if not cont or cont.chat_id != chat_id or cont.role != "assistant" or not last or last.id != cont.id:
                        yield _sse({"error": "Only the latest reply can be continued."})
                        return
                    summarizer.invalidate_from(db, chat_id, cont.id)
                async for ev in engine.generate_reply(db, chat, owner, continue_message=cont):
                    yield _sse(ev)
            except llm.LLMError as e:
                yield _sse({"error": str(e)})
                return
            finally:
                db.close()
        engine.schedule_post_turn(chat_id, owner)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/{chat_id}/messages")
def send_message(chat_id: int, body: SendMessage, user: User = Depends(current_user), db: Session = Depends(get_db)):
    owned_or_404(db, Chat, chat_id, user)
    return _stream(chat_id, body.content)


@router.post("/{chat_id}/continue")
def continue_chat(chat_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Have the character/narrator speak without a new user message (e.g. open a scenario)."""
    owned_or_404(db, Chat, chat_id, user)
    return _stream(chat_id, None)


@router.post("/{chat_id}/messages/{mid}/continue")
def continue_message(chat_id: int, mid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Extend a reply that was cut off by the length limit."""
    owned_or_404(db, Chat, chat_id, user)
    return _stream(chat_id, None, continue_id=mid)


@router.post("/{chat_id}/regenerate")
def regenerate(chat_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    owned_or_404(db, Chat, chat_id, user)
    return _stream(chat_id, None, regenerate=True)


def _own_message(db: Session, chat_id: int, mid: int, user: User) -> Message:
    owned_or_404(db, Chat, chat_id, user)
    m = db.get(Message, mid)
    if not m or m.chat_id != chat_id:
        raise HTTPException(404, "Not found")
    return m


@router.put("/{chat_id}/messages/{mid}", response_model=MessageOut)
def edit_message(chat_id: int, mid: int, body: EditMessage, user: User = Depends(current_user), db: Session = Depends(get_db)):
    m = _own_message(db, chat_id, mid, user)
    m.content = body.content
    from .. import tokens

    m.token_count = tokens.count(body.content)
    db.commit()
    summarizer.invalidate_from(db, chat_id, mid)
    return m


@router.delete("/{chat_id}/messages/{mid}")
def delete_message(chat_id: int, mid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    m = _own_message(db, chat_id, mid, user)
    db.delete(m)
    db.commit()
    summarizer.invalidate_from(db, chat_id, mid)
    return {"ok": True}


@router.post("/{chat_id}/suggestions")
async def suggest_replies(chat_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Three possible next lines for the user, written by the local model. Nothing is saved."""
    from ..memory import prompts

    from .. import tokens

    chat = owned_or_404(db, Chat, chat_id, user)
    async with engine.chat_lock(chat_id):
        cast = context.load_cast(db, chat, _owner_name(db, chat))
        # A separate, out-of-character prompt: reusing the roleplay prompt makes the
        # model answer as the character instead of as the user.
        recent = db.scalars(
            select(Message).where(Message.chat_id == chat_id, Message.role != "system").order_by(Message.id.desc()).limit(12)
        ).all()[::-1]
        transcript = "\n".join(f"{cast.speaker(m)}: {tokens.trim_to(m.content, 400)}" for m in recent) or "(nothing yet)"
        last = cast.speaker(recent[-1]) if recent and recent[-1].role != "user" else ", ".join(cast.char_names)
        chars = ", ".join(cast.char_names)
        persona = cast.persona.description.strip() if cast.persona and cast.persona.description.strip() else "no details given"
        sc = chat.scene or {}
        scene_txt = "; ".join(str(x) for x in (sc.get("location"), sc.get("mood")) if x) or "unknown"
        msgs = [
            {"role": "system", "content": prompts.SUGGEST_SYSTEM.format(user=cast.user_name, chars=chars, persona=persona,
                                                                         cast=context.cast_line(cast), scene=scene_txt)},
            {"role": "user", "content": prompts.SUGGEST_REPLIES.format(user=cast.user_name, chars=chars, last=last,
                                                                        transcript=tokens.trim_to(transcript, 3000))},
        ]
        try:
            raw = await llm.complete(msgs, max_tokens=400, temperature=0.9, json_mode=True)
        except llm.LLMError as e:
            raise HTTPException(502, str(e)) from e
    data = llm.parse_json(raw)
    replies = data.get("replies") if isinstance(data, dict) else data if isinstance(data, list) else None
    if not replies:
        replies = [ln.strip(" -•\t") for ln in raw.splitlines() if ln.strip(" -•\t")]
    out = []
    for r in replies:
        r = str(r).strip()
        if r.lower().startswith(cast.user_name.lower() + ":"):
            r = r[len(cast.user_name) + 1:].strip()
        if not r or any(r.startswith(n + ":") for n in cast.char_names):
            continue  # a line for the character, not for the user
        out.append(r[:400])
    out = out[:3]
    if not out:
        raise HTTPException(502, "The model didn't return any suggestions. Try again.")
    return {"replies": out}


# --- Memory inspection --------------------------------------------------------

@router.get("/{chat_id}/memories", response_model=list[MemoryOut])
def list_memories(chat_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    owned_or_404(db, Chat, chat_id, user)
    return db.scalars(select(MemoryItem).where(MemoryItem.chat_id == chat_id).order_by(MemoryItem.pinned.desc(), MemoryItem.id.desc())).all()


@router.post("/{chat_id}/memories", response_model=MemoryOut)
async def add_memory(chat_id: int, body: MemoryIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    chat = owned_or_404(db, Chat, chat_id, user)
    item = await longterm.add_memory(db, chat, body.content, body.kind, body.importance, body.pinned)
    if item is None:
        raise HTTPException(409, "A very similar memory already exists")
    return item


@router.put("/{chat_id}/memories/{mem_id}", response_model=MemoryOut)
async def update_memory(chat_id: int, mem_id: int, body: MemoryIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    owned_or_404(db, Chat, chat_id, user)
    m = db.get(MemoryItem, mem_id)
    if not m or m.chat_id != chat_id:
        raise HTTPException(404, "Not found")
    if m.content != body.content:
        emb = await llm.embed([body.content])
        m.embedding = longterm._to_bytes(emb[0]) if emb else None
    m.content, m.kind, m.importance, m.pinned = body.content, body.kind, body.importance, body.pinned
    db.commit()
    return m


@router.delete("/{chat_id}/memories/{mem_id}")
def delete_memory(chat_id: int, mem_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    owned_or_404(db, Chat, chat_id, user)
    m = db.get(MemoryItem, mem_id)
    if not m or m.chat_id != chat_id:
        raise HTTPException(404, "Not found")
    db.delete(m)
    db.commit()
    return {"ok": True}


@router.get("/{chat_id}/summaries")
def list_summaries(chat_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    owned_or_404(db, Chat, chat_id, user)
    rows = db.scalars(select(Summary).where(Summary.chat_id == chat_id).order_by(Summary.to_message_id)).all()
    return [{"id": s.id, "from": s.from_message_id, "to": s.to_message_id, "level": s.level, "content": s.content, "tokens": s.token_count} for s in rows]


@router.get("/{chat_id}/context")
async def preview_context(chat_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Exactly what the model would see on the next turn, with the token breakdown."""
    chat = owned_or_404(db, Chat, chat_id, user)
    built = await context.build_prompt(db, context.load_cast(db, chat, _owner_name(db, chat)))
    last = chat.last_context or {}
    extra = {k: last[k] for k in ("health", "server_prompt_tokens", "overflow") if k in last}
    return {"stats": {**built.stats, **extra}, "messages": built.messages}
