"""Builds the prompt for each turn within an explicit token budget.

Layout (top to bottom), with what is guaranteed to be included:

  1. System instructions + character sheet(s) + user persona   ALWAYS (pinned)
  2. STORY SO FAR: rolling summaries of older messages          up to budget_summaries
  3. MEMORY: retrieved long-term facts                          up to budget_memories
  4. SCENE: structured scene state                              ALWAYS
  5. Recent messages, verbatim                                  whatever budget is left
  6. Reminder line folded into the newest user message          ALWAYS

Because 1, 4 and 6 are always present, the model can't lose track of who it
is, who it's talking to and where they are, no matter how long the chat gets.
Older messages are summarised (memory/summarizer.py) before they would fall
out of the window instead of silently disappearing.
"""

import json
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import tokens
from ..cards import apply_macros
from ..config import get_settings
from ..models import Character, Chat, Message, Persona, Summary
from . import longterm, prompts

APPEARANCE_ORDER = ["height", "body", "skin", "hair", "eyes", "face", "style", "features", "other"]


@dataclass
class ChatCast:
    chat: Chat
    characters: list[Character]
    persona: Persona | None
    user_name: str

    @property
    def char_names(self) -> list[str]:
        return [c.name for c in self.characters]

    @property
    def lead(self) -> Character:
        return self.characters[0]

    def speaker(self, m: Message) -> str:
        if m.role == "user":
            return self.user_name
        if self.chat.mode == "scenario":
            return "Narrator"
        for c in self.characters:
            if c.id == m.character_id:
                return c.name
        return self.lead.name


@dataclass
class BuiltPrompt:
    messages: list[dict]
    stats: dict = field(default_factory=dict)


def load_cast(db: Session, chat: Chat, fallback_user_name: str = "User") -> ChatCast:
    chars = [p.character for p in chat.participants]
    persona = db.get(Persona, chat.persona_id) if chat.persona_id else None
    return ChatCast(chat, chars, persona, persona.name if persona else fallback_user_name)


def now_str() -> str:
    tz = ZoneInfo(get_settings().timezone)
    return datetime.now(tz).strftime("%A %d %B %Y, %H:%M")


def character_sheet(c: Character, user_name: str = "User") -> str:
    lines = []

    def add(label, value):
        if value and str(value).strip():
            lines.append(f"{label}: {str(value).strip()}")

    add("Summary", c.tagline)
    add("Occupation", c.occupation)
    add("Personality", c.personality)
    appearance = c.appearance or {}
    if appearance:
        keys = [k for k in APPEARANCE_ORDER if appearance.get(k)] + [k for k in appearance if k not in APPEARANCE_ORDER and appearance.get(k)]
        add("Appearance", "; ".join(f"{k}: {appearance[k]}" for k in keys))
    add("Background", c.backstory)
    add("Interests", c.interests)
    add("Daily routine", c.daily_routine)
    add("Relationship with the user", c.relationship_to_user)
    add("Speech style", c.speech_style)
    if c.example_dialogue.strip():
        lines.append("Example of how they talk:\n" + c.example_dialogue.strip())
    gender = f", {c.gender}" if c.gender else ""
    sheet = prompts.CHAR_SHEET.format(name=c.name, age=c.age, gender=gender, fields="\n".join(lines))
    return apply_macros(sheet, c.name, user_name)


def pinned_block(cast: ChatCast) -> str:
    chat = cast.chat
    if chat.mode == "companion":
        head = prompts.COMPANION_SYSTEM.format(char=cast.lead.name, user=cast.user_name, now=now_str())
    else:
        head = prompts.SCENARIO_SYSTEM.format(user=cast.user_name)
    parts = [head, "# CHARACTERS (all adults)"]
    parts += [character_sheet(c, cast.user_name) for c in cast.characters]
    persona_desc = cast.persona.description.strip() if cast.persona and cast.persona.description else ""
    parts.append(f"# THE USER\n{cast.user_name}" + (f": {persona_desc}" if persona_desc else ""))
    if chat.mode == "scenario":
        if chat.premise.strip():
            parts.append("# PREMISE\n" + apply_macros(chat.premise.strip(), cast.lead.name, cast.user_name))
        if chat.narrator_style.strip():
            parts.append("# NARRATION STYLE\n" + apply_macros(chat.narrator_style.strip(), cast.lead.name, cast.user_name))
    return "\n\n".join(parts)


