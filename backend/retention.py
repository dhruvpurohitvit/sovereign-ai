"""
How long chats, uploads, generated files and finished jobs are kept. The owner decides; until then, for ever.

  chats      days since anything last happened in the chat. Its messages, files and finished jobs go with it,
             because they hold the same text.
  uploads    days since the file was saved. Every file in a chat's folder that is not listed as generated counts.
  generated  days since the file was made
  jobs       days since the job finished, was cancelled or failed

A chat with a waiting or running job is left alone. Whatever cannot be removed completely, because a file is
open or the document index cannot be reached, keeps its row, is counted as failed and is tried again next time.

What deleting means here: the rows are gone from the database, the files from the workspace and the passages from
the document index, so Sovereign can no longer show or search them. It is not proof against someone who examines
the disk. SQLite overwrites the deleted rows (secure_delete) and VACUUM rebuilds its file, but the text of files
and of the document index can stay on the disk until something else overwrites it, on an SSD for longer than any
program can control. Copies elsewhere, such as backups, are not touched. Only an encrypted disk covers those cases.

The audit log is never purged here. The caller checks that the person is the owner.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import time
from collections import Counter
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime

from backend import audit, workspace, store
from backend.db import db, delete_session_rows
from backend.jobs import TERMINAL_STATUSES
from backend.logger import log

KINDS = ("chats", "uploads", "generated", "jobs")
MAX_DAYS = 36500
INDEXED = (".pdf", ".txt", ".md")  # what api.py hands to the document index
TABLES_FILE = ".tables.sqlite3"  # copies of a chat's CSV files, made again when they are next asked about


# ---------------------------------------------------------------- settings

def get_days() -> dict[str, int | None]:
    """Days per kind. None: kept for ever."""
    with closing(db.get_connection()) as connection:
        stored = {row["kind"]: row["days"] for row in connection.execute("SELECT kind, days FROM retention")}
    return {kind: stored.get(kind) for kind in KINDS}


def set_days(days: dict[str, int | None], *, actor: str) -> dict[str, int | None]:
    """Change the kinds that are named and leave the others. Nothing is deleted before the next purge()."""
    for kind, value in days.items():
        if kind not in KINDS:
            raise ValueError(f"Choose from {', '.join(KINDS)}")
        if value is not None and (type(value) is not int or not 1 <= value <= MAX_DAYS):
            raise ValueError(f"Days must be a whole number from 1 to {MAX_DAYS}, or empty to keep everything")
    audit.record("retention.settings", actor=actor, outcome="allowed", details=dict(days))
    with closing(db.get_connection()) as connection, connection:
        for kind, value in days.items():
            if value is None:
                connection.execute("DELETE FROM retention WHERE kind = ?", (kind,))
            else:
                connection.execute("INSERT INTO retention (kind, days) VALUES (?, ?) "
                                   "ON CONFLICT (kind) DO UPDATE SET days = excluded.days", (kind, value))
    return get_days()


# ---------------------------------------------------------- what would go

@dataclass
class _Plan:
    """What goes from one chat."""

    session_id: str
    owner: str | None
    folder: str | None  # None: the id cannot be the name of a folder, so its files cannot be found
    whole: bool = False
    uploads: list[str] = field(default_factory=list)
    generated: list[str] = field(default_factory=list)
    artifact_ids: list[int] = field(default_factory=list)
    job_ids: list[str] = field(default_factory=list)
    documents: set[str] = field(default_factory=set)  # paths to take out of the document index

    def counts(self) -> Counter:
        return Counter(chats=int(self.whole), uploads=len(self.uploads), generated=len(self.artifact_ids),
                       jobs=len(self.job_ids))


def _seconds(text: str | None) -> float:
    """Chats are stored in local time, jobs in UTC. A date that cannot be read counts as new: when in doubt, keep."""
    if text is None:
        return float("-inf")
    try:
        return datetime.fromisoformat(text).timestamp()
    except (ValueError, TypeError, OSError, OverflowError):
        return float("inf")


def _folder(session_id: str) -> str | None:
    """The chat's folder. None for an id that names no chat folder, and for a link to somewhere else."""
    try:
        folder = workspace.session_folder(session_id)
    except ValueError:
        return None
    real = os.path.join(os.path.realpath(workspace.WORKSPACE_DIR), os.path.basename(folder))
    return folder if os.path.normcase(os.path.realpath(folder)) == os.path.normcase(real) else None


