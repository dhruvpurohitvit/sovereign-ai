"""
Web search in the app. The rules are in backend/websearch; this file only knows who is asking.

When the feature is off, and for guests, every route answers 404, as if it did not exist.
"""

from __future__ import annotations

import time
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from backend.contracts import AuditUnavailable, PolicyDenied
from backend.db import db
from backend.websearch import chat, flow, settings


def _user(request: Request) -> dict:
    user = request.state.user
    if not settings.enabled() or user["role"] == "guest":
        raise HTTPException(status_code=404, detail="Not Found")
    return user


def _owner(user: Annotated[dict, Depends(_user)]) -> dict:
    if user["role"] != "owner":
        raise HTTPException(status_code=403, detail="Only the host can do this")
    return user


User = Annotated[dict, Depends(_user)]
Owner = Annotated[dict, Depends(_owner)]
router = APIRouter(prefix="/web")


class SwitchOn(BaseModel):
    minutes: int


class ProposalIn(BaseModel):
    session_id: str
    kind: Literal["search", "fetch"] = "search"
    text: str


def _check_chat(session_id: str, user: dict) -> None:
    if not db.session_exists(session_id) or not db.session_belongs_to_user(session_id, user["username"]):
        raise HTTPException(status_code=404, detail="Session not found")


def _shown(proposal: flow.Proposal) -> dict:
    return {"id": proposal.id, "kind": proposal.kind, "text": proposal.text, "host": proposal.host,
            "seconds_left": max(0, int(proposal.expires - time.monotonic()))}


@router.get("/status")
def web_status(user: User):
    return {**flow.status(), "can_switch": user["role"] == "owner"}


@router.post("/switch")
def turn_on(change: SwitchOn, user: Owner):
    if settings.provider() is None:
        raise HTTPException(status_code=409, detail=flow.NO_PROVIDER)
    try:
        flow.permissions().turn_on(user["username"], settings.profile(), change.minutes * 60)
    except PolicyDenied as error:
        raise HTTPException(status_code=403, detail=str(error)) from error
    except AuditUnavailable as error:
        raise HTTPException(
            status_code=503, detail="The audit log cannot be written, so web search stays off.") from error
    return web_status(user)


@router.delete("/switch")
def turn_off(user: Owner):
    try:
        flow.permissions().turn_off(user["username"])
    except AuditUnavailable:
        pass  # it is off already; only the entry is missing
    return web_status(user)


@router.get("/chats/{session_id}")
def web_in_chat(session_id: str, user: User):
    """What waits for a decision in this chat, and what earlier requests brought."""
    _check_chat(session_id, user)
    return {
        "restricted": chat.NOTE if chat.has_web(session_id) else "",
        "waiting": [_shown(proposal) for proposal in flow.waiting(user["username"], session_id)],
        "entries": chat.entries(session_id),
    }


@router.post("/proposals")
def propose(wanted: ProposalIn, user: User):
    """Check a text and keep it for the person to look at. Sends nothing."""
    _check_chat(wanted.session_id, user)
    try:
        return _shown(flow.propose(user["username"], wanted.session_id, wanted.kind, wanted.text))
    except PolicyDenied as error:
        raise HTTPException(status_code=403, detail=str(error)) from error


@router.post("/proposals/{proposal_id}/approve")
def approve(proposal_id: str, user: User):
    """The click on "Send". The only way for a text to leave."""
    proposal = flow.take(proposal_id, user["username"])
    if proposal is None:
        raise HTTPException(status_code=404, detail="This request was already decided, or it has expired.")
    _check_chat(proposal.session_id, user)
    try:
        return flow.approve(proposal)
    except PolicyDenied as error:
        raise HTTPException(status_code=403, detail=str(error)) from error


@router.delete("/proposals/{proposal_id}")
def reject(proposal_id: str, user: User):
    return {"removed": flow.take(proposal_id, user["username"]) is not None}


def privacy_note() -> str:
    """Added to the statement on /privacy, which would otherwise not be true while web search is on."""
    if not settings.enabled() or not flow.status()["on"]:
        return ""
    return " Web search is on: a text that someone approves is sent to the internet by a separate program."
