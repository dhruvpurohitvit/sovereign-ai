"""
How a request about an app becomes actions. The model does not run the show here, unlike in backend/agents.py:

1. The user's words, and nothing else, become a list of steps: read, press, or type this text.
2. Plain code goes through the list. For each step the model sees the window and picks the one control that is meant.

So whatever a window says, it cannot add a step, repeat one, or change the text that is typed. It can still mislead the
model about which control is meant, and that is why the user is asked before each action (backend/desktop.py).
"""

from __future__ import annotations

import json
from concurrent.futures import CancelledError
from pathlib import PureWindowsPath

from backend import agents, desktop
from backend.agents import AgentResult
from backend.contracts import AgentRecord, ContextSegment, InferenceRequest, SchemaInvalid, ToolContext
from backend.tools.registry import validate

MAX_STEPS = 6
_TOO_LONG = "The window has too much text for the model."


def _object(**properties) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def _plan_schema(apps: list[str]) -> dict:
    return _object(steps={"type": "array", "minItems": 1, "maxItems": MAX_STEPS, "items": _object(
        do={"enum": ["read", "press", "type"]}, app={"enum": apps}, target={"type": "string", "maxLength": 300},
        text={"type": "string", "maxLength": 5000})})


_PLAN = (
    "Split the user's request about apps on their computer into steps, in order. A step is one of these:\n"
    '"press": press one button or other control. target names it.\n'
    '"type": replace the text of one box. target names the box, text is exactly what the user wants in it.\n'
    '"read": answer a question from what the window shows. target is the question.\n'
    'Leave text empty except for "type". Add nothing the user did not ask for. Reply with one JSON object.')


def run(line, registry, context: ToolContext, record: AgentRecord, prompt: str) -> AgentResult:
    """`line` sends requests to the model, `registry` runs the tools and asks the user. CancelledError comes through."""
    def ask(request: InferenceRequest | None) -> dict:
        if request is None:
            raise SchemaInvalid(_TOO_LONG)
        future = line.submit(record, request)
        result = future.result()
        if result.stop_reason == "cancelled" and not future.timed_out:
            raise CancelledError
        try:
            reply = json.loads(result.text)
        except ValueError:
            raise SchemaInvalid("The model gave no usable reply.") from None
        validate(reply, request.schema)
        return reply

    apps = sorted({PureWindowsPath(program).stem for program in desktop.allowed()})
    if not apps:
        return AgentResult("answer", "No app is allowed yet. The owner can allow one on the Tools page.")
    done: list[str] = []
    steps: list[dict] = []
    try:
        steps = ask(InferenceRequest(({"role": "system", "content": _PLAN}, {"role": "user", "content": prompt}),
                                     schema=_plan_schema(apps), context_tokens=record.context_tokens))["steps"]
        for step in steps:
            done.append(_do(step, ask, registry, context, record))
    except _Ended as error:
        done.append(str(error))
    except SchemaInvalid as error:
        done.append(f"This did not work: {error}")
    else:
        return AgentResult("answer", "\n".join(done), steps=len(done))
    left = [f"{step['do']} “{step['target']}”" for step in steps[len(done) - 1:]]
    if left:
        done.append(f"Not done: {', '.join(left)}.")
    return AgentResult("answer", "\n".join(done), steps=len(done))


class _Ended(Exception):
    """A step was refused or not possible. The steps after it may depend on it, so none of them is done."""


def _do(step: dict, ask, registry, context: ToolContext, record: AgentRecord) -> str:
    looked = registry.call(desktop.LOOK, {"app": step["app"]}, context)
    if not looked.ok:
        raise _Ended(looked.error)
    controls = looked.value["controls"]
    window = ContextSegment(json.dumps(looked.value, ensure_ascii=False), f"tool:{desktop.LOOK}", tainted=True)

    def choose(question: str, schema: dict) -> dict:
        return ask(agents.build_request(record, question, schema, [], [window], []))

    if step["do"] == "read":
        return choose(f"Answer from the window: {step['target']}", _object(answer={"type": "string", "minLength": 1}))["answer"]

    usable = [one["id"] for one in controls if step["do"] in one.get("can", "")]
    chosen = choose(f"The user wants to {step['do']} here: {step['target']}\nReply with the id of that control, or -1 when "
                    "the window does not have it.", _object(id={"enum": [*usable, -1]}))["id"]
    if chosen == -1:
        raise _Ended(f"The window has no “{step['target']}” that could be used.")
    typing = step["do"] == "type"
    result = registry.call(desktop.TYPE if typing else desktop.PRESS,
                           {"id": chosen, **({"text": step["text"]} if typing else {})}, context)
    if not result.ok:
        raise _Ended(result.error)
    return result.value["result"]
