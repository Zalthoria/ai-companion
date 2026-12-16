"""Structured scene state, updated after every turn.

`scene["sees"]` is the image seam: a camera-style description of what the
lead character (companion mode) or the user (scenario mode) is looking at.
Image generation will read it together with the character's appearance and
current outfit.
"""

import json
import logging

from .. import llm
from ..models import Message
from .context import ChatCast, now_str
from . import prompts

log = logging.getLogger("aic.scene")

KEYS = ("location", "time", "present", "activity", "outfits", "mood", "ongoing", "sees")


def initial_scene(cast: ChatCast) -> dict:
    names = [cast.user_name] + cast.char_names
    scene = {"location": "", "time": "", "present": names, "activity": {}, "outfits": {}, "mood": "", "ongoing": [], "sees": ""}
    if cast.chat.mode == "companion":
        scene["time"] = now_str()
    return scene


def _clean(new: dict, old: dict) -> dict:
    out = dict(old)
    for k in KEYS:
        if k not in new:
            continue
        v = new[k]
        if k in ("present", "ongoing"):
            if isinstance(v, list):
                out[k] = [str(x)[:200] for x in v][:12]
        elif k in ("activity", "outfits"):
            if isinstance(v, dict):
                out[k] = {str(a)[:80]: str(b)[:300] for a, b in v.items()}
        elif isinstance(v, (str, int, float)):
            out[k] = str(v)[:600]
    return out


async def update_scene(cast: ChatCast, exchange: list[Message]) -> dict | None:
    """Return the updated scene, or None if the model call failed (keep the old one)."""
    chat = cast.chat
    pov = cast.lead.name if chat.mode == "companion" else cast.user_name
    from .. import tokens

    transcript = "\n".join(f"{cast.speaker(m)}: {tokens.trim_to(m.content, 900)}" for m in exchange)
    prev = chat.scene or {}
    if chat.mode == "companion":
        prev = {**prev, "time": now_str()}
    prompt = prompts.SCENE_UPDATE.format(
        user=cast.user_name, pov=pov, previous=json.dumps(prev, ensure_ascii=False), exchange=transcript
    )
    msgs = [{"role": "user", "content": prompt}]
    for attempt in range(2):
        try:
            raw = await llm.complete(msgs, max_tokens=1000, temperature=0.1, json_mode=True)
        except llm.LLMError as e:
            log.warning("scene update failed: %s", e)
            return None
        data = llm.parse_json(raw)
        if isinstance(data, dict) and any(k in data for k in KEYS):
            if attempt:
                log.info("scene update succeeded on retry")
            return _clean(data, prev)
        log.warning("scene update returned non-JSON (%d chars), attempt %d", len(raw), attempt + 1)
        msgs = msgs + [{"role": "assistant", "content": raw[:400]}, {"role": "user", "content": prompts.SCENE_RETRY}]
    return None