def scene_block(scene: dict) -> str:
    if not scene:
        return ""
    lines = []
    for k in ("location", "time", "mood"):
        if scene.get(k):
            lines.append(f"{k.capitalize()}: {scene[k]}")
    if scene.get("present"):
        lines.append("Present: " + ", ".join(map(str, scene["present"])))
    for k, label in (("activity", "Doing"), ("outfits", "Wearing")):
        v = scene.get(k)
        if isinstance(v, dict) and v:
            lines.append(f"{label}: " + "; ".join(f"{n}: {a}" for n, a in v.items()))
    if scene.get("ongoing"):
        lines.append("Open threads: " + "; ".join(map(str, scene["ongoing"])))
    return "# SCENE (current)\n" + "\n".join(lines) if lines else ""


REPLY_TOKENS = {"short": 0.5, "medium": 1.0, "long": 1.8}  # x max_reply_tokens


def reply_tokens(chat: Chat) -> int:
    return int(get_settings().max_reply_tokens * REPLY_TOKENS.get(chat.reply_length or "medium", 1.0))


def summarized_upto(db: Session, chat_id: int) -> int:
    last = db.scalars(select(Summary.to_message_id).where(Summary.chat_id == chat_id).order_by(Summary.to_message_id.desc()).limit(1)).first()
    return last or 0


def cast_line(cast: ChatCast) -> str:
    """Short who's-who repeated right before every reply, so names don't drift."""
    parts = []
    for c in cast.characters:
        what = c.occupation or c.tagline
        parts.append(f"{c.name} ({c.age}{', ' + what[:60] if what else ''})")
    persona = cast.persona.description.strip().split(".")[0][:80] if cast.persona and cast.persona.description else ""
    user = f"{cast.user_name} (the user{': ' + persona if persona else ''})"
    return "Cast: " + "; ".join(parts + [user]) + "."


def reminder(cast: ChatCast) -> str:
    chat = cast.chat
    scene = chat.scene or {}
    where = f" Location: {scene['location']}." if scene.get("location") else ""
    present = f" Present: {', '.join(map(str, scene['present']))}." if scene.get("present") else ""
    doing = ""
    if isinstance(scene.get("activity"), dict) and scene["activity"]:
        doing = " Doing: " + "; ".join(f"{n}: {a}" for n, a in list(scene["activity"].items())[:4]) + "."
    if chat.mode == "companion":
        who = f"You are {cast.lead.name}, talking with {cast.user_name}."
    else:
        who = f"You are the narrator; {cast.user_name} is the human's character."
    note = f" {chat.author_note.strip()}" if chat.author_note.strip() else ""
    length = " " + prompts.REPLY_LENGTH.get(chat.reply_length or "medium", "")
    return f"[{who} {cast_line(cast)}{where}{present}{doing}{note} {prompts.NO_REPEAT}{length}]"


def _normalise_roles(msgs: list[dict]) -> list[dict]:
    """Many chat templates need strict user/assistant alternation after the system
    message. Merge consecutive same-role turns and make sure a user turn comes first."""
    out: list[dict] = []
    for m in msgs:
        if out and out[-1]["role"] == m["role"] and m["role"] != "system":
            out[-1] = {"role": m["role"], "content": out[-1]["content"] + "\n\n" + m["content"]}
        else:
            out.append(dict(m))
    if len(out) > 1 and out[1]["role"] == "assistant":
        out.insert(1, {"role": "user", "content": "(The conversation begins.)"})
    return out


