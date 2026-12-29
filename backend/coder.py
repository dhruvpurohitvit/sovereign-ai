"""
sovereign code <folder>: a coding agent that can propose, and only the user can let it act.

The agent is another program that speaks the Agent Client Protocol (ACP, https://agentclientprotocol.com):
JSON-RPC, one message per line, over stdin and stdout. It runs in backend/isolation.py, so it has no network.

What it sees is a copy of the last commit, which it can read and never write. Git's own folder, files that were
never committed (.env, for example) and other agents' settings are not in the copy.
What it wants to change arrives here as a request. The user sees all of it and answers each one. Then this module
does it, not the agent:
  - a file goes into the copy and becomes a commit on a new branch. The user's own files, index and current
    branch are never touched, and nothing is pushed.
  - a command runs in an isolation of its own: no network, and it can read the copy but not change it.
  - a question to the local model (_sovereign/model) is passed on to Ollama. It is the agent's only way out, and
    it chooses neither the address nor the model.

The repository is untrusted. Git runs isolated too. The repository's own settings are read by one git command that
resolves HEAD; every other one uses a git folder of ours. No git command that knows hooks, filters or
core.fsmonitor touches the user's files. docs/CODING_AGENT.md says what this means for OpenCode.
"""

from __future__ import annotations

import contextlib
import difflib
import errno
import json
import os
import queue
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from collections.abc import Callable
from pathlib import Path, PurePosixPath

from backend import audit, isolation
from backend.contracts import ChildSpec, IsolationError, PolicyDenied

CONTEXT_TOKENS = 16_384
ANSWER_TOKENS = 4_096
COMMAND_SECONDS = 300
ANSWER_SECONDS = 30  # how long the agent may leave our messages unread
MAX_LINE = 10_000_000  # bytes in one message
MAX_WRITE = 200_000  # characters: more than anyone would really read before saying yes
MAX_OUTPUT = 64_000  # bytes of a command's output
MAX_FILE, MAX_COPY, MAX_FILES = 5_000_000, 300_000_000, 50_000
MAX_REFUSED = 100  # requests against the rules before the agent is stopped

# Instructions and settings for coding agents. Some of them start programs, and all of them speak to the agent with
# the owner's voice, so they are not copied and the agent cannot write them.
AGENT_FILES = {"agents.md", "agent.md", "claude.md", "gemini.md", "context.md", "opencode.json", "opencode.jsonc",
               ".opencode", ".claude", ".agents", ".codex", ".cursor", ".gemini", ".mcp.json", ".vscode", ".zed"}
_DEVICE = re.compile(r"(con|prn|aux|nul|conin\$|conout\$|com[0-9¹²³]|lpt[0-9¹²³])\s*(\.|$)", re.IGNORECASE)
# Printable by Unicode's rules, and yet nothing is seen: fillers, a blank and the variation selectors.
_UNSEEN = re.compile("[\u034f\u115f\u1160\u17b4\u17b5\u2800\u3164\ufe00-\ufe0f\uffa0\U000e0100-\U000e01ef]")


class CodingError(RuntimeError):
    """The session cannot start or go on. The message is for the user."""


# ------------------------------------------------------------------ showing

def visible(text: str) -> str:
    """One line in which nothing can move the cursor, change direction, hide, or pose as a new line."""
    text = text.replace("\t", "→   ")
    return "".join(c if c.isprintable() and not _UNSEEN.match(c) else f"<U+{ord(c):04X}>" for c in text)


def framed(text: str, width: int | None = None) -> str:
    """
    Text from the agent or the repository, each row behind a bar. Rows are cut here and not by the terminal:
    a long line would go on without the bar, where it could look like a question of ours.
    """
    width = max(20, (width or shutil.get_terminal_size().columns) - 6)
    rows = []
    for line in text.split("\n"):
        row, used = "", 0
        for char in visible(line):
            size = 2 if unicodedata.east_asian_width(char) in "WF" else 1
            if used + size > width:
                rows.append(row)
                row, used = "", 0
            row, used = row + char, used + size
        rows.append(row)
    return "\n".join(f"  | {row}" for row in rows)


def difference(old: str | None, new: str) -> str:
    """Every changed line. Line ends other than \\n, and a missing one at the end, are shown too."""
    if old is None:
        lines = ["+" + line for line in new.split("\n")]
        return "\n".join(lines[:-1] if new.endswith("\n") else [*lines, "(no line end after the last line)"])
    before, after = ([line if line.endswith("\n") else line + "(no line end here)\n" for line in
                      re.findall(r"[^\n]*\n|[^\n]+", text)] for text in (old, new))
    return "".join(list(difflib.unified_diff(before, after))[2:]).removesuffix("\n")


