import sqlite3

from app import crypto
from app.schemas import CharacterIn, find_minor_signals
from tests.conftest import SAMPLE_CHAR, FakeLLM, read_sse, setup_admin, wait_bg


# --- Validation ---------------------------------------------------------------

def test_age_under_18_rejected(client):
    setup_admin(client)
    r = client.post("/api/characters", json={**SAMPLE_CHAR, "age": 17})
    assert r.status_code == 422
    assert "18" in r.text


def test_minor_description_rejected(client):
    setup_admin(client)
    r = client.post("/api/characters", json={**SAMPLE_CHAR, "backstory": "She is 16 and in school."})
    assert r.status_code == 422


def test_minor_signal_false_positives_avoided():
    assert find_minor_signals("She has a 5-year-old brother and a 9 year old cat.") == []
    assert find_minor_signals("Her height is 165 cm and she is 29.") == []
    assert find_minor_signals("She left home 15 years ago.") == []
    assert find_minor_signals("I'm 17") != []
    assert find_minor_signals("a 16-year-old student") != []
    CharacterIn.model_validate({**SAMPLE_CHAR})


# --- Locking & encryption -----------------------------------------------------

def test_locked_until_unlocked(client, tmp_path):
    setup_admin(client)
    assert client.post("/api/characters", json=SAMPLE_CHAR).status_code == 200
    crypto.lock()
    assert client.get("/api/characters").status_code == 423
    assert client.post("/api/unlock", json={"passphrase": "wrong wrong wrong"}).status_code == 401
    assert client.post("/api/unlock", json={"passphrase": "correct horse battery staple"}).status_code == 200
    assert client.get("/api/characters").json()[0]["name"] == "Mira"


def test_private_text_is_encrypted_on_disk(client, tmp_path):
    setup_admin(client)
    cid = client.post("/api/characters", json=SAMPLE_CHAR).json()["id"]
    chat = client.post("/api/chats", json={"mode": "companion", "character_ids": [cid]}).json()
    read_sse(client.post(f"/api/chats/{chat['id']}/messages", json={"content": "secret pineapple sentence"}))
    wait_bg()
    raw = sqlite3.connect(tmp_path / "data" / "companion.db").execute("select content from messages").fetchall()
    assert len(raw) >= 3  # greeting, user message, reply
    blob = " ".join(r[0] for r in raw)
    assert "pineapple" not in blob and blob.count("enc1:") == len(raw)
    names = sqlite3.connect(tmp_path / "data" / "companion.db").execute("select name, personality from characters").fetchall()
    assert names and all("Mira" not in n and "Warm" not in p for n, p in names)
    keyfile = (tmp_path / "data" / "keycheck.json").read_text()
    assert "correct horse" not in keyfile


def test_setup_rejects_same_passphrase_and_password(client):
    r = client.post("/api/setup", json={"passphrase": "samesamesame1", "username": "admin", "password": "samesamesame1"})
    assert r.status_code == 400


# --- Access control -----------------------------------------------------------

def test_users_cannot_see_each_other_but_admin_can(client, monkeypatch):
    from app import config

    setup_admin(client)
    cid = client.post("/api/characters", json=SAMPLE_CHAR).json()["id"]
    chat_id = client.post("/api/chats", json={"mode": "companion", "character_ids": [cid]}).json()["id"]
    client.post("/api/logout")

    monkeypatch.setattr(config.get_settings(), "allow_registration", True)
    assert client.post("/api/register", json={"username": "other", "password": "password123"}).status_code == 200
    assert client.get(f"/api/chats/{chat_id}").status_code == 404
    assert client.get(f"/api/chats/{chat_id}/memories").status_code == 404
    assert client.get(f"/api/characters/{cid}").status_code == 404
    assert client.get("/api/chats?all_users=true").json() == []
    client.post("/api/logout")

    client.post("/api/login", json={"username": "admin", "password": "hunter2hunter2"})
    assert client.get(f"/api/chats/{chat_id}/messages").status_code == 200


# --- Chat + memory pipeline ---------------------------------------------------

