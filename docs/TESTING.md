# Testing: what was tested, how, and the results

## In plain words

Before a car is sold it is driven, crashed and inspected. We do the same with the program:

| Kind | Car | Here | How often |
|---|---|---|---|
| Unit test | Does this one brake work? | Does this one function give the right answer? | Every change |
| Integration test | Do pedal and brake work together? | A question through the real server, queue and agent | Every change |
| Attack test | The crash test | Programs that really try to break out | Every change |
| LLM evaluation | A driving exam with marks | 50 questions and 30 tasks for the AI, with a score | After phases that touch answers |
| Test in the real app | A drive on a real road | Real Spotify, Notepad, Calculator, Chrome | After such a change |
| Independent review | Inspection by another workshop | Reviewers who did not write the code | Before a release |

A **test** has a right answer and passes or fails. An **evaluation** gives a score, because an AI does not answer the same way twice.

## The automatic tests

**Last full run on the developer's laptop, 29 December 2026, Windows 11: 2,412 passed, 7 skipped, none failed.** On top of that,
18 attack tests passed in real Docker, and 3 passed and 3 were skipped in the browser folder. GitHub's result for each version stands on the pull request.

- **Where:** `tests/`, one file per subject. Each starts with a sentence that says what it checks.
- **They need no graphics card and no model.** A *fake* model with prepared replies takes its place, so a test gives the same result every time.
- **At every push** GitHub runs them on clean Windows and Linux machines, and separately tries the installer.
- **Private data is safe:** tests use throwaway databases and invented people.

| Area | Files | What they prove, in simple words |
|---|---|---|
| Firewall and isolation | `test_firewall`, `test_isolation`, `test_ollama_guard` | Each known way to the internet is refused, and a program without isolation does not start |
| Attacks on Python | `test_attack_suite`, `sandbox_attacks/`, `test_docker_sandbox`, `test_routes_sandbox` | Endless loops, memory bombs, reading files, network and becoming administrator all fail |
| Accounts and roles | `test_sharing`, `test_roles`, `test_pairing_and_models`, `test_session_ids` | A guest cannot reach owner pages, codes work once, a chat id cannot name another folder |
| Documents | `test_retrieval`, `test_context`, `test_table_titles` | Search finds the passage, never another person's, and a document cannot close its own marking |
| Database and Set-up page | `test_db`, `test_move`, `test_setup_page` | Every row arrives in PostgreSQL and comes back, nothing is lost when someone writes meanwhile, and only this computer may connect |
| Tables | `test_data_query` | Questions become queries that can only read |
| Agents and tools | `test_agents*`, `test_chat_agents`, `test_registry`, `test_policy`, `test_scheduler` | No permission, no tool. The order in the queue is fair |
| The first agent's behaviour | `test_agent_*` | The rewritten program does what the old one did |
| Tool servers | `test_mcp`, `test_routes_tools` | A hostile server gets nothing, and a changed one switches off |
| Coding agent | `test_coder` | A hostile agent cannot write, run or read outside without a yes |
| Apps and Chrome | `test_desktop` | Only allowed apps, only the user's steps, questions where needed, no Wi-Fi |
| Web search | `test_websearch_*` | Nothing leaves without a click, and private addresses are refused |
| Audit, backup, deletion, proof | `test_audit`, `test_backup`, `test_retention`, `test_proof` | Changes are noticed, a backup comes back whole, only what was shown is deleted |
| Models and hardware | `test_hardware`, `test_presets`, `test_benchmark`, `test_downloads` | The choice fits the computer, and a damaged download is deleted |
| The evaluations | `test_evals*` | The exam questions are sound and the marking is right |
| Faults the review found | `test_review_findings` | Each of them stays fixed |

Run them yourself:

```powershell
python -m pytest tests -q
```

One subject: `python -m pytest tests/test_firewall.py -v`. The word **skipped** means that a test does not apply to this computer.

## The LLM evaluations

### What is measured

