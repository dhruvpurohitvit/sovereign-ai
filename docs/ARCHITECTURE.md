# Architecture: how the code works

For students and developers. Read [PROJECT_GUIDE.md](PROJECT_GUIDE.md) first.

## The path of a request

```mermaid
sequenceDiagram
  participant B as Browser
  participant A as api.py
  participant J as jobs.py
  participant G as agent
  participant O as Ollama
  B->>A: POST /jobs (question, file)
  A->>A: signed in? limits? file type?
  A->>J: save the job
  A-->>B: job_id at once
  B->>A: GET /jobs/id/events
  J->>G: run, one job at a time
  G->>G: search the user's documents
  G->>O: question and passages
  O-->>G: words
  G-->>J: each step and piece of text
  J-->>B: server-sent events
```

Why a queue: the graphics card can work on one answer at a time. Why events: a phone that loses its signal asks again with the number of the last event and misses nothing.

## Folders

| Path | Job |
|---|---|
| `sovereign.py` | Installs, starts, stops, tray icon. Uses only the standard library, because nothing is installed yet |
| `backend/api.py` | Web addresses for accounts, chat, files, devices |
| `backend/routes_*.py` | Addresses for tools, sandbox, web, proof, and data and backup |
| `backend/store.py`, `move.py` | The door to SQLite or PostgreSQL, and the move between them |
| `backend/code_runner.py`, `routes_setup.py` | Docker or browser, languages, the Set-up page |
| `backend/jobs.py` | The queue: order, cancel, events, recovery after a crash |
| `backend/agent/` | The normal chat: search, pick a model, answer, run code, correct, save |
| `backend/agents.py`, `chat_agents.py` | "Use tools": one step at a time, each checked |
| `backend/scheduler.py`, `inference/` | Several agents share one loaded model |
| `backend/tools/` | Tool registry, table queries, Docker sandbox, Word and PowerPoint files |
| `backend/rag_engine.py`, `retrieval/` | Cut documents, search by meaning and by word, join both |
| `backend/policy.py`, `roles.py`, `contracts.py` | Who may do what, as pure functions |
| `backend/egress.py`, `isolation.py`, `ollama_guard.py` | Firewall and isolation |
| `backend/desktop*.py` | Rules, plan, Windows part and separate Chrome |
| `backend/coder.py`, `mcp/`, `websearch/` | Coding agent, tool servers, web search |
| `backend/audit.py`, `backup.py`, `retention.py`, `proof.py` | Log, backups, deletion, Proof page |
| `frontend-react/src/features/` | One folder per page |
| `android/` | The Android app |
| `evals/`, `tests/` | Evaluations and tests |

## Where data lives

| Data | Place |
|---|---|
| Accounts, chats, jobs, grants, allowed apps | `storage/app_state.db` (SQLite), or PostgreSQL when the owner chose it |
| State of web search | `storage/websearch.db` |
| Security events | `storage/audit.jsonl`, with `audit.head` as its end marker |
| Uploaded and made files | `workspace/`, one folder per chat |
| Passages of documents | `chroma_db/`, each with its owner |
| Separate Chrome | `storage/browser/` |
| Models | `.sovereign/ollama` on Windows, otherwise Ollama's own folder |

## Document search

1. Read the file and cut it along headings and paragraphs.
2. `all-MiniLM-L6-v2`, a small model on the computer, turns each passage into numbers.
3. A question is searched twice: by meaning (Chroma) and by word (SQLite FTS5).
4. Both lists are joined and the best three go to the model.
5. Both searches filter by owner **inside** the query. A missing owner gives an empty list.

## How a tool call is checked

```mermaid
flowchart LR
  M[Model asks for a tool] --> S{Known tool and valid input?}
  S -- no --> X[Refused]
  S -- yes --> P{Profile, web text, grant?}
  P -- no --> X
  P -- yes --> L[Write the audit entry]
  L --> R[Run it]
  R --> T[Result is marked as outside data]
  T --> M
```

If the audit entry cannot be written, the tool does not run.

## Control of apps

1. The user's words become a plan of steps: *open, visit, type, press, read*. No window has been read at that point.
2. For each step the controls of the window are read by name, as a screen reader does it. No screenshot is taken.
3. Code compares the wanted name with the controls. Only when none fits exactly is the model asked to choose one.
4. `desktop.py` checks app, forbidden words, harmless list and, if needed, asks the person.
5. `desktop_windows.py` checks that the control is still the same and presses it.

Choosing by code first is what made it fast and stopped it from playing the wrong song.

## Work on it

```powershell
git clone -b integration https://github.com/dhruvpurohitvit/sovereign-ai
```

```powershell
python -m venv .venv; .venv\Scripts\python -m pip install -r requirements.txt
```

```powershell
cd frontend-react; npm ci; npm run build
```

```powershell
.venv\Scripts\python -m backend.serve
```

**Add a tool.** Write a function `(context, arguments) -> dict`, describe it with a `ToolSpec` (name, sentence, JSON schema, the capabilities it needs),
register it as `backend/tools/chat_tools.py` does, and test it: without a grant it must be refused.

**Add a page.** A folder in `frontend-react/src/features/`, an entry in `navItemsFor` in `App.jsx`, and a route that checks the role on the server.

**Rules for a change.** One branch, a test for each new decision, all tests green on Windows and Linux, documents updated, and a person merges.

The list of web addresses is in the [reference page](REFERENCE.md#api). With `SOVEREIGN_EXPOSE_DOCS=true` the server shows them at `/docs`.

## Decisions and why

| Decision | Instead of | Reason |
|---|---|---|
| Rules in code | Asking a model "is this safe?" | A model can be talked into things |
| Plan first, then look | Let the agent choose its next step freely | It failed two-step tasks, and a window could have changed the plan |
| Names of buttons | Screenshots and coordinates | Faster, and it knows what it presses |
| A second Chrome with an empty profile | The user's own Chrome | No sign-ins to misuse, and it cannot press "Allow" in Sovereign |
| Python in the browser | Docker for everyone | Nothing to install |
| SQLite | A database server | Nothing to install or guard. PostgreSQL is an option |