def test_chat_turn_scene_facts_and_context(client):
    setup_admin(client)
    cid = client.post("/api/characters", json=SAMPLE_CHAR).json()["id"]
    chat = client.post("/api/chats", json={"mode": "companion", "character_ids": [cid]}).json()
    msgs = client.get(f"/api/chats/{chat['id']}/messages").json()
    assert msgs[0]["role"] == "assistant" and "{{user}}" not in msgs[0]["content"]

    events = read_sse(client.post(f"/api/chats/{chat['id']}/messages", json={"content": "Hi Mira, my favourite genre is mystery."}))
    assert any("delta" in e for e in events) and any("done" in e for e in events)
    wait_bg()

    c = client.get(f"/api/chats/{chat['id']}").json()
    assert c["scene"]["location"] == "a quiet bookshop"
    mems = client.get(f"/api/chats/{chat['id']}/memories").json()
    assert any("mystery" in m["content"] for m in mems)

    ctx = client.get(f"/api/chats/{chat['id']}/context").json()
    system = ctx["messages"][0]["content"]
    assert "## Mira" in system and "Age: 27" in system and "# SCENE" in system and "mystery" in system
    assert ctx["messages"][-1]["role"] == "user" and "You are Mira, talking with admin" in ctx["messages"][-1]["content"]


def test_long_chat_gets_summarised_and_identity_stays_pinned(client):
    setup_admin(client)
    cid = client.post("/api/characters", json=SAMPLE_CHAR).json()["id"]
    chat_id = client.post("/api/chats", json={"mode": "companion", "character_ids": [cid]}).json()["id"]
    filler = "We kept talking about the weather and the shop and nothing in particular. " * 6
    for i in range(14):
        read_sse(client.post(f"/api/chats/{chat_id}/messages", json={"content": f"Turn {i}. {filler}"}))
        wait_bg()
    sums = client.get(f"/api/chats/{chat_id}/summaries").json()
    assert sums, "expected rolling summaries"
    ctx = client.get(f"/api/chats/{chat_id}/context").json()
    st = ctx["stats"]
    assert st["total"] <= st["context_size"] - st["reply_reserved"]
    assert st["history_dropped_unsummarised"] == 0
    system = ctx["messages"][0]["content"]
    assert "## Mira" in system and "# STORY SO FAR" in system


def test_regenerate_and_edit(client):
    setup_admin(client)
    cid = client.post("/api/characters", json=SAMPLE_CHAR).json()["id"]
    chat_id = client.post("/api/chats", json={"mode": "companion", "character_ids": [cid]}).json()["id"]
    read_sse(client.post(f"/api/chats/{chat_id}/messages", json={"content": "hello"}))
    wait_bg()
    before = client.get(f"/api/chats/{chat_id}/messages").json()
    read_sse(client.post(f"/api/chats/{chat_id}/regenerate"))
    wait_bg()
    after = client.get(f"/api/chats/{chat_id}/messages").json()
    assert len(after) == len(before) and after[-1]["id"] != before[-1]["id"]
    uid = [m for m in after if m["role"] == "user"][0]["id"]
    assert client.put(f"/api/chats/{chat_id}/messages/{uid}", json={"content": "hello again"}).json()["content"] == "hello again"


def test_scenario_mode_multi_character(client):
    setup_admin(client)
    a = client.post("/api/characters", json=SAMPLE_CHAR).json()["id"]
    b = client.post("/api/characters", json={**SAMPLE_CHAR, "name": "Theo", "age": 31, "first_message": ""}).json()["id"]
    r = client.post("/api/chats", json={"mode": "scenario", "character_ids": [a, b], "premise": "A storm traps everyone in the bookshop overnight."})
    assert r.status_code == 200
    chat_id = r.json()["id"]
    ev = read_sse(client.post(f"/api/chats/{chat_id}/continue"))
    assert any("done" in e for e in ev)
    ctx = client.get(f"/api/chats/{chat_id}/context").json()["messages"][0]["content"]
    assert "narrator" in ctx and "## Theo" in ctx and "storm" in ctx


def test_companion_needs_exactly_one_character(client):
    setup_admin(client)
    a = client.post("/api/characters", json=SAMPLE_CHAR).json()["id"]
    assert client.post("/api/chats", json={"mode": "companion", "character_ids": [a, a]}).status_code == 422


# --- Cards ------------------------------------------------------------------------

