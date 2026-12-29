# Roadmap

**Goal:** an offline-first, multi-agent assistant for confidential data. One-line install, a model measured to suit the
computer, several agents at once on one shared model, Python without Docker, and an exportable report of every outbound attempt.

| Phase | Result | Status |
|---|---|---|
| 0 | Plan, threat model, evaluation sets, baselines | Done |
| 0.5 | Close the firewall bypasses found in Phase 0 | **Ready for review** |
| 0.6 | Cut Ollama off from the internet on Windows | **Ready for review** |
| 1 | Clean-room refactor, same behaviour | **Ready for review** |
| 2 | Models chosen by measuring the hardware | Code ready for review. Speeds of the presets not measured yet |
| 3 | Lightweight concurrent agents | Built, and an option in the chat ("Use tools"). The runs with 1 to 20 agents and the comparison with llama.cpp are not done |
| 4 | Sandboxed Python without Docker | Built and attacked in a real browser. Ready for review when CI is green |
| 5 | Optional web search | Built, off until a provider and a confinement are chosen. No real search was made |
| 6 | Local coding agent | Our side is built and tested with a stand-in agent. OpenCode does not fit the rules as it is: [CODING_AGENT.md](CODING_AGENT.md). No packet capture |
| 7 | Voice and desktop | Tools page, MCP servers, emergency stop, and desktop control on Windows: one switch, allowed apps only, asks before risky or all actions, and a separate Chrome with an empty profile. Voice on Windows, off by default |
| 8 | Organisation readiness | Audit log, roles, retention, encrypted backup and the Privacy Proof page are built. The offline bundle was tried with stand-in packages only |
| 9 | Basic and Full set-up: Docker and PostgreSQL by button | Built: the Set-up page moves the data to PostgreSQL and back, opens Docker and downloads only the chosen languages. Opening a closed Docker was tested only with a stand-in: [BASIC_AND_FULL.md](BASIC_AND_FULL.md) |

"Built" means that the code and its tests exist. The acceptance criteria below decide when a phase is done. Phases 4 to 8 come
together on the branch `integration`. The documents for readers start at [README.md](README.md).

One branch and one pull request per phase. [HANDOFF.md](HANDOFF.md) says where the work stands.

## Rules for every phase

The seven rules are listed in [THREAT_MODEL.md](THREAT_MODEL.md). Every phase must also:

- pass all tests on clean Windows and Linux machines in CI;
- run the Phase 0 sets again and publish the result next to the baseline;
- publish only numbers that were measured, with the hardware and settings.

**Two profiles**, chosen at setup and shown in the header. *Confidential* (default): no web search, no sharing outside, no
third-party MCP servers, audit log on. *Personal*: the administrator may switch on web search, voice and desktop tools one by one.

## Baseline (Phase 0)

Measured on 28 December 2026 at commit `1ae9e04`: Windows 11, RTX 4060 Laptop (8 GB), Ollama 0.40.16, `qwen3:8b` fully on
the GPU, 8K context, model already loaded. How each number is calculated is in [evals/README.md](../evals/README.md).

**Finding the right passage** (40 answerable questions, 983 chunks from 6 documents)

| recall@1 | recall@3 | recall@5 | recall@10 | MRR | nDCG@10 |
|---|---|---|---|---|---|
| 0.450 | **0.775** | 0.775 | 0.825 | 0.603 | 0.653 |

The app gives the model 3 passages, so recall@3 is the number that matters today.

**Answers** (all 50 questions, asked 3 times)

| Measure | Result | Range over the 3 passes |
|---|---|---|
| Answer contains the expected facts | 77.5% | 77.5% each time |
| The same, when the right passage was found | 96.8% | - |
| Faithfulness, marked by a second local model | 85.8% | 84.6-86.5% |
| Unanswerable questions refused | 96.7% (29 of 30) | 90-100% |
| Answerable questions refused | 6.7% | - |
| Time to first token | p50 0.90 s, p95 1.04 s | p50 0.90-0.90 s |
| Total time | p50 2.4 s, p95 7.5 s | p50 2.4-2.5 s |

