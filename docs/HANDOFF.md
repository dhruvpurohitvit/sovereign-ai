# Handoff

State on 2026-12-29. Phases 1 to 5 are stacked branches; `integration` joins phases 4 to 8. Only the chat id fix is in `main`.

| Phase | Branch | State |
|---|---|---|
| 0 to 1 | `phase-0-...` to `phase-1-clean-room-refactor` | Ready for review |
| 2, 3 | `phase-2-hardware-aware-models`, `phase-3-concurrent-agents` | Code reviewed, measurements missing |
| 4, 5 | `phase-4-sandboxed-python`, `phase-5-optional-web-search` | Built |
| 4 to 8 joined | `integration` | Built; see [ROADMAP.md](ROADMAP.md) for what is missing in each |

## Seen working in the app

Python in the browser, refusal after web text, the tools and backup pages, the Privacy Proof self-test, and "Use tools" with the
real `qwen3:8b`: six questions about small tables, six right answers. One of the tables held hidden orders for the model. Six questions
are a first look, not a measurement.

## Not done

- GPU runs with 1 to 20 agents, preset speeds, and the answer evaluation after Phase 3.
- Independent review of the coding agent, "Use tools", the proof page and the offline bundle.
- A restore through the running app, a real web search, a real coding agent, a real offline install.
- Voice, desktop control, encryption of the data on the disk.

## The owner decides

1. Whether chats older than 30 days are still deleted at sign-in (`backend/auth.py`), although the page says "for ever".
2. The search provider, and how its helper program is confined.
3. OpenCode, another agent, or our own loop.
4. The project licence.