def test_card_import_png_and_json(client):
    import base64
    import json
    import struct
    import zlib

    setup_admin(client)
    card = {"spec": "chara_card_v2", "data": {"name": "Rowan", "description": "A travelling cartographer.", "personality": "Calm",
                                                "first_mes": "Hello {{user}}.", "mes_example": "", "scenario": "", "tags": ["fantasy"]}}

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))

    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)) + \
        chunk(b"tEXt", b"chara\x00" + base64.b64encode(json.dumps(card).encode())) + chunk(b"IEND", b"")
    r = client.post("/api/characters/import", files={"file": ("rowan.png", png, "image/png")})
    assert r.status_code == 200
    d = r.json()
    assert d["name"] == "Rowan" and d["age"] is None and d["warnings"]

    # Round trip through our own export keeps the age.
    cid = client.post("/api/characters", json=SAMPLE_CHAR).json()["id"]
    exported = client.get(f"/api/characters/{cid}/export").json()
    r = client.post("/api/characters/import", files={"file": ("mira.json", json.dumps(exported).encode(), "application/json")})
    assert r.json()["age"] == 27 and r.json()["appearance"]["hair"] == "short auburn bob"


def test_avatar_is_encrypted_and_private(client, tmp_path, monkeypatch):
    import struct
    import zlib

    from app import config

    setup_admin(client)
    cid = client.post("/api/characters", json=SAMPLE_CHAR).json()["id"]

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))

    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)) + chunk(b"IEND", b"")
    c = client.post(f"/api/characters/{cid}/avatar", files={"file": ("a.png", png, "image/png")}).json()
    mid = c["avatar_media_id"]
    assert client.get(f"/api/media/{mid}").content == png
    on_disk = (tmp_path / "data" / "media" / f"{mid}.bin").read_bytes()
    assert on_disk != png and not on_disk.startswith(b"\x89PNG")
    client.post("/api/logout")
    assert client.get(f"/api/media/{mid}").status_code == 401
    monkeypatch.setattr(config.get_settings(), "allow_registration", True)
    client.post("/api/register", json={"username": "other", "password": "password123"})
    assert client.get(f"/api/media/{mid}").status_code == 404


def test_proactive_message(client):
    import asyncio
    from datetime import timedelta

    from app import engine
    from app.db import SessionLocal
    from app.models import Chat, utcnow

    setup_admin(client)
    cid = client.post("/api/characters", json=SAMPLE_CHAR).json()["id"]
    chat_id = client.post("/api/chats", json={"mode": "companion", "character_ids": [cid], "proactive": True}).json()["id"]
    read_sse(client.post(f"/api/chats/{chat_id}/messages", json={"content": "talk later"}))
    wait_bg()
    db = SessionLocal()
    db.get(Chat, chat_id).last_user_at = utcnow() - timedelta(hours=5)
    db.commit()
    db.close()
    assert asyncio.run(engine.proactive_tick()) == 1
    assert asyncio.run(engine.proactive_tick()) == 0  # doesn't nag twice
    msgs = client.get(f"/api/chats/{chat_id}/messages").json()
    assert msgs[-1]["proactive"] is True
    assert any("has not written for" in str(c["messages"]) for c in FakeLLM.calls)


def test_summary_trigger_adapts_to_small_context(monkeypatch):
    from app import config
    from app.memory.summarizer import effective_trigger

    config.get_settings.cache_clear()
    monkeypatch.setenv("AIC_CONTEXT_SIZE", "8192")
    monkeypatch.setenv("AIC_SUMMARIZE_TRIGGER_TOKENS", "6000")
    assert effective_trigger() < 3000
    monkeypatch.setenv("AIC_CONTEXT_SIZE", "32768")
    config.get_settings.cache_clear()
    assert effective_trigger() == 6000
    config.get_settings.cache_clear()


def test_presets_are_valid_adults_and_addable(client):
    from app.presets import PRESETS

    setup_admin(client)
    for p in PRESETS:
        CharacterIn.model_validate({k: v for k, v in p.items() if k != "key"})
        assert p["age"] >= 18
    listed = client.get("/api/presets").json()
    assert len(listed) == len(PRESETS)
    c = client.post(f"/api/presets/{listed[0]['key']}").json()
    assert c["name"] == PRESETS[0]["name"] and client.get("/api/characters").json()
    assert client.post("/api/presets/nope").status_code == 404


