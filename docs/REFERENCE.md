# Models, speed, settings and API

Back to the [README](../README.md). These parts were moved here from it.

## Models

`backend/model_config.py` picks the strongest models that fit **entirely** in your GPU's memory. A model that spills into system RAM is several times slower. Run `python -m backend.setup_models` to pull them. The launcher does this for you.

| Tier | GPU memory | Chat + code | Photos and PDFs |
|---|---|---|---|
| small | under 8 GB, or CPU | `qwen3:4b` | `qwen3-vl:4b` (or `qwen3-vl:2b`) |
| **medium** | 8–12 GB (RTX 4060/4070 laptops) | **`qwen3:8b`** | `qwen3-vl:8b` (or `qwen2.5vl:7b`) |
| large | 16 GB+ | `qwen3:14b` | `qwen3-vl:8b` (or `qwen2.5vl:7b`) |
| max (only if you ask) | 24 GB, or 8 GB + 32 GB RAM | `qwen3:30b` (30B mixture-of-experts) | `qwen3-vl:8b` |

The bracketed model is a fallback that setup uses if your Ollama is too old for the newer one.

**Want the biggest brain instead of the fastest replies?** `max` uses Qwen3 30B. It knows noticeably more, but on an 8 GB laptop it runs partly from system RAM, roughly 3–4 times slower, and needs 32 GB of RAM. Try it with:

```bash
set SOVEREIGN_TIER=max        (Windows, then start Sovereign from the same window)
SOVEREIGN_TIER=max ./start.sh (macOS / Linux)
```

Override anything with environment variables:

```bash
SOVEREIGN_TIER=medium                     # skip auto-detection
SOVEREIGN_MODEL_GENERAL=llama3.1:8b       # replace one role
SOVEREIGN_MODEL_VISION=gemma3:12b
SOVEREIGN_KEEP_ALIVE=30m                  # unload the model after 30 idle minutes (default: keep it loaded)
```

**Phone & devices** shows which tier and models are active. You can also choose a specific model per chat under **Model settings**.

## Speed

What makes answers feel quick:

| | |
|---|---|
| **Live answers** | Words appear on the phone as the GPU writes them (usually well under a second after sending), not after the whole answer is done. If the connection drops, it picks up again with the full text so far. |
| **No hidden essay** | Qwen3 normally writes a long private reasoning pass before every answer. That is off by default. Tick **🧠 Think deeply** when you want it, for maths, logic or tricky code. |
| **One model stays loaded** | Chat and code use the same model, so an 8 GB GPU never swaps models in the middle of a conversation. It is loaded when Sovereign starts and stays in GPU memory until you quit, when the memory is handed back. |
| **Tuned Ollama** | Flash attention, a compressed (8-bit) context cache, one answer at a time. The launcher sets these for you. |
| **Remembers the chat** | The model sees the latest turns of the conversation, so follow-up questions ("and how many people live there?") work. |

**Rough speed on an RTX 4060 laptop (8 GB) with `qwen3:8b`:** roughly 40 tokens (about 30 words) per second once it starts, with the first words after a fraction of a second. That's a typical figure for this GPU, not one measured on yours. It's in the same range as cloud chat apps for everyday answers. Guests wait in a fair queue when several people ask at the same moment.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `SOVEREIGN_PUBLIC_URL` | (auto: LAN IP) | Address put in the pairing QR code, for example a Tailscale URL |
| `AUTH_COOKIE_SECURE` | `false` | Set `true` when served over HTTPS |
| `SOVEREIGN_ALLOW_SIGNUP` | `false` | Allow more accounts after the owner account exists |
| `SOVEREIGN_GPU_PAUSE_C` · `SOVEREIGN_GPU_RESUME_C` | `83` · `72` | Hold new jobs while the GPU is hot, until it cools to the resume point |
| `SOVEREIGN_JOB_COOLDOWN_S` | `0` | Seconds to wait between jobs (lets fans catch up) |
| `SOVEREIGN_GPU_WORKERS` | `1` | Jobs that may run on the GPU at the same time |
| `SOVEREIGN_MAX_UPLOAD_MB` | `25` | Largest upload accepted |
| `AUTH_MAX_FAILED_LOGINS` / `AUTH_LOCKOUT_SECONDS` | `5` / `300` | Lockout after repeated wrong passwords |
| `SOVEREIGN_DB_PATH` | `storage/app_state.db` | SQLite database for users, sessions and jobs |
| `SOVEREIGN_DATABASE_URL` | empty | A PostgreSQL on this computer to use instead, for servers without a screen. Otherwise use the Set-up page |
| `SOVEREIGN_EXPOSE_DOCS` | `false` | Serve the OpenAPI docs at `/docs` |
| `VLLM_BASE_URL` | (unset) | Use a vLLM server instead of Ollama |
| `SOVEREIGN_OFFLINE_GUARD` | `1` | The outbound firewall and the Ollama isolation on Windows. `0` turns both off (not recommended) |
| `SOVEREIGN_KEEP_ALIVE` | `-1` | How long the model stays in GPU memory after a reply (`-1` = while Sovereign runs) |
| `SOVEREIGN_WARM_UP` | `1` | Load the chat model at start-up so the first answer is fast |

