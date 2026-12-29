"""
The owner's list of installed MCP servers, and the only code that starts them.

    servers.add("notes", program, args, readable=(folder,), actor=owner)
    review = servers.review("notes")                      # show it to the owner
    servers.approve("notes", review.seen, actor=owner)    # now it may run
    for tool in servers.inspect("notes", actor=owner, profile=profile): ...   # show each tool
    servers.approve_tool("notes", tool.name, tool.seen, {Capability.READ}, actor=owner)

`seen` is a hash of exactly what was shown. An approval names it, so nothing can be swapped between looking and
approving. Before every start the program and the scripts named in its arguments are hashed again, and before every
call the server's tools are listed again. What is no longer the same is switched off until the owner approves it anew,
also when it changes back.

Every start goes through backend.isolation, so no server has a network. Approvals are read from the database for each
call, so taking one back works at once; a server that is running is ended.

A script is hashed together with everything in its folder, because it loads modules from there. Not covered: modules
from other folders (`python -m name`, a global node_modules), DLLs beside the program, and files in a folder the server
may write to. The review names what the owner cannot rely on.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
from collections.abc import Iterable, Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from backend import audit, isolation, policy, store
from backend.contracts import Capability, ChildSpec, Feature, IsolationError, PolicyDenied, Profile
from backend.store import DEFAULT_DB_PATH, PROJECT_ROOT
from backend.mcp.client import Limits, McpClient, McpError

_SERVER_NAME = re.compile(r"[a-z0-9_-]{1,32}")  # no dot, so mcp.<server>.<tool> can be read in one way only
MAX_FILES = 20_000  # in the folder of a script
MAX_FOLDER_BYTES = 500_000_000
_NOT_APPROVED = "It has not been approved yet."


@dataclass(frozen=True)
class Server:
    name: str
    program: str
    args: tuple[str, ...]
    readable: tuple[str, ...]
    writable: tuple[str, ...]
    local_only: bool = False  # the owner's word: its results hold no text from strangers (see agents.py)
    approved: bool = False
    reason: str = ""  # why it is off


@dataclass(frozen=True)
class Review:
    """What the owner decides about, and the hash that stands for it."""

    server: Server
    files: Mapping[str, str]  # path -> SHA-256 of the program, the scripts in its arguments, and their folders
    seen: str
    warnings: tuple[str, ...] = ()  # what the hashes do not cover


@dataclass(frozen=True)
class Tool:
    """Name, description, schema and annotations are the server's own words: show them as text, never as markup."""

    server: str
    name: str
    description: str
    schema: Mapping[str, Any]
    seen: str  # hash of name, description and schema
    capabilities: frozenset[Capability] = frozenset()  # given by the owner; empty: not approved
    reason: str = field(default="", compare=False)  # why it is off
    annotations: Mapping[str, Any] = field(default_factory=dict, compare=False)  # claims, only to be shown


def create_tables(connection: sqlite3.Connection) -> None:
    connection.execute("CREATE TABLE IF NOT EXISTS mcp_servers (name TEXT PRIMARY KEY, spec TEXT NOT NULL, "
                       "approved TEXT, reason TEXT NOT NULL)")
    connection.execute("CREATE TABLE IF NOT EXISTS mcp_tools (server TEXT NOT NULL, name TEXT NOT NULL, "
                       "definition TEXT NOT NULL, annotations TEXT NOT NULL, seen TEXT NOT NULL, "
                       "capabilities TEXT NOT NULL, reason TEXT NOT NULL, PRIMARY KEY (server, name))")