def test_ready_made_scenarios(client):
    from app.presets import SCENARIOS

    setup_admin(client)
    assert len(client.get("/api/scenarios").json()) == len(SCENARIOS)
    for sc in SCENARIOS:
        chat = client.post(f"/api/scenarios/{sc['key']}").json()
        assert chat["mode"] == "scenario" and chat["premise"]
    # Starting again reuses the same characters rather than duplicating them.
    client.post(f"/api/scenarios/{SCENARIOS[0]['key']}")
    names = [c["name"] for c in client.get("/api/characters").json()]
    assert len(names) == len(set(names))
    chat_id = client.get("/api/chats").json()[0]["id"]
    ev = read_sse(client.post(f"/api/chats/{chat_id}/continue"))
    assert any("done" in e for e in ev)
    system = client.get(f"/api/chats/{chat_id}/context").json()["messages"][0]["content"]
    assert "{{user}}" not in system and "# PREMISE" in system


def test_scenario_with_own_character(client):
    setup_admin(client)
    cid = client.post("/api/presets/mira").json()["id"]
    chat = client.post("/api/scenarios/bully", json={"character_id": cid}).json()
    assert chat["character_ids"] == [cid]
    system = client.get(f"/api/chats/{chat['id']}/context").json()["messages"][0]["content"]
    assert "## Mira Calloway" in system and "Hana" not in system and "Mira Calloway's quiet, gentle boyfriend" in system
    assert "follow the PREMISE" in system
    names = [c["name"] for c in client.get("/api/characters").json()]
    assert "Hana Mori" not in names


# --- Trash, clean-up, backups --------------------------------------------------------

def _png():
    import struct
    import zlib

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))

    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)) + chunk(b"IEND", b"")


def _counts(path):
    db = sqlite3.connect(path)
    return {t: db.execute(f"select count(*) from {t}").fetchone()[0]
            for t in ["chats", "messages", "summaries", "memory_items", "chat_participants", "media", "characters"]}


def test_trash_restore_and_purge_leaves_nothing(client, tmp_path):
    setup_admin(client)
    cid = client.post("/api/characters", json=SAMPLE_CHAR).json()["id"]
    client.post(f"/api/characters/{cid}/avatar", files={"file": ("a.png", _png(), "image/png")})
    chat_id = client.post("/api/chats", json={"mode": "companion", "character_ids": [cid]}).json()["id"]
    for i in range(2):
        read_sse(client.post(f"/api/chats/{chat_id}/messages", json={"content": f"my favourite colour is blue{i}"}))
        wait_bg()

    # Deleting a character trashes it with its chats; both disappear from lists but are restorable.
    client.delete(f"/api/characters/{cid}")
    assert client.get("/api/characters").json() == [] and client.get("/api/chats").json() == []
    assert client.get(f"/api/chats/{chat_id}").status_code == 404
    trash = client.get("/api/trash").json()
    assert len(trash["characters"]) == 1 and len(trash["chats"]) == 1
    client.post(f"/api/trash/characters/{cid}/restore")
    assert len(client.get("/api/chats").json()) == 1
    assert client.get(f"/api/chats/{chat_id}/messages").json()

    # Delete forever: nothing left in any table or on disk.
    before = _counts(tmp_path / "data" / "companion.db")
    assert before["messages"] and before["memory_items"] and before["media"]
    assert list((tmp_path / "data" / "media").glob("*.bin"))
    client.delete(f"/api/characters/{cid}")
    client.delete("/api/trash")
    assert all(v == 0 for v in _counts(tmp_path / "data" / "companion.db").values()), _counts(tmp_path / "data" / "companion.db")
    assert list((tmp_path / "data" / "media").glob("*.bin")) == []


def test_expired_trash_is_purged_and_orphans_swept(client, tmp_path):
    from datetime import timedelta

    from app import maintenance
    from app.db import SessionLocal
    from app.models import Chat, utcnow

    setup_admin(client)
    cid = client.post("/api/characters", json=SAMPLE_CHAR).json()["id"]
    chat_id = client.post("/api/chats", json={"mode": "companion", "character_ids": [cid]}).json()["id"]
    client.delete(f"/api/chats/{chat_id}")
    (tmp_path / "data" / "media").mkdir(exist_ok=True)
    (tmp_path / "data" / "media" / "stray.bin").write_bytes(b"x")
    db = SessionLocal()
    db.get(Chat, chat_id).deleted_at = utcnow() - timedelta(days=31)
    db.commit()
    assert maintenance.purge_expired(db) == 1
    assert maintenance.sweep_orphans(db) >= 1
    db.close()
    assert _counts(tmp_path / "data" / "companion.db")["messages"] == 0
    assert not (tmp_path / "data" / "media" / "stray.bin").exists()
    assert client.get("/api/characters").json()  # the character itself wasn't touched


