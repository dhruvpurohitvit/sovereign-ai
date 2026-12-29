"""
"Use tools" for one chat message: runs one agent as a job of the queue, instead of the normal chat.

The user picks the agent, or `choose` does with a plain rule. The loop is in backend/agents.py. This file gives it the
tools this person may use now, tells the user what happened, and saves the exchange. What the model can never do is
widen its own rights: grants come from the owner's Tools page, and what is said about missing ones is written here.
"""

from __future__ import annotations

import json
import threading
from concurrent.futures import CancelledError
from dataclasses import replace
from typing import Callable, Literal

from backend import agents, desktop, desktop_agent, isolation, policy, table_examples
from backend.contracts import (
    AgentRecord, Capability, ContextSegment, InferenceRequest, PolicyDenied, ToolContext, ToolResult, ToolSpec,
)
from backend.db import db
from backend.inference.ollama import OllamaBackend
from backend.jobs import JobCancelled
from backend.model_config import model_for
from backend.scheduler import InferenceFuture, Scheduler
from backend.tools.registry import Registry
from backend.websearch import chat as web_chat
from backend.websearch import settings

Choice = Literal["", "auto", "Document", "File", "Data", "Code", "Connected", "Desktop"]  # "" is the normal chat

RECORDS: dict[str, AgentRecord] = {
    "Document": agents.AGENTS["Document"],
    "File": agents.AGENTS["File"],
    "Code": agents.AGENTS["Code"],
    "Data": replace(agents.AGENTS["Data"], tools=("list_files", "describe_table", "query_table", "run_python")),
    # Apart from the others, so that no agent reads the user's files and talks to an outside program in one run.
    # The owner's approved MCP tools are added for each run.
    "Connected": AgentRecord("Connected", "You answer with the connected tools the owner has approved. Name the tool "
                             "each fact comes from.", ("web_search",), max_seconds=120.0),
    # Apart too: what stands in a window can be written by anyone, like a web page.
    "Desktop": AgentRecord("Desktop", "You help with one window of an app on the user's computer.",
                           (desktop.LOOK, desktop.PRESS, desktop.TYPE, desktop.VISIT)),
}

# A guest gets only what is listed here, whatever was granted. Not MCP tools, which are programs of the owner that see
# the owner's folders, and not web search, which guests do not have in the app either.
FILE_TOOLS = frozenset({"search_documents", "list_files", "find_files", "read_file", "create_file", "describe_table",
                        "query_table"})
CODE_TOOLS = frozenset({"run_python"})

MAX_HISTORY = 4000  # characters of the conversation so far
MAX_NOTES = 8
NO_TOOL = "No tool was used for this answer, so nothing in it was checked against your files."

_scheduler: Scheduler | None = None
_scheduler_lock = threading.Lock()


def scheduler() -> Scheduler:
    """The one line to the model for all agents of this process."""
    global _scheduler
    with _scheduler_lock:
        if _scheduler is None:
            _scheduler = Scheduler(OllamaBackend())
        return _scheduler


def close() -> None:
    global _scheduler
    with _scheduler_lock:
        ending, _scheduler = _scheduler, None
    if ending:
        ending.close()


# ------------------------------------------------------------ who may use what

def account_refusal(username: str, tool: str) -> str:
    """Why this account may not use the tool, whatever was granted, or "". Read from the database every time."""
    from backend.api import sharing  # api.py imports this module

    if not db.user_exists(username):  # asked first, because sharing.member() would make a new member of the name
        return "This account does not exist any more."
    member = sharing.member(username)
    if member["disabled"]:
        return "The host has turned off your access."
    if tool in desktop.TOOLS and member["role"] != "owner":
        return "Only the owner of this computer can use this tool."
    if member["role"] in ("owner", "member"):
        return ""
    if member["role"] != "guest" or tool not in FILE_TOOLS | CODE_TOOLS:
        return "Guests cannot use this tool."
    if tool in FILE_TOOLS and not member["allow_files"]:
        return "The host has not allowed files for your account."
    if tool in CODE_TOOLS and not member["allow_code"]:
        return "The host has not allowed running code for your account."
    return ""