class Servers:
    """Safe to use from several threads. Call close() at shutdown."""

    def __init__(self, db_path: str | None = None, limits: Limits = Limits()):
        self._db_path, self._limits = str(db_path or DEFAULT_DB_PATH), limits
        self._lock = threading.Lock()  # guards the three below
        self._running: dict[str, McpClient] = {}
        self._starting: dict[str, threading.Lock] = {}  # one start at a time per server
        self._closed = False
        with closing(self._connect()) as connection, connection:
            create_tables(connection)

    # ------------------------------------------------------------ the list

    def add(self, name: str, program: str, args: Iterable[str] = (), *, readable: Iterable[str] = (),
            writable: Iterable[str] = (), local_only: bool = False) -> None:
        """Put a server on the list, switched off. Raises ValueError. To change one, remove it and add it again."""
        server = Server(name, program, tuple(args), tuple(readable), tuple(writable), local_only is True)
        if not isinstance(name, str) or not _SERVER_NAME.fullmatch(name):
            raise ValueError("A server name has 1 to 32 small letters, digits, hyphens or underscores.")
        self._check_paths(server)
        spec = {key: getattr(server, key) for key in ("program", "args", "readable", "writable", "local_only")}
        try:
            with closing(self._connect()) as connection, connection:
                connection.execute("INSERT INTO mcp_servers VALUES (?, ?, NULL, ?)",
                                   (name, json.dumps(spec), _NOT_APPROVED))
        except sqlite3.IntegrityError:
            raise ValueError(f"There already is a server named {name}.") from None

    def remove(self, name: str, *, actor: str) -> None:
        """Forget the server, its tools and every approval."""
        with closing(self._connect()) as connection, connection:
            connection.execute("DELETE FROM mcp_servers WHERE name = ?", (name,))
            connection.execute("DELETE FROM mcp_tools WHERE server = ?", (name,))
        self._stop(name, actor, "The server was removed.", always_record=True)

    def list(self) -> list[Server]:
        with closing(self._connect()) as connection:
            return [_server(row) for row in connection.execute(f"{_SELECT_SERVER} ORDER BY name")]

    def tools(self, name: str | None = None) -> list[Tool]:
        """Every known tool, or those of one server, as they were last seen. Starts nothing."""
        with closing(self._connect()) as connection:
            rows = connection.execute(f"{_SELECT_TOOL} WHERE CAST(? AS TEXT) IS NULL OR server = ? ORDER BY server, name",
                                      (name, name))
            return [_tool(row) for row in rows]

    # ------------------------------------------------------------ approval

    def review(self, name: str) -> Review:
        """Hash the files as they are now. Raises ValueError when there is no such server or a file is missing."""
        server = self._server(name)
        if server is None:
            raise ValueError(f"There is no server named {name}.")
        try:
            files, warnings = _hash_files(server)
        except OSError as error:
            raise ValueError(f"A program file cannot be read ({type(error).__name__}).") from None
        shown = [server.program, server.args, server.readable, server.writable, server.local_only, files,
                 # Where the paths lead: a folder can be replaced by a link to another one.
                 [os.path.realpath(path) for path in (server.program, *server.readable, *server.writable)]]
        return Review(server, files, _digest(shown), warnings)

    def approve(self, name: str, seen: str, *, actor: str) -> None:
        """Let the server run. `seen` comes from the review the owner looked at. Its tools need their own approval."""
        review = self.review(name)
        if review.seen != seen:
            raise ValueError("The server changed after it was shown. Look at it again.")
        audit.record("mcp.approve", actor=actor, outcome="allowed", target=name, details={"files": dict(review.files)})
        with closing(self._connect()) as connection, connection:
            # If the name belongs to another server by now, this hash does not fit it and it will not start.
            connection.execute("UPDATE mcp_servers SET approved = ?, reason = '' WHERE name = ?", (seen, name))
            # The program may be another one now, and only describe its tools in the same words.
            connection.execute("UPDATE mcp_tools SET capabilities = '[]', reason = ? WHERE server = ?",
                               ("The server was approved anew. Look at its tools again.", name))

    def inspect(self, name: str, *, actor: str, profile: Profile) -> list[Tool]:
        """Start an approved server and ask for its tools, so that the owner can look at them."""
        client = self._client(name, actor, profile)
        with self._watch(name, client, actor):
            self._refresh(name, client, actor)
        return self.tools(name)

    def approve_tool(self, name: str, tool: str, seen: str, capabilities: Iterable[Capability], *,
                     actor: str) -> None:
        """
        Let agents use a tool that needs `capabilities`. The owner chooses them; what the server claims about itself
        does not count. Users still need a grant for each one from the Registry.
        """
        given = sorted({Capability(capability).value for capability in capabilities})
        if not given:
            raise ValueError("A tool needs at least one capability.")
        known = next((item for item in self.tools(name) if item.name == tool), None)
        if known is None or known.seen != seen:
            raise ValueError("The tool changed after it was shown. Look at it again.")
        target = f"mcp.{name}.{tool}"
        audit.record("mcp.approve", actor=actor, outcome="allowed", target=target,
                     details={"capabilities": given, "definition": seen})
        with closing(self._connect()) as connection, connection:
            changed = connection.execute(
                "UPDATE mcp_tools SET capabilities = ?, reason = '' WHERE server = ? AND name = ? AND seen = ?",
                (json.dumps(given), name, tool, seen)).rowcount
        if not changed:
            raise ValueError("The tool changed after it was shown. Look at it again.")

    def revoke(self, name: str, tool: str | None = None, *, actor: str) -> None:
        """Take back the approval of a server, or of one tool. Either way the server is ended if it is running."""
        reason = f"The owner took back the approval of {tool or 'this server'}."
        with closing(self._connect()) as connection, connection:
            if tool is None:
                connection.execute("UPDATE mcp_servers SET approved = NULL, reason = ? WHERE name = ?", (reason, name))
            else:
                connection.execute("UPDATE mcp_tools SET capabilities = '[]', reason = ? WHERE server = ? AND name = ?",
                                   (reason, name, tool))
        # After the change, as in the Registry: a broken audit log must not keep an approval alive.
        self._stop(name, actor, reason, always_record=True)

    # ------------------------------------------------------------ use

    def call(self, tool: Tool, arguments: dict, *, actor: str, profile: Profile) -> dict:
        """
        Run an approved tool; the server is started when needed. `tool` is what the caller got from tools(): when the
        definition or the approval is not exactly the same any more, the call is refused.
        Raises PolicyDenied, IsolationError or McpError.
        """
        self._require(tool)
        client = self._client(tool.server, actor, profile)
        with self._watch(tool.server, client, actor):
            self._refresh(tool.server, client, actor)
            self._require(tool)
            return client.call_tool(tool.name, arguments)

    def running(self) -> list[str]:
        with self._lock:
            return [name for name, client in self._running.items() if not client.failure]

    def stop(self, name: str, *, actor: str) -> None:
        """End the server. It stays approved and starts again when a tool is used."""
        self._stop(name, actor, "The server was stopped.")

    def close(self) -> None:
        """End every server and start none again."""
        with self._lock:
            self._closed = True
            names = list(self._running)
        for name in names:
            self._stop(name, "server", "Sovereign is shutting down.")

    # ------------------------------------------------------------ inside

    def _require(self, tool: Tool) -> None:
        now = next((item for item in self.tools(tool.server) if item.name == tool.name), None)
        if now is None or not now.capabilities:
            raise PolicyDenied(f"This tool is off. {now.reason if now else ''}".strip())
        if now != tool:
            raise PolicyDenied("This tool was approved anew with other settings. Load the tools again.")

    def _client(self, name: str, actor: str, profile: Profile) -> McpClient:
        """The running server, or a new one if it is approved and unchanged."""
        decision = policy.feature_allowed(profile, Feature.THIRD_PARTY_MCP)
        if not decision.allowed:
            raise PolicyDenied(decision.reason)
        with self._lock:
            starting = self._starting.setdefault(name, threading.Lock())
        with starting:
            server, approved = self._approval(name)
            with self._lock:
                client = self._running.get(name)
            if client and not client.failure:
                return client
            if client:
                self._drop(name, client, actor, client.failure)
            return self._start(server, approved, actor)

    def _approval(self, name: str) -> tuple[Server, str]:
        with closing(self._connect()) as connection:
            row = connection.execute(f"{_SELECT_SERVER} WHERE name = ?", (name,)).fetchone()
        if row is None or not row[2]:
            raise PolicyDenied(f"The server {name} is off. {row[3] if row else 'It is not installed.'}")
        return _server(row), row[2]

    def _start(self, server: Server, approved: str, actor: str) -> McpClient:
        name = server.name
        try:
            same = self.review(name).seen == approved
        except ValueError:
            same = False
        if not same:
            reason = "Its program changed after it was approved."
            with closing(self._connect()) as connection, connection:
                connection.execute("UPDATE mcp_servers SET approved = NULL, reason = ? WHERE name = ? AND approved = ?",
                                   (reason, name, approved))
            audit.record("mcp.changed", actor=actor, outcome="refused", target=name, reason=reason)
            raise PolicyDenied(f"The server {name} is off. {reason}")

        client = None
        try:
            self._check_paths(server)  # again: a folder may have become a link to somewhere else
            process = isolation.start(ChildSpec(f"mcp:{name}", server.program, server.args,
                                                readable=server.readable, writable=server.writable))
            client = McpClient(process, self._limits)
            with self._lock:  # known before it is used, so that revoke() and close() find it from here on
                self._running[name] = client
                closed = self._closed
            if closed:
                raise PolicyDenied("Sovereign is shutting down.")
            if self._approval(name)[1] != approved:
                raise PolicyDenied(f"The server {name} was approved anew. Try again.")
            client.connect()
            audit.record("mcp.start", actor=actor, outcome="allowed", target=name,
                         details={"program": server.program, "protocol": client.version})
            return client
        except BaseException as error:
            if client:
                with self._lock:
                    if self._running.get(name) is client:
                        del self._running[name]
                client.stop(grace=0)
            known = isinstance(error, (IsolationError, McpError, PolicyDenied, ValueError))
            audit.record("mcp.start", actor=actor, outcome="refused", target=name,
                         reason=str(error) if known else type(error).__name__)
            raise

    def _refresh(self, name: str, client: McpClient, actor: str) -> None:
        """Compare the server's tools with what is known, and switch off what is not the same."""
        listed = {tool["name"]: tool for tool in client.list_tools()}
        changed = []
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            if not connection.execute("SELECT 1 FROM mcp_servers WHERE name = ?", (name,)).fetchone():
                raise PolicyDenied(f"The server {name} is not installed.")  # removed a moment ago
            known = {tool.name: tool for tool in map(_tool, connection.execute(f"{_SELECT_TOOL} WHERE server = ?",
                                                                               (name,)))}
            for tool in known.values():
                if tool.name not in listed and tool.capabilities:
                    changed.append((tool.name, "The server no longer offers this tool."))
                    connection.execute("UPDATE mcp_tools SET capabilities = '[]', reason = ? WHERE server = ? "
                                       "AND name = ?", (changed[-1][1], name, tool.name))
                elif tool.name not in listed and tool.reason == _NOT_APPROVED:
                    # Never approved, so nothing is lost. One that was approved stays, with the reason it is off.
                    connection.execute("DELETE FROM mcp_tools WHERE server = ? AND name = ?", (name, tool.name))
            for tool in listed.values():
                annotations = json.dumps(tool.pop("annotations"))
                seen, before = _digest(tool), known.get(tool["name"])
                if before and before.seen == seen:
                    connection.execute("UPDATE mcp_tools SET annotations = ? WHERE server = ? AND name = ?",
                                       (annotations, name, before.name))
                    continue
                reason = before.reason if before else _NOT_APPROVED
                if before and before.capabilities:
                    reason = "The server changed this tool after it was approved."
                    changed.append((before.name, reason))
                connection.execute("INSERT INTO mcp_tools VALUES (?, ?, ?, ?, ?, '[]', ?) ON CONFLICT (server, name) "
                                   "DO UPDATE SET definition = excluded.definition, annotations = excluded.annotations, "
                                   "seen = excluded.seen, capabilities = excluded.capabilities, reason = excluded.reason",
                                   (name, tool["name"], json.dumps(tool), annotations, seen, reason))
        for tool_name, reason in changed:
            audit.record("mcp.changed", actor=actor, outcome="refused", target=f"mcp.{name}.{tool_name}", reason=reason)

    @contextmanager
    def _watch(self, name: str, client: McpClient, actor: str) -> Iterator[None]:
        try:
            yield
        finally:
            if client.failure:
                self._drop(name, client, actor, client.failure)

    def _stop(self, name: str, actor: str, reason: str, always_record: bool = False) -> None:
        with self._lock:
            client = self._running.get(name)
        if client:
            self._drop(name, client, actor, reason)
        elif always_record:
            audit.record("mcp.stop", actor=actor, outcome="info", target=name, reason=reason)

    def _drop(self, name: str, client: McpClient, actor: str, reason: str) -> None:
        with self._lock:
            if self._running.get(name) is not client:
                return  # someone else ended it and wrote the entry
            del self._running[name]
        client.stop(grace=0)
        audit.record("mcp.stop", actor=actor, outcome="info", target=name, reason=reason)

    def _check_paths(self, server: Server) -> None:
        """
        Raise ValueError for folders that would let a server read all chats, or approve itself in the database. The
        isolation layer refuses a few more, such as the home folder.
        """
        paths = (server.program, *server.readable, *server.writable)
        if not all(isinstance(text, str) and "\0" not in text for text in (*paths, *server.args)):
            raise ValueError("The command and the folders must be text.")
        if not all(os.path.isabs(path) for path in paths):
            raise ValueError("The program and the folders need full paths.")
        from backend import rag_engine, workspace  # slow to import

        data = {os.path.dirname(os.path.realpath(path)) for path in (DEFAULT_DB_PATH, self._db_path, audit.path())}
        data |= {os.path.realpath(folder) for folder in (workspace.WORKSPACE_DIR, rag_engine.INDEX_FOLDER)}
        for folder in (os.path.dirname(server.program), *server.readable, *server.writable):
            private = data | {os.path.realpath(PROJECT_ROOT)} if folder in server.writable else data
            if any(_overlap(folder, item) for item in private):
                raise ValueError("A server cannot use a folder with Sovereign's own data or program in it.")
        if any(_inside(server.program, folder) for folder in server.writable):
            raise ValueError("A server cannot write to the folder of its own program.")

    def _server(self, name: str) -> Server | None:
        return next((server for server in self.list() if server.name == name), None)

    def _connect(self) -> sqlite3.Connection:
        return store.connect(self._db_path, timeout=10)