def test_daily_backup_is_encrypted_copy_and_pruned(client, tmp_path, monkeypatch):
    from datetime import date, timedelta

    from app import config, maintenance

    setup_admin(client)
    r = client.post("/api/characters", json={**SAMPLE_CHAR, "personality": "backup-marker-text"})
    assert r.status_code == 200, r.text
    s = config.get_settings()
    monkeypatch.setattr(s, "data_dir", tmp_path / "data")
    db_src = tmp_path / "data" / "companion.db"
    monkeypatch.setattr(type(s), "db_path", property(lambda self: db_src))
    monkeypatch.setattr(s, "backup_keep", 3)
    monkeypatch.setattr(s, "backup_dir", tmp_path / "bk")
    start = date(2026, 1, 1)
    for i in range(5):
        maintenance.backup_now(start + timedelta(days=i))
    folders = sorted(p.name for p in maintenance.backup_dir().iterdir())
    assert folders == ["2026-01-03", "2026-01-04", "2026-01-05"]
    snap = maintenance.backup_dir() / "2026-01-05"
    assert (snap / "keycheck.json").exists()
    assert b"backup-marker-text" not in (snap / "companion.db").read_bytes()
    assert sqlite3.connect(snap / "companion.db").execute("select count(*) from characters").fetchone()[0] == 1
    assert maintenance.backup_now(start + timedelta(days=4)) is None  # once per day


def test_suggested_replies(client):
    setup_admin(client)
    cid = client.post("/api/presets/mira").json()["id"]
    chat_id = client.post("/api/chats", json={"mode": "companion", "character_ids": [cid]}).json()["id"]
    n_before = len(client.get(f"/api/chats/{chat_id}/messages").json())
    r = client.post(f"/api/chats/{chat_id}/suggestions")
    assert r.status_code == 200 and len(r.json()["replies"]) == 3
    assert len(client.get(f"/api/chats/{chat_id}/messages").json()) == n_before  # nothing saved
    call = FakeLLM.calls[-1]["messages"]
    assert "You write ONLY admin's possible next messages" in call[0]["content"]
    assert "You are Mira" not in call[0]["content"]  # not the in-character prompt


def test_cut_off_reply_can_be_continued_and_length_setting(client):
    setup_admin(client)
    cid = client.post("/api/presets/mira").json()["id"]
    chat_id = client.post("/api/chats", json={"mode": "companion", "character_ids": [cid]}).json()["id"]
    ev = read_sse(client.post(f"/api/chats/{chat_id}/messages", json={"content": "LONGTEST tell me a story"}))
    wait_bg()
    assert any(e.get("truncated") for e in ev)
    last = client.get(f"/api/chats/{chat_id}/messages").json()[-1]
    assert last["truncated"] is True
    read_sse(client.post(f"/api/chats/{chat_id}/messages/{last['id']}/continue"))
    wait_bg()
    msgs = client.get(f"/api/chats/{chat_id}/messages").json()
    assert msgs[-1]["id"] == last["id"] and msgs[-1]["truncated"] is False
    assert msgs[-1]["content"].startswith("This reply goes on and on and") and len(msgs[-1]["content"]) > len(last["content"])

    assert client.patch(f"/api/chats/{chat_id}", json={"reply_length": "short"}).json()["reply_length"] == "short"
    ctx = client.get(f"/api/chats/{chat_id}/context").json()
    assert "one to three sentences" in ctx["messages"][-1]["content"]
    assert client.patch(f"/api/chats/{chat_id}", json={"reply_length": "huge"}).status_code == 422


def test_scene_tracking_survives_truncated_and_chatty_json(client):
    setup_admin(client)
    cid = client.post("/api/presets/mira").json()["id"]
    chat_id = client.post("/api/chats", json={"mode": "companion", "character_ids": [cid]}).json()["id"]
    for mode in ("truncate", "garbage_once"):
        FakeLLM.scene_mode = mode
        client.patch(f"/api/chats/{chat_id}", json={"scene": {"location": ""}})
        read_sse(client.post(f"/api/chats/{chat_id}/messages", json={"content": "hello"}))
        wait_bg()
        chat = client.get(f"/api/chats/{chat_id}").json()
        assert chat["scene"]["location"] == "a quiet bookshop", mode
        assert chat["last_context"]["health"]["scene"] == "ok"