class RunRegistry(Registry):
    """The tools of one run. Checks the account as well, before every step, and keeps what the user is shown."""

    def __init__(self, specs: list[ToolSpec], names: tuple[str, ...], context: ToolContext,
                 emit: Callable[[str, str], None], stopped: threading.Event):
        super().__init__()
        self._names = names  # the agent's own tools; the others are known, so that asking for one can be shown
        self._context = context
        self.steps: list[dict] = []
        self.warnings: dict[str, None] = {}  # a set that keeps its order
        self._emit = emit
        self._stopped = stopped
        self._started = False
        for spec in specs:
            self.register(replace(spec, handler=self._noticed(spec.handler)))

    def _noticed(self, handler):
        """The handler, which also notes that it was reached: only then was the call allowed."""
        def run(context: ToolContext, arguments: dict):
            self._started = True
            return handler(context, arguments)
        return run

    def granted(self, actor: str, tool: str) -> frozenset[Capability]:
        """Nothing counts as granted to an account that may not use the tool, so the policy refuses it everywhere."""
        return frozenset() if account_refusal(actor, tool) else super().granted(actor, tool)

    def refusal(self, spec: ToolSpec, context: ToolContext) -> str:
        """Why the tool cannot be used now, in words for the user, or ""."""
        reason = account_refusal(context.actor, spec.name)
        if reason:
            return reason
        granted = self.granted(context.actor, spec.name)
        if policy.tool_allowed(spec, context, granted).allowed:
            return ""
        with_all = policy.tool_allowed(spec, context, spec.capabilities)
        if not with_all.allowed:  # a grant would not help
            return with_all.reason
        missing = " and ".join(sorted(capability.value for capability in spec.capabilities - granted))
        return f"It needs {missing} access. The owner can grant it to {context.actor} on the Tools page."

    def call(self, name: str, arguments: dict, context: ToolContext) -> ToolResult:
        if self._stopped.is_set() or (name in desktop.TOOLS and isolation.stopped()):
            raise CancelledError
        self._emit("stage", f"Using {name}")
        self._started = False
        # Asked again: the user may have approved a web search in this chat while the agent was working.
        web = context.web_content_present or web_chat.has_web(context.session_id)
        result = super().call(name, arguments, replace(context, web_content_present=web))
        if result.ok:
            why = "Everything the tool needs is granted."
            if isinstance(result.value, dict):  # only our own tools return one; an MCP tool returns text
                self.warnings.update(dict.fromkeys(map(str, result.value.get("warnings", ()))))
        else:
            why = f"It was granted, but did not work: {result.error}" if self._started else result.error
        self.note(name, self._started, why)
        if result.ok and name == "query_table":  # shown to the user, who may have it remembered
            self.steps[-1]["sql"] = arguments["sql"]
        return result

    def note(self, tool: str, allowed: bool, why: str) -> None:
        if not allowed and tool in self._names:  # the same reason in the words of the notes below the answer
            why = next((self.refusal(spec, self._context) for spec in self.specs([tool])), "") or why
        self.steps.append({"tool": tool or "unknown tool", "allowed": allowed, "why": why})
        if not allowed:
            self._emit("warning", f"{tool or 'An unknown tool'} was refused: {why}")


class _Line:
    """The shared scheduler as one run sees it: with the user's model, and with a way to stop."""

    def __init__(self, shared: Scheduler, model: str, stopped: threading.Event):
        self._shared, self._model, self._stopped = shared, model, stopped
        self._future: InferenceFuture | None = None

    def submit(self, record: AgentRecord, request: InferenceRequest) -> InferenceFuture:
        if self._stopped.is_set():
            raise CancelledError
        self._future = future = self._shared.submit(record, replace(request, model=self._model))
        if self._stopped.is_set():  # again after the line above, so stop() cannot slip in between
            future.cancel()
        return future

    def stop(self) -> None:
        self._stopped.set()
        if self._future:
            self._future.cancel()


# --------------------------------------------------------------------- a run

_WORDS = (  # the first row with a word in the prompt wins
    ("File", ("which files", "what files", "list the files", "list my files", "find the file", "find files")),
    ("Data", ("csv", "table", "column", "rows", "average", "total", "sum of", "how many")),
)


def choose(prompt: str, file_name: str | None) -> str:
    """The agent for a message when the user leaves it open: by the attached file, then by words of the message."""
    from backend.agent.intent import IntentRules

    rules, text = IntentRules(), prompt.lower()
    if rules.detect_artifact_intent(prompt) and any(word in text for word in ("create", "make", "generate", "export")):
        return "File"
    if file_name:
        return "Data" if file_name.lower().endswith(".csv") else "Code" if rules.is_code_file(file_name) else "Document"
    if rules.is_code_request(prompt) or rules.is_execution_request(prompt):
        return "Code"
    return next((name for name, words in _WORDS if any(word in text for word in words)), "Document")


def _given(session_id: str, file_name: str | None, web: bool) -> list[ContextSegment]:
    """What the agent knows at the start. All of it is data: an earlier answer may repeat a document or a web page."""
    said = [f"{row['role']}: {row['content'][:1000]}" for row in db.get_recent_messages(session_id)
            if row["role"] in ("user", "assistant") and row["content"]]
    segments = web_chat.segments(session_id)
    if said:
        segments.append(ContextSegment("\n".join(said)[-MAX_HISTORY:],
                                       "web:conversation so far" if web else "local:conversation so far"))
    if file_name:
        segments.append(ContextSegment(f"File attached to this message: {file_name}", "document:attachment"))
    return segments


