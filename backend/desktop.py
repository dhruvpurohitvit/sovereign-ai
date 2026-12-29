"""
Desktop control: an agent reads and operates the windows of programs the owner has allowed. Windows only, never in the
Confidential profile, and only for the owner.

Off until the owner turns it on, which gives the grants for the tools; turning it off takes them back.

What a model asks for is never enough. A press or a text waits until the owner has seen exactly what would happen and
has clicked "Allow". For an app where the owner wants to be asked about risky actions only, code decides what is not
risky, from a short list; everything it does not know is asked. Before anything is done, all is checked again: the
emergency stop, the grant, the program, and that the control is still the same one.
"""

from __future__ import annotations

import re
import secrets
import sqlite3
import sys
import threading
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import PureWindowsPath

from backend import audit, desktop_browser, egress, isolation, policy, store
from backend.contracts import Capability, Feature, PolicyDenied, Profile, ToolContext, ToolSpec
from backend.db import DEFAULT_DB_PATH
from backend.websearch import chat as web_chat

WINDOWS = sys.platform == "win32"
ASK_SECONDS = 90
OPEN_SECONDS = 15
LOADING_SECONDS = 2
LOOK, PRESS, TYPE, VISIT = "desktop_look", "desktop_press", "desktop_type", "desktop_visit"
TOOLS = frozenset({LOOK, PRESS, TYPE, VISIT})
# Cannot be allowed. A browser shows Sovereign itself, where the agent could press "Allow", and can send anything
# anywhere. The others run whatever is typed into them, or change the system.
NEVER = frozenset(f"{name}.exe" for name in (
    "chrome", "msedge", "firefox", "brave", "opera", "vivaldi", "iexplore", "chromium", "arc", "tor", "msedgewebview2",
    "librewolf", "waterfox", "zen", "floorp", "thorium", "palemoon", "duckduckgo", "hyper", "warp", "tabby", "windsurf",
    "code - insiders", "vscodium", "zed",
    "cmd", "powershell", "pwsh", "powershell_ise", "windowsterminal", "wt", "conhost", "openconsole", "bash", "wsl",
    "mintty", "alacritty", "wezterm-gui", "putty", "python", "pythonw", "py", "node", "java", "javaw", "wscript",
    "cscript", "mshta", "rundll32", "mmc", "regedit", "taskmgr", "explorer", "systemsettings", "applicationframehost",
    "code", "cursor", "devenv", "idea64", "pycharm64", "control", "msconfig", "securityhealthhost", "sechealthui",
    "shellexperiencehost", "startmenuexperiencehost", "searchhost", "shellhost", "lockapp", "msinfo32", "services",
    "wifitask", "netplwiz", "credentialuibroker", "consent"))
# These do what is typed into them, so they are asked about every time.
ALWAYS_ASK = frozenset({"claude.exe", "chatgpt.exe", "codex.exe", "docker desktop.exe"})
_PLAYERS = frozenset({"spotify.exe", "microsoft.media.player.exe", "vlc.exe", "applemusic.exe", "itunes.exe"})
# Refused in every app, whoever agrees: the connections and the protection of this computer.
_FORBIDDEN = re.compile(r"wi-?fi|wlan|bluetooth|air ?plane|flight mode|mobile data|hotspot|\bvpn\b|firewall|defender|"
                        r"anti-?virus|real-time protection|shut.?down|power off|(restart|reboot).*(computer|pc|windows|now)", re.IGNORECASE)
# What an app may do without a question when the owner chose "only risky". Exact names: "Search" is here, "Send" is not.
_HARMLESS = frozenset((
    "play", "pause", "next", "previous", "search", "back", "forward", "home", "zoom in", "zoom out", "mute", "unmute",
    "clear search field"))
_CALCULATOR = frozenset((  # harmless only there: "Clear" may empty a list elsewhere, and digits may dial a number
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "plus", "minus",
    "multiply by", "divide by", "equals", "percent", "square root", "square", "decimal separator", "clear", "clear entry"))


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
    return closing(store.connect(DEFAULT_DB_PATH, each_saved=True))


def create_tables(connection: sqlite3.Connection) -> None:
    connection.execute("CREATE TABLE IF NOT EXISTS desktop_programs (key TEXT PRIMARY KEY, program TEXT NOT NULL, "
                       "risky_only INTEGER NOT NULL DEFAULT 0)")


with _connect() as _connection:
    create_tables(_connection)


def refusal(profile: Profile) -> str:
    """Why there is no desktop control here, or ""."""
    if not WINDOWS:
        return "Desktop control only works on Windows."
    decision = policy.feature_allowed(profile, Feature.DESKTOP_TOOLS)
    return "" if decision.allowed else decision.reason


# -------------------------------------------------------- allowed programs

def _name(program: str) -> str:
    return PureWindowsPath(program).name.lower()