_SELECT_SERVER = "SELECT name, spec, approved, reason FROM mcp_servers"
_SELECT_TOOL = "SELECT server, name, definition, annotations, seen, capabilities, reason FROM mcp_tools"


def _server(row: tuple) -> Server:
    name, spec, approved, reason = row
    spec = {key: tuple(value) if isinstance(value, list) else value for key, value in json.loads(spec).items()}
    return Server(name, **spec, approved=bool(approved), reason=reason)


def _tool(row: tuple) -> Tool:
    server, name, definition, annotations, seen, capabilities, reason = row
    definition = json.loads(definition)
    return Tool(server, name, definition["description"], definition["inputSchema"], seen,
                frozenset(map(Capability, json.loads(capabilities))), reason, json.loads(annotations))


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode("ascii")).hexdigest()


def _hash_files(server: Server) -> tuple[dict[str, str], tuple[str, ...]]:
    """
    The program, every argument that names a file, also as --option=file, and the whole folder of each such file. A
    relative one is looked up where the program will run. Files in writable folders are data that changes all the
    time, so they are left out with a warning.
    """
    hashes, warnings = {server.program: _hash_file(server.program)}, []
    for argument in server.args:
        for text in (argument, argument.partition("=")[2]):
            path = os.path.normpath(os.path.join(os.path.dirname(server.program), text))
            if not text or not os.path.isfile(path):
                continue
            if any(_inside(path, folder) for folder in server.writable):
                warnings.append(f"{path} is in a folder the server may write to. Changes to it are not noticed.")
                continue
            hashes[path] = _hash_file(path)
            folder = os.path.join(os.path.dirname(path), "")
            if folder not in hashes:
                hashes[folder] = _hash_folder(folder, server.writable)
    if len(hashes) == 1:
        warnings.append("No script file is named in the arguments, so only the program itself is checked for changes.")
    return hashes, tuple(warnings)


