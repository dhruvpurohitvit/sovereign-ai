"""
The owner's Set-up page: which database, and where code runs. Everything is below /admin, which only the owner enters.

A password or a server link is accepted only from this computer itself, so that it never crosses the network. The
administrator's password is used once, to make a user and a database for Sovereign, and is not kept.
"""

from __future__ import annotations

import ipaddress
import threading
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, SecretStr

from backend import audit, code_runner, move, routes_tools, speech, store
from backend.contracts import AuditUnavailable, Profile
from backend.routes_store import needs
from backend.websearch import flow, settings

router = APIRouter(prefix="/admin/setup")
_moving = threading.Lock()


class Database(BaseModel):
    """Either a link, or the password of PostgreSQL's administrator."""

    link: SecretStr = SecretStr("")
    password: SecretStr = SecretStr("")
    admin: str = Field("postgres", max_length=63)
    port: int = Field(5432, ge=1, le=65535)


class Code(BaseModel):
    run_code: Literal["docker", "browser"]


class Language(BaseModel):
    on: bool


class Voice(BaseModel):
    on: bool


class Mode(BaseModel):
    mode: Profile


def _at_this_computer(request: Request) -> bool:
    try:
        direct = ipaddress.ip_address(request.client.host).is_loopback
    except (AttributeError, ValueError):
        return False
    return direct and not any(name in request.headers for name in ("x-forwarded-for", "forwarded", "tailscale-user-login"))


def _only_here(request: Request) -> None:
    if not _at_this_computer(request):
        raise HTTPException(status_code=403, detail="Open this page on the computer Sovereign runs on, as "
                                                    "http://localhost, to change the database.")


def _change(action, *arguments, **options):
    """One move at a time, and none while an answer is being written."""
    from backend.api import jobs  # api.py imports this module

    waiting = jobs.overview()
    if waiting["running"] or waiting["waiting"]:
        raise HTTPException(status_code=409, detail="An answer is being written. Try again when it is finished.")
    if not _moving.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="The database is being changed already.")
    try:
        return action(*arguments, **options)
    except (move.MoveError, ValueError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    except AuditUnavailable as error:
        raise HTTPException(status_code=503, detail="The audit log cannot be written, so nothing was done") from error
    finally:
        _moving.release()


@router.get("")
def read_setup(request: Request, _user: str = needs("settings.manage")):
    warning = ""
    if store.postgres is not None:
        try:
            if move.check(store.postgres)["open_to_network"]:
                warning = ("This PostgreSQL also listens on your network. Sovereign itself uses it only on this computer. "
                           "Its setting listen_addresses = 'localhost' closes that.")
        except move.MoveError as error:
            warning = str(error)
    code, docker = code_runner.settings(), code_runner.docker_state()
    return {
        "here": _at_this_computer(request),
        "database": {"kind": "postgresql" if store.postgres else "sqlite",
                     "place": store.postgres.shown() if store.postgres else store.DEFAULT_DB_PATH,
                     "old_copy": move.old_copy(), "warning": warning},
        "code": {**code, "docker": docker,
                 "languages": code_runner.languages(code["docker_languages"], docker == "running")},
        "runs": code_runner.recent_runs(),
        "voice": speech.state(),
    }


# -------------------------------------------------------------------- mode

@router.get("/mode")
def read_mode(request: Request, _user: str = needs("settings.manage")):
    return {"mode": settings.profile(), "here": _at_this_computer(request)}


@router.post("/mode")
def choose_mode(body: Mode, request: Request, user: str = needs("settings.manage")):
    """Personal or Confidential, until Sovereign is closed. The stricter way is open from every device of the owner."""
    from backend.api import jobs

    before = settings.profile()
    if body.mode == before:
        return {"mode": before}
    if body.mode == Profile.PERSONAL and not _at_this_computer(request):
        raise HTTPException(status_code=403, detail="Personal mode can only be switched on at the computer Sovereign "
                                                    "runs on, as http://localhost.")
    if body.mode == Profile.CONFIDENTIAL:
        settings.choose_profile(body.mode)  # first, so that nothing new starts in the old mode while we look
        busy = jobs.overview()
        if busy["running"] or busy["waiting"]:  # an answer keeps the mode in which it began
            settings.choose_profile(before)
            raise HTTPException(status_code=409, detail="An answer is being written. Cancel it or wait, then switch.")
    try:
        audit.record("mode.choose", actor=user, outcome="allowed", target=body.mode.value)
    except AuditUnavailable as error:  # the stricter mode stays: it needs no permission
        raise HTTPException(status_code=503, detail="The audit log cannot be written") from error
    settings.choose_profile(body.mode)
    if body.mode == Profile.CONFIDENTIAL:
        for server in routes_tools.servers().running():
            routes_tools.servers().stop(server, actor=user)
        flow.permissions().turn_off(user)
    return {"mode": body.mode}


# ---------------------------------------------------------------- database

@router.post("/database/postgresql")
def use_postgresql(body: Database, request: Request, user: str = needs("settings.manage")):
    _only_here(request)
    link, password = body.link.get_secret_value().strip(), body.password.get_secret_value()

    def connect():
        if link:
            chosen = store.Link.parse(link)
        elif password:
            chosen = move.make_database(password, port=body.port, admin=body.admin)
        else:
            raise ValueError("Paste a server link, or type the password of PostgreSQL.")
        return move.to_postgres(chosen, actor=user)

    return {"rows": sum(_change(connect).values())}


@router.post("/database/sqlite")
def use_sqlite(request: Request, user: str = needs("settings.manage")):
    _only_here(request)
    return {"rows": sum(_change(move.to_sqlite, actor=user).values())}


@router.delete("/database/old-copy")
def delete_old_copy(request: Request, user: str = needs("settings.manage")):
    _only_here(request)
    _change(move.delete_old_copy, actor=user)
    return {"old_copy": move.old_copy()}


# --------------------------------------------------------------------- code

def _save(user: str, **changes) -> None:
    from backend.api import sharing

    try:
        audit.record("setup.code", actor=user, outcome="allowed", details=changes)
    except AuditUnavailable as error:
        raise HTTPException(status_code=503, detail="The audit log cannot be written, so nothing was done") from error
    sharing.update_settings(**changes)


@router.post("/code")
def choose_code(body: Code, user: str = needs("settings.manage")):
    """Choosing Docker opens it now, and lets Sovereign open it again whenever code is to run."""
    _save(user, run_code=body.run_code, start_docker=body.run_code == "docker")
    problem = code_runner.open_docker() if body.run_code == "docker" else ""
    return {"problem": problem}


@router.post("/voice")
def choose_voice(body: Voice, user: str = needs("settings.manage")):
    """Switching it on downloads the speech program and its model when they are not here yet."""
    if body.on and (reason := speech.refusal()):
        raise HTTPException(status_code=422, detail=reason)
    _save(user, voice=body.on)
    if body.on and not speech.ready():
        speech.download(actor=user)
    return speech.state()


@router.post("/languages/{language}")
def choose_language(language: Literal["python", "javascript", "java", "c"], body: Language,
                    user: str = needs("settings.manage")):
    """Switching one on downloads it when it is not here yet. Switching it off keeps it on the disk."""
    chosen = [one for one in code_runner.LANGUAGES
              if (body.on if one == language else one in code_runner.settings()["docker_languages"])]
    _save(user, docker_languages=chosen)
    if body.on and code_runner.docker_state() == "running" and language not in code_runner.ready():
        code_runner.download(language, actor=user)
    return {"languages": chosen}
