"""Token estimates.

Backends disagree on tokenizer endpoints, so by default we estimate from
character count. The estimate is deliberately a little pessimistic: running
slightly under budget is harmless, running over makes the backend silently
truncate the *start* of the prompt, which is exactly where the character
sheet lives and is the classic cause of "it forgot who it is".
"""

from .config import get_settings

PER_MESSAGE_OVERHEAD = 6  # chat-template tokens around each message


def count(text: str) -> int:
    if not text:
        return 0
    cpt = get_settings().chars_per_token
    return int(len(text) / cpt) + 1


def count_messages(messages: list[dict]) -> int:
    return sum(count(m.get("content", "")) + PER_MESSAGE_OVERHEAD for m in messages)


def trim_to(text: str, max_tokens: int) -> str:
    if count(text) <= max_tokens:
        return text
    cpt = get_settings().chars_per_token
    return text[: int(max_tokens * cpt)].rsplit(" ", 1)[0] + " …"
