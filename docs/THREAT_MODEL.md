# Threat model

Status: Phase 0, 2026-12-28, commit `1ae9e04`. Each gap below says how it was found:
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

`backend/egress.py` replaces `socket.connect`, `connect_ex` and `getaddrinfo`. That covers ordinary Python libraries,
but it is not a complete barrier.

| Path to a public address | Result | Found |
|---|---|---|
| `socket.connect` | Refused and logged | tested |
| `asyncio.open_connection` on Windows (`ProactorEventLoop`) | **Connected, not logged** | tested |
| UDP `sendto` | **Sent, not logged** | tested |
| `socket.gethostbyname` | **Resolved, not logged** | tested |
| Any address on the private network | Allowed by design, so another device at home or in the office is reachable | read |

The asyncio result matters most: FastAPI runs on asyncio, so any async library in this process can get out.

Other gaps: a log entry has the time and destination but not the process or reason, only the last 50 are kept, and
they are lost on restart (read). The model-download window has no time limit and opening it is not recorded (read).

**Plan:** close the three bypasses and complete the log first (see the roadmap, Phase 0.5). Then treat the Python guard as the
inner layer, with an operating-system rule as the outer one, because Python code can always undo a Python patch.

### 2. Exfiltration through child processes

| Process | State today | Found |
|---|---|---|
| Any child of the server | **Connects freely** | tested |
| Ollama desktop app | **Held a connection to 185.199.110.133:443 (GitHub) while idle.** Its log shows an hourly update check | tested |
| `ollama pull` from the Model hub | Downloads outside the guard, with no log entry | read |
| `docker run` | Pulls a missing image from the internet by itself | read |

**Plan:** one launcher function for child processes. It applies the operating-system isolation, checks that it works
with a probe connection, and refuses to start the child if the probe gets out. Run the model runtime without its desktop app.

### 3. Exfiltration through search queries (Phase 5)

A search query can carry a name, a diagnosis or a sentence from a document. **Plan:** the search agent has no access to
documents, history, files or memory. The exact query is shown for approval, and ordinary code blocks queries that
contain personal data or text matching private documents. This filter will miss paraphrases, so the approval and the
"unavailable in Confidential" rule are the real controls.

### 4. Prompt injection

Retrieved document text is placed inside the **system** message (`agent.py`, `llm_node`), the most trusted position,
with no marking that it is data (read). An instruction hidden in a PDF therefore speaks with the app's own voice.
Today the damage is limited, because the model has no tools and code runs only when the user's own words ask for it.
Phase 3 adds tools, so this must be fixed before that.

**Plan:** put untrusted text in a separate, labelled user message. Track which context is untrusted and have code turn off
write, execute and desktop tools while it is present. Labels reduce injection but do not stop it: the permission check does.

### 5. Tool poisoning (Phases 3, 6 and 7)

A tool's description or output can contain instructions, and an update can change a tool after it was approved.
**Plan:** a fixed list of allowed tools with pinned versions, a hash of every tool description approved by the
administrator, a stop when the hash changes, and schema checks on arguments and results.

### 6. Sandbox escape

Docker runs have no network, 256 MB of memory, one CPU, 64 processes and `no-new-privileges`. Gaps (all read;
Docker was not running during this review):

- The container runs as root with default capabilities and a writable root file system.
- On timeout only the `docker` command is stopped. The container can keep running, and the next run in the same
  server process then fails, because the container name is reused.
- Output size is not limited.
- Image tags are not pinned to a digest.

**Plan:** drop all capabilities, use a non-root user, a read-only root, an output limit, a unique name with a forced
kill, and pinned digests. Pyodide runs only in the browser (Phase 4), never in the server, Node or Deno process.

### 7. One user reading another user's data

Retrieval filters by owner and returns nothing when the owner is missing. The baseline tests this directly.
Gaps:

- `GET /privacy` answers without a sign-in, although its description says "anyone signed in". It shows the model names and the
  blocked destinations (tested).
- Retention deletes old chats and files but **not their indexed text or their job records**, which hold the prompts and
  answers. The job records were tested; the indexed text, which stays searchable, was read.
- Behind Tailscale Funnel every visitor appears as 127.0.0.1, so the limit on wrong invite and pairing codes is
  shared: one visitor's mistakes can lock out everyone (read).

### 8. Stolen laptop

Chats, uploads, the document index and logs are stored as plain files (read). The Windows or Linux account password
does not protect a disk that is taken out. **Plan:** check for BitLocker or LUKS during setup and warn clearly now;
encrypt the app's own data in Phase 8, with the key held by the operating system's key store.

### 9. Supply chain

`requirements.txt` has no versions or hashes. The installer runs the latest `uv` script and the latest `main` branch
without a checksum (Node.js is checked). Models downloaded from Hugging Face are not checked (read).
**Plan:** a locked requirements file with hashes, checksums for models in Phase 2, signed releases in Phase 8.

## What this project will not claim

It will not say "HIPAA compliant" or "unhackable". It can show which attempts were blocked, which exceptions were
opened, and the result of a self-test. That is evidence, not a guarantee.