# -------------------------------------------------------------------- paths

def _bad_name(name: str) -> bool:
    """Names that are not what they look like on some system. The same rule everywhere, so a branch works everywhere."""
    lower = name.casefold()
    return (name in ("", ".", "..") or visible(name) != name or bool(set(name) & set('<>:"|?*\\/'))
            or name.endswith((" ", ".")) or bool(_DEVICE.match(name))
            or lower == ".git" or bool(re.match(r"git~\d", lower)))


def _find_program(name: str, avoid: Path) -> str | None:
    """
    Like shutil.which, but never from the current folder, which Windows searches first, nor from the repository:
    a git.exe lying there must not be taken for the real one.
    """
    names = [name] if sys.platform != "win32" or name.lower().endswith(".exe") else [name + ".exe"]
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if not os.path.isabs(folder) or Path(os.path.realpath(folder)).is_relative_to(avoid):
            continue
        for candidate in (os.path.join(folder, n) for n in names):
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
    return None


def _git_program(avoid: Path) -> str:
    git = _find_program("git", avoid)
    if not git:
        raise CodingError("Git is not installed. Get it from https://git-scm.com")
    inner = Path(git).parent.parent / "mingw64" / "bin" / "git.exe"  # cmd\git.exe only starts this one
    return str(inner if inner.is_file() else os.path.realpath(git))


# --------------------------------------------------------------- repository

