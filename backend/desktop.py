"""
Desktop control: an agent reads and operates the windows of programs the owner has allowed. Windows only, never in the
Confidential profile, and only for the owner.

What a model asks for is never enough. Every press and every text waits until the owner has seen exactly what would
happen and has clicked "Allow". Before it is done, everything is checked again: the emergency stop, the grant, the
program, and that the control is still the same one.
"""

from __future__ import annotations

import secrets
import sqlite3
import sys
import threading
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import PureWindowsPath

from backend import audit, isolation, policy
from backend.contracts import Capability, Feature, PolicyDenied, Profile, ToolContext, ToolSpec
from backend.db import DEFAULT_DB_PATH
from backend.websearch import chat as web_chat

WINDOWS = sys.platform == "win32"
ASK_SECONDS = 90
LOOK, PRESS, TYPE = "desktop_look", "desktop_press", "desktop_type"
TOOLS = frozenset({LOOK, PRESS, TYPE})
# Cannot be allowed. A browser shows Sovereign itself, where the agent could press "Allow", and can send anything
# anywhere. The others run whatever is typed into them, or change the system.
NEVER = frozenset(f"{name}.exe" for name in (
    "chrome", "msedge", "firefox", "brave", "opera", "vivaldi", "iexplore", "chromium", "arc", "tor", "msedgewebview2",
    "cmd", "powershell", "pwsh", "powershell_ise", "windowsterminal", "wt", "conhost", "openconsole", "bash", "wsl",
    "mintty", "alacritty", "wezterm-gui", "putty", "python", "pythonw", "py", "node", "java", "javaw", "wscript",
    "cscript", "mshta", "rundll32", "mmc", "regedit", "taskmgr", "explorer", "systemsettings", "applicationframehost",
    "code", "cursor", "devenv", "idea64", "pycharm64", "control", "msconfig", "securityhealthhost", "sechealthui"))


@dataclass
class Ask:
    id: str
    actor: str
    session_id: str
    program: str
    window: str
    action: str  # "press" or "type"
    control: str
    text: str
    replaces: str
    answered: threading.Event = field(default_factory=threading.Event)
    allowed: bool = False


_lock = threading.Lock()
_asks: dict[str, Ask] = {}
_seen: dict[str, list] = {}  # chat to the controls it was shown last
_using: set[str] = set()  # chats with a desktop agent at work


def _connect() -> closing[sqlite3.Connection]:
    return closing(sqlite3.connect(DEFAULT_DB_PATH, timeout=30, isolation_level=None))


with _connect() as _connection:
    _connection.execute("CREATE TABLE IF NOT EXISTS desktop_apps (program TEXT PRIMARY KEY)")


def refusal(profile: Profile) -> str:
    """Why there is no desktop control here, or ""."""
    if not WINDOWS:
        return "Desktop control only works on Windows."
    decision = policy.feature_allowed(profile, Feature.DESKTOP_TOOLS)
    return "" if decision.allowed else decision.reason


# -------------------------------------------------------- allowed programs

def _name(program: str) -> str:
    return PureWindowsPath(program).name.lower()


def allowed() -> list[str]:
    """The paths the owner has allowed. NEVER is asked again: it may have grown since."""
    with _connect() as connection:
        rows = connection.execute("SELECT program FROM desktop_apps ORDER BY program").fetchall()
    return [program for (program,) in rows if _name(program) not in NEVER]


def _windows() -> list:
    from backend import desktop_windows

    return desktop_windows.windows()


def open_programs() -> list[dict]:
    """The programs with a window now, for the owner to choose from."""
    titles: dict[str, list[str]] = {}
    for window in _windows():
        if window.title and _name(window.program) not in NEVER:
            titles.setdefault(window.program, []).append(window.title)
    return [{"program": program, "titles": found} for program, found in sorted(titles.items())]


def allow(program: str, *, actor: str) -> None:
    if _name(program) in NEVER:
        raise ValueError("This program can never be allowed.")
    if program not in {window.program for window in _windows()}:  # so that no typed path gets in
        raise ValueError("This program has no open window.")
    audit.record("desktop.allow", actor=actor, outcome="allowed", target=_name(program))
    with _connect() as connection:
        connection.execute("INSERT OR IGNORE INTO desktop_apps VALUES (?)", (program,))


def forbid(program: str, *, actor: str) -> None:
    with _connect() as connection:
        connection.execute("DELETE FROM desktop_apps WHERE program = ?", (program,))
    # After the delete: a broken audit log must not keep it allowed.
    audit.record("desktop.forbid", actor=actor, outcome="info", target=_name(program))


# ------------------------------------------------------------- the question

@contextmanager
def using(session_id: str):
    """While an agent works, the stop button is shown. Afterwards nothing it saw is kept."""
    with _lock:
        _using.add(session_id)
    try:
        yield
    finally:
        with _lock:
            _using.discard(session_id)
            _seen.pop(session_id, None)


def running() -> list[str]:
    with _lock:
        return ["desktop control"] if _using else []


def waiting(actor: str) -> list[dict]:
    with _lock:
        return [{"id": ask.id, "program": ask.program, "window": ask.window, "action": ask.action,
                 "control": ask.control, "text": ask.text, "replaces": ask.replaces}
                for ask in _asks.values() if ask.actor == actor]


def decide(ask_id: str, allow_it: bool, *, actor: str) -> bool:
    """The owner's click. Works once. False when there is no such question (any more)."""
    with _lock:
        ask = _asks.get(ask_id)
        if ask is None or ask.actor != actor:
            return False
        del _asks[ask_id]
        ask.allowed = allow_it
    ask.answered.set()
    return True