def _hash_file(path: str) -> str:
    with open(path, "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _hash_folder(folder: str, writable: Iterable[str]) -> str:
    """One hash for the names and contents of everything below. A linked folder counts as the place it leads to."""
    top = os.path.realpath(folder)
    entries: dict[str, str] = {}
    size = 0

    def fail(error: OSError) -> None:
        raise error  # os.walk would skip a folder it cannot read

    for here, folders, files in os.walk(top, onerror=fail):
        for name in list(folders):
            path = os.path.join(here, name)
            leads_to = os.path.realpath(path)
            if any(_inside(path, item) for item in writable):
                folders.remove(name)
            elif leads_to != path:  # a symbolic link or a Windows junction
                entries[path] = f"-> {leads_to}"
                folders.remove(name)
            else:
                entries[path] = "folder"
        for name in files:
            path = os.path.join(here, name)
            if not os.path.isfile(path):  # a broken link, or a pipe that would never end
                entries[path] = "not a file"
                continue
            size += os.path.getsize(path)
            if len(entries) >= MAX_FILES or size > MAX_FOLDER_BYTES:
                raise ValueError(f"The folder {folder} is too big to check for changes. "
                                 "Put the server in a folder of its own.")
            entries[path] = _hash_file(path)
    return _digest({os.path.relpath(path, top): value for path, value in entries.items()})


def _inside(path: str, folder: str) -> bool:
    return Path(os.path.realpath(path)).is_relative_to(os.path.realpath(folder))


def _overlap(one: str, other: str) -> bool:
    one, other = Path(os.path.realpath(one)), Path(other)
    return one.is_relative_to(other) or other.is_relative_to(one)
