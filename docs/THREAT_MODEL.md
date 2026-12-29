# Threat model

Status: Phase 0, 2026-12-28, commit `1ae9e04`; threats 1, 2, 6 and 7 updated in Phases 0.5 and 0.6, 2026-12-29. Each gap below says how it was found:
**tested** means a probe was run on Windows 11 with Python 3.11, **read** means it was found by reading the code.

## What is protected

1. Documents, photos, chats and everything derived from them: index, generated files, logs, backups.
2. The rule that nothing leaves the computer without the owner's knowledge.
3. One user's data from every other user.
4. The host computer itself: files, accounts and hardware.

## Who and what is not trusted

| Source | Why |
|---|---|
| Documents, web pages, screens, tool output and tool descriptions | They can carry text written to steer the model |
| The model's own output | It can be steered or simply wrong, so it never grants access |
| Code the model writes | Runs only in a sandbox |
| Guests, and anyone who can reach the port | May probe the API or other people's data |
| Child processes: Ollama, Docker, later MCP servers and the coding agent | They have their own network access |
| Packages, models and installers fetched from the internet | They can be replaced or tampered with |

Out of scope: an attacker who already controls the administrator account or the operating system, and hardware attacks
on a computer that is running and unlocked.

## Rules every phase must keep

Outgoing connections are refused unless allowed. A child process without its own network isolation does not start.
Retrieval always filters by owner. Tools get only the permissions granted to them. Ordinary code, not a model, makes
every security decision.

## Threats

### 1. Exfiltration through the server process

`backend/egress.py` uses Python's audit hook, which reports socket and process calls from C before they happen. asyncio on
Windows and multiprocessing on Linux are not reported, so those are guarded separately. Tests: `tests/test_firewall.py`.

| Path to a public address | Phase 0 | Now | Found |
|---|---|---|---|
| `socket.connect` | Refused and logged | Refused and logged | tested |
| asyncio TCP and UDP on Windows (`ProactorEventLoop`) | **Connected, not logged** | Refused and logged | tested |
| Any connection under `uvloop`, which a Linux install picked by default | **Connected, not logged** | Server refuses to start on it | tested |
| UDP `sendto`, `sendmsg` | **Sent, not logged** | Refused and logged | tested |
| `gethostbyname`, reverse lookups | **Resolved, not logged** | Refused and logged | tested |
| Model hub connection kept for reuse | **Stayed open after the window** | Closed with the window | tested |
| A compiled library that opens its own socket (`grpcio` and `hf-xet` are installed) | Not seen | **Still not seen** | read |
| Any address on the private network | Allowed by design | **Still allowed** | read |

Refusals and internet windows are saved in `storage/audit.jsonl` with time, process, destination and reason. Each entry holds
a hash of the one before, so a changed or missing entry is noticed. Whoever can write to the folder can recalculate the
whole chain; only a copy kept elsewhere shows that. Old entries are kept, so the log grows without a limit.
A window lasts at most 60 seconds for new connections, and a download already running may finish. During a window the
thread may reach any address, not only Hugging Face (read).

**Remaining:** this guard is the inner layer. Code inside the process can undo it, and compiled code can go around it. Only
an operating-system rule closes that (decision 3 in the roadmap).

### 2. Exfiltration through child processes

| Process | State today | Found |
|---|---|---|
| A program the server did not plan to start | Refused and logged (Phase 0: connected freely) | tested |
| Sovereign's Ollama on Windows | A private copy, blocked by Windows Firewall for IPv4, IPv6 and the local network. It is not started unless a test connection is refused | tested |
| Name lookups by that Ollama | **Still work**, because Windows' own DNS service makes them. A name can carry a little data out | tested |
| `llama-server.exe`, the program that runs the model | Same rule. No connection seen during a chat, but it has no simple way to attempt one, so the block itself is not proven | read |
| Ollama on Linux and macOS | **Not isolated** | read |
| Ollama desktop app, no longer used by Sovereign on Windows | **Held a connection to 185.199.110.133:443 (GitHub) while idle.** Its log shows an hourly update check | tested |
| `ollama pull` | On Windows a temporary, unblocked Ollama that is stopped afterwards. Logged with the model name when started from the Model hub | tested |
| PostgreSQL | Only on this computer, by a connector in plain Python that the firewall sees. A password or link is accepted only from this computer | tested |
| Docker Desktop | Opened after the owner switched it on (`egress.open_docker`, logged). Never stopped or reset | tested with a stand-in |
| `docker run` | No longer downloads a missing image (`--pull never`); containers have no network | tested |

