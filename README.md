# AI Companion

A private, self-hosted AI companion with long-term memory. It runs on your own PC with a local model, and you reach it from your phone over Tailscale as an installable web app.

- **Two modes.** *Companion*: one character with their own life, routine and moods, who can message you first. *Scenario*: a story premise with several characters and a narrator.
- **Memory that doesn't drift.** Each turn, the character sheet and your persona are pinned into the prompt. A structured scene state (where you are, who's there, what they're wearing, what's going on) is updated after each reply. Older messages are rolled into summaries instead of being dropped, and long-term facts are recalled by relevance. You can see and edit all of it in the app, plus the exact prompt and token budget.
- **Customisable characters.** Personality, background, structured appearance, daily routine, speech style and example dialogue. Every character must be 18 or older. SillyTavern cards (V1, V2, V3; JSON or PNG) can be imported and exported.
- **Private by design.** Chats, memories, summaries, scene state, character sheets and images are encrypted on disk. The key comes from a passphrase that exists only in your head and in the server's memory while it runs. Each user sees only their own data, and the admin can see everything. Nothing goes to any third party.
- **Works with any model server** that speaks the OpenAI API: llama.cpp server, KoboldCpp, TabbyAPI and others.

## Setup on Windows

1. **Install Python 3.11 or newer** from python.org. Tick "Add python.exe to PATH".
2. **Get the code:**
   ```
   git clone https://github.com/Zalthoria/ai-companion.git
   cd ai-companion
   copy .env.example .env
   ```
3. **Edit `.env`.** Point `AIC_LLM_BASE_URL` at your model server and set `AIC_CONTEXT_SIZE` to the context size you started it with. Optionally, set `AIC_DATA_DIR` to choose where the encrypted data goes.
4. **Start your model server.** For example, with llama.cpp:
   ```
   llama-server -m your-model.gguf -c 16384 -ngl 99 --port 8080
   ```
   Make `-c` match `AIC_CONTEXT_SIZE`. This is the most important setting for memory: if the server's context is smaller than the app thinks, the server silently cuts the *start* of the prompt, which is where the character sheet is.
5. **Start the app:** double-click `start.bat`. The first run installs dependencies.
6. **First-run setup.** Open http://127.0.0.1:8710 on the PC and choose:
   - an **encryption passphrase**, which locks all your data. You'll enter it each time the server starts. **If you lose it, the data cannot be recovered.**
   - an **admin username and password**, used to sign in. Make the password different from the passphrase.

After a restart, `start.bat` asks for the passphrase in its window. Press Enter to skip, and unlock from the web page instead, for example from your phone.

## Using it from your phone (Tailscale)

The server listens only on `127.0.0.1`. To reach it over your tailnet with HTTPS, which the installable app requires:

```
tailscale serve --bg 8710
```

Tailscale prints an address like `https://your-pc.your-tailnet.ts.net`. Then:

1. Set `AIC_COOKIE_SECURE=true` in `.env` and restart the app.
2. Open that address on your phone, sign in, and choose **Add to Home Screen** (Android: browser menu → Install app; iPhone: Safari → Share → Add to Home Screen).

Tailscale encrypts the connection end to end between your devices, so nobody in between can read it. Don't use `tailscale funnel`, which would make the app public on the internet.

## Optional: better memory recall with embeddings

Without embeddings, memories are recalled by keyword match. For recall by meaning, run a small embedding model as a second llama.cpp server on the CPU, and set `AIC_EMBED_BASE_URL` in `.env`:

```
llama-server -m nomic-embed-text-v1.5.Q8_0.gguf --embedding -ngl 0 --port 8081
```

## Settings worth knowing

All settings are in `.env` (see `.env.example`).

| Setting | Default | What it does |
|---|---|---|
| `AIC_CONTEXT_SIZE` | 16384 | Total prompt budget. Must match the model server. |
| `AIC_MAX_REPLY_TOKENS` | 600 | Reserved for the reply. |
| `AIC_BUDGET_SUMMARIES` / `AIC_BUDGET_MEMORIES` | 1500 / 800 | Token caps for "story so far" and recalled facts. |
| `AIC_SUMMARIZE_TRIGGER_TOKENS` | 6000 | Unsummarised history above this gets summarised after the next reply. Keep it well below what's left after the other parts. |
| `AIC_SCENE_TRACKING`, `AIC_FACT_EXTRACTION` | true | Each adds a short model call after every reply. On one GPU, the next reply waits for them. Turn them off to compare speed and coherence. |
| `AIC_PROACTIVE_ENABLED` | false | Lets companion chats that opted in send a message after 3+ hours of silence. |

