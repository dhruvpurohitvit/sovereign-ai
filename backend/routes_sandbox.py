"""
The server's part of "Run in the browser": the page Python runs in, the chat's files, and the block after a breach.

Python itself never runs here. The browser reports a breach; from then on this user stays blocked, also after a
reload or on another device, until they click "Allow again". Only the reason is kept, never code or output.
"""

import os
import sqlite3
import threading
import time
from collections import defaultdict, deque
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from backend import audit, store
from backend.contracts import AuditUnavailable, PolicyDenied, Profile, ToolContext
from backend.db import DEFAULT_DB_PATH, db
from backend.tools import chat_tools
from backend.websearch import chat

PAGE = Path(__file__).resolve().parent.parent / "frontend-react" / "dist" / "sandbox.html"

# A breach is logged only when it blocks, and blocking again needs an "Allow again". Limiting that click
# therefore limits the log, and a breach itself never has to be turned away.
MAX_ALLOWS_PER_HOUR = 20

router = APIRouter()
_allows: dict[str, deque] = defaultdict(deque)
_lock = threading.Lock()


class Violation(BaseModel):
    reason: Literal["timeout", "memory", "output", "violation", "malformed"]


def _connect() -> closing[sqlite3.Connection]:
    return closing(store.connect(DEFAULT_DB_PATH, each_saved=True))  # each statement is saved


def create_tables(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TABLE IF NOT EXISTS sandbox_blocks (username TEXT PRIMARY KEY, reason TEXT NOT NULL, at TEXT NOT NULL)")


with _connect() as _connection:
    create_tables(_connection)


def _state(username: str) -> dict:
    with _connect() as connection:
        row = connection.execute("SELECT reason FROM sandbox_blocks WHERE username = ?", (username,)).fetchone()
    return {"user": username, "blocked": row[0] if row else ""}


@router.get("/sandbox.html", include_in_schema=False)
def sandbox_page():
    """The only page that may be framed, and only by this app. Its own policy forbids every connection."""
    if not PAGE.is_file():
        raise HTTPException(status_code=404, detail="The web app is not built")
    policy = PAGE.read_text(encoding="utf-8").split('http-equiv="Content-Security-Policy" content="', 1)[1].split('"', 1)[0]
    return FileResponse(PAGE, headers={
        "Content-Security-Policy": f"{policy}; frame-ancestors 'self'; sandbox allow-scripts",
        "X-Frame-Options": "SAMEORIGIN",
        "Cache-Control": "no-cache",  # the page and the hash in its policy must belong together
    })


@router.get("/sandbox/state")
def sandbox_state(request: Request, session_id: str = ""):
    """
    Asked before every run. `refused` says why this chat's code may not run: a web page could have written it.
    `files` are the chat's own files, which the code may open.
    """
    username = request.state.user["username"]
    if session_id and not db.session_belongs_to_user(session_id, username):
        raise HTTPException(status_code=404, detail="Session not found")
    refused = chat.NOTE if session_id and chat.has_web(session_id) else ""
    files = _files(session_id, username) if session_id and not refused else {}
    return {**_state(username), "refused": refused,
            "files": [{"name": name, "size": os.path.getsize(path)} for name, path in files.items()]}


@router.get("/sandbox/files/{session_id}/{name}")
def sandbox_file(session_id: str, name: str, request: Request):
    """One file for the sandbox in this person's browser. Only a name from the list works, so no path does."""
    path = _files(session_id, request.state.user["username"]).get(name)
    if path is None:
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(path, filename=name, media_type="application/octet-stream", headers={"Cache-Control": "no-store"})


def _files(session_id: str, username: str) -> dict[str, str]:
    from backend.api import sharing  # api.py imports this module

    if not sharing.access(username)["allow_files"]:
        return {}
    try:
        return chat_tools._files(ToolContext(username, session_id, Profile.CONFIDENTIAL))
    except (PolicyDenied, ValueError) as error:  # someone else's chat, or an id that is not one
        raise HTTPException(status_code=404, detail="Session not found") from error


@router.post("/sandbox/violations")
def report_violation(body: Violation, request: Request):
    username = request.state.user["username"]
    with _connect() as connection:
        blocked_now = connection.execute(
            "INSERT INTO sandbox_blocks VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
            (username, body.reason, datetime.now(timezone.utc).isoformat()),
        ).rowcount
    if blocked_now:
        _record("sandbox.breach", username, "refused", body.reason)  # if this fails, the block stays
    return _state(username)


@router.post("/sandbox/allow")
def allow_again(request: Request):
    username = request.state.user["username"]
    with _lock:
        reason = _state(username)["blocked"]
        if reason:
            recent, now = _allows[username], time.monotonic()
            while recent and recent[0] < now - 3600:
                recent.popleft()
            if len(recent) >= MAX_ALLOWS_PER_HOUR:
                raise HTTPException(status_code=429, detail="Python was stopped too often. Try again in an hour.")
            _record("sandbox.allow", username, "allowed", reason)  # if this fails, the block stays
            recent.append(now)
            with _connect() as connection:
                connection.execute("DELETE FROM sandbox_blocks WHERE username = ?", (username,))
    return _state(username)


def _record(event: str, username: str, outcome: str, reason: str) -> None:
    try:
        audit.record(event, actor=username, outcome=outcome, target="browser", reason=reason)
    except AuditUnavailable as error:
        raise HTTPException(status_code=503, detail="The audit log cannot be written. Python stays blocked.") from error
