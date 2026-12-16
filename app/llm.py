"""Thin client for any OpenAI-compatible server (llama.cpp, KoboldCpp, TabbyAPI...).

Message content is never logged: only sizes and timings.
"""

import json
import logging
import re
import time
from collections.abc import AsyncIterator

import httpx

from .config import get_settings

log = logging.getLogger("aic.llm")

# Tests swap this for an httpx.MockTransport.
transport: httpx.AsyncBaseTransport | None = None


class LLMError(RuntimeError):
    pass


def _client(base_url: str, api_key: str) -> httpx.AsyncClient:
    s = get_settings()
    return httpx.AsyncClient(
        base_url=base_url.rstrip("/"),
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=httpx.Timeout(s.llm_timeout_s, connect=10),
        transport=transport,
    )


def _sampling(**overrides) -> dict:
    s = get_settings()
    body = {
        "model": s.llm_model,
        "temperature": s.temperature,
        "top_p": s.top_p,
        "max_tokens": s.max_reply_tokens,
        # Non-standard but accepted by llama.cpp / KoboldCpp / TabbyAPI; ignored elsewhere.
        "min_p": s.min_p,
        "repetition_penalty": s.repetition_penalty,
        # Standard OpenAI fields that Ollama *does* honour (it ignores the two above).
        "frequency_penalty": s.frequency_penalty,
        "presence_penalty": s.presence_penalty,
    }
    body.update({k: v for k, v in overrides.items() if v is not None})
    return body


async def stream_chat(messages: list[dict], stop: list[str] | None = None, meta: dict | None = None, **overrides) -> AsyncIterator[str]:
    """Yield text deltas of a streamed chat completion. If `meta` is given, it
    receives "finish_reason" ("length" means the reply hit max_tokens)."""
    s = get_settings()
    body = _sampling(**overrides) | {"messages": messages, "stream": True}
    if s.llm_stream_usage:
        body["stream_options"] = {"include_usage": True}  # real prompt token count in the last chunk
    if stop:
        body["stop"] = stop
    t0 = time.monotonic()
    n_chars = 0
    async with _client(s.llm_base_url, s.llm_api_key) as c:
        try:
            async with c.stream("POST", "/chat/completions", json=body) as r:
                if r.status_code >= 400:
                    await r.aread()
                    raise LLMError(f"Model server returned {r.status_code}")
                if meta is not None:
                    meta.setdefault("prompt_tokens", None)
                async for line in r.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    usage = chunk.get("usage")
                    if meta is not None and isinstance(usage, dict) and usage.get("prompt_tokens"):
                        meta["prompt_tokens"] = usage["prompt_tokens"]
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    if meta is not None and choices[0].get("finish_reason"):
                        meta["finish_reason"] = choices[0]["finish_reason"]
                    delta = choices[0].get("delta", {}).get("content") or ""
                    if delta:
                        n_chars += len(delta)
                        yield delta
        except httpx.HTTPError as e:
            raise LLMError(f"Could not reach the model server at {s.llm_base_url}: {e.__class__.__name__}") from e
    log.info("stream done: %d chars in %.1fs", n_chars, time.monotonic() - t0)


async def complete(messages: list[dict], max_tokens: int = 400, temperature: float = 0.3, json_mode: bool = False) -> str:
    """Non-streamed completion, used for the bookkeeping calls (scene, summary, facts)."""
    s = get_settings()
    body = _sampling(max_tokens=max_tokens, temperature=temperature, repetition_penalty=1.0) | {"messages": messages}
    if json_mode and s.llm_supports_json_mode:
        body["response_format"] = {"type": "json_object"}
    t0 = time.monotonic()
    async with _client(s.llm_base_url, s.llm_api_key) as c:
        try:
            r = await c.post("/chat/completions", json=body)
        except httpx.HTTPError as e:
            raise LLMError(f"Could not reach the model server: {e.__class__.__name__}") from e
        if r.status_code >= 400 and json_mode and "response_format" in body:
            # Backend doesn't understand response_format: retry without it.
            body.pop("response_format")
            r = await c.post("/chat/completions", json=body)
        if r.status_code >= 400:
            raise LLMError(f"Model server returned {r.status_code}")
        text = r.json()["choices"][0]["message"]["content"] or ""
    log.info("complete: %d chars in %.1fs", len(text), time.monotonic() - t0)
    return text


def parse_json(text: str):
    """Best-effort JSON extraction from a local model's reply, including replies
    that were cut off mid-object (the longest valid prefix is kept)."""
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    starts = [i for i in (text.find("{"), text.find("[")) if i != -1]
    if not starts:
        return None
    start = min(starts)
    end = text.rfind("}" if text[start] == "{" else "]")
    if end > start:
        try:
            return json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            pass
    return _repair_truncated(text[start:])


def _repair_truncated(text: str):
    """Close a truncated JSON document at the last point where it was valid."""
    stack: list[str] = []
    in_str = esc = False
    cut_points: list[tuple[int, list[str]]] = []
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
                cut_points.append((i + 1, list(stack)))
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]":
            if stack:
                stack.pop()
            cut_points.append((i + 1, list(stack)))
        elif ch == ",":
            cut_points.append((i, list(stack)))
        elif ch.isdigit() or ch in "el":  # end of number / true / false / null
            cut_points.append((i + 1, list(stack)))
    for pos, st in reversed(cut_points):
        candidate = text[:pos].rstrip().rstrip(",:") + "".join(reversed(st))
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            continue
    return None


async def embed(texts: list[str]) -> list[list[float]] | None:
    """Embeddings via an OpenAI-compatible /embeddings endpoint, or None if not configured/failing."""
    s = get_settings()
    if not s.embed_base_url or not texts:
        return None
    async with _client(s.embed_base_url, s.embed_api_key) as c:
        try:
            r = await c.post("/embeddings", json={"model": s.embed_model, "input": texts})
            r.raise_for_status()
            data = sorted(r.json()["data"], key=lambda d: d.get("index", 0))
            return [d["embedding"] for d in data]
        except (httpx.HTTPError, KeyError, ValueError) as e:
            log.warning("embedding call failed: %s", e.__class__.__name__)
            return None


async def health() -> dict:
    s = get_settings()
    out = {"base_url": s.llm_base_url, "ok": False, "models": [], "model": s.llm_model, "context_size": s.context_size}
    async with _client(s.llm_base_url, s.llm_api_key) as c:
        try:
            r = await c.get("/models", timeout=5)
            r.raise_for_status()
            out["models"] = [m.get("id") for m in r.json().get("data", [])]
            out["ok"] = True
        except Exception as e:  # noqa: BLE001
            out["error"] = e.__class__.__name__
    return out
