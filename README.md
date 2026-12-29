# Sovereign AI Workbench

**Private AI on your own laptop. Your files and questions are not sent to an AI company.**

<p align="center">
  <a href="https://dhruvpurohitvit.github.io/sovereign-ai/demo/"><img src="docs/images/demo.gif" width="480" alt="Demo: Sovereign AI answers a question about a blood test report, and answers it again with the Wi-Fi off"></a>
</p>
<p align="center">
  <a href="https://dhruvpurohitvit.github.io/sovereign-ai/demo/"><b>Watch with sound</b></a> · <a href="#quick-start">Install</a> · <a href="docs/USER_GUIDE.md">User guide</a> · <a href="docs/README.md">All documents</a>
</p>
<p align="center"><sub>Animated demo with the real app screens, and sample files and answers.</sub></p>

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

It asks before downloading any AI model. Afterwards, type `sovereign` in a new terminal to start it. Run the same line again to update; your chats and files stay. Every change is tested on clean Windows and Linux machines. On a clean Mac only installing, starting and stopping was checked.

<details>
<summary>What the first run does, other ways to install, and commands</summary>

**Full set-up with Docker and PostgreSQL (optional).** The line above is all most people need: data in one SQLite file, and Python in the browser. For more, install Docker Desktop
and PostgreSQL, then either use the switches on the **Set-up** page inside Sovereign, or stop Sovereign and type one line:

```powershell
sovereign full
```

It downloads the closed boxes in which Docker runs Python, JavaScript, Java and C (about 3 GB; `sovereign full python` takes only Python), asks once for the password of PostgreSQL, and moves all
data there. `sovereign basic` moves it back. How it works, step by step: [docs/BASIC_AND_FULL.md](docs/BASIC_AND_FULL.md).

**Without the one-line setup**

- **Windows:** download the ZIP from **Code → Download ZIP**, unzip it to a short path such as `C:\Sovereign`, and double-click **`Start Sovereign.bat`**.
- **macOS or Linux:** `git clone https://github.com/dhruvpurohitvit/sovereign-ai && cd sovereign-ai && ./start.sh`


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

**Manual setup (for development)**

```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m backend.setup_models                        # models for your GPU
python download_model.py                              # document-search model
cd frontend-react && npm install && npm run build && cd ..
python -m backend.serve                               # or: cd frontend-react && npm run dev
```


</details>

## What it does

