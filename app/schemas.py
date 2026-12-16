"""Request/response shapes and validation rules."""

import re
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MIN_AGE = 18

# Phrases that state a character's own age as under 18, e.g. "she is 16",
# "a 17-year-old", "aged 15", "I'm 14". Deliberately anchored to self-
# description so "her 5-year-old brother" in a backstory does not trip it.
_MINOR_AGE_PATTERNS = [
    re.compile(r"\b(?:i\s*am|i'm|im|is|was|aged?|age\s*[:=])\s*(?:only\s+|just\s+)?(\d{1,2})\b(?!\s*(?:%|cm|kg|lbs?|ft|feet|inch|in\b|years?\s+(?:ago|of|later|since)))", re.I),
    re.compile(r"\b(?:a|an)\s+(\d{1,2})[\s-]*(?:years?|yrs?)[\s-]*old\b(?!\s+(?:brother|sister|sibling|son|daughter|child|kid|cousin|nephew|niece|dog|cat|pet|car|house))", re.I),
]
_MINOR_WORDS = re.compile(
    r"\b(underage|under-age|minor(?:s)?\b(?!\s+(?:detail|issue|role|change|key))|preteen|pre-teen|middle[- ]schooler|elementary[- ]schooler|loli|shota)\b",
    re.I,
)


def find_minor_signals(text: str) -> list[str]:
    """Return phrases in `text` that describe the character as under 18."""
    hits: list[str] = []
    if not text:
        return hits
    for pat in _MINOR_AGE_PATTERNS:
        for m in pat.finditer(text):
            try:
                n = int(m.group(1))
            except (TypeError, ValueError):
                continue
            if 0 < n < MIN_AGE:
                hits.append(m.group(0).strip())
    hits += [m.group(0) for m in _MINOR_WORDS.finditer(text)]
    return hits


class CharacterBase(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    age: int = Field(description="Must be 18 or older.")
    gender: str = ""
    tagline: str = ""
    personality: str = ""
    backstory: str = ""
    speech_style: str = ""
    example_dialogue: str = ""
    first_message: str = ""
    occupation: str = ""
    daily_routine: str = ""
    interests: str = ""
    relationship_to_user: str = ""
    appearance: dict[str, str] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    extensions: dict = Field(default_factory=dict)

    @field_validator("age")
    @classmethod
    def _adult(cls, v: int) -> int:
        if v < MIN_AGE:
            raise ValueError(f"Characters must be {MIN_AGE} or older.")
        if v > 10000:
            raise ValueError("Age looks wrong.")
        return v

    @model_validator(mode="after")
    def _no_minor_descriptions(self):
        fields = [
            self.tagline, self.personality, self.backstory, self.speech_style,
            self.example_dialogue, self.first_message, self.relationship_to_user,
            *self.appearance.values(),
        ]
        hits: list[str] = []
        for f in fields:
            hits += find_minor_signals(f)
        if hits:
            raise ValueError(
                "This character is described as under 18 (" + "; ".join(sorted(set(hits))[:5]) + "). "
                "All characters must be adults. If this is a false match, rephrase that line."
            )
        return self


class CharacterIn(CharacterBase):
    pass


class CharacterOut(CharacterBase):
    model_config = ConfigDict(from_attributes=True)
    id: int
    avatar_media_id: str | None = None
    created_at: datetime
    updated_at: datetime

    # Stored rows were validated on write; don't re-run text checks on read.
    @model_validator(mode="after")
    def _no_minor_descriptions(self):
        return self


class PersonaIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str = ""
    is_default: bool = False


class PersonaOut(PersonaIn):
    model_config = ConfigDict(from_attributes=True)
    id: int


class ChatCreate(BaseModel):
    mode: str = Field(pattern="^(companion|scenario)$")
    character_ids: list[int] = Field(min_length=1, max_length=8)
    persona_id: int | None = None
    title: str = ""
    premise: str = ""
    narrator_style: str = ""
    author_note: str = ""
    proactive: bool = False

    @model_validator(mode="after")
    def _shape(self):
        if self.mode == "companion" and len(self.character_ids) != 1:
            raise ValueError("Companion mode uses exactly one character.")
        hits = find_minor_signals(self.premise)
        if hits:
            raise ValueError("The premise describes someone under 18: " + "; ".join(hits[:3]))
        return self


class ChatUpdate(BaseModel):
    title: str | None = None
    persona_id: int | None = None
    premise: str | None = None
    narrator_style: str | None = None
    author_note: str | None = None
    proactive: bool | None = None
    scene: dict | None = None
    reply_length: str | None = Field(default=None, pattern="^(short|medium|long)$")


class ChatOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    title: str
    mode: str
    persona_id: int | None
    premise: str
    narrator_style: str
    author_note: str
    proactive: bool
    reply_length: str | None = "medium"
    scene: dict
    last_context: dict
    character_ids: list[int] = []
    created_at: datetime
    updated_at: datetime


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    role: str
    content: str
    character_id: int | None
    proactive: bool
    truncated: bool | None = False
    created_at: datetime


class SendMessage(BaseModel):
    content: str = Field(min_length=1, max_length=20000)


class EditMessage(BaseModel):
    content: str = Field(min_length=1, max_length=20000)


class MemoryIn(BaseModel):
    content: str = Field(min_length=1, max_length=2000)
    kind: str = "fact"
    importance: float = Field(default=0.6, ge=0, le=1)
    pinned: bool = False


class MemoryOut(MemoryIn):
    model_config = ConfigDict(from_attributes=True)
    id: int
    created_at: datetime


class Credentials(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    password: str = Field(min_length=8, max_length=200)
