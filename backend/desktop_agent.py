"""
How a request about an app becomes actions. The model does not run the show here, unlike in backend/agents.py:

1. The user's words, and nothing else, become a list of steps: read, press, or type this text.
2. Plain code goes through the list. For each step the model sees the window and picks the one control that is meant.

So whatever a window says, it cannot add a step, repeat one, or change the text that is typed. It can still mislead the
model about which control is meant, and that is why the user is asked before each action (backend/desktop.py).
"""

from __future__ import annotations

import json
import re
import time
from concurrent.futures import CancelledError

from backend import agents, desktop, desktop_browser
from backend.agents import AgentResult
from backend.contracts import AgentRecord, ContextSegment, InferenceRequest, SchemaInvalid, ToolContext
from backend.tools.registry import validate

MAX_STEPS = 12
_TOO_LONG = "The window has too much text for the model."


def _object(**properties) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def _plan_schema(apps: list[str]) -> dict:
    return _object(steps={"type": "array", "minItems": 1, "maxItems": MAX_STEPS, "items": _object(
        do={"enum": ["open", "visit", "read", "press", "type"]}, app={"enum": apps}, target={"type": "string", "maxLength": 300},
        text={"type": "string", "maxLength": 5000})})


_PLAN = (
    "Split the user's request about apps on their computer into steps, in order. A step is one of these:\n"
    '"press": press one button or other control once. target is what a person calls it, such as Save, 7 or Plus. '
    'To play something that was searched for, target is Play and its name.\n'
    '"type": replace the text of one box. target names the box, text is exactly what the user wants in it.\n'
    '"open": open an app. Leave target empty. The other steps open it by themselves when needed.\n'
    '"read": answer a question from what the window shows. target is the whole question.\n'
    "Use \"type\" only in an app that has a text box. In an app "
    "without one, a number is entered by pressing one button for each digit, and a calculation ends with Equals.\n"
    'Leave text empty except for "type". Add nothing the user did not ask for. Reply with one JSON object.')


_VISIT = (
    '"visit": open a site or search the web in the browser. target is the address or the search words, as the user said '
    "them. Start with it for the browser, and never type an address or press Search for it. To open one of the results, "
    'use "press" with target such as first result.')


def _counts(app: str, registry, context: ToolContext) -> str:
    """What kind of window it is, as numbers. Nothing a window says may reach the plan, and a number says nothing."""
    looked = registry.call(desktop.LOOK, {"app": app}, context)
    if not looked.ok:
        return f"{app}: {looked.error}"
    can = [one.get("can", "") for one in looked.value["controls"]]
    return f"{app}: {sum('press' in one for one in can)} buttons, {sum('type' in one for one in can)} text boxes"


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

    allowed = desktop.allowed()
    if not allowed:
        return AgentResult("answer", "No app is allowed yet. The owner can allow one on the Tools page.")
    apps = _meant(prompt, sorted({app.name for app in allowed}))
    if not apps:
        return AgentResult("answer", f"Which app? Allowed are: {', '.join(sorted({app.name for app in allowed}))}.")
    done: list[str] = []
    steps: list[dict] = []
    try:
        browser = next((app.name for app in allowed if app.key == desktop_browser.KEY and app.name in apps), "")
        system = "\n".join([_PLAN, *([_VISIT] if browser else []), *(_counts(app, registry, context) for app in apps)])
        steps = ask(InferenceRequest(({"role": "system", "content": system}, {"role": "user", "content": prompt}),
                                     schema=_plan_schema(apps), context_tokens=record.context_tokens))["steps"]
        if not re.search(r"\b(play|start|listen|hear|put on)", prompt, re.IGNORECASE):  # the model likes to add this
            steps[:] = [step for step in steps if not (step["do"] == "press" and re.match("play\\b", step["target"], re.I))]
        for step in steps:
            if step["do"] == "visit":
                step.update(app=browser or step["app"], text=prompt)
        searched = ""
        for step in steps:
            if step["do"] == "type":
                searched = step["text"]
            elif step["do"] == "press" and searched and step["target"].strip().casefold() in ("play", "play button"):
                step["target"] = f"Play {searched}"  # and not what was playing before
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


def _meant(prompt: str, apps: list[str]) -> list[str]:
    """The apps the user names, or the only one there is. No other app is opened or read, not even to make the plan."""
    return named_apps(prompt, apps) or (apps if len(apps) == 1 else [])


def named_apps(prompt: str, apps: list[str]) -> list[str]:
    def meant(word: str, part: str) -> bool:
        return word == part or len(part) > 3 and (part in word or word in part and len(word) * 2 > len(part))

    words = {word for word in re.findall(r"\w+", prompt.lower()) if len(word) > 3 or word in map(str.lower, apps)}
    return [app for app in apps if any(meant(word, part) for word in words for part in re.findall(r"\w+", app.lower()))]


# How Windows names these keys. The model does not need to be asked, and it once took a wrong one for "2".
_KEYS = dict(zip("0123456789+-=", ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "plus",
                                   "minus", "equals")))
