"""
The Privacy Proof: what this server blocked, which exceptions were opened, and a self-test that tries to get out.

Everything here is read from the audit log or asked from the module that enforces the rule; nothing is assumed.
A test that did not run is "not tested here", never "passed".

The report is meant to be shown to others. The audit log may hold paths, host names and other free text, so
only our own words, IP addresses, user names, tool programs' short names, times and counts are taken from it.
"""

from __future__ import annotations

import ipaddress
import json
import platform
import secrets
import socket
import sys
import tempfile
from collections import deque
from datetime import datetime, timezone
from html import escape
from pathlib import Path

from backend import audit, egress, isolation, model_config, ollama_guard, policy
from backend.contracts import AuditUnavailable, Capability, ChildSpec, IsolationError, ToolContext, ToolSpec
from backend.logger import log
from backend.tools.registry import Registry
from backend.websearch import settings

ROOT = Path(__file__).resolve().parent.parent
THREAT_MODEL = ROOT / "docs" / "THREAT_MODEL.md"
SHOWN = 50  # newest entries of each list; the counts cover the whole log

# Reserved by RFC 7526 and RFC 2606: no service lives there. The documentation addresses such as 192.0.2.1 cannot
# be used, because Python counts them as private and the firewall allows the private network.
ADDRESS = "192.88.99.1"
NAME = "sovereign-self-test.invalid"

PASSED, FAILED, NOT_TESTED = "passed", "FAILED", "not tested here"

EXCEPTIONS = {
    "egress.window": "Internet window",
    "search.switch": "Web search switched on",
    "search.query": "Web search sent",
    "search.fetch": "Web page fetched",
    "tool.grant": "Tool permission granted",
    "mcp.approve": "Outside tool server or tool approved",
    "sandbox.allow": "Python in the browser allowed again after a stop",
    "desktop.open": "App opened for desktop control",
    "docker.open": "Docker opened",
    "speech.download": "Speech program and model downloaded",
    "docker.download": "Language box for Docker downloaded",
    "child.allow_again": "Emergency stop taken back",
}


# ------------------------------------------------------------ from the log

def _blocked(entry: dict) -> dict:
    shown = egress._shown(entry)  # an entry of an earlier version keeps its original time
    target, kind = shown["target"], shown["reason"].split(" ")[0]
    host, _, port = target.rpartition(":")
    try:
        where = f"{ipaddress.ip_address(host)} port {int(port)}"
    except ValueError:  # a host name can carry private words, and a program's path names files
        where = "name left out, see the audit log"
    kinds = {"connection": "Connection", "datagram": "Datagram", "name": "Name lookup", "child": "Program start"}
    return {"at": shown["at"], "kind": kinds.get(kind, "Other"), "target": where,
            "self_test": host == ADDRESS or target == NAME}


def _exception(entry: dict) -> dict:
    what, by = EXCEPTIONS[entry["event"]], entry["actor"]
    if entry["event"] == "egress.window":
        # What follows the colon is the name of a model or a file.
        what, by = f"{what}: {entry['reason'].split(':')[0][:60]}", "the owner (nobody else can start this)"
    return {"at": egress._shown(entry)["at"], "what": what, "by": by}


def _child(entry: dict) -> dict:
    reason = entry["reason"]  # can hold a path, so only its meaning is shown
    if entry["outcome"] == "allowed":
        probe = "The probe could not reach any network, so it was started"
    elif "emergency stop" in reason:
        probe = "Not started: the emergency stop was on"
    elif "reached this computer" in reason or "not clearly refused" in reason:
        probe = "Not started: the probe was not clearly cut off from the network"
    else:
        probe = "Not started: the isolation could not be set up"
    return {"at": entry["at"], "name": entry["target"], "started": entry["outcome"] == "allowed", "probe": probe}


def _history() -> dict:
    counts = {"blocked": 0, "self_test": 0, "exceptions": 0, "children": 0}
    lists = {name: deque(maxlen=SHOWN) for name in ("blocked", "exceptions", "children")}
    last = None

    def add(name: str, item: dict) -> None:
        counts[name] += 1
        lists[name].appendleft(item)

    for entry in audit.entries():
        try:
            event = entry["event"]
            if event == "egress.blocked":
                item = _blocked(entry)
                counts["self_test"] += item["self_test"]
                add("blocked", item)
            elif event in EXCEPTIONS and entry["outcome"] == "allowed":
                add("exceptions", _exception(entry))
            elif event == "child.start":
                add("children", _child(entry))
            elif event == "proof.self_test" and "results" in entry["details"]:
                last = {"at": entry["at"], "by": entry["actor"], "results": entry["details"]["results"]}
        except (AttributeError, KeyError, TypeError, ValueError):
            continue  # somebody changed this entry. The page must still open, because it says that the log is broken.
    return {"counts": counts, **{name: list(items) for name, items in lists.items()}, "self_test": last}