def test_cast_line_usage_and_penalties(client):
    setup_admin(client)
    cid = client.post("/api/presets/mira").json()["id"]
    chat_id = client.post("/api/chats", json={"mode": "companion", "character_ids": [cid]}).json()["id"]
    read_sse(client.post(f"/api/chats/{chat_id}/messages", json={"content": "hi"}))
    wait_bg()
    stream_calls = [c for c in FakeLLM.calls if c.get("stream")]
    body = stream_calls[-1]
    # Off by default: stacked on Ollama's repeat_penalty they caused word salad.
    assert body["frequency_penalty"] == 0 and body["presence_penalty"] == 0
    tail = body["messages"][-1]["content"]
    assert "Cast: Mira Calloway (27, Runs a second-hand bookshop); admin (the user)" in tail
    assert tail.endswith("\n\nadmin: hi")  # the user's turn is labelled with their name
    assert '"I", "me" and "my" mean admin' in body["messages"][0]["content"]
    ctx = client.get(f"/api/chats/{chat_id}/context").json()["stats"]
    assert ctx["server_prompt_tokens"] > 0 and ctx["overflow"] is False and ctx["health"]["scene"] == "ok"


def test_degeneration_guard_unit():
    from app.engine import degenerate_at

    prose = (
        '*She sets the cup down, glancing at the rain streaking the window.* "You came back," she says softly. '
        "*Her fingers trace the rim of the mug while the kettle ticks as it cools.* \"I wasn't sure you would. "
        "Last week felt strange, like we both said too much and not enough.\" *She laughs under her breath, "
        "shaking her head, and pushes a plate of biscuits across the counter toward you.* \"Eat something. "
        "You look like you walked here from the other side of town.\" *Outside, a bus hisses to a stop; "
        "somebody's umbrella snaps open, and the bell above the door rattles as the wind leans on it.* "
    ) * 2
    assert degenerate_at(prose) is None
    long_sentence = "She walked along the river, past the market, under the old bridge, " * 6 + "and stopped."
    assert degenerate_at(long_sentence) is None
    salad = "She nods. " + " ".join(["deepening insight widening vision heightening sensitivity unveiled"] * 10)
    assert degenerate_at(salad) == len("She nods.")
    loop = "Okay. " + "yes yes no " * 80
    assert degenerate_at(loop) == len("Okay.")


def test_runaway_reply_is_stopped_and_trimmed(client):
    setup_admin(client)
    cid = client.post("/api/presets/mira").json()["id"]
    chat_id = client.post("/api/chats", json={"mode": "companion", "character_ids": [cid]}).json()["id"]
    events = read_sse(client.post(f"/api/chats/{chat_id}/messages", json={"content": "RUNAWAY please"}))
    assert any("warning" in e for e in events)
    wait_bg()
    last = client.get(f"/api/chats/{chat_id}/messages").json()[-1]
    assert last["role"] == "assistant" and last["content"] == "She smiles at you." and not last["truncated"]


def test_deleting_a_reply_forgets_what_memory_learned_from_it(client):
    setup_admin(client)
    cid = client.post("/api/presets/mira").json()["id"]
    chat_id = client.post("/api/chats", json={"mode": "companion", "character_ids": [cid]}).json()["id"]
    scene_before = client.get(f"/api/chats/{chat_id}").json()["scene"]
    read_sse(client.post(f"/api/chats/{chat_id}/messages", json={"content": "my favourite colour is teal"}))
    wait_bg()
    mems = client.get(f"/api/chats/{chat_id}/memories").json()
    assert any("teal" in m["content"] for m in mems)
    pin = client.post(f"/api/chats/{chat_id}/memories", json={"content": "Pinned note", "pinned": True})
    assert pin.status_code in (200, 201)
    msgs = client.get(f"/api/chats/{chat_id}/messages").json()
    assert client.delete(f"/api/chats/{chat_id}/messages/{msgs[-1]['id']}").json()["ok"]
    assert client.delete(f"/api/chats/{chat_id}/messages/{msgs[-2]['id']}").json()["ok"]
    mems = client.get(f"/api/chats/{chat_id}/memories").json()
    assert not any("teal" in m["content"] for m in mems)
    assert any(m["content"] == "Pinned note" for m in mems)  # pinned memories are the user's: kept
    assert client.get(f"/api/chats/{chat_id}").json()["scene"] == scene_before