_KEYS |= dict.fromkeys(("×", "*", "x", "times", "multiply"), "multiply by") | dict.fromkeys(("÷", "/", "divide"), "divide by")


def _named(controls: list[dict], target: str) -> int | None:
    """The one control with exactly this name."""
    wanted = target.strip().casefold().removesuffix(" button")
    if wanted.startswith("play "):  # of all that can be played, the longest name that was asked for, and of these the first
        # "Play Yellow by Coldplay" fits "Play Yellow", but "Play Love Story" does not fit "Play Love".
        fitting = [one for one in controls if (name := one["name"].casefold()).startswith("play ")
                   and (wanted == name or wanted.startswith((f"{name} by ", f"{name} from ", f"{name} - ", f"{name} on ")))]
        return max(fitting, key=lambda one: len(one["name"]))["id"] if fitting else None
    found = [one["id"] for one in controls if one["name"].casefold() in (wanted, _KEYS.get(wanted, wanted))]
    return found[0] if len(found) == 1 else None


def _numbers(text: str) -> set[str]:
    return set(re.findall(r"\d+(?:[.,]\d+)*", text))


class _Ended(Exception):
    """A step was refused or not possible. The steps after it may depend on it, so none of them is done."""


def _do(step: dict, ask, registry, context: ToolContext, record: AgentRecord) -> str:
    def look() -> dict:
        looked = registry.call(desktop.LOOK, {"app": step["app"]}, context)
        if not looked.ok:
            raise _Ended(looked.error)
        return looked.value

    def choose(question: str, schema: dict, shown) -> dict:
        window = ContextSegment(json.dumps(shown, ensure_ascii=False), f"tool:{desktop.LOOK}", tainted=True)
        return ask(agents.build_request(record, question, schema, [], [window], []))

    if step["do"] == "visit":
        result = registry.call(desktop.VISIT, {"target": step["target"] or "about", "prompt": step["text"]}, context)
        if not result.ok:
            raise _Ended(result.error)
        return result.value["result"]
    seen = look()
    if step["do"] == "open":
        return f"{step['app']} is open."
    if step["do"] == "read":
        return _read(step["target"], seen, choose)

    typing = step["do"] == "type"
    song = step["target"].casefold().startswith("play ")
    end = time.monotonic() + 2 * desktop.LOADING_SECONDS
    while song and _named(seen["controls"], step["target"]) is None and time.monotonic() < end:
        time.sleep(0.3)
        seen = look()
    for attempt in range(2):
        controls = [one for one in seen["controls"] if step["do"] in one.get("can", "")]
        chosen = _named(controls, step["target"])
        if chosen is None and not typing and re.fullmatch(r"[0-9]{2,20}", step["target"]):  # one key per digit
            return "\n".join(_do({**step, "target": digit}, ask, registry, context, record) for digit in step["target"])
        if chosen is None and typing and "search" in step["target"].casefold():
            boxes = [one["id"] for one in controls if re.search(r"\bsearch\b|^what do you want to play", one["name"], re.I)]
            chosen = boxes[0] if len(boxes) == 1 else None
        if chosen is None and song:
            break  # a wrong song is worse than none
        if chosen is None and step["target"].strip().casefold() in _KEYS:
            chosen = -1  # a key has an exact name, so another button is never what was meant
        if chosen is None:
            chosen = choose(f"The user wants to {step['do']} here: {step['target']}\nReply with the id of that control, or -1 "
                            "when the window does not have it.", _object(id={"enum": [*(one["id"] for one in controls), -1]}),
                            [{"id": one["id"], "kind": one["kind"], "name": one["name"][:100]} for one in controls])["id"]
        if chosen != -1:
            break
        if attempt == 0:  # the window may still be loading
            time.sleep(desktop.LOADING_SECONDS)
            seen = look()
    if chosen in (None, -1):
        raise _Ended(f"The window has no “{step['target']}” that could be used.")
    result = registry.call(desktop.TYPE if typing else desktop.PRESS,
                           {"id": chosen, **({"text": step["text"]} if typing else {})}, context)
    if not result.ok:
        raise _Ended(result.error)
    return result.value["result"]


def _read(question: str, seen: dict, choose) -> str:
    controls = seen["controls"]
    # The rest of the request is left out: with it the model worked a sum out itself instead of reading the display.
    reply = choose(f"{question}\nAnswer in one sentence with what the window really shows, also when it looks wrong. ids are "
                   "the controls where it stands.", _object(
                       ids={"type": "array", "maxItems": 5, "items": {"enum": [one["id"] for one in controls]}},
                       answer={"type": "string", "minLength": 1}), seen)
    shown = [" ".join(filter(None, (one["name"], one.get("text")))) for one in controls]
    if _numbers(reply["answer"]) <= _numbers(" ".join([question, *seen["windows"], *shown])):
        return reply["answer"]
    return "The window shows: " + (" · ".join(shown[number] for number in reply["ids"]) or "nothing that answers this")