## Trash and backups

- **Trash.** Deleting a chat or character moves it to the Trash (Me → Open Trash). You can restore it for 30 days, and then it is removed for good. Deleting a character also trashes its chats, and restoring the character brings them back.
- **Clean deletes.** "Delete forever" and expired Trash remove the messages, memories, summaries and image files completely. SQLite runs with `secure_delete`, and the database is compacted afterwards. A clean-up pass at startup and every 6 hours also removes any orphaned image files.
- **Daily backups.** Once a day the app writes `backups/YYYY-MM-DD/` (database, images, key-check file) and keeps the last 7 (`AIC_BACKUP_KEEP`). Backups are exactly as encrypted as the live data. To survive a disk failure, point `AIC_BACKUP_DIR` at another drive.
- **Restoring a backup.** Stop the server, move the current `companion.db`, `keycheck.json` and `media` out of the data folder, copy the backup's versions in, then start the server and unlock with the passphrase that was in use on that day.

## Privacy and security notes

- **What's encrypted** (AES-256-GCM, with the key derived by Argon2id): message text, summaries, memories and their embeddings, scene state, character sheets, personas, chat titles and settings, and image files.
- **What isn't**: usernames, password hashes, ids, timestamps, character ages, and chat mode. Someone with the files can see how many chats exist and when they were active, but not what they say.
- **The key exists only in RAM** while the server is unlocked. Locking (Me → Lock server now) or stopping the server removes it.
- **Logs** record sizes and timings, never message content.
- **Images** are served only to their owner or an admin, through logged-in routes with random ids. No image has a public URL.
- **Admin access** lets an admin read every user's chats. That is a deliberate choice for now. A public release should revisit it, for example with per-user keys.
- **Limits**: while the server is unlocked, anything that can read the server process's memory, or sign in as you, can see the data. Keep your PC account secure.

## Development

```
python -m venv .venv && .venv\Scripts\activate
pip install -r requirements-dev.txt
pytest
python scripts/fake_llm_server.py   # canned replies on :8080, to try the UI without a GPU
```

### Layout

```
app/
  main.py            FastAPI app, lock middleware, static files
  __main__.py        `python -m app`: prints the data folder, optional console unlock
  config.py          settings (.env / AIC_* variables)
  crypto.py          passphrase → key, encrypt/decrypt, lock state
  enctypes.py        encrypted SQLAlchemy column types
  models.py          tables (multi-user from day one)
  schemas.py         validation, including the 18+ rules
  auth.py            login sessions, owner/admin access checks
  llm.py             OpenAI-compatible client (stream, complete, embeddings)
  engine.py          one turn: prompt → stream → save → background memory upkeep
  memory/
    context.py       prompt assembly within the token budget
    scene.py         structured scene state (scene["sees"] is the hook for images)
    summarizer.py    rolling and merged summaries
    longterm.py      fact extraction and retrieval
    prompts.py       all prompt templates
  cards.py           SillyTavern card import/export
  media.py           encrypted image storage
  static/            the web app (no build step)
```

## Using a llama.cpp server instead of Ollama

MoE models such as Gemma-based 26B-A4B run best in llama.cpp with the experts
kept in system RAM (`--cpu-moe`), which Ollama can't do. Create a
`start-llm.bat` next to `start.bat` (it is git-ignored) that launches
`llama-server` in its own window if it isn't already running, for example:

```bat
@echo off
curl -s -o nul http://127.0.0.1:8080/health && exit /b
start "llama-server" /min D:\llm-bench\llama\llama-server.exe -m D:\Models\model.gguf ^
  --host 127.0.0.1 --port 8080 -c 20480 -ngl 99 --cpu-moe --jinja -fa on
rem wait until the model has loaded
:wait
timeout /t 2 >nul
curl -s -o nul http://127.0.0.1:8080/health || goto wait
```

Then in `.env`: `AIC_LLM_BASE_URL=http://127.0.0.1:8080/v1` and
`AIC_CONTEXT_SIZE` equal to the `-c` value. llama.cpp honours `min_p`, so the
anti-repetition penalties can stay at 0. Embeddings can stay on Ollama.
