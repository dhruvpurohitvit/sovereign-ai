# Sovereign AI: what it was, what it is now, and every change in between

Written on 29 December 2026. This document has two parts:

- **[Part 1](#part-1-the-project-in-simple-words)** explains the project in simple words: what it does, how people use it, and how it worked before.
- **[Part 2](#part-2-the-changes-in-detail)** goes through the changes one by one: what used to happen, why, what happens now, which files changed, how many lines, and the main block of code.

At the end there is a [list of what is not finished](#what-is-not-finished) and a [glossary](#glossary).

**How to read the numbers.** "+103 / -12" means 103 lines were added and 12 removed. An edited line counts as one removed and one added. The counts come from `git diff --numstat` between the commits named in each section. Third-party files (Pyodide, `package-lock.json`) and saved measurement results are left out of the totals. Code blocks are copied from the commits, and the link above each one opens the exact lines on GitHub.

---

# Part 1: the project in simple words

## What Sovereign AI is

Sovereign AI is a private AI assistant that runs on your own computer. You can chat with it, ask questions about your documents, show it a photo, let it write and run code, and have it make Word, PowerPoint or CSV files.

The difference from a cloud chatbot is where the work happens. The AI models run on the owner's own graphics card, through a program called Ollama. No prompt, document or photo is sent to a cloud AI service.

**Who it is for:** people with confidential data, such as banks, hospitals, law firms and government teams, who are often not allowed to paste documents into a cloud chatbot.

**Where it came from:** it began as a team project for Smart India Hackathon 2026. Dhruv Purohit then extended it with the phone app, the GPU queue, guest sharing, the outbound firewall and the launcher.

## How a person uses it

1. **Install** with one line in a terminal. The installer sets up Python, the web app and Ollama, and asks before it downloads any AI model.
2. **Create the owner account** on the first visit. There is no default password.
3. **Chat** in the browser. Words appear as the model writes them.
4. **Add a document** (PDF, text) and ask about it. Only your own documents are searched for you.
5. **Connect a phone** by scanning a QR code, take a photo and ask about it. The computer does the work and the phone shows the answer.
6. **Invite friends** with a link, if you want to. Guests get their own account with a daily limit, and wait in line behind the owner's jobs.

## What happens to one question

```
You type a question
   -> it joins the GPU queue (one job at a time by default)
   -> "rag":      search your own documents for matching passages
   -> "router":   choose the model: general, code or vision
   -> either      make a file (Word, PowerPoint, CSV)
      or          let the model answer
                     -> if you asked to run code: run it in the Docker sandbox,
                        and on an error let the model fix it, at most 3 times
   -> "persist":  save the question and the answer in the chat
```

These steps are the same before and after our changes. We changed how each step is built and how well it is protected.

## The project before our changes

"Before" means commit [`1ae9e04`](https://github.com/dhruvpurohitvit/sovereign-ai/commit/1ae9e04), the state of `main` when this work began.

| Part | File | How it was |
|---|---|---|
| The agent (the steps above) | `backend/agent.py` | One file of 1,882 lines with everything in it |
| The screens | `frontend-react/src/App.jsx` | One file of 1,424 lines with almost every screen |
| Web server | `backend/api.py` | Sign-in, chats, uploads, model downloads |
| Document search | `backend/rag_engine.py` | Cut documents every 800 characters, also in the middle of a word, and searched by meaning only |
| Outbound firewall | `backend/egress.py` | Checked three Python functions |
| Code sandbox | `backend/tools/docker_sandbox.py` | Docker without a network, but running as the root user |
| Model choice | `backend/model_config.py` | Looked only at the memory of an NVIDIA card |
| Accounts and guests | `backend/auth.py`, `sharing.py`, `db.py` | Accounts, invite links, chats in SQLite |

It worked, and it already had good ideas: no default password, documents separated by owner, code without a network. But when we measured and attacked it, we found real problems:

1. A crafted chat id could make the server **write files outside its workspace**.
2. The firewall had **ways around it**, and Ollama itself was not covered at all.
3. The right passage was in the three the model gets for **31 of 40** test questions.
4. A **damaged model download** could be loaded without a check.
5. Generated code ran in Docker **as root**, with a writable system and no limit on its output.
6. The two biggest files were so large that a safe change was hard.

## The project now

| Phase | Result in one line | Where it is |
|---|---|---|
| Security fix | Chat ids can no longer point outside the workspace | **Merged into `main`** |
| 0 | A plan, a threat model and measured starting numbers | Branch, ready for review |
| 0.5 | The known ways around the firewall are closed | Branch, ready for review |
| 0.6 | On Windows, Ollama itself is cut off from the internet | Branch, ready for review |
| 1 | The two giant files are split into small ones | Branch, ready for review |
| 2 | Models are chosen from the real hardware and checked before use | Branch, code complete, speed not measured yet |
| 3 | Better document search, tool permissions, audit log, isolated programs, several agents | Branch, code complete, not measured on the GPU |
| 4 | A locked-down Docker sandbox, Python in the browser, questions about CSV files | Branch, in progress |
| 5 to 8 | Web search with approval, coding agent, outside tools, encrypted backup | In progress |

The branches build on each other: each phase starts from the one before. **Only the security fix is in `main` so far.** Someone who installs Sovereign today gets the old version plus that fix.

---

# Part 2: the changes in detail

## Overview in numbers

| Part | Commits | Files | Lines added | Lines removed |
|---|---|---|---|---|
| Security fix | 1 | 4 | 103 | 12 |
| Phase 0: plan and measurements | 1 | 17 | 5,635 | 0 |
| Phase 0.5: firewall | 1 | 13 | 610 | 114 |
| Phase 0.6: Ollama offline | 1 | 11 | 489 | 73 |
| Phase 1: clean-up (contains the security fix) | 15 | 51 | 4,288 | 3,270 |
| Phase 2: models | 7 | 25 | 3,209 | 189 |
| Phase 3: search, permissions, agents | 17 | 30 | 6,292 | 455 |
| Phase 4: safe code (so far) | 5 | 13 | 2,249 | 522 |

From the old version to Phase 4 as a whole: **131 files, +22,594 / -4,445 lines**. This is less than the sum of the rows, because some lines were changed more than once.

---

## 1. The security fix: a chat id could leave its folder

**Status:** merged into `main` with pull request #1. **Commit:** [`3cb48cd`](https://github.com/dhruvpurohitvit/sovereign-ai/commit/3cb48cd). **If you installed Sovereign before 29 December 2026, update it.**

### What used to happen

Every chat has an id, and its files are kept in a folder with that id in its name:

```
workspace/session_<chat id>/
```

Normally the server makes up the id. But the browser sends it back with every message, and the server **trusted what the browser sent**. If the id was new, the server simply created a chat with that name:

[`backend/api.py`, lines 667 to 674](https://github.com/dhruvpurohitvit/sovereign-ai/blob/1ae9e04c6156cb7788dd7745d4c58e4dbd7d2830/backend/api.py#L667-L674):

```python
def _resolve_session(session_id: Optional[str], username: str) -> str:
    if not session_id or session_id == "None":
        return db.create_session(user_id=username)
    if not db.session_exists(session_id):
        db.create_session_with_id(session_id, username)
    elif not db.session_belongs_to_user(session_id, username):
        raise HTTPException(status_code=403, detail="Session does not belong to the current user")
    return session_id
```

It then built the folder path from the same text:

[`backend/api.py`, lines 663 to 664](https://github.com/dhruvpurohitvit/sovereign-ai/blob/1ae9e04c6156cb7788dd7745d4c58e4dbd7d2830/backend/api.py#L663-L664):

```python
def _session_workspace(session_id: str) -> str:
    return os.path.abspath(os.path.join(WORKSPACE_DIR, f"session_{session_id}"))
```

In a path, `..` means "go up one folder". So an id that contained `/../` was not a name any more, but directions. `abspath` followed those directions, and the "chat folder" could be any folder on the computer that Sovereign is allowed to use.

### What someone could do with it

They had to be signed in, but **a guest account was enough**. To upload files, a guest also needed the "files" permission from the host, which is on by default.

- **Write files outside the workspace.** An uploaded file was saved in the "chat folder". The allowed file types include `.py`, so Sovereign's own program files could be replaced.
- **Delete folders outside the workspace.** Deleting an account, and the clean-up of old chats at sign-in, deleted the folder of each chat with `shutil.rmtree`. With a crafted id stored earlier, that was another folder.

We found it by reading the code and confirmed it with tests. We know of no case where it was used.

### Why it happened

The agent did clean the id before it used it, but the web server and the sign-in code each built the path **on their own, without that check**. One rule was written in three places, and two of them forgot it.

### What happens now

There is one new file, and everybody has to use it:

[`backend/workspace.py`, lines 10 to 19](https://github.com/dhruvpurohitvit/sovereign-ai/blob/3cb48cd36ee024284b7f55c790e91eab13b9d255/backend/workspace.py#L10-L19):

```python
def valid_session_id(session_id: str) -> bool:
    """Ids come from the browser and become folder names, so only letters, digits, "_" and "-" are accepted."""
    return re.fullmatch(r"[A-Za-z0-9_-]{1,64}", session_id) is not None


def session_folder(session_id: str) -> str:
    """The chat's folder. ValueError for an id that could point anywhere else, such as "x/../../backend"."""
    if not valid_session_id(session_id):
        raise ValueError("Invalid session ID")
    return os.path.join(WORKSPACE_DIR, f"session_{session_id}")
```

Only letters, digits, `_` and `-` are accepted, at most 64 characters. A dot or a slash cannot get in, so no directions can be written. We chose a list of what is **allowed** instead of a list of what is forbidden, because a list of forbidden things always misses one.

The server now refuses such an id before anything is stored:

[`backend/api.py`, lines 664 to 673](https://github.com/dhruvpurohitvit/sovereign-ai/blob/3cb48cd36ee024284b7f55c790e91eab13b9d255/backend/api.py#L664-L673):

```python
def _resolve_session(session_id: Optional[str], username: str) -> str:
    if not session_id or session_id == "None":
        return db.create_session(user_id=username)
    if not valid_session_id(session_id):
        raise HTTPException(status_code=422, detail="Invalid session ID")
    if not db.session_exists(session_id):
        db.create_session_with_id(session_id, username)
    elif not db.session_belongs_to_user(session_id, username):
        raise HTTPException(status_code=403, detail="Session does not belong to the current user")
    return session_id
```

And an id that an older version already stored is skipped when folders are deleted:

[`backend/api.py`, lines 571 to 575](https://github.com/dhruvpurohitvit/sovereign-ai/blob/3cb48cd36ee024284b7f55c790e91eab13b9d255/backend/api.py#L571-L575):

```python
def _delete_account_everywhere(username: str) -> None:
    removed = sharing.delete_account(username)
    for session_id in removed["session_ids"]:
        if valid_session_id(session_id):  # an id stored by an older version could name another folder
            shutil.rmtree(session_folder(session_id), ignore_errors=True)
```

### Where we changed it

**4 files, +103 / -12 lines**, of which tests: +71 / -0.

| File | Added | Removed |
|---|---|---|
| `tests/test_session_ids.py` | +71 | -0 |
| `backend/api.py` | +10 | -9 |
| `backend/workspace.py` | +19 | -0 |
| `backend/auth.py` | +3 | -3 |

**Tests:** `tests/test_session_ids.py` tries hostile ids on upload, on account deletion and at sign-in, and checks that a normal upload still works.

---

## 2. Phase 0: a plan and measured starting numbers

**Branch:** `phase-0-plan-and-baseline`. **Commit:** `4d22669`. No program code was changed.

### Why we did this first

"It got better" means nothing without a number from before. So we first built a test set and measured the old version.

### What was added

- `docs/ROADMAP.md`: the phases, and what must be true before each one counts as done.
- `docs/THREAT_MODEL.md`: what is protected, from whom, and where the gaps are.
- `evals/`: 50 questions about 6 public documents (40 can be answered, 10 cannot, to see whether the model admits it), and 30 tasks for calling tools.

### What we measured on the old version

Windows 11, RTX 4060 Laptop with 8 GB, model `qwen3:8b`:

| Question | Result |
|---|---|
| Is the right passage among the 3 the model gets? (recall@3) | 77.5% |
| Does the answer contain the expected facts? | 77.5% |
| The same, when the right passage was found | 96.8% |
| Does it refuse questions the documents cannot answer? | 29 of 30 |
| Tool tasks fully correct | 30 of 30 |
| Time until the first word (middle value) | 0.90 s |

**What this told us:** the search was the weak point, not the model. When the model got the right passage, it was right 97% of the time.

### Where

**17 files, +5,635 / -0 lines**, of which tests: +98 / -0.

<details>
<summary>All 17 files</summary>

| File | Added | Removed |
|---|---|---|
| `evals/corpus/pep-0703.txt` | +1,921 | -0 |
| `evals/corpus/pep-0440.txt` | +1,660 | -0 |
| `evals/corpus/pep-0668.txt` | +1,094 | -0 |
| `evals/run.py` | +265 | -0 |
| `docs/ROADMAP.md` | +167 | -0 |
| `evals/metrics.py` | +147 | -0 |
| `docs/THREAT_MODEL.md` | +132 | -0 |
| `tests/test_evals.py` | +98 | -0 |
| `evals/golden.jsonl` | +50 | -0 |
| `evals/tool_tasks.json` | +49 | -0 |
| `evals/README.md` | +37 | -0 |
| `evals/corpus/SOURCES.md` | +12 | -0 |
| `.gitattributes` | +3 | -0 |
| `evals/__init__.py` | +0 | -0 |
| `evals/corpus/nist-ai-100-1.pdf` | file with no text lines |  |
| `evals/corpus/nist-sp-800-207.pdf` | file with no text lines |  |
| `evals/corpus/nist-sp-800-88r1.pdf` | file with no text lines |  |

</details>

---

## 3. Phase 0.5: closing the ways around the firewall

**Branch:** `phase-0.5-firewall-fixes`. **Commit:** `7912d27`.

### What used to happen

Sovereign has its own outbound firewall: if any part of the server tries to reach the internet, it is refused. The old version did this by **replacing three Python functions** with its own:

[`backend/egress.py`, lines 145 to 150](https://github.com/dhruvpurohitvit/sovereign-ai/blob/1ae9e04c6156cb7788dd7745d4c58e4dbd7d2830/backend/egress.py#L145-L150):

```python
_originals["connect"] = socket.socket.connect
_originals["connect_ex"] = socket.socket.connect_ex
_originals["getaddrinfo"] = socket.getaddrinfo
socket.socket.connect = _guarded_connect
socket.socket.connect_ex = _guarded_connect_ex
socket.getaddrinfo = _guarded_getaddrinfo
```

That is like locking the front door only. Code that used another function was not checked. We tested the other doors:

| Way out | Before | Now |
|---|---|---|
| Normal connection | Refused | Refused and logged |
| asyncio on Windows | **Got out, not logged** | Refused and logged |
| Any connection under `uvloop` (a faster event loop, picked by default on Linux) | **Got out, not logged** | The server refuses to start on it |
| UDP messages | **Got out, not logged** | Refused and logged |
| Name lookups with `gethostbyname` | **Got out, not logged** | Refused and logged |
| Starting another program | **Allowed** | Refused, unless it goes through Sovereign's own launcher |
| The connection used to download a model | **Stayed open afterwards** | Closed with the download window |

Three more problems: the list of blocked attempts was lost at every restart, the `/privacy` page could be read without signing in, and a sandbox that ran out of time kept running in the background.

### What happens now

Python can report network calls itself, before they happen. This is called an **audit hook**. It works below the functions, so using another function does not help:

[`backend/egress.py`, lines 215 to 236](https://github.com/dhruvpurohitvit/sovereign-ai/blob/7912d27d89af83222c1994190a822e6396913722/backend/egress.py#L215-L236):

```python
_CHECKS = {
    "socket.connect": _check_address,  # also connect_ex
    "socket.sendto": _check_address,
    "socket.sendmsg": _check_address,
    "socket.getaddrinfo": _check_lookup,
    "socket.gethostbyname": _check_lookup,  # also gethostbyname_ex
    "socket.gethostbyaddr": _check_lookup,
    "socket.getnameinfo": _check_lookup,
    "subprocess.Popen": _check_process,
    "os.system": _check_process,
    "os.exec": _check_process,
    "os.posix_spawn": _check_process,
    "os.spawn": lambda mode, path, *_: _check_process(path),
    "os.startfile": _check_process,
    "_winapi.CreateProcess": _check_process,  # multiprocessing on Windows
}


def _audit_hook(event, args) -> None:
    check = _CHECKS.get(event)
    if check and _installed:
        check(*args)
```

Two things are not reported by Python (asyncio on Windows, and multiprocessing on Linux), so those are guarded one by one.

The only exception is a model download by the owner. It opens a **window** that closes by itself after 60 seconds at most, and both the opening and what goes through it are written down:

[`backend/egress.py`, lines 327 to 339](https://github.com/dhruvpurohitvit/sovereign-ai/blob/7912d27d89af83222c1994190a822e6396913722/backend/egress.py#L327-L339):

```python
def allowed(reason: str, seconds: float = 60):
    """
    Let the current thread open connections to the internet (owner actions only).
    It ends with the block or after `seconds`, whichever comes first. A transfer
    that is already running may finish.
    """
    previous = getattr(_local, "window", (None, 0.0))
    _record("window opened", "internet", reason)
    _local.window = (reason, time.monotonic() + seconds)
    try:
        yield
    finally:
        _local.window = previous
```

Every refusal is saved with time, process, destination and reason in `storage/egress.jsonl` and is still there after a restart.

### What it still cannot do

This firewall guards the Python server only. A compiled library that opens its own connection is not seen, and neither is another program such as Ollama. That is why Phase 0.6 exists. Addresses on your own private network are also still allowed.

### Where

**13 files, +610 / -114 lines**, of which tests: +288 / -0.

<details>
<summary>All 13 files</summary>

| File | Added | Removed |
|---|---|---|
| `tests/test_firewall.py` | +288 | -0 |
| `backend/egress.py` | +205 | -55 |
| `docs/THREAT_MODEL.md` | +31 | -29 |
| `backend/tools/docker_sandbox.py` | +35 | -6 |
| `backend/api.py` | +15 | -7 |
| `docs/ROADMAP.md` | +15 | -4 |
| `backend/hf_hub.py` | +6 | -3 |
| `README.md` | +4 | -3 |
| `.github/workflows/tests.yml` | +5 | -1 |
| `evals/run.py` | +2 | -3 |
| `sovereign.py` | +2 | -1 |
| `backend/serve.py` | +1 | -1 |
| `requirements.txt` | +1 | -1 |

</details>

---

## 4. Phase 0.6: cutting Ollama off from the internet on Windows

**Branch:** `phase-0.6-isolate-ollama`. **Commit:** `a6af379`.

### What used to happen

Ollama is a separate program, and it is the one that sees every chat. Sovereign's own firewall cannot look into it. We watched the Ollama desktop app and found it **holding a connection to GitHub while it did nothing**. Its log shows an update check every hour. We have no sign that it sent any chat text, but nothing would have stopped it.

### What happens now

1. Sovereign makes its **own private copy** of Ollama, on its own port (11500). The Ollama you use for other things is not touched.
2. Windows asks the administrator **once** to approve a firewall rule that blocks that copy.
3. **Before every start**, Sovereign reads the rules back and lets the copy try to reach the internet. Only if that is refused, it starts:

[`backend/ollama_guard.py`, lines 181 to 194](https://github.com/dhruvpurohitvit/sovereign-ai/blob/a6af37944f731889af7da8324f89ed30c66da5dc/backend/ollama_guard.py#L181-L194):

```python
def problem() -> str | None:
    """Why the private Ollama may not start, or None when it is really cut off."""
    if not PROGRAM.exists():
        return "Sovereign's private copy of Ollama is missing"
    if not _firewall_is_on():
        return "Windows Firewall is turned off"
    missing = unblocked_programs()
    if missing:
        return "no Windows Firewall rule blocks " + ", ".join(exe.name for exe in missing)
    said = _probe(PROGRAM).lower()
    # "forbidden": the firewall refused it. "unreachable": this computer is offline, and the rules are in place.
    if "forbidden by its access permissions" in said or "unreachable" in said:
        return None
    return "a test connection to the internet was not refused, although the firewall rules exist"
```

4. Downloading a model uses a second, temporary Ollama that is stopped afterwards. The one that sees your chats never goes online.

The idea behind it: do not believe that a rule works because it exists. Test it every time.

### What it still cannot do

Name lookups still work, because Windows makes them for every program. Linux and macOS are not covered by this.

### Where

**11 files, +489 / -73 lines**, of which tests: +139 / -1.

<details>
<summary>All 11 files</summary>

| File | Added | Removed |
|---|---|---|
| `backend/ollama_guard.py` | +248 | -0 |
| `tests/test_ollama_guard.py` | +136 | -0 |
| `sovereign.py` | +48 | -49 |
| `docs/THREAT_MODEL.md` | +15 | -7 |
| `docs/ROADMAP.md` | +14 | -1 |
| `backend/api.py` | +7 | -5 |
| `backend/egress.py` | +9 | -3 |
| `README.md` | +4 | -3 |
| `backend/setup_models.py` | +2 | -3 |
| `backend/model_config.py` | +3 | -1 |
| `tests/test_launcher.py` | +3 | -1 |

</details>

---

## 5. Phase 1: splitting the two giant files

**Branch:** `phase-1-clean-room-refactor`.

### What used to happen

`backend/agent.py` had 1,882 lines. Recognising what the user wants, calling the model, running code, making files and saving chats were all in one class. `App.jsx` had 1,424 lines with almost every screen. A small change in one place could break something far away. Much of the old agent also came from the first team version, and the goal was to have code that Dhruv can explain line by line.

### What happens now

| New file in `backend/agent/` | Lines | Its one job |
|---|---|---|
| `state.py` | 41 | What the steps hand to each other |
| `intent.py` | 102 | What does the user want? Decided by tables of phrases |
| `generation.py` | 197 | Choose a model and ask it |
| `execution.py` | 89 | Run code, and let the model fix errors |
| `artifacts.py` | 122 | Make Word, PowerPoint and CSV files |
| `persistence.py` | 25 | Save the exchange in the chat |
| `graph.py` | 95 | The order of the steps |
| `__init__.py` | 27 | Puts them together as `SovereignAgent` |

Together that is **698 lines instead of 1,882**, for the same behaviour. `App.jsx` went from 1,424 to 230 lines, and each screen now has its own file.

The order of the steps used to be spread over about 130 lines. Now it can be read at a glance:

[`backend/agent/graph.py`, lines 42 to 57](https://github.com/dhruvpurohitvit/sovereign-ai/blob/5c2687fbaf14a9207b221b782d223fd7603508d6/backend/agent/graph.py#L42-L57):

```python
def _build_graph(self):
    graph = self._correction_steps()
    graph.add_node("rag", self.rag_node)
    graph.add_node("router", self.router_node)
    graph.add_node("artifact", self.artifact_node)
    graph.add_node("llm", self.llm_node)
    graph.add_node("no_execution", self.no_execution_node)
    graph.add_edge(START, "rag")
    graph.add_edge("rag", "router")
    graph.add_conditional_edges(
        "router", self.should_generate_artifact, {"artifact": "artifact", "normal": "llm"})
    graph.add_edge("artifact", "persist")
    graph.add_conditional_edges(
        "llm", self.should_execute_code, {"execute": "sandbox", "skip": "no_execution"})
    graph.add_edge("no_execution", "persist")
    return graph.compile()
```

`SovereignAgent` still has the same name and is used in the same way, so the rest of the program did not have to change.

### How we know that it still behaves the same

1. **Tests first.** Before we rewrote anything, we wrote tests that describe what the old code does.
2. **Old and new side by side.** Both got more than 900,000 generated inputs, and gave the same results.
3. **The Phase 0 questions again.** Search results were identical (77.5%).

**Known bugs were kept on purpose**, about 50 of them. They are marked with `known bug` in the code and in the tests. If you change the structure and the behaviour at the same time, you cannot tell which one broke something. The wording of the prompts for making files is the one deliberate difference.

**An honest note:** "clean-room" means that new code is written from tests and descriptions, not from the old code. That was not perfect here. One writer saw parts of the old patterns in test inputs, and some fixes were made with the old code next to the new.

The security fix from section 1 is part of this phase too.

### Where

**51 files, +4,288 / -3,270 lines**, of which tests: +1,766 / -51.

<details>
<summary>All 51 files</summary>

| File | Added | Removed |
|---|---|---|
| `backend/agent.py` | +0 | -1,882 |
| `frontend-react/src/App.jsx` | +80 | -1,274 |
| `tests/test_agent_generation.py` | +460 | -0 |
| `tests/test_agent_rules.py` | +420 | -0 |
| `tests/test_agent_flow.py` | +405 | -0 |
| `tests/test_agent_artifacts.py` | +294 | -0 |
| `backend/agent/generation.py` | +197 | -0 |
| `backend/contracts.py` | +176 | -0 |
| `frontend-react/src/features/chat/ChatView.jsx` | +159 | -0 |
| `backend/agent/artifacts.py` | +122 | -0 |
| `frontend-react/src/features/models/ModelHub.jsx` | +110 | -0 |
| `backend/agent/intent.py` | +102 | -0 |
| `frontend-react/src/features/chat/useJobFollow.js` | +99 | -0 |
| `backend/agent/graph.py` | +95 | -0 |
| `backend/agent/execution.py` | +89 | -0 |
| `frontend-react/src/features/chat/Composer.jsx` | +86 | -0 |
| `frontend-react/src/features/devices/PairCard.jsx` | +85 | -0 |
| `frontend-react/src/features/settings/SettingsPage.jsx` | +85 | -0 |
| `frontend-react/src/features/chat/MessageList.jsx` | +84 | -0 |
| `frontend-react/src/features/models/HubSearch.jsx` | +84 | -0 |
| `frontend-react/src/features/devices/DevicesPage.jsx` | +81 | -0 |
| `backend/router.py` | +32 | -42 |
| `tests/test_agent_same_as_before.py` | +72 | -0 |
| `tests/test_session_ids.py` | +71 | -0 |
| `frontend-react/src/features/chat/ChatSidebar.jsx` | +69 | -0 |
| `frontend-react/src/features/status/Status.jsx` | +69 | -0 |
| `frontend-react/src/features/auth/LoginPage.jsx` | +64 | -0 |
| `frontend-react/src/features/projects/Projects.jsx` | +63 | -0 |
| `frontend-react/src/features/auth/SignupPage.jsx` | +61 | -0 |
| `frontend-react/src/features/settings/PreferenceSections.jsx` | +59 | -0 |
| `test_router.py` | +0 | -51 |
| `docs/CONTRACTS.md` | +44 | -0 |
| `tests/test_agent_rules_more.py` | +44 | -0 |
| `backend/agent/state.py` | +41 | -0 |
| `frontend-react/src/features/auth/WelcomePage.jsx` | +35 | -0 |
| `frontend-react/src/features/settings/PasswordForm.jsx` | +34 | -0 |
| `frontend-react/src/features/status/PrivacyBadge.jsx` | +34 | -0 |
| `backend/agent/__init__.py` | +27 | -0 |
| `docs/HANDOFF.md` | +26 | -0 |
| `backend/agent/persistence.py` | +25 | -0 |
| `frontend-react/src/features/chat/ArtifactList.jsx` | +24 | -0 |
| `backend/api.py` | +10 | -9 |
| `backend/workspace.py` | +19 | -0 |
| `frontend-react/src/features/auth/AuthCard.jsx` | +17 | -0 |
| `frontend-react/src/features/status/SentryBadge.jsx` | +17 | -0 |
| `README.md` | +3 | -3 |
| `backend/auth.py` | +3 | -3 |
| `docs/ROADMAP.md` | +3 | -3 |
| `frontend-react/src/components/ErrorNotice.jsx` | +6 | -0 |
| `.gitignore` | +2 | -2 |
| `docs/THREAT_MODEL.md` | +1 | -1 |

</details>

---

## 6. Phase 2: models that fit the computer, and are checked

**Branch:** `phase-2-hardware-aware-models`.

### What used to happen

- The model was chosen from the memory of an **NVIDIA** card only. AMD and Intel cards counted as "no card".
- A downloaded model was **not checked**. A damaged or changed file could be loaded.
- One test failed on every computer with a large graphics card.

### What happens now

**The hardware is really looked at.** `backend/hardware.py` reads the graphics card (NVIDIA, AMD, Intel), memory, processor and free disk space. What cannot be read is reported as unknown, never guessed.

**Three simple choices** in the Model hub: *Fast*, *Balanced* and *Smartest*. Each shows whether it fits, its size and its licence. A speed is shown only if it was measured on that computer. The default models have an Apache-2.0 or MIT licence.

**Every model is checked.** Each file has a checksum, a kind of fingerprint. After a download we calculate it again. If it does not match, the model is removed and not used. If the files cannot be read, the model is not used either:

[`backend/setup_models.py`, lines 80 to 96](https://github.com/dhruvpurohitvit/sovereign-ai/blob/d10f828aab2e5d5b141e10044d097b9c4851ddae/backend/setup_models.py#L80-L96):

```python
def check_pull(tag: str) -> tuple[bool, str]:
    """(may be used, what was found) for a model that was just pulled. A damaged one is removed."""
    if not ollama_guard.is_this_computer(model_config.OLLAMA_URL):
        return True, f"{tag} is on another computer, so its files were not checked."
    try:
        damaged = damaged_files(tag)
    except (OSError, ValueError) as error:
        model_config.set_verified(tag, False)
        advice = (" If Ollama was installed just now, sign out and in once, so that you may read its folder."
                  if isinstance(error, PermissionError) else "")
        return False, f"The files of {tag} could not be checked, so it is not used: {error}.{advice}"
    model_config.set_verified(tag, not damaged)
    if not damaged:
        return True, f"{tag}: every file matches its checksum."
    end = ("It was removed; download it again." if _remove(tag) else
           f"It could not be removed and will not be used. Remove it with `ollama rm {tag}`.")
    return False, f"{tag} is damaged: {len(damaged)} file(s) do not match their checksum. {end}"
```

This way of thinking is called **fail closed**: when in doubt, the answer is no.

**A benchmark** (`python -m backend.benchmark`) measures speed on the computer itself. It throws a result away when other programs were using the graphics card, because such a number would be wrong.

### What is not done

The benchmark is written and tested with a stand-in model, but the real speeds are **not measured yet**. The code for AMD, Intel and Linux cards was tested with simulated hardware only.

### Where

**25 files, +3,209 / -189 lines**, of which tests: +1,355 / -0.

<details>
<summary>All 25 files</summary>

| File | Added | Removed |
|---|---|---|
| `backend/benchmark.py` | +455 | -0 |
| `backend/hardware.py` | +372 | -0 |
| `tests/test_downloads.py` | +343 | -0 |
| `backend/hf_hub.py` | +210 | -115 |
| `backend/model_config.py` | +249 | -18 |
| `tests/test_hardware.py` | +249 | -0 |
| `backend/inference/ollama.py` | +202 | -0 |
| `tests/test_ollama_backend.py` | +198 | -0 |
| `tests/test_benchmark.py` | +177 | -0 |
| `tests/test_presets.py` | +142 | -0 |
| `backend/inference/fake.py` | +121 | -0 |
| `tests/test_fake_backend.py` | +112 | -0 |
| `backend/setup_models.py` | +103 | -4 |
| `tests/test_model_routes.py` | +82 | -0 |
| `frontend-react/src/features/models/ModelHub.jsx` | +50 | -20 |
| `backend/api.py` | +31 | -11 |
| `sovereign.py` | +29 | -11 |
| `tests/test_launcher.py` | +36 | -0 |
| `backend/benchmark_tasks.json` | +25 | -0 |
| `conftest.py` | +14 | -0 |
| `frontend-react/src/api.js` | +4 | -8 |
| `.github/workflows/tests.yml` | +1 | -1 |
| `README.md` | +1 | -1 |
| `tests/test_pairing_and_models.py` | +2 | -0 |
| `backend/inference/__init__.py` | +1 | -0 |

</details>

---

## 7. Phase 3: better search, permissions, audit log, isolated programs and agents

**Branch:** `phase-3-concurrent-agents`. The biggest phase, with five parts.

> **What is in use and what is not:** the new document search and the audit log are already used by the app. The agents, the scheduler, the tool permissions and the isolation are finished and tested, but **not yet connected to the chat screen**.

### 7a. Document search

**Before.** A document was cut every 800 characters, wherever that fell. Then the passages were compared with the question **by meaning only**. Meaning is good for similar ideas, but bad for exact names and numbers:

[`backend/rag_engine.py`, lines 312 to 320](https://github.com/dhruvpurohitvit/sovereign-ai/blob/1ae9e04c6156cb7788dd7745d4c58e4dbd7d2830/backend/rag_engine.py#L312-L320):

```python
results = self.collection.query(
    query_embeddings=[
        query_embedding
    ],
    n_results=min(
        top_k,
        collection_count
    ),
    where={"owner": owner},
```

**Now** two searches work together: one by meaning, one by words (a method called BM25). Their scores are added:

[`backend/rag_engine.py`, lines 180 to 186](https://github.com/dhruvpurohitvit/sovereign-ai/blob/7e5a53e15245938f08b081ec670a29166c46d945/backend/rag_engine.py#L180-L186):

```python
vectors = np.asarray(rows["embeddings"])
lengths = np.linalg.norm(vectors, axis=1) * np.linalg.norm(question)
meaning = vectors @ question / np.maximum(lengths, 1e-12)
hits = [SearchHit(text=text, source=meta.get("file_name", "Unknown"), page=meta.get("page") or None,
                  section=meta.get("section", ""), score=float(similar) + words.get(i, 0.0))
        for i, text, meta, similar in zip(rows["ids"], rows["documents"], rows["metadatas"], meaning)]
return sorted(hits, key=lambda hit: (-hit.score, hit.source, hit.text))[:top_k]
```

Documents are now cut at section titles and at the end of sentences, and each passage remembers its page. The owner filter is part of both searches.

| 40 test questions | Before | Now |
|---|---|---|
| Right passage in first place | 45.0% | **82.5%** |
| Right passage in the first three | 77.5% | **87.5%** |

**An honest note:** the test questions use words from the documents, which helps the search by words. We also asked the same 40 questions in completely different words. There it made no real difference: 35.0% before and 32.5% now for the first three. A better language model for the search would be the next step. Also, cutting at section titles did not improve these numbers by itself. We kept it because it gives page and section.

### 7b. Tool permissions

An agent can use tools, such as reading a file. A model can be tricked by a text it reads, so **a model never decides what it may do**. Plain code does. There are five permissions: read, write, execute, desktop and network. Nothing is granted at the start.

[`backend/policy.py`, lines 38 to 54](https://github.com/dhruvpurohitvit/sovereign-ai/blob/7e5a53e15245938f08b081ec670a29166c46d945/backend/policy.py#L38-L54):

```python
def tool_allowed(spec: ToolSpec, context: ToolContext, granted: frozenset[Capability]) -> Decision:
    """Every capability the tool declares must be granted, and none may be ruled out by the profile or web content."""
    needed = spec.capabilities
    if not needed:  # nothing to grant would mean allowed for everyone
        return Decision(False, "The tool does not declare what it needs access to.")
    # Capability is an Enum: the plain string "network" is not found in a set of members, so it would slip past below.
    if not all(isinstance(capability, Capability) for capability in needed):
        return Decision(False, "The tool declares a capability that is not known.")

    if context.profile != Profile.PERSONAL and needed & _NEVER_CONFIDENTIAL:
        return Decision(False, f"The Confidential profile never allows {_words(*needed & _NEVER_CONFIDENTIAL)} access.")
    if context.web_content_present and needed & _NEVER_WITH_WEB:
        return Decision(False, f"This conversation contains web content, so {_words(*needed & _NEVER_WITH_WEB)} "
                               "access is off.")
    if needed - granted:
        return Decision(False, f"You have not granted {_words(*needed - granted)} access to this tool.")
    return Decision(True, "Everything the tool needs is granted.")
```

Every call goes through one door, `Registry.call`, always in the same order:

1. Do the arguments fit the description of the tool?
2. Has this user granted the permission, and is it still valid?
3. Is it allowed in this profile, and is there text from the web in the conversation?
4. Is it written in the audit log?
5. Only then does the tool run.

If any step fails, the tool does not run. Permissions are read again for every call, so taking one back works at once.

Text from documents and tools is also kept out of the instructions. It is put in a separate message between random markers, and marked as information (`backend/context.py`). This is used by the new agents. **The old chat still puts document text into its instructions**, which is a known gap.

### 7c. The audit log

**Before,** blocked connections were written to a simple file that anyone with access could change unnoticed.

**Now** each entry contains the fingerprint of the entry before it, like links in a chain (`backend/audit.py`). Change, remove or swap one, and the chain no longer fits. We tried exactly that, and each change was noticed. Prompts, document text and passwords are never written into it.

**The limit:** someone with full access to the folder could calculate the whole chain again. Only a copy of the last fingerprint kept somewhere else would show that.

### 7d. Starting other programs without a network

Outside tools and coding agents are separate programs, so Sovereign's own firewall cannot see them. `backend/isolation.py` starts them in a closed box made by the operating system: an AppContainer on Windows, namespaces on Linux. Before each start, a small test program tries to get out of the same kind of box. If it reaches anything, nothing is started. macOS has nothing that works without an administrator, so there it refuses to start such programs.

### 7e. Several agents, one model

An agent is not a second AI. It is a **record**: a role, the tools it may use, and its limits. For example:

[`backend/agents.py`, lines 50 to 53](https://github.com/dhruvpurohitvit/sovereign-ai/blob/7e5a53e15245938f08b081ec670a29166c46d945/backend/agents.py#L50-L53):

```python
"Code",
"You write short Python programs and run them in the sandbox. Report what the program really printed.",
("run_python", "read_file", "find_files"),
max_seconds=120.0,
```

There are six: Router, Document, Code, Data, File and Verifier. They all share one loaded model through a scheduler with a limited waiting line (`backend/scheduler.py`). A waiting agent is only an entry in that line, so it is designed to need no memory on the graphics card.

**Not measured yet:** how many agents run well at the same time, and whether several agents answer better than one. If they do not, they will not be switched on.

### 7f. Five problems found in the review

After Phase 3 was written, we attacked it ourselves. Most attacks failed. These five problems were real and are fixed in commit [`7e5a53e`](https://github.com/dhruvpurohitvit/sovereign-ai/commit/7e5a53e):

**1. Permissions of a deleted user stayed.** If someone new took the same name later, they would have got the old user's tool permissions. Now they are deleted with the account (`backend/sharing.py`):

[`backend/sharing.py`, lines 420 to 426](https://github.com/dhruvpurohitvit/sovereign-ai/blob/7e5a53e15245938f08b081ec670a29166c46d945/backend/sharing.py#L420-L426):

```python
# Permissions too: someone who later takes the same name must not inherit them.
for table, column in (("jobs", "user_id"), ("tool_grants", "actor")):
    try:
        connection.execute(f"DELETE FROM {table} WHERE {column} = ?", (username,))
    except sqlite3.OperationalError as error:
        if "no such table" not in str(error):
            raise
```

**2. Sovereign's own folder could be shared with an outside tool.** That folder holds the accounts and the audit log. Now it is refused (`backend/isolation.py`):

[`backend/isolation.py`, lines 119 to 120](https://github.com/dhruvpurohitvit/sovereign-ai/blob/7e5a53e15245938f08b081ec670a29166c46d945/backend/isolation.py#L119-L120):

```python
if audit.path().parent.resolve().is_relative_to(real):
    raise IsolationError(f"{spec.name} was not started: {folder!r} holds Sovereign's accounts and audit log")
```

**3. "Unicode" text files from Windows became unreadable.** Notepad can save in a format called UTF-16, but every file was read as UTF-8. **4. Letters like "ü" disappeared** from older Windows files, because unknown characters were skipped. Both are fixed in one small function (`backend/rag_engine.py`):

[`backend/rag_engine.py`, lines 47 to 51](https://github.com/dhruvpurohitvit/sovereign-ai/blob/7e5a53e15245938f08b081ec670a29166c46d945/backend/rag_engine.py#L47-L51):

```python
def _decode(data: bytes) -> str:
    """UTF-8, or what Windows programs write: UTF-16 with its mark at the start, or single bytes of cp1252."""
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", "ignore")
    return data.decode("utf-8-sig", "sovereign.cp1252")
```

**5. Hindi words were mixed up.** The word search dropped vowel signs, so पानी (water) and पीना (to drink) looked the same. Now the signs belong to the word (`backend/retrieval/lexical.py`):

[`backend/retrieval/lexical.py`, lines 25 to 27](https://github.com/dhruvpurohitvit/sovereign-ai/blob/7e5a53e15245938f08b081ec670a29166c46d945/backend/retrieval/lexical.py#L25-L27):

```python
# M*: vowel signs belong to the word. Without them, Hindi words fall apart into single letters.
self._db.execute("CREATE VIRTUAL TABLE passages USING fts5(id UNINDEXED, body, "
                 "tokenize=\"porter unicode61 categories 'L* N* Co M*'\")")
```

We ran the new tests on the old code as well: 7 of the 9 failed there, as they should. The other 2 check cases that already worked. The search results in English stayed exactly the same.

### Where

**30 files, +6,292 / -455 lines**, of which tests: +2,910 / -9.

<details>
<summary>All 30 files</summary>

| File | Added | Removed |
|---|---|---|
| `backend/isolation.py` | +618 | -0 |
| `backend/rag_engine.py` | +204 | -389 |
| `evals/multi.py` | +536 | -0 |
| `backend/audit.py` | +394 | -0 |
| `backend/agents.py` | +375 | -0 |
| `evals/tool_tasks_multi.json` | +366 | -0 |
| `tests/test_scheduler.py` | +364 | -0 |
| `tests/test_isolation.py` | +359 | -0 |
| `tests/test_agents.py` | +354 | -0 |
| `tests/test_registry.py` | +353 | -0 |
| `tests/test_agents_integration.py` | +334 | -0 |
| `tests/test_retrieval.py` | +333 | -0 |
| `tests/test_audit.py` | +286 | -0 |
| `backend/tools/registry.py` | +252 | -0 |
| `tests/test_evals_multi.py` | +196 | -0 |
| `backend/scheduler.py` | +182 | -0 |
| `backend/egress.py` | +101 | -50 |
| `backend/retrieval/chunking.py` | +140 | -0 |
| `tests/test_firewall.py` | +111 | -8 |
| `tests/test_policy.py` | +114 | -0 |
| `tests/test_context.py` | +92 | -0 |
| `backend/context.py` | +88 | -0 |
| `backend/policy.py` | +58 | -0 |
| `backend/retrieval/lexical.py` | +54 | -0 |
| `tests/test_sharing.py` | +12 | -0 |
| `backend/sharing.py` | +7 | -4 |
| `docs/THREAT_MODEL.md` | +3 | -2 |
| `backend/inference/fake.py` | +3 | -1 |
| `tests/test_evals.py` | +2 | -1 |
| `requirements.txt` | +1 | -0 |

</details>

---

## 8. Phase 4: running code safely (in progress)

**Branch:** `phase-4-sandboxed-python`.

### 8a. The Docker sandbox

**Before,** generated code had no network, and memory, processor and the number of processes were limited. That was good. But it ran as **root** (the administrator inside the container), could change the container's system files, and could print without end.

**Now** it runs as a user without rights, on a read-only system, and its output is cut at 200,000 bytes. The exact images are pinned by fingerprint, so a changed image does not run:

[`backend/tools/docker_sandbox.py`, lines 81 to 94](https://github.com/dhruvpurohitvit/sovereign-ai/blob/c0626e9e8c9e090a7cc128e1bef69659ccbfc593/backend/tools/docker_sandbox.py#L81-L94):

```python
"docker", "run", "--rm", "--name", name,
"--pull", "never",  # the server never downloads an image by itself
"--network", "none",
"--user", "65534:65534",
"--cap-drop", "ALL",
"--security-opt", "no-new-privileges",
"--read-only",
"--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777",
*build_folder,
"--shm-size", "16m",
"--memory", f"{MEMORY_LIMIT_MB}m",
"--memory-swap", f"{MEMORY_LIMIT_MB}m",  # the same number means no swap on top
"--cpus", "1",
"--pids-limit", str(PROCESS_LIMIT),
```

### 8b. Python in the browser

Docker is a big program that many people do not have. So Python can now also run **inside the browser**, with Pyodide (a version of Python made for browsers, licence MPL-2.0).

It runs in a hidden frame that may not open any connection, not even to Sovereign itself. If the code takes too long, uses too much memory or tries to connect, it is stopped, and Python stays blocked until the user approves again. All 48 checks of our attack page passed in a Chrome-based browser. Firefox, Safari and phones are not tested yet.

**The button in the chat is still being built**, so users cannot use this yet.

### 8c. Questions about CSV files

`backend/tools/data_query.py` copies a CSV file into a small database, so that the model can ask questions with SQL. It may only read: one question at a time, at most 3 seconds and 100 rows. Everything that is not on a short list of allowed actions is refused.

An independent review found no important security hole, but **three cases where it gave a wrong answer without a warning**. They are fixed on their own branch, with tests, and will be merged into Phase 4:

1. Numbers written like `1,200.50` or `$100` were added up wrongly.
2. A file that starts with a tab had its columns shifted.
3. A missing closing quote joined several rows into one.

### Where

**13 files, +2,249 / -522 lines**, of which tests: +1,245 / -0.

<details>
<summary>All 13 files</summary>

| File | Added | Removed |
|---|---|---|
| `backend/tools/docker_sandbox.py` | +215 | -521 |
| `backend/tools/data_query.py` | +480 | -0 |
| `tests/test_data_query.py` | +473 | -0 |
| `tests/sandbox_attacks/test_attacks.py` | +279 | -0 |
| `tests/test_docker_sandbox.py` | +220 | -0 |
| `frontend-react/public/sandbox.html` | +151 | -0 |
| `tests/browser_sandbox/attack.html` | +150 | -0 |
| `frontend-react/src/sandbox/index.js` | +148 | -0 |
| `tests/browser_sandbox/server.py` | +75 | -0 |
| `tests/browser_sandbox/test_sandbox_files.py` | +37 | -0 |
| `tests/browser_sandbox/README.md` | +11 | -0 |
| `frontend-react/src/sandbox/manifest.js` | +9 | -0 |
| `backend/tools/sandbox.py` | +1 | -1 |

</details>

---

## 9. Phases 5 to 8 (in progress)

These parts are being written now. The first versions of three of them are on their own branches. None is connected to the app yet.

| Phase | What it will do | State |
|---|---|---|
| 5: web search | Off by default and not available in the Confidential profile. You see the exact search text and approve it before it leaves. Private data in it is blocked where it can be recognised | First version on `node/broker` (`backend/websearch/`) |
| 6: coding agent | `sovereign code <folder>`: may only read at first. Every change and every command needs your approval | Started |
| 7: outside tools | Connects tools through a standard called MCP, always in the closed box from 7d. An emergency stop | First version on `node/mcp` (`backend/mcp/`) |
| 7: voice and desktop | Speech without the internet, control of chosen windows | Not started |
| 8: for organisations | Roles, automatic deletion of old data, encrypted backup, a page that proves what was blocked | Database, deletion and roles on `node/store` |

---

# How everything was tested

- **Automatic tests.** The suite had 80 tests at the start. On Phase 3 it has 1,288 passing on the developer's laptop, and 3 are skipped there.
- **Two systems.** GitHub runs the tests on clean Windows and Linux machines for every branch. The latest runs of Phase 3 and Phase 4 passed.
- **Attacks.** For the firewall, the sandbox, the isolation and the audit log we wrote tests that try to break them.
- **The Phase 0 questions** were asked again after Phases 0.5, 0.6 and 1. After Phase 3 only the search was measured again, not the answers.

# What is not finished

| Still open | Why |
|---|---|
| Phases 0 to 4 are not in `main` | They are waiting for review and merge |
| Speeds and number of agents on the graphics card | Needs the laptop with nothing else running |
| Agents, tool permissions and isolation in the chat | Built and tested, not connected yet |
| Document text in the old chat still goes into the model's instructions | Known gap. The new way exists for agents only |
| Linux and macOS: Ollama is not cut off | The firewall rule exists for Windows only |
| Addresses on the private network are still allowed | Planned: only addresses on a list |
| Packages are not pinned to exact versions | Planned |
| Chats and documents are not encrypted on the disk | Part of Phase 8 |
| No project licence | To be decided, together with the former teammates if any of their code stays |

Sovereign does not claim to be "unhackable" or "HIPAA compliant". It can show what was tested and what was blocked.

# Glossary

| Word | Meaning |
|---|---|
| **Agent** | The part that decides the steps to answer a request |
| **Audit log** | A list of security events that shows if someone changed it |
| **Branch** | A separate copy of the code where work happens before it goes into `main` |
| **Checksum** | A fingerprint of a file. If one byte changes, the fingerprint changes |
| **Commit** | One saved change, with a short code such as `3cb48cd` |
| **Docker** | A program that runs other programs in a closed box, called a container |
| **Guest** | A person the owner invited, with their own limited account |
| **MCP** | A standard for connecting tools to an AI |
| **Ollama** | The program that runs AI models on your own computer |
| **RAG** | Search the documents first, then give the found passages to the model |
| **recall@3** | How often the right passage is among the first three |
| **Sandbox** | A closed place where code can run without reaching anything important |
| **Session** | One chat |
| **SQL** | The language for asking questions of a database |