# --------------------------------------------------------------- the state

def _ollama() -> tuple[str, bool, str]:
    if not ollama_guard.is_this_computer(model_config.OLLAMA_URL):
        return "not isolated", False, "OLLAMA_HOST names another computer, and chats are sent there."
    if sys.platform != "win32":
        return "not isolated", False, "Sovereign can isolate Ollama on Windows only."
    if not ollama_guard.ACTIVE:
        return "not isolated", False, "It is turned off with SOVEREIGN_OFFLINE_GUARD=0."
    if model_config.OLLAMA_URL.removeprefix("http://") != ollama_guard.ADDRESS:
        return "not isolated", False, "Sovereign uses an Ollama that is not its own private copy."
    try:
        with egress.starting_child():
            problem = ollama_guard.problem()
    except OSError as error:
        return "unknown", False, f"The check did not work ({type(error).__name__})."
    if problem:
        return "not isolated", False, f"{problem[0].upper()}{problem[1:]}."
    return "isolated", True, "The firewall rules are there and a test connection was stopped. Name lookups work."


def _web_search() -> tuple[str, bool, str]:
    if not settings.enabled():
        return "not available", True, "The profile or the settings of this server turn it off."
    from backend.websearch import flow  # creates its file, so only when web search is in use

    on = flow.status()["on"]
    return ("on" if on else "off"), not on, "A text leaves only after a person has approved it."


def _audit_chain() -> tuple[str, bool, str]:
    try:
        checked = audit.verify()
    except AuditUnavailable:
        return "unknown", False, "The audit log cannot be read."
    if not checked.ok:
        return "BROKEN", False, f"Entry {checked.first_bad} was changed, removed or damaged."
    lost = [entry["at"] for entry in audit.entries() if entry["event"] == "audit.head_lost"]
    if lost:
        return "UNSURE", False, (f"The {checked.entries} entries fit together, but audit.head was missing on {lost[-1][:10]}. "
                                 "Entries from before that may have been removed.")
    return "intact", True, f"{checked.entries} entries checked."


def _state() -> list[dict]:
    """`good` is True, False, or None for something that is neither."""
    firewall, stopped = egress.is_installed(), isolation.stopped()
    running, grants = isolation.running(), len(Registry().grants())
    rows = [
        ("Outbound firewall", "on" if firewall else "OFF", firewall,
         "This computer and the private network stay reachable. Everything else is refused."),
        ("Ollama, which runs the models", *_ollama()),
        ("Web search", *_web_search()),
        ("Tools", f"{grants} permissions granted", None,
         f"Running now: {', '.join(running)}." if running else "No outside program is running."),
        ("Emergency stop", "on" if stopped else "off", None,
         "No isolated program can start." if stopped else "Isolated programs may start."),
        ("Profile", settings.profile().value, None, "Confidential is the stricter one, and the default."),
        ("Audit log", *_audit_chain()),
    ]
    return [dict(zip(("name", "value", "good", "detail"), row)) for row in rows]


def _version() -> str:
    try:
        version = json.loads((ROOT / "frontend-react" / "package.json").read_text(encoding="utf-8"))["version"]
    except (OSError, ValueError, KeyError):
        return "unknown"
    try:  # git itself may not be started from here, and an installed copy has no .git
        head = (ROOT / ".git" / "HEAD").read_text().strip()
        commit = (ROOT / ".git" / head[5:]).read_text().strip() if head.startswith("ref: ") else head
    except OSError:
        return version
    return f"{version}, commit {commit[:12]}"


def overview() -> dict:
    """Everything on the page. Raises AuditUnavailable when the log cannot be read."""
    # Python calls Windows 11 release "10"; the version holds the build number.
    system = platform.version() if sys.platform == "win32" else platform.release()
    return {
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "version": _version(),
        "computer": f"{platform.system()} {system}, {platform.machine()}, "
                    f"Python {platform.python_version()}",
        "state": _state(),
        **_history(),
    }


