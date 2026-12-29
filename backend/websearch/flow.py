"""
From a proposed text to web text in a chat.

Anyone may propose: the person in the app, or the model through the tool `web_search`. A proposal does nothing but wait.
Only `approve` sends, and only the route that handles the person's click calls it. The id it needs is random, works
once, belongs to one user and one text, and is never given to the model.

Proposals live in memory: a query nobody approved should not end up on the disk.
"""

from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass
from functools import lru_cache

from backend.contracts import Capability, PolicyDenied, ToolContext, ToolSpec
from backend.websearch import chat, settings
from backend.websearch.approval import Permissions
from backend.websearch.private import private_texts
from backend.websearch.screen import MAX_QUERY
from backend.websearch.service import WebSearch

PROPOSAL_SECONDS = 600
MAX_WAITING = 5  # per user, so a model cannot bury someone in questions
NO_PROVIDER = "No search provider is set up."

_lock = threading.Lock()
_waiting: dict[str, Proposal] = {}


@dataclass(frozen=True)
class Proposal:
    id: str
    actor: str
    session_id: str
    kind: str  # "search" or "fetch"
    text: str
    host: str  # where it would be sent
    expires: float


@lru_cache(maxsize=1)
def permissions() -> Permissions:
    return Permissions()  # creates its file, so only once web search is really in use


def _web() -> WebSearch:
    if not settings.enabled():
        raise PolicyDenied("Web search is not available.")
    provider = settings.provider()
    if provider is None:
        raise PolicyDenied(NO_PROVIDER)
    return WebSearch(provider, permissions())


def _context(actor: str, session_id: str) -> ToolContext:
    return ToolContext(actor, session_id, settings.profile(), chat.has_web(session_id))


def _private(actor: str) -> list[str] | None:
    try:
        return private_texts(actor)
    except Exception:  # the check that gets None refuses and says why
        return None


def status() -> dict:
    """For the indicator. Only call it when `settings.enabled()`."""
    provider = settings.provider()
    state = permissions().status(settings.profile())
    if provider is None:
        return {**state, "on": False, "set_up": False, "message": NO_PROVIDER, "host": None}
    return {**state, "set_up": True, "message": "", "host": provider.host}


def propose(actor: str, session_id: str, kind: str, text: str) -> Proposal:
    """Raises PolicyDenied when the text would be refused anyway. The caller has checked who owns the chat."""
    host = _web().check(kind, text, _context(actor, session_id), _private(actor))
    now = time.monotonic()
    with _lock:
        for key in [key for key, old in _waiting.items() if old.expires <= now]:
            del _waiting[key]
        mine = [old for old in _waiting.values() if old.actor == actor]
        for old in mine:
            if (old.session_id, old.kind, old.text) == (session_id, kind, text):
                return old
        if len(mine) >= MAX_WAITING:
            raise PolicyDenied(f"{MAX_WAITING} requests are already waiting for your decision.")
        proposal = Proposal(secrets.token_urlsafe(24), actor, session_id, kind, text, host, now + PROPOSAL_SECONDS)
        _waiting[proposal.id] = proposal
    return proposal


def waiting(actor: str, session_id: str) -> list[Proposal]:
    now = time.monotonic()
    with _lock:
        return [one for one in _waiting.values()
                if (one.actor, one.session_id) == (actor, session_id) and one.expires > now]


def take(proposal_id: str, actor: str) -> Proposal | None:
    """Remove a proposal, to send it or to drop it. Another user's id is left alone."""
    with _lock:
        proposal = _waiting.get(proposal_id)
        if proposal is None or proposal.actor != actor:
            return None
        del _waiting[proposal_id]
    return proposal if proposal.expires > time.monotonic() else None


def approve(proposal: Proposal) -> dict:
    """The person agreed to send exactly this text. Returns what came back, already stored with the chat."""
    web, actor, session_id, text = _web(), proposal.actor, proposal.session_id, proposal.text
    context, private = _context(actor, session_id), _private(actor)
    permissions().approve(actor, session_id, proposal.kind, text)
    if proposal.kind == "search":
        results = [(result.url, result.segment) for result in web.search(text, context, private)]
    else:
        results = [(text, web.fetch(text, context, private))]
    return chat.save(session_id, proposal.kind, text, results)


def register_tool(registry) -> None:
    """Give agents the tool `web_search`. Without the feature there is no such tool."""
    if not settings.enabled():
        return

    def handler(context: ToolContext, arguments: dict) -> str:
        propose(context.actor, context.session_id, "search", arguments["query"])
        return "The user was asked. Nothing has been sent. If they agree, the results appear in this chat."

    registry.register(ToolSpec(
        "web_search",
        "Ask the user to allow a web search. Never put anything from their documents or about them into the query.",
        {
            "type": "object",
            "properties": {"query": {"type": "string", "minLength": 1, "maxLength": MAX_QUERY}},
            "required": ["query"],
            "additionalProperties": False,
        },
        frozenset({Capability.NETWORK}),
        handler,
    ))
