"""Import/export of SillyTavern-style character cards (V1, V2 and V3 specs).

Cards come as JSON or as PNG with the JSON base64-encoded in a tEXt chunk
("chara" for V2, "ccv3" for V3). Cards have no age field, so imports come
back as a *draft* that the user must complete (age >= 18) before saving.
"""

import base64
import json
import struct
import zlib

from .models import Character

PNG_SIG = b"\x89PNG\r\n\x1a\n"


class CardError(ValueError):
    pass


def _png_text_chunks(data: bytes) -> dict[str, str]:
    if not data.startswith(PNG_SIG):
        raise CardError("Not a PNG file")
    out, pos = {}, 8
    while pos + 8 <= len(data):
        (length,) = struct.unpack(">I", data[pos : pos + 4])
        ctype = data[pos + 4 : pos + 8]
        body = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"tEXt":
            key, _, val = body.partition(b"\x00")
            out[key.decode("latin-1")] = val.decode("latin-1")
        elif ctype == b"zTXt":
            key, _, rest = body.partition(b"\x00")
            out[key.decode("latin-1")] = zlib.decompress(rest[1:]).decode("latin-1")
        elif ctype == b"iTXt":
            key, _, rest = body.partition(b"\x00")
            comp_flag = rest[0]
            rest = rest[2:]
            _lang, _, rest = rest.partition(b"\x00")
            _tkey, _, text = rest.partition(b"\x00")
            out[key.decode("latin-1")] = (zlib.decompress(text) if comp_flag else text).decode("utf-8")
        elif ctype == b"IEND":
            break
    return out


def parse_card(raw: bytes, filename: str = "") -> dict:
    """Return the card JSON as a dict, from JSON or PNG bytes."""
    if raw.startswith(PNG_SIG):
        chunks = _png_text_chunks(raw)
        payload = chunks.get("ccv3") or chunks.get("chara")
        if not payload:
            raise CardError("This PNG has no character card data in it")
        try:
            return json.loads(base64.b64decode(payload).decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            raise CardError("Card data in the PNG is corrupt") from e
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except Exception as e:  # noqa: BLE001
        raise CardError("Not a valid card file (expected JSON or PNG)") from e


def card_to_draft(card: dict) -> dict:
    """Map a card to our character fields. Leaves `age` unset on purpose."""
    spec = card.get("spec", "")
    data = card.get("data", card) if spec in ("chara_card_v2", "chara_card_v3") else card
    get = lambda k: (data.get(k) or "").strip() if isinstance(data.get(k), str) else ""  # noqa: E731

    extensions = dict(data.get("extensions") or {})
    keep = {k: data[k] for k in ("scenario", "system_prompt", "post_history_instructions", "alternate_greetings",
                                  "character_book", "creator_notes", "creator", "character_version") if data.get(k)}
    if keep:
        extensions["card_import"] = {"spec": spec or "v1", **keep}

    ours = extensions.get("ai_companion") if isinstance(extensions.get("ai_companion"), dict) else {}
    age = ours.get("age") if isinstance(ours.get("age"), int) else None
    return {
        "name": get("name") or "Imported character",
        "age": age,
        "gender": str(ours.get("gender") or ""),
        "occupation": str(ours.get("occupation") or ""),
        "daily_routine": str(ours.get("daily_routine") or ""),
        "interests": str(ours.get("interests") or ""),
        "tagline": get("creator_notes")[:300] if len(get("creator_notes")) < 300 else "",
        "personality": get("personality"),
        "backstory": get("description"),
        "speech_style": str(ours.get("speech_style") or ""),
        "example_dialogue": get("mes_example"),
        "first_message": get("first_mes"),
        "relationship_to_user": get("scenario"),
        "appearance": {str(k): str(v) for k, v in (ours.get("appearance") or {}).items()},
        "tags": [str(t) for t in (data.get("tags") or [])][:30],
        "extensions": extensions,
        "warnings": [] if age else ["Cards don't include an age. Set the character's age (18+) before saving."],
    }


def character_to_card(c: Character) -> dict:
    """Export as a V2 card (widest compatibility). Age goes into the description."""
    description = f"{c.name} is {c.age} years old." + (f"\n{c.backstory}" if c.backstory else "")
    if c.appearance:
        description += "\nAppearance: " + "; ".join(f"{k}: {v}" for k, v in c.appearance.items() if v)
    ext = dict(c.extensions or {})
    ext["ai_companion"] = {
        "age": c.age, "gender": c.gender, "occupation": c.occupation, "daily_routine": c.daily_routine,
        "interests": c.interests, "speech_style": c.speech_style, "appearance": c.appearance,
    }
    return {
        "spec": "chara_card_v2",
        "spec_version": "2.0",
        "data": {
            "name": c.name, "description": description, "personality": c.personality,
            "scenario": c.relationship_to_user, "first_mes": c.first_message, "mes_example": c.example_dialogue,
            "creator_notes": c.tagline, "system_prompt": "", "post_history_instructions": "",
            "alternate_greetings": [], "tags": c.tags or [], "creator": "", "character_version": "",
            "extensions": ext,
        },
    }


def apply_macros(text: str, char: str, user: str) -> str:
    if not text:
        return text
    for a, b in (("{{char}}", char), ("{{user}}", user), ("<BOT>", char), ("<USER>", user), ("{{Char}}", char), ("{{User}}", user)):
        text = text.replace(a, b)
    return text