def cancel(session_id: str) -> None:
    """The user cancelled the message: a question that still waits counts as refused."""
    with _lock:
        ending = [_asks.pop(key) for key in [key for key, ask in _asks.items() if ask.session_id == session_id]]
    for ask in ending:
        ask.answered.set()


def _agreed(ask: Ask) -> bool:
    end = time.monotonic() + ASK_SECONDS
    with _lock:
        _asks[ask.id] = ask
    while not ask.answered.wait(0.2):
        if isolation.stopped() or time.monotonic() > end:
            break
    with _lock:
        _asks.pop(ask.id, None)
    return ask.allowed


# --------------------------------------------------------------- the tools

def _check(context: ToolContext, tool: str) -> None:
    """Everything that can change while an agent works. The registry has asked before; this is asked again after a wait."""
    from backend.tools.registry import Registry

    if reason := refusal(context.profile):
        raise PolicyDenied(reason)
    if isolation.stopped():
        raise PolicyDenied("The emergency stop is on.")
    if Capability.DESKTOP not in Registry().granted(context.actor, tool):
        raise PolicyDenied("The permission was taken back.")
    if web_chat.has_web(context.session_id):
        raise PolicyDenied("This chat contains text from the web or another program. Start a new chat for this.")


def _look(context: ToolContext, arguments: dict) -> dict:
    _check(context, LOOK)
    name = arguments["app"].lower().removesuffix(".exe")
    programs = {program for program in allowed() if PureWindowsPath(program).stem.lower() == name}
    if not programs:
        raise PolicyDenied("The owner has not allowed an app with this name.")
    return _show(context, programs)


def _show(context: ToolContext, programs: set[str]) -> dict:
    from backend import desktop_windows

    found = [window for window in _windows() if window.program in programs]
    if not found:
        raise PolicyDenied("This app has no open window. The user has to open it.")
    controls = desktop_windows.read(found)
    with _lock:
        _seen[context.session_id] = [(next(w.program for w in found if w.pid == one.pid), one) for one in controls]
    lines = []
    for number, one in enumerate(controls):
        can = " and ".join(word for word, yes in (("press", one.can_press), ("type", one.can_type)) if yes)
        lines.append({"id": number, "kind": one.kind, "name": one.name,
                      **({"text": one.text} if one.text else {}), **({"can": can} if can else {})})
    return {"windows": [window.title for window in found], "controls": lines}


def _press(context: ToolContext, arguments: dict) -> dict:
    return _act(context, PRESS, arguments["id"], None)


def _type(context: ToolContext, arguments: dict) -> dict:
    return _act(context, TYPE, arguments["id"], arguments["text"])


def _act(context: ToolContext, tool: str, number: int, text: str | None) -> dict:
    from backend import desktop_windows

    _check(context, tool)
    with _lock:
        seen = _seen.get(context.session_id, [])
    if number >= len(seen):
        raise PolicyDenied("There is no control with this id. Call desktop_look first.")
    program, control = seen[number]
    if not (control.can_press if text is None else control.can_type):
        raise PolicyDenied("This control cannot be pressed." if text is None else "Nothing can be typed there.")
    if text is not None and text == control.text:
        raise PolicyDenied("This step is finished: exactly this text stands there already.")
    action = "press" if text is None else "type"
    agreed = _agreed(Ask(secrets.token_urlsafe(24), context.actor, context.session_id, program, control.window, action,
                         f"{control.kind} “{control.name}”", text or "", control.text if action == "type" else ""))
    details = {"session": context.session_id, "action": action}
    if not agreed:
        audit.record("desktop.act", actor=context.actor, outcome="refused", target=_name(program), details=details,
                     reason="the user did not allow it")
        raise PolicyDenied("The emergency stop is on." if isolation.stopped() else "The user did not allow this.")
    _check(context, tool)
    if program not in allowed():
        raise PolicyDenied("The owner does not allow this app any more.")
    audit.record("desktop.act", actor=context.actor, outcome="allowed", target=_name(program), details=details)
    try:
        answered = desktop_windows.operate(control, text)
    except desktop_windows.Gone:
        raise PolicyDenied("The window has changed since, so nothing was done. Call desktop_look again.") from None
    time.sleep(0.5)  # for the window to show what came of it
    what = f"{control.kind} “{control.name}”"
    done = f"Finished: {what} was pressed." if text is None else f"Finished: “{text[:100]}” now stands in {what}."
    if not answered:
        done = f"The app did not answer in time. It may have done it: {what}."
    try:
        return {**_show(context, {program}), "result": done}
    except PolicyDenied:
        return {"result": f"{done} The app has no open window now."}


def register_tools(registry, profile: Profile) -> None:
    """Without the feature there are no such tools."""
    if refusal(profile):
        return
    names = ", ".join(sorted({PureWindowsPath(program).stem for program in allowed()})) or "none yet"
    needs = frozenset({Capability.DESKTOP})
    registry.register(ToolSpec(
        LOOK, f"Show the windows and controls of an open app on this computer. Allowed apps: {names}.",
        {"type": "object", "properties": {"app": {"type": "string", "minLength": 1, "maxLength": 100}},
         "required": ["app"], "additionalProperties": False}, needs, _look))
    number = {"id": {"type": "integer", "minimum": 0, "maximum": 1000}}
    after = "The user is asked first. Afterwards the controls are shown again, with new ids."
    registry.register(ToolSpec(
        PRESS, f"Press one button or other control that desktop_look has shown. {after}",
        {"type": "object", "properties": number, "required": ["id"], "additionalProperties": False}, needs, _press))
    registry.register(ToolSpec(
        TYPE, f"Replace the whole text of one text box that desktop_look has shown. {after}",
        {"type": "object", "properties": {**number, "text": {"type": "string", "maxLength": 5000}},
         "required": ["id", "text"], "additionalProperties": False}, needs, _type))