class Repository:
    """The user's repository, a copy of its last commit in `private`, and the new branch."""

    def __init__(self, folder: str, private: Path):
        self.folder = Path(os.path.realpath(folder))
        self.git_folder = self.folder / ".git"
        self._check()
        self._program = _git_program(self.folder)
        self.branch = f"sovereign-code-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
        self.commits = 0
        self.root = private / "copy"
        self._own = private / "git"
        self.root.mkdir()
        self._read_head()
        self.left_out: list[str] = []
        self._modes: dict[str, str] = {}
        self._make_copy()

    def _check(self) -> None:
        storage = audit.path().parent.resolve()
        if not self.folder.is_dir():
            raise CodingError(f"There is no folder {str(self.folder)!r}")
        if str(self.folder).startswith("\\\\"):
            raise CodingError("The folder is on another computer")
        if self.folder == storage or self.folder.is_relative_to(storage):
            raise CodingError("This is where Sovereign keeps its accounts and chats. No agent works in there")
        # A .git file or link names a folder somewhere else, and whoever made this folder chose where.
        if Path(os.path.realpath(self.git_folder)) != self.git_folder or not self.git_folder.is_dir():
            raise CodingError("This is not the main folder of a git repository. Make one there with: git init")
        if (self.git_folder / "reftable").exists():
            raise CodingError("This repository keeps its branches in the reftable format, which is not supported")

    def _git(self, *args: str, git_folder: Path, readable: Path, writable: tuple[str, ...] = (),
             given: bytes = b"") -> bytes:
        nothing = os.devnull
        spec = ChildSpec(
            "coder:git", self._program,
            ("-c", "core.fsmonitor=false", "-c", f"core.hooksPath={nothing}", "-c", "fastimport.unpackLimit=100000",
             "--no-replace-objects", *args),
            # "." and not the whole path: on Windows an isolated git cannot look at the folders above this one.
            env={"GIT_DIR": ".", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": nothing,
                 "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"},
            cwd=str(git_folder), readable=(str(readable),), writable=writable)
        with isolation.start(spec, stderr=subprocess.PIPE) as child:
            try:
                out, error = child.communicate(given, timeout=COMMAND_SECONDS)
            except BaseException:
                child.kill()
                raise
        if child.returncode and b"could not open '/dev/null'" in error:
            raise IsolationError("Git cannot run isolated on this version of Windows, so the coding agent cannot be used")
        if child.returncode:
            raise CodingError(f"Git could not {args[0]}: {visible(error.decode('utf-8', 'replace').strip())[-300:]}")
        return out

    def _read_head(self) -> None:
        try:
            said = self._git("rev-parse", "--show-object-format", "HEAD^{commit}",
                             git_folder=self.git_folder, readable=self.git_folder).decode().split()
        except CodingError as error:
            raise CodingError(f"The repository has no commit to start from, or cannot be read. {error}") from error
        if len(said) != 2 or said[0] not in ("sha1", "sha256") or not re.fullmatch(r"[0-9a-f]{40,64}", said[1]):
            raise CodingError("The repository's last commit cannot be read")
        self.head = self.base = said[1]
        # A git folder of ours that only borrows the repository's objects: its settings and hooks play no part.
        (self._own / "objects" / "info").mkdir(parents=True)
        (self._own / "objects" / "pack").mkdir()
        (self._own / "refs" / "heads").mkdir(parents=True)
        (self._own / "HEAD").write_text("ref: refs/heads/none\n")
        (self._own / "config").write_text(
            "[core]\n\trepositoryformatversion = 1\n\tbare = true\n"
            + ("[extensions]\n\tobjectFormat = sha256\n" if said[0] == "sha256" else ""))
        (self._own / "objects" / "info" / "alternates").write_bytes(
            os.fsencode((self.git_folder / "objects").as_posix()) + b"\n")

    def _read(self, *args: str, given: bytes = b"") -> bytes:
        return self._git(*args, git_folder=self._own, readable=self.git_folder / "objects",
                         writable=(str(self._own),), given=given)

    def _make_copy(self) -> None:
        """Written from the stored bytes, so no filter runs, and no link or odd name from the repository exists here."""
        wanted, total = [], 0
        for entry in self._read("ls-tree", "-r", "-l", "-z", self.base).split(b"\0")[:-1]:
            about, _, raw = entry.partition(b"\t")
            mode, _, digest, size = about.decode().split()
            path = raw.decode("utf-8", "backslashreplace")
            parts = path.split("/")
            if (mode not in ("100644", "100755", "100664") or int(size) > MAX_FILE or any(map(_bad_name, parts))
                    or any(part.casefold() in AGENT_FILES for part in parts)):
                self.left_out.append(path)
                continue
            total += int(size)
            wanted.append((path, mode, digest))
            if total > MAX_COPY or len(wanted) > MAX_FILES:
                raise CodingError("This repository is too large for the coding agent")
        data = self._read("cat-file", "--batch", given="".join(f"{digest}\n" for *_, digest in wanted).encode())
        at = 0
        for path, mode, digest in wanted:
            end = data.index(b"\n", at)
            name, kind, size = data[at:end].decode().split()
            if (name, kind) != (digest, "blob"):
                raise CodingError("Git's answer does not fit the question")
            content, at = data[end + 1:end + 1 + int(size)], end + 2 + int(size)
            target = self.root / path
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                with open(target, "xb") as file:
                    file.write(content)
            except OSError as error:  # two names that are one on this system, or a path that is too long for it
                if error.errno == errno.ENOSPC:
                    raise
                self.left_out.append(path)
                continue
            target.chmod(0o755 if mode == "100755" else 0o644)
            self._modes[path] = mode

    def locate(self, path: object) -> str:
        """The path inside the copy, with / between its parts and "" for the copy itself. PolicyDenied for any other."""
        if not isinstance(path, str) or not path or len(path) > 1000:
            raise PolicyDenied("A path is missing or not valid")
        given = Path(path)
        if given.is_absolute():
            try:
                given = given.relative_to(self.root)
            except ValueError:
                raise PolicyDenied("This path is outside the folder") from None
        if any(map(_bad_name, given.parts)):
            raise PolicyDenied("This path leaves the folder, or has a name that is not allowed")
        # Nothing here should be a link. If something is, or is a short name such as LONGNA~1, the real path differs.
        real = Path(os.path.realpath(self.root / given))
        if os.path.normcase(real) != os.path.normcase(self.root / given):
            raise PolicyDenied("This path leads somewhere else than it says")
        return PurePosixPath(*real.relative_to(self.root).parts).as_posix() if real != self.root else ""

    def check_write(self, path: str) -> None:
        folders = [parent.as_posix() for parent in PurePosixPath(path).parents][:-1]
        if not path or (self.root / path).is_dir():
            raise PolicyDenied("This is a folder")
        if any(part.casefold() in AGENT_FILES for part in path.split("/")):
            raise PolicyDenied("Settings of coding agents cannot be changed by one")
        if any((self.root / folder).is_file() for folder in folders):
            raise PolicyDenied("A part of this path is a file")
        lower = path.casefold()
        for hidden in map(str.casefold, self.left_out):  # it would replace something that the user is not shown
            if hidden == lower or hidden.startswith(lower + "/") or lower.startswith(hidden + "/"):
                raise PolicyDenied("The repository has something here that was left out of the copy")

    def write(self, path: str, content: str) -> str:
        """Commit the file on the new branch, then put it into the copy. Returns the commit."""
        data = content.encode("utf-8")
        name = path.replace("\\", "\\\\").replace('"', '\\"')
        message = f"Write {path}\n\nProposed by the coding agent and approved by the user.\n".encode()
        stream = ("commit refs/heads/work\n"
                  f"committer Sovereign coding agent <agent@localhost> {int(time.time())} +0000\n"
                  f"data {len(message)}\n").encode() + message + (
                  f'from {self.head}\nM {self._modes.get(path, "100644")} inline "{name}"\n'
                  f"data {len(data)}\n").encode() + data + b"\n"
        self._read("fast-import", "--quiet", given=stream)
        commit = (self._own / "refs" / "heads" / "work").read_text().strip()
        self._hand_over(commit)
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        self._modes.setdefault(path, "100644")
        return commit

    def _hand_over(self, commit: str) -> None:
        """
        Add the new objects and the branch to the user's repository. Only new files with names of ours are made there.
        Done here because files that an isolated program makes on Windows stay open to every program of low trust.
        """
        objects, heads = self.git_folder / "objects", self.git_folder / "refs" / "heads"
        for source in (self._own / "objects").glob("??/*"):
            folder = self._real(objects / source.parent.name)
            if not (folder / source.name).exists():
                new = folder / f"tmp_obj_{secrets.token_hex(8)}"
                new.write_bytes(source.read_bytes())
                new.chmod(0o444)
                new.replace(folder / source.name)
        branch = self._real(heads) / self.branch
        # The way git itself does it: whoever holds the .lock file may change the branch.
        lock = branch.with_name(branch.name + ".lock")
        with open(lock, "x", encoding="ascii", newline="\n") as file:
            file.write(commit + "\n")
        try:
            if (branch.read_text().strip() if branch.exists() else self.base) != self.head or \
                    bool(self.commits) != branch.exists():
                raise CodingError(f"Someone else changed the branch {self.branch}")
            lock.replace(branch)
        finally:
            lock.unlink(missing_ok=True)
        self.head = commit
        self.commits += 1

    @staticmethod
    def _real(folder: Path) -> Path:
        folder.mkdir(exist_ok=True)
        if Path(os.path.realpath(folder)) != folder:
            raise CodingError("A folder inside .git is a link to somewhere else")
        return folder