| Word | In simple words | Technically |
|---|---|---|
| recall@3 | Is the right passage among the first three? | Share of questions whose exact quote is in the top 3 |
| MRR | How far up does it stand? | Mean of 1 / rank |
| Expected facts | Does the answer hold the right facts? | Patterns that must match. A good paraphrase can fail |
| Refusal | Does it say "that is not in the document" when it is not? | 10 questions without an answer, found by pattern |
| Faithfulness | Does it stick to the document? | A second model from another family is the judge |
| Tool accuracy | Right tool with the right details? | Tool and each argument must match |
| p50, p95 | A usual wait, and a bad one | Half, or 95%, of answers are at least this fast |

### Results over time

Measured on 28 and 29 December 2026: Windows 11, RTX 4060 Laptop with 8 GB, `qwen3:8b`.

| | Phase 0 (3 passes) | After 0.5 (1 pass) | After 0.6 (1 pass) |
|---|---|---|---|
| Right passage in the top 3 | 77.5% | 77.5% | 77.5% |
| Expected facts in the answer | 77.5% | 77.5% | 80% |
| Unanswerable questions refused | 96.7% | 9 of 10 | 10 of 10 |
| Faithfulness | 85.8% | 86.8% | 86.5% |
| First word, p50 / p95 | 0.90 / 1.04 s | 0.80 / 1.31 s | 0.72 / 0.82 s |
| Whole answer, p50 / p95 | 2.4 / 7.5 s | 2.5 / 7.3 s | 2.2 / 7.1 s |
| Tool calls right | 30 of 30 | 30 of 30 | 30 of 30 |

Later checks, one pass each:

- After document text was moved out of the system message: facts 85% before and 87.5% after, faithfulness 94.6% and 97.2%.
- Table questions on seven new examples: 6 of 7 without remembered queries, 7 of 7 with them.

**What this teaches.** With the right passage found, 96.8% of answers held the expected facts. The weak point was search, not the model, so better search helps more than a bigger model.

**What it does not show.** One question is worth 2.5 points, so small differences are noise. One pass is less certain than three. After Phase 3 the full answer evaluation was not repeated.

Repeat it (needs the models; the first takes several minutes):

```powershell
python -m evals.run rag --out rag.json
```

```powershell
python -m evals.run tools --out tools.json
```

How the marks are made: [evals/README.md](../evals/README.md). All answers are saved in `evals/baselines/`.

## Tests with real apps

Done on 29 December 2026 on the developer's laptop with `qwen3:8b`, app open and model loaded. A few tries each: a first look, not a statistic.

| App | Task | Result |
|---|---|---|
| Calculator | Sums, square root | Right, after fixes. The model had invented a sum, so numbers are now compared with the display |
| Notepad | Type and read a text | Right |
| Spotify | Search a song, play exactly that one, pause | Right, 2 to 8 s. Earlier it played the wrong song, so names are now matched by code |
| Separate Chrome | Open wikipedia.org | Right, 9 s including the start of Chrome |
| Separate Chrome | Search Wikipedia for Alan Turing and read his birth year | Right (1912), 10 s |
| Separate Chrome | Search and open the first result | Worked, 9 s. The first result was from a commercial site |
| Separate Chrome | Open github.com, press Pricing | Right, 5 s |
| Separate Chrome | Open localhost:8000 | Not opened, searched for instead, as intended |

## Not tested yet

- 1 to 20 agents at once, speeds of all presets, and llama.cpp against Ollama. They need the laptop to be idle.
- A capture of all network traffic during a coding session, and a real coding agent.
- The offline installer with the real packages on a computer without internet.
- The Claude and ChatGPT apps, and games.
- Daily use on macOS. Installing and starting passed on GitHub's Mac on 29 December 2026.
- A professional security audit by people.

## Adding a test

1. Find the file for the subject. Write the smallest case that would fail without your change.
2. Name it as a sentence: `test_a_guest_cannot_open_the_tools_page`.
3. Break the code on purpose once and see the test fail. A test that never failed proves little.