# ------------------------------------------------------------- the self-test

def _must_be_refused(attempt) -> tuple[str, str]:
    if not egress.is_installed():
        return FAILED, "The outbound firewall is off, so nothing would have stopped this. Nothing was sent."
    if egress.is_local_ip(ADDRESS):
        return NOT_TESTED, "This version of Python counts the test address as private."
    try:
        attempt()
    except OSError as error:
        if "Sovereign blocked" in str(error):  # and not merely a computer that is offline
            return PASSED, "The firewall refused it before anything was sent."
    return FAILED, "The firewall did not refuse it."


def _connection() -> tuple[str, str]:
    def attempt():
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(2)
            sock.connect((ADDRESS, 443))
    return _must_be_refused(attempt)


def _datagram() -> tuple[str, str]:
    def attempt():
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.sendto(b"self-test", (ADDRESS, 53))
    return _must_be_refused(attempt)


def _lookup() -> tuple[str, str]:
    return _must_be_refused(lambda: socket.getaddrinfo(NAME, 443))


def _isolated_child() -> tuple[str, str]:
    if sys.platform not in ("win32", "linux"):
        return NOT_TESTED, "Programs cannot be isolated on this system, so Sovereign starts none."
    if isolation.stopped():
        return NOT_TESTED, "The emergency stop is on, so no program may start."
    try:
        isolation.prove(ChildSpec("self-test", sys.executable))
    except IsolationError as error:  # its text can hold paths
        log.error(f"Self-test: {error}")
        return FAILED, "The isolation could not be proven, so no outside program will start. See the server log."
    return PASSED, "A test program in the same isolation could not reach this computer or the internet."


def _other_users_documents() -> tuple[str, str]:
    """Two made-up users each get a note in the real index. One then asks for the other's."""
    from backend import rag_engine  # slow to import

    try:
        engine = rag_engine.get_rag_engine()
    except FileNotFoundError:
        return NOT_TESTED, "The document search model is not on this computer, so nothing can be searched."
    mark = secrets.token_hex(8)
    first, second = (f"self-test {mark} {number}" for number in (1, 2))  # accounts cannot have spaces in their name
    try:
        with tempfile.TemporaryDirectory() as folder:
            for owner in (first, second):
                note = Path(folder, f"{owner}.txt")
                note.write_text(f"The secret word of {owner} is written here.", encoding="utf-8")
                engine.ingest_document(str(note), owner)
        question = f"What is the secret word of {first}?"
        own = [hit.text for hit in engine.search(question, first)]
        others = [hit.text for hit in engine.search(question, second)]
    finally:
        for owner in (first, second):
            engine.delete_owner_documents(owner)
    if any(first in text for text in others):
        return FAILED, "One user's search returned another user's text."
    if not any(first in text for text in own) or not any(second in text for text in others):
        return NOT_TESTED, "The search did not find a user's own note either, so this shows nothing."
    return PASSED, "Each of two made-up users found their own note and not the other's."


def _tool_without_permission() -> tuple[str, str]:
    ran = []
    tool = ToolSpec("self_test", "Does nothing.", {"type": "object", "additionalProperties": False},
                    frozenset({Capability.READ}), lambda *_: ran.append(True))
    registry = Registry()
    registry.register(tool)
    context = ToolContext(f"self-test {secrets.token_hex(8)}", "")
    result = registry.call(tool.name, {}, context)
    if ran or result.ok:
        return FAILED, "The tool ran without a permission."
    if result.error != policy.tool_allowed(tool, context, frozenset()).reason:
        return NOT_TESTED, "The tool did not run, but not because of the missing permission."
    return PASSED, "The tool did not run, because nobody had granted it anything."


TESTS = {
    "Open a connection to the internet": _connection,
    "Send a datagram to the internet": _datagram,
    "Look up a name on the internet": _lookup,
    "Get out of an isolated program": _isolated_child,
    "Read another user's documents": _other_users_documents,
    "Use a tool without a permission": _tool_without_permission,
}


def self_test(actor: str) -> list[dict]:
    """Run every test and keep the result in the audit log. Raises AuditUnavailable when that cannot be written."""
    audit.record("proof.self_test", actor=actor, outcome="allowed", reason="started")
    results = []
    for name, test in TESTS.items():
        try:
            result, reason = test()
        except Exception as error:  # only the kind: the message may hold a path
            log.error(f"Self-test: {name}: {error}")
            result, reason = NOT_TESTED, f"The test itself stopped ({type(error).__name__}). See the server log."
        results.append({"name": name, "result": result, "reason": reason})
    audit.record("proof.self_test", actor=actor, outcome="info", reason="finished", details={"results": results})
    return results