# ------------------------------------------------------------------ session

def ask_ollama(messages: list[dict], tools: list[dict]) -> dict:
    from backend import model_config
    from backend.inference.ollama import OllamaBackend

    said, calls = [], []

    def receive(message: dict) -> None:
        said.append(message.get("content") or "")
        calls.extend(message.get("tool_calls") or [])

    body = {"model": model_config.model_for("coder"), "messages": messages,
            "options": {"num_ctx": CONTEXT_TOKENS, "num_predict": ANSWER_TOKENS}}
    if tools:
        body["tools"] = tools
    final = OllamaBackend().chat(body, receive) or {}
    return {"message": {"role": "assistant", "content": "".join(said), "tool_calls": calls},
            "stopReason": final.get("done_reason", "")}


class Session:
    """
    One agent at work. `show` gets lines for the user, `approve` asks for a yes, `ask_model` is ask_ollama.
    One thread handles one message after the other, so there is never more than one question open.
    """

    def __init__(self, repository: Repository, agent: list[str], home: Path, *, show: Callable[[str], None],
                 approve: Callable[[], bool], ask_model: Callable[[list, list], dict] = ask_ollama,
                 readable: tuple[str, ...] = ()):
        self.repository, self._show, self._approve, self._ask_model = repository, show, approve, ask_model
        self._id, self._session, self._refused, self._text = 0, None, 0, ""
        self._terminals: dict[str, dict] = {}
        self._in: queue.Queue = queue.Queue(20)
        self._out: queue.Queue = queue.Queue(20)
        self._child = isolation.start(ChildSpec(
            "coder:agent", agent[0], tuple(agent[1:]), env={"HOME": str(home), "USERPROFILE": str(home)},
            cwd=str(home), readable=(str(repository.root), *readable), writable=(str(home),)))
        for work in (self._receive, self._send_all):  # a pipe can block for ever, and then Ctrl+C would not work
            threading.Thread(target=work, daemon=True, name="coding agent").start()
        try:
            hello = self._call("initialize", {
                "protocolVersion": 1,
                "clientCapabilities": {
                    "fs": {"readTextFile": True, "writeTextFile": True}, "terminal": True,
                    "_meta": {"sovereign/model": {"contextTokens": CONTEXT_TOKENS}}},
                "clientInfo": {"name": "sovereign", "version": "1"}})
            if hello.get("protocolVersion") != 1:
                raise CodingError("The agent speaks another version of the Agent Client Protocol")
            session = self._call("session/new", {"cwd": str(repository.root), "mcpServers": []}).get("sessionId")
            if not isinstance(session, str):
                raise CodingError("The agent did not start a session")
            self._session = session
        except BaseException:
            self.close()
            raise

    def __enter__(self) -> Session:
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def close(self) -> None:
        self._child.kill()
        self._child.wait()

    def prompt(self, text: str) -> str:
        result = self._call("session/prompt", {"sessionId": self._session, "prompt": [{"type": "text", "text": text}]})
        self._say(end=True)
        return str(result.get("stopReason"))

    # ------------------------------------------------------------- messages

    def _receive(self) -> None:
        with contextlib.suppress(OSError, ValueError):  # the pipe was closed
            while line := self._child.stdout.readline(MAX_LINE + 1):
                self._in.put(line)
                if len(line) > MAX_LINE:
                    return
        self._in.put(b"")

    def _send_all(self) -> None:
        with contextlib.suppress(OSError, ValueError):
            while True:
                self._child.stdin.write(self._out.get())
                self._child.stdin.flush()

    def _send(self, message: dict) -> None:
        try:
            self._out.put(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n", timeout=ANSWER_SECONDS)
        except queue.Full:
            raise CodingError("The agent does not read its messages any more") from None

    def _next(self) -> dict:
        while True:
            try:
                line = self._in.get(timeout=0.2)  # short, so that Ctrl+C is noticed
                break
            except queue.Empty:
                continue
        if not line:
            raise CodingError("The agent has ended")
        try:
            message = json.loads(line) if len(line) <= MAX_LINE else None
        except (ValueError, RecursionError):
            message = None
        if not isinstance(message, dict):
            raise CodingError("The agent sent something that is not a message")
        return message

    def _call(self, method: str, params: dict) -> dict:
        """Send a request, and serve the agent's own requests until the answer comes."""
        self._id += 1
        self._send({"id": self._id, "method": method, "params": params})
        while True:
            message = self._next()
            if "method" in message:
                self._serve(message)
            elif message.get("id") == self._id:
                if not isinstance(message.get("result"), dict):
                    raise CodingError(f"The agent refused {method}: {visible(str(message.get('error')))[:300]}")
                return message["result"]

    def _serve(self, message: dict) -> None:
        method, params = message["method"], message.get("params")
        params = params if isinstance(params, dict) else {}
        if "id" not in message:
            if method == "session/update":
                self._update(params.get("update"))
            return
        handler = self._HANDLERS.get(method) if isinstance(method, str) else None
        if handler is None:
            return self._send({"id": message["id"], "error": {"code": -32601, "message": "Method not found"}})
        try:
            if self._session is None or params.get("sessionId") != self._session:
                raise PolicyDenied("There is no such session")
            answer = {"result": handler(self, params)}
        except PolicyDenied as error:
            self._refused += 1
            audit.record("code.request", actor="coder:agent", outcome="refused", target=method, reason=str(error),
                         details={"path": str(params.get("path"))[:300]} if "path" in params else None)
            if self._refused > MAX_REFUSED:
                raise CodingError("The agent keeps asking for things that are not allowed, and was stopped") from error
            answer = {"error": {"code": -32000, "message": str(error)}}
        except (CodingError, audit.AuditUnavailable):  # what cannot be recorded must not go on
            raise
        except (OSError, RuntimeError) as error:
            self._show(f"  That did not work: {visible(str(error))}")
            answer = {"error": {"code": -32000, "message": f"Failed: {error}"}}
        self._send({"id": message["id"], **answer})

    def _update(self, update: object) -> None:
        if not isinstance(update, dict):
            return
        content = update.get("content")
        if update.get("sessionUpdate") == "agent_message_chunk" and isinstance(content, dict):
            self._text += str(content.get("text", ""))
            self._say()
        elif update.get("sessionUpdate") == "tool_call":
            self._say(end=True)
            self._show(framed(f"[{str(update.get('title'))[:200]}]"))

    def _say(self, end: bool = False) -> None:
        """The agent's words, a whole line at a time."""
        whole, newline, rest = self._text.rpartition("\n")
        if end or len(rest) > 10_000:
            whole, newline, rest = self._text, self._text, ""
        if newline:
            self._show(framed(whole.removesuffix("\n")))
        self._text = rest

    # ------------------------------------------------- the agent's requests

    def _ask(self, event: str, target: str, title: str, text: str, details: dict) -> None:
        """Show all of it and wait for a yes. The answer is on the disk before anything happens."""
        self._say(end=True)
        self._show(f"\n{title}\n{framed(text)}")
        allowed = self._approve()
        audit.record(event, actor="user", outcome="allowed" if allowed else "refused", target=target,
                     reason="approved in the terminal" if allowed else "not approved in the terminal", details=details)
        if not allowed:
            raise _Declined("The user said no")

    def _read_file(self, params: dict) -> dict:
        path = self.repository.root / self.repository.locate(params.get("path"))
        if not path.is_file():
            raise FileNotFoundError("There is no such file")
        try:
            text = path.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            raise OSError("This file is not text") from None
        first, limit = params.get("line") or 1, params.get("limit")
        if type(first) is not int or first < 1 or limit is not None and (type(limit) is not int or limit < 0):
            raise PolicyDenied("line or limit is not valid")
        lines = re.findall(r"[^\n]*\n|[^\n]+", text)[first - 1:]
        return {"content": "".join(lines if limit is None else lines[:limit])}

    def _write_file(self, params: dict) -> dict:
        path, content = self.repository.locate(params.get("path")), params.get("content")
        self.repository.check_write(path)
        if not isinstance(content, str) or len(content) > MAX_WRITE:
            raise PolicyDenied(f"The content must be text of at most {MAX_WRITE} characters, to be reviewed")
        try:
            size = len(content.encode("utf-8"))
        except UnicodeEncodeError:
            raise PolicyDenied("The content is not valid text") from None
        file, old, title = self.repository.root / path, None, "The agent wants to CREATE this file:"
        if file.exists():
            data, title = file.read_bytes(), "The agent wants to CHANGE this file:"
            try:
                old = data.decode("utf-8")
            except UnicodeDecodeError:
                title = f"The agent wants to REPLACE this file of {len(data)} bytes, which is not text, with:"
            if old == content:
                return {}
        self._ask("code.write", path, f"{title}\n{framed(path)}", difference(old, content),
                  {"branch": self.repository.branch, "bytes": size})
        try:
            commit = self.repository.write(path, content)
        except BaseException as error:
            audit.record("code.write.done", actor="server", outcome="info", target=path, reason="failed",
                         details={"error": type(error).__name__})
            raise
        audit.record("code.write.done", actor="server", outcome="info", target=path, reason="committed",
                     details={"branch": self.repository.branch, "commit": commit})
        self._show(f"  Saved on the branch {self.repository.branch}")
        return {}

    def _run_command(self, params: dict) -> dict:
        command, args, env = params.get("command"), params.get("args") or [], params.get("env") or []
        if not isinstance(command, str) or not command or not isinstance(args, list) or not isinstance(env, list) \
                or not all(isinstance(arg, str) for arg in args) \
                or not all(isinstance(e, dict) and isinstance(e.get("name"), str) and isinstance(e.get("value"), str)
                           for e in env):
            raise PolicyDenied("The command is not valid")
        if command.replace("/", "\\").startswith("\\\\"):  # even asking whether it exists would call that computer
            raise PolicyDenied("A program on another computer or a device cannot be run")
        limit = params.get("outputByteLimit")
        limit = min(limit, MAX_OUTPUT) if type(limit) is int and limit >= 0 else MAX_OUTPUT
        root = self.repository.root
        cwd = root / self.repository.locate(params["cwd"]) if params.get("cwd") else root
        if os.path.isabs(command):
            program = command
        elif "/" in command or "\\" in command:
            program = str(root / self.repository.locate(str(cwd / command)))
        else:
            program = _find_program(command, self.repository.folder)
        if not program or not os.path.isfile(program):
            raise FileNotFoundError("There is no such program")
        if sum(map(len, [program, *args, *(e["name"] + e["value"] for e in env)])) > 20_000:
            raise PolicyDenied("The command is too long to be reviewed")
        if not cwd.is_dir():
            raise FileNotFoundError("There is no such folder")
        where = cwd.relative_to(root).as_posix()
        shown = [f"program   {program}", *(f"argument  {arg}" for arg in args),
                 *(f"setting   {e['name']}={e['value']}" for e in env), f"in        {where}",
                 f"can read  the copy, and everything in {os.path.dirname(program)}"]
        # One row each, so that a line break inside an argument cannot make it look like two.
        text = "\n".join(line.replace("\n", "<U+000A>") for line in shown)
        self._ask("code.command", program, "The agent wants to RUN this command, without network and without changing "
                  "files:", text, {"args": args, "settings": [e["name"] for e in env], "in": where})
        result = self._run(ChildSpec("coder:command", program, tuple(args), cwd=str(cwd), readable=(str(root),),
                                     env={e["name"]: e["value"] for e in env}), limit)
        audit.record("code.command.done", actor="server", outcome="info", target=program,
                     reason="too slow, stopped" if result["exit"] is None else f"exit code {result['exit']}")
        self._show(framed(result["output"]) + f"\n  Exit code: {result['exit']}")
        name = f"terminal-{len(self._terminals) + 1}"
        self._terminals[name] = result
        return {"terminalId": name}

    @staticmethod
    def _run(spec: ChildSpec, limit: int) -> dict:
        """The command ends before the agent hears of it. That is simpler than one that goes on in the background."""
        kept, total = b"", 0

        def read() -> None:
            nonlocal kept, total
            while chunk := child.stdout.read1(65_536):
                total += len(chunk)
                kept = (kept + chunk)[-limit:] if limit else b""

        with isolation.start(spec, stdin=subprocess.DEVNULL, stderr=subprocess.STDOUT) as child:
            reader = threading.Thread(target=read, daemon=True)
            reader.start()
            deadline = time.monotonic() + COMMAND_SECONDS
            try:
                # Both: a program can close its output and go on, or end and leave another one writing.
                while (reader.is_alive() or child.poll() is None) and time.monotonic() < deadline:
                    reader.join(0.2)
                    if not reader.is_alive() and child.poll() is None:
                        time.sleep(0.05)
                stopped = reader.is_alive() or child.poll() is None
            finally:
                child.kill() if reader.is_alive() or child.poll() is None else None
            reader.join()
            code = child.wait()
        return {"output": kept.decode("utf-8", "replace"), "truncated": total > len(kept),
                "exit": None if stopped else code}

    def _terminal(self, params: dict) -> dict:
        name = params.get("terminalId")
        if not isinstance(name, str) or name not in self._terminals:
            raise PolicyDenied("There is no such terminal")
        return self._terminals[name]

    def _output(self, params: dict) -> dict:
        result = self._terminal(params)
        return {"output": result["output"], "truncated": result["truncated"], "exitStatus": self._exit(params)}

    def _exit(self, params: dict) -> dict:
        code = self._terminal(params)["exit"]
        return {"exitCode": code, "signal": "SIGKILL" if code is None else None}

    def _kill(self, params: dict) -> dict:
        self._terminal(params)  # it has ended long ago
        return {}

    def _release(self, params: dict) -> dict:
        self._terminal(params)
        del self._terminals[params["terminalId"]]
        return {}

    def _permission(self, params: dict) -> dict:
        """
        The agent asks whether it may do something itself. It may not: only this module acts, on requests that say
        exactly what happens. A yes here would approve a description, and the isolation would stop the act anyway.
        """
        call, options = params.get("toolCall"), params.get("options")
        title = str(call.get("title")) if isinstance(call, dict) else ""
        self._show("  Refused, because the agent wanted to do this itself instead of asking for it:\n"
                   + framed(title[:500]))
        audit.record("code.permission", actor="server", outcome="refused", target="coder:agent",
                     reason="the agent may not act itself")
        for option in options if isinstance(options, list) else []:
            if isinstance(option, dict) and option.get("kind") == "reject_once":
                return {"outcome": {"outcome": "selected", "optionId": option.get("optionId")}}
        return {"outcome": {"outcome": "cancelled"}}

    def _model(self, params: dict) -> dict:
        """Only messages and tool descriptions pass. The address, the model and its settings are ours."""
        messages, tools = params.get("messages"), params.get("tools") or []
        if not isinstance(messages, list) or not messages or not isinstance(tools, list) \
                or not all(isinstance(tool, dict) for tool in tools) \
                or not all(isinstance(m, dict) and m.get("role") in ("system", "user", "assistant", "tool")
                           and isinstance(m.get("content"), str) for m in messages):
            raise PolicyDenied("The question to the model is not valid")
        keep = ("role", "content", "tool_calls", "tool_name")
        return self._ask_model([{key: m[key] for key in keep if key in m} for m in messages], tools)

    _HANDLERS = {
        "fs/read_text_file": _read_file,
        "fs/write_text_file": _write_file,
        "terminal/create": _run_command,
        "terminal/output": _output,
        "terminal/wait_for_exit": _exit,
        "terminal/kill": _kill,
        "terminal/release": _release,
        "session/request_permission": _permission,
        "_sovereign/model": _model,
    }


class _Declined(OSError):
    """The user's no. The agent is told, and may go on with something else."""


# ----------------------------------------------------------------- terminal

def _show(text: str) -> None:
    try:
        print(text, flush=True)
    except UnicodeEncodeError:  # a terminal that does not know every character still shows that there is one
        encoding = sys.stdout.encoding or "ascii"
        print(text.encode(encoding, "backslashreplace").decode(encoding), flush=True)


def _approve() -> bool:
    """Keys pressed before the question was on the screen do not count."""
    if sys.platform == "win32":
        import msvcrt

        while msvcrt.kbhit():
            msvcrt.getwch()
    else:
        import termios

        termios.tcflush(sys.stdin, termios.TCIFLUSH)
    try:
        return input("Allow this? Type yes, or press Enter to refuse: ").strip().lower() == "yes"
    except EOFError:
        return False


def main(folder: str | None, agent: list[str] | None) -> int:
    """`agent` is a program that speaks ACP, with its arguments."""
    from backend import egress, ollama_guard

    if not folder:
        _show("Which folder?  python sovereign.py code <folder> --agent <program> [arguments]")
        return 2
    if not agent:
        _show("No coding agent is set up. OpenCode is not installed, and cannot work under these rules without a\n"
              "decision by the owner: see docs/CODING_AGENT.md. Any other program that speaks ACP can be named with\n"
              "  python sovereign.py code <folder> --agent <program> [arguments]")
        return 2
    if not (sys.stdin and sys.stdin.isatty()):
        _show("This needs a terminal: every change is approved by hand.")
        return 2
    if not ollama_guard.is_this_computer(os.environ.get("OLLAMA_HOST")):
        _show("OLLAMA_HOST names another computer. The coding agent only works with a model on this one.")
        return 2
    egress.install()
    try:
        with tempfile.TemporaryDirectory(prefix="sovereign-code-", ignore_cleanup_errors=True) as private:
            private = Path(os.path.realpath(private))
            (private / "home").mkdir()
            repository = Repository(folder, private)
            program = agent[0] if os.path.isabs(agent[0]) else _find_program(agent[0], repository.folder)
            if not program:
                raise CodingError(f"There is no program {agent[0]!r}")
            scripts = [os.path.realpath(arg) if os.path.isfile(arg) else arg for arg in agent[1:]]
            _show("The agent sees a copy of your last commit. Changes you have not committed are not in it, and your\n"
                  "files stay as they are. It has no network, and asks before each change and each command.")
            if repository.left_out:
                _show(f"Left out ({len(repository.left_out)}): links, large files, odd names and settings of agents:\n"
                      + framed("\n".join(repository.left_out[:20])))
            try:
                with Session(repository, [program, *scripts], private / "home", show=_show, approve=_approve,
                             readable=tuple({os.path.dirname(s) for s in scripts if os.path.isfile(s)})) as session:
                    while task := input("\nWhat should it do? (Enter to finish) ").strip():
                        if (reason := session.prompt(task)) != "end_turn":
                            _show(f"  It stopped: {visible(reason)[:100]}")
            except (KeyboardInterrupt, EOFError):
                _show("\nStopped.")
            finally:
                if repository.commits:
                    _show(f"\nApproved changes: {repository.commits}, on the branch {repository.branch}\n"
                          f"  look    git diff HEAD...{repository.branch}\n"
                          f"  take    git merge {repository.branch}\n"
                          f"  drop    git branch -D {repository.branch}")
                else:
                    _show("\nNothing was changed.")
    except (CodingError, IsolationError, audit.AuditUnavailable, OSError) as error:
        _show(f"\n  ✗ {visible(str(error))}")
        return 1
    return 0
