# Sovereign AI Workbench

**Private AI that runs on your own GPU and that you can use from your phone.**

Chat, ask questions about your documents, photograph a page or a receipt and ask about it, generate and run code, and produce Word, PowerPoint or CSV files. Every model runs on your computer. No prompt, document or photo is sent to a cloud AI service.

Built as a team project for Smart India Hackathon 2026. [Dhruv Purohit](https://github.com/dhruvpurohitvit) then extended it with the phone app, GPU queue, guest sharing, outbound firewall and launcher. The [first version](https://github.com/dhruvpurohitvit/local-gpts) is no longer updated.

```
 Phone (browser or home-screen app)            Laptop / workstation
 ┌──────────────────────────┐   Wi-Fi or     ┌──────────────────────────────────────────────────┐
 │ type, or photo / file    │   Tailscale    │ FastAPI  ──►  GPU job queue  ──►  LangGraph agent │
 │ live progress            │ ─────────────► │  auth, pairing,  (one job at a     RAG (ChromaDB)  │
 │ answer + downloads       │ ◄───────────── │  upload limits    time on the GPU)  Ollama models  │
 └──────────────────────────┘  server-sent   │                                     Docker sandbox │
                                  events      └──────────────────────────────────────────────────┘
```

**All documents, from a plain introduction to the technical detail: [docs/README.md](docs/README.md).** Click-by-click help: [user guide](docs/USER_GUIDE.md).

---

## The problem it solves

Teams that handle confidential data (banks, hospitals, legal and government teams) often cannot paste documents into cloud chatbots, because of policy, regulation or contracts. A local model avoids that, but a local setup usually breaks down in practice:

| Real-world problem | What the workbench does |
|---|---|
| Data must not leave the machine | All models run locally through Ollama. A network sentry reports outbound connections. |
| One user's documents must not reach another user's answers | Every document chunk is tagged with its owner, and retrieval filters on the owner. A missing owner returns nothing instead of everything. |
| Local GPUs are scarce; two big requests at once run out of VRAM | Requests go into a **GPU job queue** that runs one job at a time (configurable), shows your place in the line, and limits how many jobs one user can queue. |
| The GPU is in a laptop on a desk, but the question comes up on your phone | The laptop serves a **phone-friendly web app** on the local network. Pair the phone by **scanning a QR code**; take a photo and ask about it. |
| Phones lose signal and lock their screen mid-answer | Jobs are saved in SQLite and progress is streamed as events. A phone that reconnects resumes from the last step it saw, and the answer waits for you. |
| Generated code could be harmful | Code runs in a network-isolated Docker container. If it fails, the error goes back to the model, with at most 3 attempts. |
| Shipped default passwords get left on | There are no default accounts. The first visitor creates the owner account, and sign-up then closes. Repeated wrong passwords are locked out. |
| Different machines have different GPUs | Models are chosen by GPU memory tier and can be overridden per role. |
| "Does my question go to some AI company?" | No. Answers are made on the host's GPU, and an outbound firewall stops the server's own Python code from reaching the internet. |

---

## Features

- **Fast, live answers.** Words stream onto the phone as the GPU writes them; the model stays loaded; Qwen3's long hidden reasoning is off unless you tick **Think deeply**. See [Speed](#speed).
- **Nothing goes to an AI company.** Answers are made on the host's GPU, and an outbound firewall keeps the server off the internet. See [Where your messages go](#where-your-messages-go-and-where-they-dont).
- **Chat with routing to the right model.** General questions, code and images each go to a model suited to them (see [Models](#models)).
- **Document Q&A (RAG).** Upload PDF, TXT or Markdown; it is chunked, embedded locally and searched for every question, only within your own documents.
- **Apps and Chrome (Windows, Personal profile, off by default).** The owner can let the AI press buttons in allowed apps and in a separate Chrome. See the [user guide](docs/USER_GUIDE.md#11-let-the-ai-use-an-app-such-as-spotify).
- **Voice (Windows, Personal profile, off by default).** Speak instead of typing and hear the answer. Your voice becomes text on this computer, in a program without network. See the [user guide](docs/USER_GUIDE.md#speak-instead-of-typing).
- **Vision.** Photos, screenshots and scanned PDFs go to a vision model. On a phone, the **Camera** button opens the camera directly.
- **Code generation and execution** in a network-isolated Docker sandbox, with automatic error correction.
- **File generation.** Ask for a Word document, a PowerPoint deck or a CSV and download it.
- **Phone remote.** QR pairing, a mobile layout, live step-by-step progress, resume after reconnecting, a list of signed-in devices with remote sign-out, and installation to the home screen over HTTPS.
- **Share your GPU with friends.** Invite links with an expiry, a people limit and a daily message limit; guests take turns fairly behind your own jobs; one switch pauses all guests; jobs pause when the GPU runs hot. See [Share with friends](#share-with-friends).
- **Model hub (host only).** Search Hugging Face, download GGUF files and load them into Ollama, or pull Ollama models by name.
- **Accounts and settings.** Per-user sessions, history, default model, temperature, context size and retention period.

---

## Quick start

One line sets up everything. No Git, Python or Node.js needed first.

**Windows** (PowerShell, or the terminal in VS Code):

```powershell
irm https://raw.githubusercontent.com/dhruvpurohitvit/sovereign-ai/main/install.ps1 | iex
```

**macOS or Linux:**

```bash
curl -fsSL https://raw.githubusercontent.com/dhruvpurohitvit/sovereign-ai/main/install.sh | bash
```

Every change is tested on clean Windows and Linux machines. On a clean Mac only installing, starting and stopping was checked.

It goes into the `Sovereign` folder in your home folder. The AI models are not part of the setup: it asks whether to download the ones that suit your computer, or you can choose your own later in the **Model hub**. Afterwards, type `sovereign` in a new terminal to start it. Run the same line again to update; your chats and files stay.

**Full set-up with Docker and PostgreSQL (optional).** The line above is all most people need: data in one SQLite file, and Python in the browser. For more, install Docker Desktop
and PostgreSQL, then either use the switches on the **Set-up** page inside Sovereign, or stop Sovereign and type one line:

```powershell
sovereign full
```

It downloads the closed boxes in which Docker runs Python, JavaScript, Java and C (about 3 GB; `sovereign full python` takes only Python), asks once for the password of PostgreSQL, and moves all
data there. `sovereign basic` moves it back. How it works, step by step: [docs/BASIC_AND_FULL.md](docs/BASIC_AND_FULL.md).

<details>
<summary>Without the one-line setup</summary>

- **Windows:** download the ZIP from **Code → Download ZIP**, unzip it to a short path such as `C:\Sovereign`, and double-click **`Start Sovereign.bat`**.
- **macOS or Linux:** `git clone https://github.com/dhruvpurohitvit/sovereign-ai && cd sovereign-ai && ./start.sh`
</details>

The first run sets up everything and tells you what it is doing:

| Step | What happens |
|---|---|
| 1 | Creates a private Python environment (`.venv`). Nothing is installed system-wide. |
| 2 | Installs the Python packages (a few minutes, once). |
| 3 | Builds the web app (offers to install Node.js if it is missing; release zips skip this step). |
| 4 | Installs and starts **Ollama**, which runs the models (offers to install it with winget / Homebrew / the official script). |
| 5 | Finds the models that fit your GPU and asks whether to download them now (several GB, once). |
| 6 | Downloads the small document-search model. |
| 7 | Checks for Docker. Without it, everything works except running code. Choose the languages on the **Set-up** page, or fetch them with `sovereign docker`. |
| 8 | Asks whether friends on other networks should reach you. If yes, it sets up a free Tailscale Funnel address. |

Then it starts Sovereign **in the background** and opens it in its own window. On a fresh install you first **create the owner account** (there is no default password). Windows may ask whether to allow Python on your network; allow it for private networks so phones can connect.

Later runs start in seconds. A **tray icon** (menu bar on macOS) stays while it runs:

- **Open Sovereign AI**
- **Invite friends / host dashboard**
- **Pause guests**: your own messages keep running
- **Start when I sign in**: runs at login with no window
- **Open logs folder** · **Quit**

You can also use these commands (after the one-line setup, type `sovereign` instead of `python sovereign.py`): `python sovereign.py status`, `stop`, `setup`, `autostart on|off`, and options `--skip-models`, `--internet`, `--no-window`.

<details>
<summary>Manual setup (for development)</summary>

```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m backend.setup_models                        # models for your GPU
python download_model.py                              # document-search model
cd frontend-react && npm install && npm run build && cd ..
python -m backend.serve                               # or: cd frontend-react && npm run dev
```
</details>

---

## Android app

The `android/` folder is a small native app. It is a full-screen window onto a host's Sovereign server, and it adds:

- a home-screen icon,
- the camera (full-size photos, kept private to the app),
- downloads of generated files,
- opening invite links shared from WhatsApp or other apps.

- **Get it:** every Sovereign server offers it at **`<server address>/app/android`**. The invite page shows a *Get the Android app* button on Android phones. It is also attached to each GitHub release.
- **Install:** Android asks you to allow installs from your browser once, because the app is not from the Play Store.
- **Connect:** paste the invite link, or long-press the link in WhatsApp → **Share** → **Sovereign AI**. The app remembers the server.
- **Build it yourself:** `cd android && ./gradlew assembleRelease` (JDK 17+ and the Android SDK). The APK is in `app/build/outputs/apk/release/`. Copy it to `downloads/Sovereign-AI.apk` to serve it. To sign with your own key, set `SOVEREIGN_KEYSTORE`, `SOVEREIGN_KEYSTORE_PASSWORD`, `SOVEREIGN_KEY_ALIAS` and `SOVEREIGN_KEY_PASSWORD`. Otherwise the debug key is used.

iPhones use the web app instead: open the invite link in Safari, then **Share → Add to Home Screen**.

---

## Use it from your phone

1. Make sure the phone and the computer are on the **same Wi-Fi**.
2. Start Sovereign (`Start Sovereign.bat` or `./start.sh`). It listens on the network and prints the phone address.
3. On the computer, open **Phone & devices → Show pairing QR code**.
4. Scan the code with the phone's camera. The phone is now signed in as you. No password typing.
5. In the chat, tap **📷 Camera**, take a photo and ask about it. The computer's GPU does the work; the phone shows each step and then the answer.

The pairing code works once and expires after 5 minutes. It travels in the URL fragment (`/#pair=…`), which browsers never send to servers or logs. You can sign out any device from **Phone & devices**.

### Away from home: Tailscale (recommended)

[Tailscale](https://tailscale.com) gives your devices a private network with HTTPS, without opening ports on your router:

```bash
tailscale serve --bg 8000                      # on the computer
export SOVEREIGN_PUBLIC_URL=https://<your-pc>.<tailnet>.ts.net
export AUTH_COOKIE_SECURE=true
python -m backend.serve
```

Over HTTPS the phone can **install the app to the home screen** (Chrome: ⋮ → *Add to Home screen*; Safari: Share → *Add to Home Screen*). It then opens full-screen like a normal app.

> Do not expose port 8000 directly to the internet. Use the same Wi-Fi or Tailscale.

---

## Share with friends

Your laptop becomes a small AI server for friends, classmates or a project group. They use it from their own phone or laptop, on any network, and your GPU does the work.

### 1. Give the server a public HTTPS address (free)

Friends are not on your Tailscale network, so use **Tailscale Funnel**. It publishes one port at a fixed `https://<your-pc>.<tailnet>.ts.net` address, with a real certificate. You don't need to open router ports or know your IP.

**Easiest:** run `python sovereign.py --internet` (or answer *yes* on first run). It installs Tailscale if needed, signs you in, turns Funnel on and uses that address everywhere. By hand:

```bash
# once: install Tailscale, sign in, and enable Funnel for your tailnet when it asks
tailscale funnel --bg 8000

export SOVEREIGN_PUBLIC_URL=https://<your-pc>.<tailnet>.ts.net
export AUTH_COOKIE_SECURE=true
python -m backend.serve
```

Stop sharing on the internet at any time with `tailscale funnel --bg off` (or `tailscale funnel reset`).

### 2. Invite people

Open **Host → Invite someone**. Set:

- a label (for example "Project group"),
- an expiry from 1 hour to 30 days,
- how many people may use the invite,
- their messages per day,
- whether they may upload photos and files, and whether they may run code.

You get a link and a QR code to send. The code is shown once and stored only as a hash. Invites can be revoked.

A friend opens the link, sees what they get and the privacy notice, picks a username and password, and is in. Their phone can install the app to the home screen like any other app.

### 3. Stay in control

| Control | What it does |
|---|---|
| **Pause guests** | Guests' messages wait (or are refused) while yours keep running. Use it when you need the GPU. |
| **Fair queue** | Your own messages go first. Guests then take turns, so one person sending 20 questions can't block everyone. |
| **Heat guard** | No new job starts above 83 °C. Jobs resume below 72 °C. Change these with `SOVEREIGN_GPU_PAUSE_C` / `SOVEREIGN_GPU_RESUME_C`, and add a pause between jobs with `SOVEREIGN_JOB_COOLDOWN_S`. |
| **Per-person limits** | Change a person's daily limit, block their uploads, turn them off (signs them out everywhere), or delete them with all their chats, files and indexed documents. |
| **Model and machine pages** | Only for you. Guests cannot pull models, load models, or see system pages. |

### Privacy: private mode and team mode

You pick one mode for the server, and every guest sees it before joining.

- **Private (default):** you see who used the server, how much, and when. You don't see what they wrote.
- **Team:** you can also read guests' conversations, for example in a project group where you help each other. When you switch to team mode, each guest must accept the new notice before they can send again. Chats from before they accept are not shown to you.

Guests can delete their own account and data at any time. Even in private mode, their messages are processed and stored on your laptop. Treat that data with care, and don't use team mode without telling people (the app makes sure they are told).

---

## Where your messages go (and where they don't)

A friend 20 km or 80 km away types a question on their phone. This is the whole trip:

1. **Phone → your laptop.** Encrypted with HTTPS. With Tailscale Funnel the encryption ends *on your laptop*: Tailscale's relay only passes along bytes it cannot read.
2. **Your laptop answers it.** The Sovereign server hands the question to Ollama on `127.0.0.1` (this computer only), and Qwen runs on your GPU.
3. **Your laptop → phone.** The answer streams back word by word over the same encrypted connection.

No OpenAI, Anthropic, Google or any other AI service is involved at any point. That is enforced, not just promised:

- **Outbound firewall** (`backend/egress.py`). Python code in the server process cannot connect, send or look up a name outside this computer and your private network, and it can start only Docker, Ollama, isolated tools and the apps you allow for desktop control. Each refusal is saved in `storage/audit.jsonl` with the time, process, destination and reason. The one exception is the **Model hub**, which only you (the host) can use to download model weights: it opens for at most 60 seconds at a time, and that is logged too.
- **Ollama is cut off by Windows Firewall** (`backend/ollama_guard.py`, Windows only for now). Sovereign runs its own copy of Ollama in `.sovereign/ollama`, on port 11500. Setup asks for administrator approval once, to add outbound block rules for that copy. Before every start the copy tries to reach the internet, and it is not started unless Windows refuses. Models are downloaded by a second, temporary Ollama that never sees a chat. The Ollama you use elsewhere does not change. To remove the rules, run `Remove-NetFirewallRule -Group 'Sovereign AI'` in an administrator PowerShell.
- **What it does not cover yet:** compiled libraries inside the server that open their own connections, Docker itself, name lookups by Ollama (Windows makes those for it), and Ollama on Linux and macOS. [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md) lists every known gap.
- **Telemetry switched off** for ChromaDB, Hugging Face and LangChain as well, in case the firewall is ever disabled.
- **Ollama listens on this computer only** (`127.0.0.1`), so nobody on your Wi-Fi can use your GPU directly.
- Everyone can tap **🔒 Private: answered on the host's laptop** in the chat to see the models in use, "Cloud AI services used: none", and the number of blocked outbound attempts (`GET /privacy`, after signing in).

Keep the Sovereign folder **out of OneDrive, Dropbox or Google Drive**. Chats are stored in that folder, and a sync app would upload them. On Windows, the launcher spots OneDrive and offers to move itself to `C:\Sovereign`.

---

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

---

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

---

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

---

## Project layout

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

---

## Tests

```bash
pytest tests          # job queue, agent behaviour, pairing, sharing, privacy, sign-in, uploads (no GPU needed)
```

The remaining `test_*.py` files in the repository root are older integration checks and go away as `tests/` replaces them. Some need Ollama, Docker and the embedding model.

---

## Security notes

- No default credentials. The first account is created in the browser on first start.
- Session tokens are random, stored only as SHA-256 hashes, sent as `HttpOnly`, `SameSite=Lax` cookies, and can be revoked per device.
- Wrong passwords and wrong pairing codes are rate-limited per client.
- Uploads are limited by type and size and stored per session. Server file paths are never returned to the browser.
- Document retrieval is filtered by owner.
- Guests come only from invites. Invite codes have 60 bits of randomness, are stored hashed, expire and have a use limit, and wrong codes are rate-limited. A guest account cannot reach host pages; this is checked on the server, not only hidden in the app.
- Generated code runs in Docker with networking disabled.
- The server process cannot connect to the internet (outbound firewall); only the host's Model hub downloads are let through.
- API docs are off by default.