def _never(program: str) -> bool:
    """Also python3.12.exe, and a program that is itself a VPN or a firewall."""
    name = _name(program)
    return name in NEVER or re.match(r"(python|node|java)w?[\d.]*\.exe$", name) is not None or \
        "vpn" in name or _FORBIDDEN.search(name.removesuffix(".exe")) is not None


@dataclass(frozen=True)
class App:
    key: str  # opens it: a path, or the id of an app from the Store
    program: str  # its path when it was allowed
    risky_only: bool

    @property
    def name(self) -> str:
        return PureWindowsPath(self.program).stem


def allowed() -> list[App]:
    """What the owner has allowed. NEVER is asked again: it may have grown since."""
    with _connect() as connection:
        rows = connection.execute("SELECT key, program, risky_only FROM desktop_programs ORDER BY program").fetchall()
    return [App(key, program, bool(risky) and _name(program) not in ALWAYS_ASK) for key, program, risky in rows
            if not _never(program)]


def _windows() -> list:
    from backend import desktop_windows

    return desktop_windows.windows()


def open_programs() -> list[dict]:
    """The programs with a window now, for the owner to choose from."""
    found: dict[str, dict] = {}
    for window in _windows():
        if window.title and not _never(window.program):
            found.setdefault(window.key, {"key": window.key, "program": window.program, "titles": []})
            found[window.key]["titles"].append(window.title)
    if desktop_browser.find():  # it needs no open window: nobody could have opened it
        found[desktop_browser.KEY] = {"key": desktop_browser.KEY, "program": desktop_browser.PROGRAM,
                                      "titles": ["Chrome with an empty profile, without your sign-ins"]}
    return sorted(found.values(), key=lambda one: one["program"])


def allow(key: str, risky_only: bool | None = None, *, actor: str) -> None:
    """Allow an app, or change when it asks."""
    program = next((app.program for app in allowed() if app.key == key), None) or \
        next((window.program for window in _windows() if window.key == key), None)  # so that no typed path gets in
    if program is None and key == desktop_browser.KEY and desktop_browser.find():
        program = desktop_browser.PROGRAM
    if program is None:
        raise ValueError("This app has no open window. Open it first.")
    if _never(program):
        raise ValueError("This program can never be allowed.")
    if risky_only is None:
        risky_only = _name(program) not in ALWAYS_ASK
    if risky_only and _name(program) in ALWAYS_ASK:
        raise ValueError("This app does what is typed into it, so every action is asked.")
    audit.record("desktop.allow", actor=actor, outcome="allowed", target=_name(program),
                 details={"asks": "risky actions only" if risky_only else "every action"})
    with _connect() as connection:
        connection.execute("INSERT INTO desktop_programs VALUES (?, ?, ?) ON CONFLICT (key) DO UPDATE SET "
                           "program = excluded.program, risky_only = excluded.risky_only", (key, program, risky_only))


def forbid(key: str, *, actor: str) -> None:
    with _connect() as connection:
        connection.execute("DELETE FROM desktop_programs WHERE key = ?", (key,))
    # After the delete: a broken audit log must not keep it allowed.
    audit.record("desktop.forbid", actor=actor, outcome="info", target=_name(key))


# --------------------------------------------------------------- the switch

def is_on(actor: str) -> bool:
    from backend.tools.registry import Registry

    registry = Registry()
    return all(Capability.DESKTOP in registry.granted(actor, tool) for tool in TOOLS)


def switch(on: bool, registry, *, actor: str) -> None:
    """The big button. It is nothing but the grants for the tools, so that no second setting can say something else."""
    for tool in sorted(TOOLS):
        if on:
            registry.grant(actor, tool, Capability.DESKTOP, granted_by=actor)
        else:
            registry.revoke(actor, tool, revoked_by=actor)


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


def _harmless(program: str, control, text: str | None) -> bool:
    name = control.name.strip().casefold()
    if program == desktop_browser.PROGRAM and text is None:  # any page can call its button "Search"
        return control.kind == "link" and desktop_browser.is_public(control.text)
    if text is not None:  # into a search box, and nothing is lost
        return re.search(r"\bsearch\b", name) is not None or name == "what do you want to play?"  # Spotify's search box
    return control.kind == "tab" or (control.kind == "button" and (
        name in _HARMLESS or name.startswith("play ") and _name(program) in _PLAYERS
        or _name(program) == "calculatorapp.exe" and name in _CALCULATOR))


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
    keys = {app.key for app in allowed() if app.name.lower() == name}
    if not keys:
        raise PolicyDenied("The owner has not allowed an app with this name.")
    if not any(window.key in keys for window in _windows()):
        if desktop_browser.KEY in keys:
            egress.open_browser(desktop_browser.command())
        else:
            egress.open_app(min(keys))
        end = time.monotonic() + OPEN_SECONDS
        while not any(window.key in keys for window in _windows()):
            if time.monotonic() > end or isolation.stopped():
                raise PolicyDenied("The app did not open.")
            time.sleep(0.2)
        return _settled(context, keys, 3)
    return _show(context, keys)