**Tool calling** (30 tasks, one call each, temperature 0)

| Model | Fully correct | p50 | p95 |
|---|---|---|---|
| `qwen3:8b` (the app's default here) | 30 of 30 | 0.64 s | 1.58 s |
| `qwen2.5:3b` (comparison) | 27 of 30 | 0.31 s | 0.62 s |

The app has no tool calling yet, so this measures the model with the tools planned for Phase 3.

**Owner isolation:** 100 searches as another user or with no user returned nothing.

### What the baseline shows

1. **Search is the weak point, not the model.** With the right passage the model is right 97% of the time. Better search
   (keyword plus meaning, chunks that follow headings, reranking) should help more than a bigger model.
2. **When search misses, the model often makes something up.** Asked for the PEP 668 marker file, it invented
   `__init__.py` and `.import-marker`. In one pass it claimed that 11 agencies had moved to zero trust, which is in no document.
3. **The model picker misreads ordinary words.** A question containing "container images" went to the vision model, and its first word
   took 6.7-7.2 s instead of 0.9 s. "Paragraph" and "geography" also match, because they contain "graph".
4. **Markdown uploads fail**, although the README lists them: the reader rejects `.md`.
5. **Faithfulness is a rough number.** The second model approved 11 of the 27 factually incomplete or wrong answers. Compare it
   between versions, but do not quote it alone.
6. One existing test, `test_tier_is_picked_from_gpu_memory[None-small]`, fails on any computer with an NVIDIA GPU of 7.5 GB or
   more, because it expects none. The other 91 tests pass.

### After Phase 0.5

One pass of each set on 29 December 2026, same computer and models. Search scores are identical (recall@3 0.775), expected
facts 77.5%, unanswerable refused 9 of 10, faithfulness 86.8%, first token p50 0.80 s and p95 1.31 s, total p50 2.5 s and
p95 7.3 s, tool calls 30 of 30. One pass is less certain than the baseline's three. The slowest first tokens were slower
than before (1.04 s). Docker Desktop was closing during this run, and one pass cannot settle the cause. The 6 blocked attempts in that file were Python running
`cmd /c ver` to read the Windows version, which no longer happens.

### After Phase 0.6

One pass of each set on the isolated Ollama, 29 December 2026: search scores identical, expected facts 80%, unanswerable
refused 10 of 10, faithfulness 86.5%, first token p50 0.72 s and p95 0.82 s, total p50 2.2 s and p95 7.1 s, tool calls
30 of 30. The slower p95 after Phase 0.5 did not come back.

### Document text moved out of the system message

One pass each on 29 December 2026 with `qwen3:8b`, before and after: expected facts 85% and 87.5% (34 and 35 of 40), unanswerable
refused 10 of 10 both times, faithfulness 94.6% and 97.2%. One pass cannot show an improvement, only that nothing got clearly worse.

### Remembered table questions

A person can approve the SQL under a table answer; the Data agent then gets the closest approved questions as examples.
Measured on 29 December 2026 with `qwen3:8b` through the whole app, one pass each: 3 of 7 right without examples and 6 of 7 with
them, on the questions the wording was chosen with; 6 of 7 and 7 of 7 on seven new ones. No example was applied where it did not
belong. The case it still gets wrong: "active customers in Pune", where the column holds the value `A`.

## Phases and acceptance criteria

### Phase 0.5: firewall fixes
- The asyncio, UDP and `gethostbyname` bypasses are refused and logged, with a test for each on Windows and Linux.
- Every refusal is saved with time, process, destination and reason, and survives a restart.
- The model-download window closes by itself and its opening is recorded.
- `GET /privacy` needs a sign-in. A container that times out is really stopped.
- Added during the work: uvloop on Linux is refused, unapproved child processes do not start, and no connection to the Model
  hub is kept after its window closes.
- **Not covered:** compiled libraries and approved programs (Docker, Ollama). They need decision 3 below.

### Phase 0.6: isolate Ollama on Windows
- Sovereign's Ollama is a private copy with one block rule per program, approved by the administrator once.
- It does not start when a rule is missing or narrowed, Windows Firewall is off, or a test connection gets out (tested).
- Chat and Model hub downloads work, and the user's own Ollama is unchanged.
- **Not covered:** name lookups, Linux and macOS, Docker.

### Phase 1: clean-room refactor
- `backend/agent/` has `state`, `intent`, `artifacts`, `generation`, `execution`, `persistence` and `graph` modules, and
  `from backend.agent import SovereignAgent` works as before.
- Tests that describe today's behaviour are written **first** and pass on both the old and the new code. Known bugs are
  kept and listed, not silently fixed.
- New code is written from those tests, not copied. `App.jsx` is split by feature.
- The root `test_*.py` scripts are removed once their checks exist in `tests/`.
- Evaluation results stay within the spread of the baseline's three passes.

Files that still mostly match the first version (share of lines last changed before 10 September 2026, by `git blame`):

| Share | Files |
|---|---|
| All | `tools/docker_sandbox.py`, `network_sentry.py`, `tools/doc_generator.py`, `logger.py`, `main.py`, `Dockerfile.tools`, `CHANGELOG.md`, `download_model.py`, `dockerrequirement.txt`, `test_sandbox.py`, `test_vision.py`, `test_step2.py` |
| 85-98% | `test_step3.py`, `test_phase4.py`, `agent.py`, `db.py`, `requirements.txt`, `rag_engine.py`, `test_router.py`, `hf_hub.py` |
| 58-80% | `router.py`, `model_manager.py` |

Phase 1 as written replaces only `agent.py`. The others need a decision (below). `main.py`, `Dockerfile.tools`,
`dockerrequirement.txt` and `CHANGELOG.md` look unused and could simply be deleted.

### Phase 2: hardware-aware models
- `hardware.py` reports GPU vendor, VRAM, RAM, CPU, free disk and disk speed, and works with no GPU.
- `benchmark.py` measures prompt speed, tokens per second, time to first token, peak memory and tool accuracy per model.
- Fast, Balanced and Smartest presets show fit, measured or clearly labelled estimated speed, size and licence before a download.
- A download with a wrong checksum is deleted and never loaded.

### Phase 3: concurrent agents
- One loaded model serves every agent. Idle agents use no GPU memory (measured).
- Results published for 1, 2, 4, 6, 8, 12 and 20 agents: throughput, latency, memory, accuracy; llama.cpp compared with Ollama.
- Every tool call passes a schema check, and a denied permission cannot be overridden by the model (tested).
- Several agents ship as an option only if they beat one agent on the Phase 0 sets.

### Phase 4: sandboxed Python
- Python runs with Docker absent, only in the browser, in a worker inside a sandboxed iframe with an opaque origin.
- The attack suite (escape, bombs, SQL injection, path traversal, request forgery, injection, tool poisoning) passes in CI.
- Any violation kills the worker, is logged, and blocks a retry until the user approves.

### Phase 5: web search
- Absent in Confidential. In Personal: off by default, switches itself off, and shows a visible indicator.
- No query leaves without the user seeing its exact text. The broker refuses private addresses, also after a redirect.
- Write, execute and desktop tools are refused while web text is in context (tested).
- **Off until two decisions are made:** the search provider, and how the operating system confines the process that fetches
  pages (threat 3 in [THREAT_MODEL.md](THREAT_MODEL.md)). The settings are described in `backend/websearch/settings.py`.

### Phase 6: coding agent
- `sovereign code <folder>` reviews read-only by default. Each write and each command needs approval, on its own branch.
- A packet capture of a full session shows no outside traffic.

### Phase 7: voice and desktop
- Speech works offline on the CPU. Only allowed apps and chosen folders or windows can be reached. The emergency stop works during any action.

- Voice, 29 December 2026: whisper.cpp 1.9.2 with `small.en`, on the CPU without network. Two sentences made by the voice of Windows were
  understood and sent in about 3 s each: a question was answered and read aloud, and an order pressed 12 + 30 in the real Calculator. Not
  tried with a person, a real microphone or noise.
- Desktop control in everyday apps, 29 December 2026, `qwen3:8b`, one pass each, after fixes made on these same apps: Calculator (sums,
  square root), Notepad (type, read) and Spotify (search, play the song asked for, pause) worked. Spotify requests took 2 to 8 s
  with the app open and the model loaded. A sum's result is checked against the window, because the model once invented one.
- The separate Chrome, same day and model, one pass each: open a site, search and read an answer, open the first result and press a named link
  all worked, in 5 to 10 s. The first result can be an advertisement.
- Desktop control, first version, 29 December 2026: 8 of 8 tasks right with `qwen3:8b` on a small test program (one pass, simple windows). An agent
  that chose its own next step failed the same two-step tasks, so the steps are now made from the user's words first. Not measured
  with large everyday apps. There is no screenshot, so an app that does not name its controls cannot be used. Links are pressed only in the separate Chrome.

### Phase 8: organisation readiness
- Changing or removing any past audit entry is detected. Backup and restore are tested. The offline bundle installs with no network.
- The Privacy Proof page exports blocked attempts, exceptions, child-process isolation and a self-test result.

## Decisions needed

| # | Question | Options | Recommendation |
|---|---|---|---|
| 1 | Firewall bypasses | Fix now as Phase 0.5, or wait for a later phase | Decided: fixed in Phase 0.5 |
| 2 | Older folder `C:\AI\sovereign-ai` with 7 commits that were never pushed, plus uncommitted changes | Bring all of it, choose parts, or leave it | **Choose parts.** Bring the sandbox-timeout fix, document and memory work. Leave the web search out: it sends queries to Tavily or Brave from the server process, which breaks the Phase 5 rules |
| 3 | Isolating child processes on Windows (decided: done for Ollama in Phase 0.6) | Windows Firewall rule per program (administrator approval once), AppContainer, or WSL/Docker | **Firewall rule per program**, on a private copy of each executable, checked by a probe before every start. On Linux, a network namespace |
| 4 | Private network access | Allow all of it (today), or only this computer plus addresses the administrator lists | **Only listed addresses**, in both profiles |
| 5 | Files that match the first version | Rewrite only `agent.py`, or also the sandbox, database, search and document modules | **Also those four**, as each phase reaches them, instead of one huge Phase 1 |
| 6 | Project licence | None today, so nobody else may legally reuse the code. Teammates wrote part of it | **Decide after the rewrite**, with your teammates' written agreement if any of their code remains |
| 7 | Model licences | `qwen2.5:3b` and `qwen2.5-coder:3b` (suggestions in the Model hub) and `qwen2.5vl:3b` (small tier fallback) carry the Qwen Research licence. Ollama labels the last one Apache, its publisher does not | **Use only Apache or MIT models as defaults** |
| 8 | Questions to a database in plain words, as Vanna AI does | Install Vanna, use its community copy, or extend our own "Tables" agent | **Extend our own.** Vanna was archived on 29 March 2026 and has a critical flaw on record that lets a prompt run code (CVE-2024-5826). Our agent already turns questions into read-only SQL. What Vanna adds is a memory of approved example questions and column descriptions, which can be added to it |
| 9 | SQLite or PostgreSQL for the app's own data | Stay, switch, or support both | Decided by the owner on 29 December 2026: **both.** SQLite stays the default, PostgreSQL is an option since Phase 9 |

## Risks already visible

- **Agent target.** With `qwen3:8b` loaded at 8K context, 975 MiB of this 8 GB card was free (measured). By calculation,
  each extra 4K-token agent on that model needs about 306 MiB, so 4 to 6 agents need a smaller model. On 6 GB the 8B
  model does not leave room at all. A 4B model is the likely shared brain; Phase 3 must measure it.
- **Python in the browser** runs only while a page is open. A job that keeps going after the phone locks cannot use it.
- **Browsers have no hard memory limit for a worker.** The limit has to be set on the WebAssembly memory itself.
- **A 100% tool score leaves no room to improve.** Harder, multi-step tasks are needed before Phase 3 compares agents.

## What needs the developer's own laptop

GPU measurements (all of Phases 2 and 3), the Windows Firewall approval, packet captures, microphone and desktop tools,
and phone tests. CI machines have no GPU, so they cover the installer, unit, API and sandbox tests.
