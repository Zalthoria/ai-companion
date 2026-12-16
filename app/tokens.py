"""Token estimates.

Backends disagree on tokenizer endpoints, so by default we estimate from
character count. The estimate is deliberately a little pessimistic: running
slightly under budget is harmless, running over makes the backend silently
truncate the *start* of the prompt, which is exactly where the character
sheet lives and is the classic cause of "it forgot who it is".
"""

import json
import logging

from .config import get_settings

PER_MESSAGE_OVERHEAD = 6  # chat-template tokens around each message
log = logging.getLogger("aic.tokens")
_calibrated: float | None = None


def _calib_file():
    return get_settings().data_dir / "token_calibration.json"


def chars_per_token() -> float:
    """Configured value, or the one measured from the model server's real counts
    (slightly pessimistic, so we err on the side of fitting)."""
    global _calibrated
    if _calibrated is None:
        try:
            _calibrated = float(json.loads(_calib_file().read_text())["chars_per_token"])
        except (OSError, ValueError, KeyError):
            _calibrated = 0.0
    return _calibrated * 0.95 if _calibrated else get_settings().chars_per_token


def calibrate(estimated_tokens: int, actual_tokens: int) -> None:
    """Learn the real chars-per-token ratio from the server's reported prompt size."""
    global _calibrated
    if not actual_tokens or actual_tokens < 200 or not estimated_tokens:
        return
    measured = chars_per_token() * estimated_tokens / actual_tokens
    if not 1.5 < measured < 8:
        return
    raw = (_calibrated or measured)
    _calibrated = round(0.7 * raw + 0.3 * measured, 3)
    try:
        _calib_file().write_text(json.dumps({"chars_per_token": _calibrated}))
    except OSError:
        pass


def count(text: str) -> int:
    if not text:
        return 0
    return int(len(text) / chars_per_token()) + 1


def count_messages(messages: list[dict]) -> int:
    return sum(count(m.get("content", "")) + PER_MESSAGE_OVERHEAD for m in messages)


def trim_to(text: str, max_tokens: int) -> str:
    if count(text) <= max_tokens:
        return text
    return text[: int(max_tokens * chars_per_token())].rsplit(" ", 1)[0] + " …"
