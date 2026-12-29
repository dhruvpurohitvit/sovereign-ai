"""
Tamper-evident audit log: what Sovereign allowed, what it refused, and why.

One JSON object per line in audit.jsonl beside the database. A full file is renamed to audit.000001.jsonl
and so on; nothing is ever deleted here, and the chain runs on from file to file. Each entry holds the
SHA-256 of the one before it, and audit.head holds the number and hash of the newest entry.

Canonical JSON, both hashed and stored: ASCII, keys sorted, no spaces.

What verify() finds with the chain alone:
  - an edited entry: its own hash is wrong, or, if that was recalculated, the next entry's `prev` is
  - an entry removed or inserted in the middle, or entries in another order: `seq` and `prev` do not fit
  - a half-written line after a power cut: it stays in the file as evidence and the chain goes on after it,
    so verify() keeps reporting that place

What the chain alone cannot see, and audit.head adds: entries cut off at the end, or a last entry that was
replaced. The next record() continues from audit.head, so the gap stays visible afterwards.

What neither can see: someone who may write to this folder can recalculate every hash, audit.head included,
or delete everything. Only a copy of audit.head kept outside this computer reveals that. If audit.head itself
is lost, verify() reports it, and the next record() adds an `audit.head_lost` entry.

Standard library only and no sockets: this runs inside the firewall's audit hook.
Never put prompts, document text, passwords or tokens in it.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import sys
import threading
import time
from collections import deque
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path
from typing import BinaryIO, Iterable, Iterator

from backend.contracts import AuditUnavailable

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

MAX_SEGMENT_BYTES = 10_000_000  # then a new file starts
LOCK_SECONDS = 10.0  # how long to wait for another thread or process
OUTCOMES = ("allowed", "refused", "info")
FIELDS = {"seq", "at", "event", "actor", "process", "outcome", "target", "reason", "details", "prev", "hash"}
START = (0, "0" * 64)  # (seq, hash) before the first entry

_lock = threading.Lock()
_local = threading.local()
_pending: deque[dict] = deque()  # refusals that happened while the same thread was busy with this log

if hasattr(os, "register_at_fork"):  # a forked child would inherit a lock that nobody releases
    os.register_at_fork(after_in_child=lambda: globals().update(_lock=threading.Lock()))


@dataclass(frozen=True)
class Verification:
    ok: bool
    entries: int  # readable entries in all files
    first_bad: int | None  # the `seq` that is wrong, unreadable or missing first


def path() -> Path:
    database = os.environ.get("SOVEREIGN_DB_PATH")
    folder = Path(database).parent if database else Path(__file__).resolve().parent.parent / "storage"
    return folder / "audit.jsonl"


# ------------------------------------------------------------------- locking

def _try_lock(fd: int, size: int = 1) -> bool:
    try:
        if sys.platform == "win32":
            msvcrt.locking(fd, msvcrt.LK_NBLCK, size)
        else:  # flock and not lockf: that one is lost when any other handle of this process on the file is closed
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


@contextmanager
def file_lock(file: Path, size: int = 1) -> Iterator[None]:
    """Hold `file` against other processes. The system releases it when a process dies. Not for threads."""
    fd = os.open(file, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        deadline = time.monotonic() + LOCK_SECONDS
        while not _try_lock(fd, size):
            if time.monotonic() > deadline:
                raise TimeoutError(errno.ETIMEDOUT, "another process holds the lock", str(file))
            time.sleep(0.005)
        try:
            yield
        finally:
            if sys.platform == "win32":  # on Linux closing the file is enough
                msvcrt.locking(fd, msvcrt.LK_UNLCK, size)
    finally:
        os.close(fd)


@contextmanager
def _locked() -> Iterator[None]:
    """
    One thread of one process at a time. The same thread can come back here in the middle of its own
    work, because a finalizer or signal handler may run at any point and be refused by the firewall.
    Waiting would then last forever and writing would break the chain, so that call fails at once.
    """
    if getattr(_local, "busy", False):
        raise AuditUnavailable("This thread is already using the audit log")
    _local.busy = True
    try:
        if not _lock.acquire(timeout=LOCK_SECONDS):
            raise AuditUnavailable("The audit log is busy")
        try:
            with file_lock(path().with_name("audit.lock")):
                yield
        finally:
            _lock.release()
    except OSError as error:
        raise AuditUnavailable(f"The audit log cannot be used: {error}") from error
    finally:
        _local.busy = False


# ------------------------------------------------------------------- reading

def _canonical(entry: dict) -> bytes:
    return json.dumps(entry, sort_keys=True, separators=(",", ":")).encode("ascii")


def _hash(entry: dict) -> str:
    return hashlib.sha256(_canonical({key: value for key, value in entry.items() if key != "hash"})).hexdigest()


def _parse(line: bytes) -> dict | None:
    """The entry on this line, or None. Says nothing yet about its hash."""
    try:
        entry = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if isinstance(entry, dict) and entry.keys() == FIELDS and type(entry["seq"]) is int \
            and isinstance(entry["details"], dict):
        return entry
    return None


def _intact(line: bytes, entry: dict | None) -> bool:
    # Comparing the bytes too catches a second key of the same name, which json.loads would hide.
    return entry is not None and entry["hash"] == _hash(entry) and line.rstrip(b"\n") == _canonical(entry)


def _segments() -> list[Path]:
    """The full files, oldest first."""
    found = []
    for file in path().parent.iterdir():
        match = re.fullmatch(r"audit\.(\d{6,})\.jsonl", file.name)
        if match:
            found.append((int(match[1]), file))
    return [file for _, file in sorted(found)]


def _read_head() -> tuple[int, str] | None:
    try:
        head = json.loads(path().with_name("audit.head").read_bytes())
        seq, digest = head["seq"], head["hash"]
    except (FileNotFoundError, ValueError, KeyError, TypeError, RecursionError):
        return None
    return (seq, digest) if type(seq) is int and seq > 0 and isinstance(digest, str) else None


def _open_log() -> tuple[list[Path], BinaryIO | None, int]:
    """
    A fixed view of the log, taken under the lock and then read without it, so a long read never blocks
    a refusal. Full files do not change. On Windows the open file cannot be renamed; a new one then starts later.
    """
    segments = _segments()
    try:
        active = path().open("rb")
    except FileNotFoundError:
        return segments, None, 0
    return segments, active, os.fstat(active.fileno()).st_size


def _lines(segments: list[Path], active: BinaryIO | None, size: int) -> Iterator[bytes]:
    try:
        for segment in segments:
            with segment.open("rb") as file:
                yield from file
        while active and size > 0 and (line := active.readline(size)):
            size -= len(line)
            yield line
    finally:
        if active:
            active.close()


def entries(*, event: str | None = None, after: int = 0) -> Iterator[dict]:
    """Like read, one at a time and without a limit."""
    if not path().parent.is_dir():
        return
    with _locked():
        view = _open_log()
    try:
        for line in _lines(*view):
            entry = _parse(line)
            if entry and entry["seq"] > after and event in (None, entry["event"]):
                yield entry
    except OSError as error:
        raise AuditUnavailable(f"The audit log cannot be read: {error}") from error


def read(*, event: str | None = None, after: int = 0, limit: int = 200) -> list[dict]:
    """Entries with a `seq` above `after`, oldest first. Unreadable lines are left out; verify() reports them."""
    return list(islice(entries(event=event, after=after), limit))


def verify() -> Verification:
    """Check every entry in every file. The module docstring says what this can and cannot find."""
    if not path().parent.is_dir():
        return Verification(True, 0, None)
    with _locked():
        head, view = _read_head(), _open_log()
    count, first_bad, at_head = 0, None, False
    seq, digest = START
    try:
        for line in _lines(*view):
            entry = _parse(line)
            count += entry is not None
            if first_bad is not None:
                continue
            if not _intact(line, entry) or (entry["seq"], entry["prev"]) != (seq + 1, digest):
                first_bad = seq + 1
                continue
            seq, digest = entry["seq"], entry["hash"]
            at_head = at_head or (seq, digest) == head
    except OSError as error:
        raise AuditUnavailable(f"The audit log cannot be read: {error}") from error
    if first_bad is None:
        if head and not at_head:  # cut off at the end, or the entry it names was replaced
            first_bad = min(head[0], seq + 1)
        elif not head and count:  # nothing left to say whether the end is missing
            first_bad = seq + 1
    return Verification(first_bad is None, count, first_bad)


# ------------------------------------------------------------------- writing

def _last_line(file: Path) -> tuple[bytes, bool]:
    """The last complete line, and whether half a line follows it. Reads only the end of the file."""
    try:
        with file.open("rb") as stream:
            size, block = stream.seek(0, os.SEEK_END), 4096
            while True:
                stream.seek(max(0, size - block))
                parts = stream.read(block).split(b"\n")
                if len(parts) > 2 or block >= size:
                    return (parts[-2] if len(parts) > 1 else b""), bool(parts[-1])
                block *= 2
    except FileNotFoundError:
        return b"", False


def _position() -> tuple[tuple[int, str], bool, bool]:
    """(seq, hash) to continue from, whether the file ends in half a line, and whether audit.head was lost."""
    line, torn = _last_line(path())
    head = _read_head()
    if head is None:
        last = START
        for candidate in _lines(*_open_log()):
            entry = _parse(candidate)
            if _intact(candidate, entry):
                last = (entry["seq"], entry["hash"])
        return last, torn, last != START
    if not line:  # a new file has just started
        line = next((found for file in reversed(_segments()) if (found := _last_line(file)[0])), b"")
    tail = _parse(line)
    if tail and tail["seq"] > head[0]:
        # The power went after writing entries and before audit.head. Follow the chain from audit.head, so
        # that entries which do not belong to it are never accepted.
        for candidate in _lines(*_open_log()):
            entry = _parse(candidate)
            if _intact(candidate, entry) and (entry["seq"], entry["prev"]) == (head[0] + 1, head[1]):
                head = (entry["seq"], entry["hash"])
    return head, torn, False


def _write_head(seq: int, digest: str) -> None:
    # Written in place: it is far smaller than a disk sector, and replacing the file fails on Windows
    # whenever a virus scanner has it open.
    fd = os.open(path().with_name("audit.head"), os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
    try:
        data = json.dumps({"seq": seq, "hash": digest}).encode("ascii") + b"\n"
        if os.write(fd, data) != len(data):
            raise OSError(errno.ENOSPC, "could not write all of audit.head")
        os.ftruncate(fd, len(data))
    finally:
        os.close(fd)


def _write(bodies: list[dict]) -> list[dict]:
    (seq, digest), torn, head_lost = _position()
    if head_lost:
        bodies = [_body("audit.head_lost", actor="system", outcome="info", target="audit.head",
                        reason=f"Missing or unreadable: entries after {seq} may have been removed"), *bodies]
    written = []
    for body in bodies:
        entry = {"seq": seq + 1, **body, "prev": digest}
        entry["hash"] = _hash(entry)
        seq, digest = entry["seq"], entry["hash"]
        written.append(entry)
    data = b"".join(_canonical(entry) + b"\n" for entry in written)

    file = path()
    with suppress(FileNotFoundError):
        if file.stat().st_size >= MAX_SEGMENT_BYTES:
            segments = _segments()
            number = int(segments[-1].name.split(".")[1]) + 1 if segments else 1
            with suppress(PermissionError):  # Windows: someone is reading it. Go on in this file for now.
                file.rename(file.with_name(f"audit.{number:06d}.jsonl"))
                torn = False
    fd = os.open(file, os.O_RDWR | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0), 0o600)
    try:
        size = os.fstat(fd).st_size
        data = b"\n" + data if torn else data
        try:
            if os.write(fd, data) != len(data):
                raise OSError(errno.ENOSPC, "could not write the whole entry")
            os.fsync(fd)  # before audit.head, which must never be ahead of the log after a power cut
            _write_head(seq, digest)
        except OSError:
            with suppress(OSError):
                os.ftruncate(fd, size)  # our own incomplete bytes, not evidence
            raise
    finally:
        os.close(fd)
    return written[1:] if head_lost else written


def _body(event: str, *, actor: str, outcome: str, target: str = "", reason: str = "",
          details: dict | None = None) -> dict:
    if outcome not in OUTCOMES:
        raise ValueError(f"outcome must be one of {OUTCOMES}, not {outcome!r}")
    body = {
        "at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "event": event,
        "actor": actor,
        "process": f"{os.path.basename(sys.executable)} ({os.getpid()})",
        "outcome": outcome,
        "target": target,
        "reason": reason,
        "details": details or {},
    }
    return json.loads(json.dumps(body, allow_nan=False))  # as it will be read back, or its hash would differ


def record_many(items: Iterable[dict]) -> list[dict]:
    """Several entries in one write. Each item holds the arguments of record."""
    bodies = [_body(**item) for item in items]
    if getattr(_local, "busy", False):
        _pending.extend(body for body in bodies if body["outcome"] == "refused")
        raise AuditUnavailable("This thread is already using the audit log. Refusals are written afterwards.")
    try:
        path().parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise AuditUnavailable(f"The audit log cannot be used: {error}") from error
    with _locked():
        written = _write(bodies)
        with suppress(OSError):  # the caller's own entries are safe; these stay for the next call
            for _ in range(100):  # writing one may cause another
                if not _pending:
                    break
                _write([_pending[0]])
                _pending.popleft()
    return written


def record(event: str, *, actor: str, outcome: str, target: str = "", reason: str = "",
           details: dict | None = None) -> dict:
    """
    Append one entry and return it. When this returns, the entry is on the disk. Raises AuditUnavailable when
    it is not; the action must then not go ahead.
    """
    return record_many([{"event": event, "actor": actor, "outcome": outcome, "target": target,
                         "reason": reason, "details": details}])[0]
