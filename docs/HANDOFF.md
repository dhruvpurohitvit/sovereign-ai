# Handoff

State on 2026-12-29. Branches are stacked: each phase starts from the one before. Nothing is merged into `main`.

| Phase | Branch | State |
|---|---|---|
| 0, 0.5, 0.6 | `phase-0-…`, `phase-0.5-…`, `phase-0.6-…` | Ready for review |
| 1 | `phase-1-clean-room-refactor` | Ready for review |

## Phase 1 in short

- `backend/agent/` replaces `agent.py`; `App.jsx` is split by feature; `router.py` is rewritten.
- The new code was written from tests and signatures. One writer saw fragments of the old patterns in generated test inputs, and the
  fixes after the comparison were made next to the old code, so "clean-room" is not perfect.
- Old and new gave the same result on more than 900,000 generated inputs. The wording of the file-making prompts differs on purpose.
- About 50 known bugs are kept and marked `# known bug:`.
- One old security hole was fixed: a chat id could point outside the workspace folder (`tests/test_session_ids.py`).

## Evaluation (one pass, `qwen3:8b`)

Retrieval equals the baseline exactly (recall@3 0.775). Tools 30 of 30, expected facts 80%, unanswerable questions refused 9 of 10. It ran before the
review fixes, which do not touch document search. Times are not reported, because other work ran at the same time.

## Known failing test

`test_tier_is_picked_from_gpu_memory` fails on computers with a graphics card. Phase 2 fixes it.
