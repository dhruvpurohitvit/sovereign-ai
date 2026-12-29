# Contracts, version 1

Types: `backend/contracts.py`. Only the orchestrator changes them. Below: what each module promises, and who writes which file.

## Module interfaces

**`backend/audit.py`**: `record(event, *, actor, outcome, target="", reason="", details=None) -> dict`, `verify() -> Verification(ok, entries, first_bad)`,
`read(*, event=None, after=0, limit=200) -> list[dict]`, `path() -> Path`. JSON Lines in `audit.jsonl` beside the database (`SOVEREIGN_DB_PATH`).
Each entry has `seq, at (UTC, ISO 8601), event, actor, process, outcome, target, reason, details, prev, hash`; `hash` is SHA-256 over the canonical JSON of
the entry without `hash`, and `prev` is the previous entry's hash. `outcome` is `allowed`, `refused` or `info`. `event` is dotted, for example
`egress.blocked`, `egress.window`, `tool.call`, `tool.grant`, `child.start`, `sandbox.kill`, `auth.sign_in`, `search.query`.
Never put prompts, document text, passwords or tokens in it. Safe across threads and processes. Raises `AuditUnavailable` when it cannot write.
Standard library and `backend.contracts` only, and no sockets: it runs inside the firewall's audit hook.

**`backend/policy.py`**: pure functions, no I/O. `feature_allowed(profile, feature) -> Decision`;
`tool_allowed(spec, context, granted: frozenset[Capability]) -> Decision`; `parse_profile(text) -> Profile` (anything unknown is Confidential).
Confidential refuses every `Feature` and the `NETWORK` and `DESKTOP` capabilities, whatever was granted.

**`backend/tools/registry.py`**: `Registry(db_path=None)` with `register(spec)`, `specs(names=None)`, `grant(actor, tool, capability, *, granted_by, expires_at=None)`,
`revoke(actor, tool, capability=None, *, revoked_by)`, `granted(actor, tool) -> frozenset[Capability]`, `call(name, arguments, context) -> ToolResult`.
`call` validates arguments against the schema, asks `policy.tool_allowed`, writes the audit entry **before** running, then runs the handler.
Unknown tool, invalid arguments or refusal gives `ToolResult(ok=False)`; nothing is raised to the model loop. `validate(value, schema)` raises `SchemaInvalid`.

**`backend/context.py`**: `build_messages(system, segments, history, user) -> list[dict]`. Tainted segments go in a separate, delimited `user`
message placed before the question, never in `system`. A segment cannot close its own delimiter.

**`backend/isolation.py`**: `start(spec: ChildSpec, **popen) -> subprocess.Popen` and `prove(spec) -> None`. `start` proves first, that is, a
probe under the same isolation must fail to reach a public address, and raises `IsolationError` otherwise. Uses `egress.starting_child()`. No elevation prompt.

**`backend/inference/`**: `fake.FakeBackend(slots=4, tokens_per_second=..., first_token_s=..., script=...)`; later `ollama.py` and `llamacpp.py`. All follow `InferenceBackend`.

**`backend/scheduler.py`**: `Scheduler(backend, *, max_queue=64)` with `submit(record: AgentRecord, request) -> Future[InferenceResult]`,
`stats()`, `close()`. Admits at most `capacity().slots` at once, first in first out, `QueueFull` beyond `max_queue`, enforces `max_seconds`.

**`backend/hardware.py`**: `detect() -> Hardware` (gpu_vendor, gpu_name, vram_total_bytes, vram_free_bytes, ram_total_bytes, ram_free_bytes, cpu_name,
cpu_threads, disk_free_bytes). Unknown values are `None`, never guessed. `disk_read_mb_s()` is separate, because it takes time.

**`from backend.agent import SovereignAgent`** keeps working unchanged through Phase 1.

## One writer per path

Contracts and shared files belong to the orchestrator: `backend/contracts.py`, `backend/api.py`, `sovereign.py`, `requirements.txt`, `package.json`,
`package-lock.json`, `conftest.py`, `.github/`, `README.md`, `docs/`. Everything else belongs to the node named in the agent's brief. An agent that needs a
change elsewhere describes it in its report.