## API

All endpoints except health, sign-in and pairing need a signed-in session cookie.

| Endpoint | What it does |
|---|---|
| `POST /jobs` | Queue a message (optional file). Returns at once with a `job_id`. |
| `GET /jobs/{id}/events?after=N` | Server-sent events: one per step, live answer text as `partial` events (`offset` + `text`), then `done` or `error`. Reconnect with the last index seen. |
| `GET /privacy` | Where answers come from, the models in use, and the outbound firewall's status |
| `GET /jobs/{id}` · `GET /jobs` · `POST /jobs/{id}/cancel` | Result, recent jobs, cancel a job that has not started |
| `POST /chat` | Synchronous version for scripts: queues the job and waits |
| `POST /pair/start` · `POST /auth/pair` | Create a QR pairing code · redeem it on the phone |
| `GET /auth/devices` · `DELETE /auth/devices/{id}` | Signed-in devices · sign one out |
| `GET /models/roles` | Active GPU tier and model per role |
| `GET /auth/invite/{code}` · `POST /auth/join` | Preview an invite · create a guest account with it |
| `GET /me/access` · `POST /me/consent` · `DELETE /me` | Your limits and privacy notice · accept the notice · delete your account and data |
| `GET /admin/overview` | Host only: queue, GPU temperature, people, usage, invites |
| `POST /admin/invites` · `DELETE /admin/invites/{id}` | Host only: create · revoke an invite |
| `PATCH /admin/settings` | Host only: pause sharing, privacy mode, default daily limit |
| `PATCH /admin/members/{user}` · `DELETE /admin/members/{user}` | Host only: limits, uploads, code, turn off · delete with all data |
| `GET /admin/members/{user}/sessions` | Host only, team mode, guest has accepted: read a guest's chats |

Example from a script:

```bash
curl -b cookies.txt -F prompt="Summarise this" -F file=@report.pdf http://localhost:8000/jobs
curl -b cookies.txt -N http://localhost:8000/jobs/<job_id>/events
```

## Project layout

The main files. [ARCHITECTURE.md](ARCHITECTURE.md) explains how all the parts fit together.

```
backend/
  api.py            HTTP API; also serves the built web app
  jobs.py           GPU job queue: SQLite-backed, ordered, resumable event stream
  pairing.py        one-time QR pairing codes for phones
  auth.py           accounts, sessions, login lockout, first-run setup
  model_config.py   model per role and GPU tier
  router.py         decides general / code / vision for a request
  agent/            LangGraph agent, one file per job: RAG → route → generate → sandbox → self-correct → save
  rag_engine.py     ChromaDB document search, scoped to the owner
  tools/            Docker sandbox, Word/PowerPoint/CSV generation
  sharing.py        roles, invite codes, guest limits, privacy modes
  gpu_guard.py      pauses new jobs while the GPU is hot
  egress.py         outbound firewall: the server can only reach this computer
  serve.py          plain server start (sovereign.py is the friendly launcher)
  setup_models.py   pulls the models for this machine's tier
sovereign.py        one-command install + background run + tray icon
Start Sovereign.bat / start.sh   double-click / terminal entry points
frontend-react/     React app (mobile layout, PWA manifest, service worker)
android/            Android app (native WebView shell, camera, downloads, invite links)
downloads/          the built Android app, served at /app/android
tests/              unit and API tests that need no GPU or models
.github/workflows/  tests on every push; release zip + APK on a version tag
```