async def build_prompt(db: Session, cast: ChatCast, extra_instruction: str | None = None) -> BuiltPrompt:
    s = get_settings()
    chat = cast.chat
    total = s.context_size - reply_tokens(chat) - 64  # small safety margin

    pinned = pinned_block(cast)
    scene = scene_block(chat.scene)
    remind = reminder(cast)
    fixed = tokens.count(pinned) + tokens.count(scene) + tokens.count(remind) + 3 * tokens.PER_MESSAGE_OVERHEAD
    if extra_instruction:
        fixed += tokens.count(extra_instruction)

    # Summaries: newest first until the budget is used.
    summaries = db.scalars(select(Summary).where(Summary.chat_id == chat.id).order_by(Summary.to_message_id)).all()
    picked_sums, used = [], 0
    for sm in reversed(summaries):
        if used + sm.token_count > s.budget_summaries:
            break
        picked_sums.insert(0, sm)
        used += sm.token_count
    story = "# STORY SO FAR\n" + "\n\n".join(sm.content for sm in picked_sums) if picked_sums else ""

    # Unsummarised history, newest first.
    after = summarized_upto(db, chat.id)
    history = db.scalars(
        select(Message).where(Message.chat_id == chat.id, Message.id > after, Message.role != "system").order_by(Message.id)
    ).all()

    # Retrieval query: the latest exchange plus the scene.
    query_parts = [m.content for m in history[-3:]] + [scene]
    memories = await longterm.retrieve(db, chat, "\n".join(query_parts), s.budget_memories)
    mem = "# MEMORY (long-term facts)\n" + "\n".join(f"- {m.content}" for m in memories) if memories else ""

    remaining = total - fixed - tokens.count(story) - tokens.count(mem)
    kept: list[Message] = []
    hist_tokens = 0
    for i, m in enumerate(reversed(history)):
        t = (m.token_count or tokens.count(m.content)) + tokens.PER_MESSAGE_OVERHEAD
        if hist_tokens + t > remaining and i >= s.min_recent_messages:
            break
        kept.insert(0, m)
        hist_tokens += t
    dropped = len(history) - len(kept)

    system = "\n\n".join(p for p in (pinned, story, mem, scene) if p)
    msgs = [{"role": "system", "content": system}]
    for m in kept:
        role = "user" if m.role == "user" else "assistant"
        content = m.content
        if role == "assistant" and chat.mode == "companion" and len(cast.characters) > 1:
            content = f"{cast.speaker(m)}: {content}"
        elif role == "user" and s.label_user_turns:
            # Name the speaker so "I"/"you" in the user's lines can't be misread
            # as the character's own words.
            content = f"{cast.user_name}: {content}"
        msgs.append({"role": role, "content": content})

    tail = remind + ("\n" + extra_instruction if extra_instruction else "")
    if msgs[-1]["role"] == "user":
        msgs[-1]["content"] = f"{tail}\n\n{msgs[-1]['content']}"
    else:
        msgs.append({"role": "user", "content": tail})
    msgs = _normalise_roles(msgs)

    stats = {
        "context_size": s.context_size,
        "reply_reserved": reply_tokens(chat),
        "pinned": tokens.count(pinned),
        "scene": tokens.count(scene),
        "summaries": tokens.count(story),
        "summaries_used": len(picked_sums),
        "summaries_total": len(summaries),
        "memories": tokens.count(mem),
        "memories_used": len(memories),
        "history": hist_tokens,
        "history_messages": len(kept),
        "history_dropped_unsummarised": dropped,
        "total": tokens.count_messages(msgs),
    }
    return BuiltPrompt(msgs, stats)


def prompt_preview(built: BuiltPrompt) -> str:
    return json.dumps(built.messages, ensure_ascii=False, indent=1)
