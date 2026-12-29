"""
The owner's page for their data: how long it is kept, the audit log as a file, and backups.

Everything is below /admin, which the server opens to the owner only; each route also asks the table in roles.py.

Backups are kept in the folder "backups" beside the database. A passphrase comes in the request body, and is never
stored, logged or put in the audit log. Restoring here checks and unpacks a backup and stops there: the running
server keeps its data. The owner then stops the server and runs the command from the answer, which puts it into use.
"""

import json
import re
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, SecretStr, StrictInt

from backend import audit, backup, retention
from backend.contracts import AuditUnavailable
from backend.db import PROJECT_ROOT
from backend.roles import role_allows


@asynccontextmanager
async def _while_running(_app):
    with backup.server_running():
        yield


router = APIRouter(prefix="/admin/store", lifespan=_while_running)


def needs(action: str):
    """The signed-in name, when that person's role allows the action."""
    def check(request: Request) -> str:
        user = request.state.user
        if not role_allows(user.get("role"), action):
            raise HTTPException(status_code=403, detail="Your account may not do this")
        return user["username"]
    return Depends(check)


def _answer(action, *arguments, **options):
    """Run it, and turn what it refuses into an answer the page can show."""
    try:
        return action(*arguments, **options)
    except (backup.BackupError, ValueError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except AuditUnavailable as error:
        raise HTTPException(status_code=503, detail="The audit log cannot be written, so nothing was done") from error


# --------------------------------------------------------------- retention

@router.get("/retention")
def read_retention(_user: str = needs("retention.manage")):
    """The days, and what a purge would delete now."""
    return {"days": retention.get_days(), "preview": retention.preview()}


@router.patch("/retention")
def change_retention(days: dict[str, Optional[StrictInt]], user: str = needs("retention.manage")):
    _answer(retention.set_days, days, actor=user)
    return read_retention(user)


@router.post("/retention/purge")
def purge(user: str = needs("retention.manage")):
    return _answer(retention.purge, actor=user)


# --------------------------------------------------------------- audit log

@router.get("/audit")
def export_audit_log(user: str = needs("audit.read")):
    """
    The log as a text file. The first line says whether the chain was intact; the others are the lines of the log
    exactly as stored, also unreadable ones, so the chain can be checked again elsewhere.
    """
    before = _answer(audit.verify)  # writing an entry can hide that audit.head was missing
    _answer(audit.record, "audit.export", actor=user, outcome="allowed")
    checked = _answer(audit.verify)
    first = {"export": {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "ok": before.ok and checked.ok,
                        "entries": checked.entries, "first_bad": before.first_bad or checked.first_bad}}
    with audit._locked():
        view = audit._open_log()

    def lines():
        yield json.dumps(first).encode("ascii") + b"\n"
        yield from audit._lines(*view)

    name = f"sovereign-audit-{datetime.now():%Y%m%d-%H%M%S}.jsonl"
    return StreamingResponse(lines(), media_type="application/x-ndjson",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ----------------------------------------------------------------- backups

class Passphrase(BaseModel):
    passphrase: SecretStr  # shown as stars wherever it might be printed


def _folder():
    return backup.server_lock().with_name("backups")


def _file(name: str):
    path = _folder() / name
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*\.backup", name) or not path.is_file():
        raise HTTPException(status_code=404, detail="Backup not found")
    return path


@router.get("/backups")
def list_backups(_user: str = needs("backup.create")):
    files = sorted(_folder().glob("*.backup"), key=lambda file: file.stat().st_mtime, reverse=True)
    return {"folder": str(_folder()), "backups": [
        {"name": file.name, "bytes": file.stat().st_size,
         "at": datetime.fromtimestamp(file.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")}
        for file in files]}


@router.post("/backups")
def create_backup(body: Passphrase, user: str = needs("backup.create")):
    _folder().mkdir(mode=0o700, exist_ok=True)
    path = _folder() / f"sovereign-{datetime.now():%Y%m%d-%H%M%S}.backup"
    size = _answer(backup.create, path, body.passphrase.get_secret_value(), actor=user)
    return {"name": path.name, "bytes": size}


@router.get("/backups/{name}")
def download_backup(name: str, user: str = needs("backup.create")):
    path = _file(name)
    _answer(audit.record, "backup.download", actor=user, outcome="allowed", target=name)
    return FileResponse(path, filename=name, media_type="application/octet-stream")


@router.post("/backups/{name}/unpack")
def unpack_backup(name: str, body: Passphrase, user: str = needs("backup.restore")):
    """Check the backup and unpack it beside the data in use, which stays as it is."""
    folder = _answer(backup.unpack, _file(name), body.passphrase.get_secret_value(), actor=user)
    python = sys.executable
    if " " in python:
        python = f'& "{python}"' if sys.platform == "win32" else f"'{python}'"  # PowerShell needs the &
    return {"folder": str(folder), "run_in": PROJECT_ROOT, "command": f'{python} -m backend.backup activate "{folder}"'}