- **Answers from your documents.** Upload a PDF or text file and ask. Each person's files are searched only for that person.
- **Reads photos and scans** with a local vision model.
- **Writes and runs code**, reads its own errors and tries again, at most 3 times. Python runs in a locked frame in the browser, so Docker is optional. Docker adds JavaScript, Java and C.
- **Makes files:** Word, PowerPoint and CSV.
- **Works from your phone.** Scan a QR code, or use the [Android app](docs/PHONE_AND_SHARING.md#android-app). Friends can join by invite and wait in a fair queue.
- **Fits your computer.** It checks your hardware and suggests models that fit.

## Private, and you can check it

- **Two modes, one button.** *Confidential* refuses web search, sharing outside, other companies' tools and app control. In *Personal*, the owner can switch them on one by one.
- **Refused and logged.** The server's own Python code cannot reach the internet. Each refusal is recorded with the time, program, destination and reason.
- **Privacy Proof page.** Shows what was blocked, which exceptions were opened and a self-test, as a report you can export.
- **For organisations:** an activity log that shows tampering, roles, automatic deletion, encrypted backups and an emergency stop for tools.

It does not cover everything, for example Docker itself, or Ollama on Linux and macOS. The known gaps are in the [threat model](docs/THREAT_MODEL.md), and [SECURITY.md](docs/SECURITY.md) explains the rest in plain words.

## Measured results

Windows 11, RTX 4060 Laptop (8 GB), `qwen3:8b`, 50 questions about 6 public documents, 28 December 2026, 3 passes:

| What was measured | Result |
|---|---|
| Right passage among the first 3 found | 77.5% |
| Answer held the expected facts | 77.5% |
| The same, when the right passage was found | 96.8% |
| Said "not in the document" when it was not | 29 of 30 |
| First word, usual wait (p50) | 0.90 s |
| Whole answer, usual wait (p50) | 2.4 s |

Search is the weak point, not the model, so better search comes first. Later runs, the method and its limits are in [TESTING.md](docs/TESTING.md).

## New, and still being tested

| Feature | State |
|---|---|
| Voice, app control and a separate Chrome | Windows only, Personal mode, off by default |
| Several agents on one model | Works as the "Use tools" option in the chat. Not measured with many agents yet |
| Web search | Built and off by default. Nothing is sent without a click |
| Coding agent (`sovereign code`) | Our side is built and tested with a stand-in agent. [No real coding agent runs in it yet](docs/CODING_AGENT.md) |

## How it works

```
 Phone (browser or home-screen app)            Laptop / workstation
 ┌──────────────────────────┐   Wi-Fi or     ┌──────────────────────────────────────────────────┐
 │ type, or photo / file    │   Tailscale    │ FastAPI  ──►  GPU job queue  ──►  LangGraph agent │
 │ live progress            │ ─────────────► │  auth, pairing,  (one job at a     RAG (ChromaDB)  │
 │ answer + downloads       │ ◄───────────── │  upload limits    time on the GPU)  Ollama models  │
 └──────────────────────────┘  server-sent   │                                     Docker sandbox │
                                  events      └──────────────────────────────────────────────────┘
```

Built with Python, FastAPI, LangGraph, ChromaDB, Ollama, React and Docker, with SQLite or PostgreSQL. Read the [project guide](docs/PROJECT_GUIDE.md) for the whole idea, [ARCHITECTURE.md](docs/ARCHITECTURE.md) for the design, and [REFERENCE.md](docs/REFERENCE.md) for models, speed, settings and the API.

<details>
<summary>The problems it solves</summary>

Teams that handle confidential data (banks, hospitals, legal and government teams) often cannot paste documents into cloud chatbots, because of policy, regulation or contracts. A local model avoids that, but a local setup usually breaks down in practice:

| Real-world problem | What the workbench does |
|---|---|
| Data must not leave the machine | All models run locally through Ollama. A network sentry reports outbound connections. |
| One user's documents must not reach another user's answers | Every document chunk is tagged with its owner, and retrieval filters on the owner. A missing owner returns nothing instead of everything. |
| Local GPUs are scarce; two big requests at once run out of VRAM | Requests go into a **GPU job queue** that runs one job at a time (configurable), shows your place in the line, and limits how many jobs one user can queue. |
| The GPU is in a laptop on a desk, but the question comes up on your phone | The laptop serves a **phone-friendly web app** on the local network. Pair the phone by **scanning a QR code**; take a photo and ask about it. |
| Phones lose signal and lock their screen mid-answer | Jobs are saved in SQLite and progress is streamed as events. A phone that reconnects resumes from the last step it saw, and the answer waits for you. |
| Generated code could be harmful | Code runs without network, in Docker or in a locked browser frame. If it fails, the error goes back to the model, with at most 3 attempts. |
| Shipped default passwords get left on | There are no default accounts. The first visitor creates the owner account, and sign-up then closes. Repeated wrong passwords are locked out. |
| Different machines have different GPUs | Models are chosen by GPU memory tier and can be overridden per role. |
| "Does my question go to some AI company?" | No. Answers are made on the host's GPU, and an outbound firewall stops the server's own Python code from reaching the internet. |

</details>

<details>
<summary>Security notes</summary>

- No default credentials. The first account is created in the browser on first start.
- Session tokens are random, stored only as SHA-256 hashes, sent as `HttpOnly`, `SameSite=Lax` cookies, and can be revoked per device.
- Wrong passwords and wrong pairing codes are rate-limited per client.
- Uploads are limited by type and size and stored per session. Server file paths are never returned to the browser.
- Document retrieval is filtered by owner.
- Guests come only from invites. Invite codes have 60 bits of randomness, are stored hashed, expire and have a use limit, and wrong codes are rate-limited. A guest account cannot reach host pages; this is checked on the server, not only hidden in the app.
- Generated code runs without network, in a Docker container or in a locked frame in the browser (Python only).
- The server process cannot connect to the internet (outbound firewall); only the host's Model hub downloads are let through.
- API docs are off by default.

</details>

## Tests

```bash
pytest tests
```

They need no GPU and no models, and run on Windows and Linux for every change.

## About

Started as a team project for Smart India Hackathon 2026. [Dhruv Purohit](https://github.com/dhruvpurohitvit) then extended it with the phone app, GPU queue, guest sharing, outbound firewall, launcher and the phases in the [roadmap](docs/ROADMAP.md). The [first version](https://github.com/dhruvpurohitvit/local-gpts) is no longer updated.