Programs start only through `egress.run` (Docker, the host's Ollama commands), `backend/isolation.py` (without network), the web search helper, and `egress.open_app` (apps the owner allowed). Docker,
and Ollama outside Windows, are **not** isolated yet, so rule 2 is only partly met.

The rules are read back and tested at each start, not while Ollama runs: an administrator who removes one is noticed at
the next start. The private copy lies in a folder the user can write to, so this does not stop malware that already runs
as that user.

MCP servers, the coding agent and its commands run in `backend/isolation.py` (AppContainer on Windows, namespaces on Linux). A probe
must fail to get out before every start, or nothing starts. macOS has no such isolation, so nothing starts there (tested).

**Plan:** a network namespace for Ollama on Linux, and a DNS block.

### 3. Exfiltration through search queries (Phase 5)

A search query can carry a name, a diagnosis or a sentence from a document. What stands in the way (all tested):

- **It does not exist by default.** In Confidential there are no routes, no tool and nothing on the screen. In Personal it
  also needs `SOVEREIGN_WEB_SEARCH=1`, a search provider, and the owner's switch, which ends by itself after at most 4 hours.
- **Only a click sends.** The app shows the exact text and where it goes. The model may propose a query with a tool, but
  it never learns the id that approves one. An approval works once, for one user, one chat and one text.
- **Ordinary code refuses** personal numbers, secrets, and five words in a row from the user's documents and chat files.
- **A separate process fetches.** It gets one approved address, no documents and no history. It refuses private addresses,
  also after a redirect.
- **Web text marks the chat.** From then on that chat runs no code and creates no files. The mark is kept on the server.

**What remains:**

- A paraphrase, a single name or a translation passes the filter. The person who approves is the real control.
- Text in pictures, and in PDFs that could not be indexed, is not compared.
- The name of the site is visible to the DNS provider.
- **The fetching process is not confined by the operating system.** Every other child process must prove that it has no network
  (rule 2), and this one cannot, because the network is its job. If a fault in Python or OpenSSL let a web page take it over,
  it could read the user's files and send them anywhere. That is why it stays off behind a setting of its own until the
  owner has chosen a way to confine it.

### 4. Prompt injection

In the normal chat, passages from documents go to the model in a separate message marked as data, never in the system message (tested
with a hostile document). The model has no tools there, and code runs only when the user's own words ask for it.

"Use tools" is separate: there, documents, earlier answers and tool results are labelled data in a user message, every tool needs the
owner's grant, and web text turns off tools that change things (tested). Labels reduce injection but do not stop it: the permission check does.

The normal chat tells the model the names and column titles of the chat's CSV files. Whoever made the file chose those words, so
they go into the same separate block as web text (tested with hostile titles), and only for a person who may use files.

A person can have the SQL under a table answer remembered (`backend/table_examples.py`). The server takes question and SQL from the
saved chat, not from the page, refuses a chat with web text, and gives them to later chats of that person only, as data (tested). A
hostile table could still lead the model to a wrong query that somebody approves; the SQL is shown first and can only read.

**What remains:** Word files are written from passages between plain `<context>` tags, which a document could close, and a misled model that writes something false or imitates a note of ours
in its answer. The list of tool steps under an answer comes from the server.

### 4b. Desktop control (Phase 7)

Off until the owner turns the switch on, which is nothing but the grants for its tools. Off in Confidential, only on Windows, only for the owner (`backend/desktop.py`, tested).

- **Text in a window gives orders:** the steps and the typed text are made from the user's words before any window is read; the plan
  is only told how many buttons and text boxes there are. The model then only picks which control is meant.
- **What is asked:** every press and text waits for a click that shows program, window, control and text. For an app where the owner chose
  "risky actions only", a short list in code (search, play, tabs, digits in Calculator) is done without a question. Everything else is asked.
- **Wi-Fi, Bluetooth, VPN, firewall, shutting down:** controls with such English names are refused in every app, and Windows Settings can never be
  allowed. It is a list of words, so a control with another name or language is only stopped by the question.
- **Apps that run what is typed** (Claude, ChatGPT, Codex, Docker Desktop) are asked about every time.
- **The agent approves itself:** the user's own browsers, where Sovereign is shown, can never be allowed. Nor can terminals, script hosts and system
  tools. This is a list of names, so a renamed or unknown program of that kind gets through if the owner allows it.
- **Something changes while the question waits:** stop, grant, app, web text and the control itself are checked again after the click.
- **Passwords:** the content of a password box is never read, and nothing is typed there. A password shown as plain text is read.
- **The wrong window:** no mouse or keyboard is imitated. Controls of another process inside the window, such as a web page, are left out.

- **The separate Chrome** (`backend/desktop_browser.py`): an empty profile, recognised by its command line at every look. A site is opened only when the user
  named it, anything else becomes a search. Addresses of this computer and network are refused in the address, in links, and by Chrome's own host
  rules (tested, the last one in a real Chrome). A public name whose DNS entry points into the network is not caught by them. Links to public sites are pressed unasked, other buttons of a page never.

### 4c. Voice

Off until the owner turns it on, off in Confidential, not for guests (`backend/speech.py`, tested).

- **Your voice leaves the computer:** the speech program runs without any network, gets the sound through a pipe and may write nowhere. The log
  holds that something was said, not what. The answer is read only by a voice the browser reports as local.
- **A changed program:** what is downloaded must have the SHA-256 written in the code, otherwise it is thrown away.
- **Somebody else in the room, a video or the answer itself speaks:** this can send a message, as if typed. It can use an allowed app for the
  actions that need no question, and nothing more: a question is answered by a click only, and nothing is heard while an answer is made or read.
- **A hostile recording:** only 16 kHz mono sound of up to one minute is taken, and it gets a header made by Sovereign.

**What remains in desktop control:** words for a search go to DuckDuckGo without the filter of threat 3, because the user wrote them. Chrome itself can contact Google, and whoever signs in there gives the agent that sign-in.
A link's address can carry something the page chose, but not the user's data. An allowed app that is closed is opened when the user names it, and it is not confined. It has its own network access, files and "Open" window; Sovereign's firewall does not cover it. An app
names its own buttons, so a hostile one can mislead the person who clicks "Allow". An action already sent to an app cannot be recalled by the stop.

### 5. Tool poisoning (Phases 3, 6 and 7)

A tool's description or output can contain instructions, and an update can change a tool after it was approved.
**Done for MCP servers** (`backend/mcp/`, `backend/routes_tools.py`; tested with a hostile server in the real isolation):

- The owner approves the program and each tool by hash. A changed program, script folder, description or schema switches it off
  until a new approval, and a new approval starts without grants.
- Servers have no network and only the folders the owner named. The Confidential profile starts none.
- Results count as web content, so tools that change things are off afterwards, unless the owner marked the server as local-only.
- The emergency stop ends every program started through `backend/isolation.py` and blocks new ones, also after a restart.

**Not covered:** modules loaded from outside the script's folder (`python -m name`, a global `node_modules`), libraries beside the
program itself, and files in folders the server may write to. The page warns about them. The script folder is hashed at each start,
not while the server runs. Which capability a tool needs is the owner's judgement: a server with a writable folder can write there
from any of its tools. The emergency stop ends Docker runs, but not Docker itself or Ollama.

### 6. Sandbox escape

**Docker** runs have no network, no capabilities, a user without rights, a read-only file system, limits on memory, processor time,
processes and output, and images pinned to a digest that are downloaded only after the owner's click. Every run is in the audit log before it starts. The attack suite in `tests/sandbox_attacks/`
runs in CI on Linux. A fault in Docker or the system kernel would still get out.

**Python in the browser** runs in a worker inside a sandboxed frame without an address of its own. A breach stops it, is logged, and blocks
the next run until the user allows it. The attacks run in a real Chrome in CI. The report of a breach comes from the user's own browser, so
someone who controls that browser can hide it, but reaches only what they could reach anyway. numpy and pandas come with the app: each file is
compared with a fixed SHA-256 before it enters the frame, and code cannot fetch other packages (tested). The code gets copies
of the files of its own chat, never of another chat or user (tested). It has no connection, so it cannot send them on, and changes are not kept.

### 7. One user reading another user's data

Retrieval filters by owner and returns nothing when the owner is missing. The baseline tests this directly.
Gaps:

- The owner's retention page also removes indexed text and job records (tested). Nothing else deletes chats by age.
- Behind Tailscale Funnel every visitor appears as 127.0.0.1, so the limit on wrong invite and pairing codes is
  shared: one visitor's mistakes can lock out everyone (read).

### 8. Stolen laptop

Chats, uploads, the document index and logs are stored as plain files (read). The Windows or Linux account password
does not protect a disk that is taken out. **Plan:** check for BitLocker or LUKS during setup and warn clearly now;
encrypt the app's own data in Phase 8, with the key held by the operating system's key store.

### 9. Supply chain

`requirements.txt` has no versions or hashes. The installer runs the latest `uv` script and the latest `main` branch
without a checksum (Node.js is checked). GGUF models from Hugging Face are checked against the published checksum.
Since Phase 2 a model with a wrong checksum is deleted. The offline bundle (`scripts/make_offline_bundle.py`) locks every package by hash, and
its installer checks every file before it runs anything. The bundle is not signed: its SHA-256 has to travel separately.

**Plan:** a locked requirements file for the normal install too, and signed releases.

## What this project will not claim

It will not say "HIPAA compliant" or "unhackable". It can show which attempts were blocked, which exceptions were
opened, and the result of a self-test. That is evidence, not a guarantee.