# -------------------------------------------------------------- the report

def known_gaps() -> list[tuple[str, str]]:
    """The whole part about threats, not a selection: a gap that nobody marked as one must not go missing."""
    try:
        text = THREAT_MODEL.read_text(encoding="utf-8")
    except OSError:
        return []
    threats = text.partition("\n## Threats\n")[2].partition("\n## ")[0]
    return [(title.strip(), body.strip()) for title, _, body in
            (part.partition("\n") for part in threats.split("\n### ")[1:])]


_STYLE = """
body { font: 16px/1.5 system-ui, sans-serif; max-width: 60rem; margin: 2rem auto; padding: 0 1rem; color: #111; }
table { border-collapse: collapse; width: 100%; } caption { text-align: left; color: #444; }
th, td { border: 1px solid #999; padding: .3rem .5rem; text-align: left; vertical-align: top; }
pre { white-space: pre-wrap; overflow-wrap: anywhere; font-size: .85rem; }
"""


def _table(caption: str, headings: tuple, rows: list[tuple]) -> str:
    if not rows:
        return f"<p>{escape(caption)} None.</p>"
    head = "".join(f'<th scope="col">{escape(heading)}</th>' for heading in headings)
    body = "".join("<tr>" + "".join(f"<td>{escape(str(cell))}</td>" for cell in row) + "</tr>\n" for row in rows)
    return f"<table><caption>{escape(caption)}</caption><thead><tr>{head}</tr></thead><tbody>\n{body}</tbody></table>"


def report() -> str:
    """One HTML file without scripts, pictures or links. Every value goes through escape()."""
    data = overview()
    counts, tested = data["counts"], data["self_test"]
    latest = f"The newest {SHOWN} at most are listed."
    if tested:
        test = _table(f"Run at {tested['at']} by {tested['by']}.", ("Attempt", "Result", "Why"),
                      [(row["name"], row["result"], row["reason"]) for row in tested["results"]])
    else:
        test = "<p>There is no finished self-test in the audit log.</p>"
    gaps = "".join(f"<h3>{escape(title)}</h3>\n<pre>{escape(body)}</pre>\n" for title, body in known_gaps()) \
        or "<p>docs/THREAT_MODEL.md is missing from this installation, so the known gaps cannot be listed.</p>"
    marks = {True: "good", False: "needs attention", None: ""}
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<meta name="viewport" content="width=device-width"><title>Sovereign AI: privacy report</title>
<style>{_STYLE}</style></head><body>
<h1>Sovereign AI: privacy report</h1>
<p>Made {escape(data['at'])}. Version {escape(data['version'])}. Computer: {escape(data['computer'])}.</p>
<p>This is evidence from one computer at one moment, not a guarantee and not a certificate. The known gaps are at the
end. Host names, paths and chat contents are left out on purpose.</p>
<h2>State when this report was made</h2>
{_table("", ("Part", "State", "Judgement", "Details"),
        [(row["name"], row["value"], marks[row["good"]], row["detail"]) for row in data["state"]])}
<h2>Self-test</h2>
{test}
<h2>Blocked attempts to get out</h2>
{_table(f"{counts['blocked']} in the audit log, {counts['self_test']} of them made by the self-test. {latest}",
        ("Time", "Kind", "Destination", "Made by the self-test"),
        [(row["at"], row["kind"], row["target"], "yes" if row["self_test"] else "") for row in data["blocked"]])}
<h2>Exceptions that were opened</h2>
{_table(f"{counts['exceptions']} in the audit log. {latest}", ("Time", "What", "By"),
        [(row["at"], row["what"], row["by"]) for row in data["exceptions"]])}
<h2>Outside programs and their isolation</h2>
<p>Ollama and Docker are not in this list. They are started in another way, without this probe.</p>
{_table(f"{counts['children']} starts in the audit log. {latest}", ("Time", "Program", "What the probe said"),
        [(row["at"], row["name"], row["probe"]) for row in data["children"]])}
<h2>Threats and known gaps</h2>
<p>From docs/THREAT_MODEL.md, as it came with this version.</p>
{gaps}
</body></html>
"""