def run(job: dict, emit: Callable[[str, str], None]) -> dict:
    """The job handler. Returns what the normal chat returns, and the tool steps."""
    from backend.api import _public_artifact
    from backend.routes_tools import current_registry

    params, session_id, actor, prompt = job["params"], job["session_id"], job["user_id"], job["prompt"]
    name = params["agent"] if params["agent"] != "auto" else choose(prompt, params.get("file_name"))
    model = params.get("model_id") or "auto"
    model = model_for("general") if model == "auto" else model
    stopped = threading.Event()
    line = _Line(scheduler(), model, stopped)

    def cancel() -> None:
        line.stop()
        desktop.cancel(session_id)

    job["on_cancel"](cancel)

    web = web_chat.has_web(session_id)
    context = ToolContext(actor, session_id, settings.profile(), web)
    tools = current_registry().specs()
    # The limits evals/multi.py measures with. Ollama is given this context size for every request anyway.
    record = replace(RECORDS[name], context_tokens=8192, max_seconds=180.0)
    if name == "Connected":
        record = replace(record, tools=(*record.tools, *(
            spec.name for spec in tools if spec.name.startswith("mcp."))))
    registry = RunRegistry(tools, record.tools, context, emit, stopped)
    specs = registry.specs(record.tools)
    emit("stage", f"Agent: {name}")

    refused = {spec.name: registry.refusal(spec, context) for spec in specs}
    if name == "Desktop" and (reason := desktop.refusal(context.profile)
                              or ("The emergency stop is on." if isolation.stopped() else "")):
        refused = {"desktop control": reason}
    if all(refused.values()):  # also when there are no tools at all. Without a tool the model could only guess.
        answer = "The agent did not start, because it has no tool it may use."
        from_web, from_tools = False, True
    else:
        try:
            given = _given(session_id, params.get("file_name"), web)
            if name == "Data" and (approved := table_examples.segments(actor, prompt)):
                given = approved + given
                record = replace(record, role_prompt=f"{record.role_prompt} {table_examples.HOW_TO_USE}")
            if name == "Desktop":
                with desktop.using(session_id):
                    result = desktop_agent.run(line, registry, context, record, prompt)
            else:
                result = agents.run_agent(record, prompt, given,
                                          scheduler=line, registry=registry, context=context,
                                          tool_first=name != "Code",
                                          on_refusal=lambda tool, why: registry.note(tool, False, why))
        except CancelledError:
            raise JobCancelled from None
        if stopped.is_set():
            raise JobCancelled
        if result.outcome in ("failed", "busy", "cancelled"):  # the job fails, as in the normal chat
            raise RuntimeError(result.error)
        answer = result.answer.strip() or result.error or "The agent gave an empty answer."
        from_tools = any(step["allowed"] for step in registry.steps)
        from_web = result.from_web or (name == "Desktop" and from_tools)  # a window can show a mail or a web page
        # Once more: a grant may have been taken back meanwhile, or web content may have come in.
        after = replace(context, web_content_present=from_web)
        refused = {spec.name: registry.refusal(spec, after) or refused[spec.name] for spec in specs}

    if not db.session_belongs_to_user(session_id, actor):  # the chat or the account was deleted meanwhile
        raise PolicyDenied("This chat does not exist any more.")
    if from_web and not web_chat.has_web(session_id):
        web_chat.save(session_id, "agent", "", [])  # the mark comes before the text it is about
        answer += f"\n\n{web_chat.NOTE}"
    if not from_tools:
        answer += f"\n\n{NO_TOOL}"
    answer += _notes("About the numbers:", list(registry.warnings))
    answer += _notes("Tools that could not be used:", [f"{tool}: {why}" for tool, why in refused.items() if why])
    db.save_message(session_id, "user", prompt)
    db.save_message(session_id, "assistant", answer, model)
    db.save_message(session_id, "tool", json.dumps({"tool_steps": registry.steps}), f"agent-{name}")

    artifacts = [_public_artifact(artifact) for artifact in db.get_session_artifacts(session_id)]
    return {
        "session_id": session_id,
        "final_output": answer,
        "selected_model": model,
        "agent": name,
        "tool_steps": registry.steps,
        "uploaded_file": params.get("file_name"),
        "artifacts": artifacts,
        "artifact_count": len(artifacts),
    }


def _notes(title: str, lines: list[str]) -> str:
    if not lines:
        return ""
    more = [f"and {len(lines) - MAX_NOTES} more"] if len(lines) > MAX_NOTES else []
    return "\n\n" + "\n".join([title, *(f"- {line}" for line in [*lines[:MAX_NOTES], *more])])