def _settled(context: ToolContext, keys: set[str], seconds: float) -> dict:
    """An app shows its window before it is ready: go on when it has not changed for a moment."""
    before, end = None, time.monotonic() + seconds
    while True:
        time.sleep(0.4)
        seen = _show(context, keys)
        # More than minimize, maximize and close.
        if seen["controls"] == before and len(before) > 3 or time.monotonic() > end:
            return seen
        before = seen["controls"]


def _visit(context: ToolContext, arguments: dict) -> dict:
    """Open a site or a search in the separate Chrome. The words come from the user, never from a window."""
    _check(context, VISIT)
    if desktop_browser.KEY not in {app.key for app in allowed()}:
        raise PolicyDenied("The owner has not allowed the separate Chrome.")
    url = desktop_browser.address(arguments["target"], arguments["prompt"])
    titles = [window.title for window in _windows() if window.key == desktop_browser.KEY]
    egress.open_browser(desktop_browser.command(url))
    end = time.monotonic() + OPEN_SECONDS
    while (now := [window.title for window in _windows() if window.key == desktop_browser.KEY]) in ([], titles):
        if isolation.stopped() or time.monotonic() > end:
            raise PolicyDenied("The page did not open.")
        time.sleep(0.2)
    del now
    what = "the search" if url.startswith(desktop_browser.SEARCH) else url
    return {**_settled(context, {desktop_browser.KEY}, 5), "result": f"Finished: {what} is open in the separate Chrome."}


def _show(context: ToolContext, keys: set[str]) -> dict:
    from backend import desktop_windows

    found = [window for window in _windows() if window.key in keys]
    if not found:
        raise PolicyDenied("This app has no open window.")
    # Started twice, an app has every button twice. Windows lists the window in front first: use only that copy.
    found = [window for window in found if window.pid == found[0].pid]
    controls = desktop_windows.read(found)
    with _lock:
        _seen[context.session_id] = [(next(w for w in found if w.pid == one.pid), one) for one in controls]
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
    window, control = seen[number]
    program = window.program
    if not (control.can_press if text is None else control.can_type):
        raise PolicyDenied("This control cannot be pressed." if text is None else "Nothing can be typed there.")
    if text is not None and text == control.text:
        return {"result": "Exactly this text stands there already."}
    if _FORBIDDEN.search(control.name):
        raise PolicyDenied("Connections and protection of this computer are never changed by an agent.")
    app = next((app for app in allowed() if app.key == window.key), None)
    if app is None:
        raise PolicyDenied("The owner does not allow this app any more.")
    if control.kind == "link" and control.text.startswith("http") and not desktop_browser.is_public(control.text):
        raise PolicyDenied("Links to this computer or network are not opened.")
    action = "press" if text is None else "type"
    unasked = app.risky_only and _harmless(program, control, text)
    agreed = unasked or _agreed(Ask(secrets.token_urlsafe(24), context.actor, context.session_id, program, control.window, action,
                         f"{control.kind} “{control.name}”" + (f" to {control.text}" if control.kind == "link" else ""), text or "", control.text if action == "type" else ""))
    details = {"session": context.session_id, "action": action, "asked": not unasked}
    if not agreed:
        audit.record("desktop.act", actor=context.actor, outcome="refused", target=_name(program), details=details,
                     reason="the user did not allow it")
        raise PolicyDenied("The emergency stop is on." if isolation.stopped() else "The user did not allow this.")
    _check(context, tool)
    if window.key not in {one.key for one in allowed()}:
        raise PolicyDenied("The owner does not allow this app any more.")
    audit.record("desktop.act", actor=context.actor, outcome="allowed", target=_name(program), details=details)
    try:
        answered = desktop_windows.operate(control, text)
    except desktop_windows.Gone:
        raise PolicyDenied("The window has changed since, so nothing was done.") from None
    time.sleep(0.5)  # for the window to show what came of it
    what = f"{control.kind} “{control.name}”"
    done = f"Finished: {what} was pressed." if text is None else f"Finished: “{text[:100]}” now stands in {what}."
    if not answered:
        done = f"The app did not answer in time. It may have done it: {what}."
    try:
        return {**_show(context, {window.key}), "result": done}
    except PolicyDenied:
        return {"result": f"{done} The app has no open window now."}


def register_tools(registry, profile: Profile) -> None:
    """Without the feature there are no such tools."""
    if refusal(profile):
        return
    names = ", ".join(sorted({app.name for app in allowed()})) or "none yet"
    needs = frozenset({Capability.DESKTOP})
    registry.register(ToolSpec(
        LOOK, f"Show the windows and controls of an app on this computer. Opens the app when it is closed. Allowed apps: {names}.",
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
    registry.register(ToolSpec(
        VISIT, "Open a site or a web search in the separate Chrome, which has an empty profile. The words go to the internet.",
        {"type": "object", "properties": {"target": {"type": "string", "minLength": 1, "maxLength": 300},
                                          "prompt": {"type": "string", "maxLength": 50_000}},
         "required": ["target", "prompt"], "additionalProperties": False}, needs, _visit))
