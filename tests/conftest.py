"""Test setup: throwaway data dir, fast KDF, and a fake OpenAI-compatible model.

Tests only ever use neutral, made-up sample data.
"""

import json
import re
import time

import httpx
import pytest


def fake_llm_handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path.endswith("/models"):
        return httpx.Response(200, json={"data": [{"id": "fake-model"}]})
    if path.endswith("/embeddings"):
        body = json.loads(request.content)
        inputs = body["input"] if isinstance(body["input"], list) else [body["input"]]
        data = []
        for i, text in enumerate(inputs):
            v = [0.0] * 32
            for w in re.findall(r"[a-z]+", text.lower()):
                v[hash(w) % 32] += 1.0
            data.append({"index": i, "embedding": v})
        return httpx.Response(200, json={"data": data})

    body = json.loads(request.content)
    msgs = body["messages"]
    last = msgs[-1]["content"]
    FakeLLM.calls.append(body)
    if "could send next" in last:
        content = json.dumps({"replies": ["*waves* \"Hi!\"", "\"Tell me more.\"", "*smiles quietly*"]})
    elif "scene state" in last or "Reply with ONLY the JSON object" in last:
        first = next(m["content"] for m in msgs if "scene state" in m["content"])
        prev = json.loads(first.split("PREVIOUS STATE:\n", 1)[1].split("\n\nLATEST EXCHANGE", 1)[0] or "{}")
        prev.update({"location": "a quiet bookshop", "mood": "friendly", "sees": "Shelves of old books in warm lamplight."})
        content = json.dumps(prev)
        if FakeLLM.scene_mode == "truncate":
            content = content[: len(content) * 2 // 3]
        elif FakeLLM.scene_mode == "garbage_once" and "Reply with ONLY" not in last:
            content = "Sure! Here is the updated scene, described in prose because I am a roleplay model."
    elif "Merge these consecutive story summaries" in last:
        content = "Merged summary of earlier events."
    elif last.startswith("Summarize the following"):
        n = last.count("\n")
        content = f"Summary of a chunk ({n} lines). Mira and Alex talked about books."
    elif "extract durable facts" in last:
        found = re.findall(r"my favourite (\w+) is (\w+)", last, re.I)
        facts = [{"content": f"Alex's favourite {a} is {b}.", "kind": "preference", "importance": 0.8} for a, b in found]
        content = json.dumps({"facts": facts})
    else:
        user_line = last.split("\n\n")[-1][:60]
        content = f"Mira replies to: {user_line}"

    finish = "stop"
    if body.get("stream") and "RUNAWAY" in last:
        filler = "quiet gentle calm soft warm still bright clear open honest steady tender " * 12
        content = "She smiles at you. " + filler
    if "LONGTEST" in json.dumps(msgs) and "Continue your previous message" not in last:
        content, finish = "This reply goes on and on and", "length"
    if body.get("stream"):
        chunks = [content[i : i + 7] for i in range(0, len(content), 7)]
        sse = "".join(f"data: {json.dumps({'choices': [{'delta': {'content': c}}]})}\n\n" for c in chunks)
        sse += f"data: {json.dumps({'choices': [{'delta': {}, 'finish_reason': finish}]})}\n\n"
        if body.get("stream_options", {}).get("include_usage"):
            n = sum(len(m["content"]) for m in msgs) // 4
            sse += f"data: {json.dumps({'choices': [], 'usage': {'prompt_tokens': n, 'completion_tokens': 10}})}\n\n"
        sse += "data: [DONE]\n\n"
        return httpx.Response(200, content=sse.encode(), headers={"content-type": "text/event-stream"})
    return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": content}}]})


class FakeLLM:
    calls: list[dict] = []
    scene_mode = "ok"  # ok | truncate | garbage_once


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("AIC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("AIC_COOKIE_SECURE", "false")  # test client talks plain http
    monkeypatch.setenv("AIC_BACKUP_DIR", str(tmp_path / "backups"))
    monkeypatch.setenv("AIC_EMBED_BASE_URL", "http://fake-embed/v1")
    monkeypatch.setenv("AIC_CONTEXT_SIZE", "4096")
    monkeypatch.setenv("AIC_SUMMARIZE_TRIGGER_TOKENS", "400")
    monkeypatch.setenv("AIC_FACT_EXTRACTION_EVERY", "1")
    from app import config, crypto, db, llm

    config.get_settings.cache_clear()
    monkeypatch.setattr(crypto, "_KDF", {"time_cost": 1, "memory_cost": 8 * 1024, "parallelism": 1})
    crypto.lock()
    llm.transport = httpx.MockTransport(fake_llm_handler)
    FakeLLM.calls = []
    FakeLLM.scene_mode = "ok"
    from app import tokens

    tokens._calibrated = None
    db.init_engine()  # the app's real default: <data_dir>/companion.db

    from fastapi.testclient import TestClient

    from app.main import create_app

    with TestClient(create_app()) as c:
        yield c
    crypto.lock()
    llm.transport = None
    config.get_settings.cache_clear()


def wait_bg(timeout=5.0):
    from app import engine

    t0 = time.time()
    while engine._bg_tasks and time.time() - t0 < timeout:
        time.sleep(0.02)
    time.sleep(0.05)


SAMPLE_CHAR = {
    "name": "Mira",
    "age": 27,
    "gender": "woman",
    "tagline": "Bookshop owner with a dry sense of humour",
    "personality": "Warm, curious, teasing, loves puzzles.",
    "backstory": "Runs a second-hand bookshop she inherited from her aunt.",
    "occupation": "Bookshop owner",
    "daily_routine": "Opens the shop at 10:00, closes at 19:00, runs in the park on Sundays.",
    "first_message": "*looks up from the counter* Oh, hi {{user}}. Looking for anything in particular?",
    "appearance": {"hair": "short auburn bob", "eyes": "green", "style": "oversized cardigans"},
}


def setup_admin(client, passphrase="correct horse battery staple", username="admin", password="hunter2hunter2"):
    r = client.post("/api/setup", json={"passphrase": passphrase, "username": username, "password": password})
    assert r.status_code == 200, r.text
    return r


def read_sse(resp) -> list[dict]:
    return [json.loads(line[5:]) for line in resp.text.splitlines() if line.startswith("data:")]