def _files(folder: str | None) -> dict[str, float]:
    """Path and time of each file directly in the folder. What programs left in subfolders goes with the chat."""
    if folder is None or not os.path.isdir(folder):
        return {}
    with os.scandir(folder) as entries:
        return {entry.path: entry.stat(follow_symlinks=False).st_mtime for entry in entries
                if not entry.is_dir(follow_symlinks=False) and not entry.name.startswith(TABLES_FILE)}


def _same(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _session_ids(connection: sqlite3.Connection) -> list[str]:
    query = "SELECT session_id FROM sessions WHERE session_id IS NOT NULL"
    if _has_jobs(connection):
        query += " UNION SELECT session_id FROM jobs"  # jobs can outlive their chat
    return [row["session_id"] for row in connection.execute(query)]


def _has_jobs(connection: sqlite3.Connection) -> bool:
    # backend/jobs.py makes this table when the server starts, which may never have happened here.
    return bool(store.columns(connection, "jobs"))


def _plan(connection: sqlite3.Connection, session_id: str, days: dict[str, int | None]) -> _Plan:
    now = time.time()

    def expired(kind: str, moment: float) -> bool:
        return days[kind] is not None and float("-inf") < moment < now - days[kind] * 86400

    chat = connection.execute("SELECT user_id, created_at FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
    plan = _Plan(session_id, chat["user_id"] if chat else None, _folder(session_id))
    jobs = connection.execute(
        "SELECT job_id, status, params_json, created_at, finished_at FROM jobs WHERE session_id = ?", (session_id,)
    ).fetchall() if _has_jobs(connection) else []
    finished = [job for job in jobs if job["status"] in TERMINAL_STATUSES]
    plan.job_ids = [job["job_id"] for job in finished if expired("jobs", _seconds(job["finished_at"]))]
    if chat is None or len(finished) < len(jobs):
        return plan

    files = _files(plan.folder)
    artifacts = connection.execute(
        "SELECT id, file_path, created_at FROM artifacts WHERE session_id = ?", (session_id,)).fetchall()
    listed = {_same(row["file_path"]) for row in artifacts if row["file_path"]}
    uploads = [path for path in files if _same(path) not in listed]
    messages = [row["timestamp"] for row in connection.execute(
        "SELECT timestamp FROM messages WHERE session_id = ?", (session_id,))]

    last_activity = max([
        _seconds(chat["created_at"]), *map(_seconds, messages), *files.values(),
        *(_seconds(row["created_at"]) for row in artifacts),
        *(_seconds(job[name]) for job in jobs for name in ("created_at", "finished_at")),
    ])
    if expired("chats", last_activity):
        plan.whole = True
        plan.uploads = uploads
        plan.artifact_ids = [row["id"] for row in artifacts]
        plan.job_ids = [job["job_id"] for job in jobs]
        gone = [*files, *(json.loads(job["params_json"]).get("file_path") or "" for job in jobs)]
    else:
        plan.uploads = [path for path in uploads if expired("uploads", files[path])]
        old = [row for row in artifacts if expired("generated", _seconds(row["created_at"]))]
        plan.artifact_ids = [row["id"] for row in old]
        # A file made again under the same name is listed twice. It stays while one of the rows does.
        kept = {_same(row["file_path"]) for row in artifacts if row not in old and row["file_path"]}
        paths = {_same(row["file_path"]) for row in old if row["file_path"]} - kept
        plan.generated = [path for path in files if _same(path) in paths]
        gone = [*plan.uploads, *plan.generated]
    plan.documents = {path for path in gone if path.lower().endswith(INDEXED)}
    return plan


def _plans(days: dict[str, int | None]) -> list[_Plan]:
    if not any(days.values()):
        return []
    with closing(db.get_connection()) as connection:
        plans = [_plan(connection, session_id, days) for session_id in _session_ids(connection)]
    return [plan for plan in plans if any(plan.counts().values())]


def _total(counts: Counter) -> dict[str, int]:
    return {kind: counts[kind] for kind in KINDS}


def preview() -> dict[str, int]:
    """How many of each kind purge() would delete now, including what goes along with a chat. Deletes nothing."""
    return _total(sum((plan.counts() for plan in _plans(get_days())), Counter()))


# ---------------------------------------------------------------- deleting

def purge(*, actor: str) -> dict:
    """
    Delete what preview() counts. Returns {"deleted": {kind: number}, "failed": chats that could not be cleaned
    completely, "compacted": whether the database file was rebuilt without the deleted text}.

    Deleted data may remain on the disk until it is overwritten; see the top of this file.
    Raises AuditUnavailable, before anything is deleted, when the audit log cannot be written.
    """
    days = get_days()
    plans = _plans(days)
    planned = _total(sum((plan.counts() for plan in plans), Counter()))
    if not plans:
        return {"deleted": planned, "failed": 0, "compacted": False}
    audit.record("retention.purge", actor=actor, outcome="allowed", reason="Planned", details=planned)
    if any(plan.documents for plan in plans):
        _load_index()  # takes seconds the first time, which must not happen while the database is locked

    done, failed = Counter(), 0
    for plan in plans:
        try:
            done += _purge_chat(plan.session_id, days)
        except Exception as error:  # one stubborn chat must not stop the others
            failed += 1
            log.error(f"Retention could not clean up one chat: {type(error).__name__}")  # its message may name a file
    deleted = _total(done)
    if failed or deleted != planned:
        audit.record("retention.purge", actor=actor, outcome="info", reason="Result differs from the plan",
                     details={**deleted, "failed": failed})
    return {"deleted": deleted, "failed": failed, "compacted": _compact()}


def _purge_chat(session_id: str, days: dict[str, int | None]) -> Counter:
    """
    Looks again under the write lock, because the chat may have been used since the preview. The rows are only
    really gone once the files and passages are, so a failure or a power cut leaves something to try again with.
    """
    with closing(db.get_connection()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        plan = _plan(connection, session_id, days)
        if plan.whole and plan.folder is None:
            raise ValueError("the chat's folder is not inside the workspace")
        connection.executemany("DELETE FROM artifacts WHERE id = ?", [(item,) for item in plan.artifact_ids])
        if plan.job_ids:
            connection.executemany("DELETE FROM jobs WHERE job_id = ?", [(item,) for item in plan.job_ids])
        if plan.whole:
            delete_session_rows(connection, session_id)
        if plan.owner:  # nothing is indexed without an owner
            for path in sorted(plan.documents):
                _forget_document(path, plan.owner)
        if plan.whole:
            if os.path.isdir(plan.folder):
                shutil.rmtree(plan.folder)
        elif plan.uploads or plan.generated:
            for name in ("", "-journal", "-wal", "-shm"):  # it holds a copy of the files that go
                _remove(os.path.join(plan.folder, TABLES_FILE + name))
            for path in (*plan.uploads, *plan.generated):
                _remove(path)
        return plan.counts()


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


def _load_index() -> None:
    try:
        from backend.rag_engine import get_rag_engine

        get_rag_engine()
    except Exception:  # _forget_document meets the same error and decides what it means
        pass


def _forget_document(path: str, owner: str) -> None:
    from backend import rag_engine

    try:
        rag_engine.delete_document(path, owner)
    except FileNotFoundError:  # no embedding model
        if os.path.isdir(rag_engine.INDEX_FOLDER):
            raise  # but there was one once, so the text may still be in the index


def _compact() -> bool:
    """Rebuild the file without the deleted text and empty the write-ahead log. Not possible while others use it."""
    if store.in_postgres(db.db_path):
        return store.compact(db.db_path)
    try:
        with closing(db.get_connection()) as connection:
            connection.execute("VACUUM")
            return connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
    except sqlite3.OperationalError:
        return False
