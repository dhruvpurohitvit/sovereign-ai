"""
Web search, put together. Each request passes these steps in this order, and the first "no" ends it:

    profile -> owner's switch -> screen -> approval of the exact text -> audit entry -> broker

Nothing is sent before the last step. Opening a result is a request of its own with its own approval, because a URL
can carry data out as well as a query can. Every refusal raises PolicyDenied with a message for the user.

What comes back is tainted. A caller that puts it into a conversation must set `web_content_present` in the
ToolContext from then on, so that write, execute and desktop tools stay off.

The audit log gets a hash of the query, not its text. Someone who guesses a short query can check the guess against it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlencode

from backend import audit, egress, policy
from backend.contracts import ContextSegment, Feature, PolicyDenied, ToolContext
from backend.websearch import broker, extract
from backend.websearch.approval import Permissions, fingerprint
from backend.websearch.screen import MAX_QUERY, screen

MAX_RESULTS = 10
MAX_REPLY = 6 * broker.MAX_BODY + 10_000  # JSON writes one character as up to six
_COMMAND = [sys.executable, "-I", "-S", str(Path(broker.__file__).resolve())]
_KILL_AFTER = broker.SECONDS + 5  # the broker keeps its own time; this is for a name lookup that hangs


@dataclass(frozen=True)
class Provider:
    """A search service that answers GET with JSON. Everything Sovereign needs to know about it is here."""

    host: str
    path: str
    query_parameter: str
    results: tuple[str, ...]  # the keys that lead to the list of results
    title: str = "title"  # the names of the fields in each result
    url: str = "url"
    snippet: str = "snippet"
    fixed: tuple[tuple[str, str], ...] = field(default=(), repr=False)  # other parameters; may hold an API key


@dataclass(frozen=True)
class Result:
    url: str  # checked to be plain https, but chosen by someone else
    segment: ContextSegment  # title and snippet


class WebSearch:
    def __init__(self, provider: Provider, permissions: Permissions):
        self._provider = provider
        self._permissions = permissions

    def check(self, kind: str, text: str, context: ToolContext, private_texts: Iterable[str]) -> str:
        """Every step before the approval, so that nobody is asked about a text that would be refused. The host."""
        return self._checked(kind, text, context, private_texts).host

    def _checked(self, kind: str, text: str, context: ToolContext, private_texts: Iterable[str]) -> _Request:
        request = _Request(self._permissions, kind, text, context)
        if kind == "search":
            provider = self._provider
            parameters = {**dict(provider.fixed), provider.query_parameter: text}
            request.check(private_texts, text, MAX_QUERY,
                          lambda: f"https://{provider.host}{provider.path}?{urlencode(parameters)}")
        else:
            request.check(private_texts, _decoded(text), broker.MAX_URL, lambda: text)
        return request

    def search(self, query: str, context: ToolContext, private_texts: Iterable[str]) -> list[Result]:
        """Needs `permissions.approve(actor, session, "search", query)` for exactly this query."""
        provider = self._provider
        request = self._checked("search", query, context, private_texts)
        page = request.send()
        try:
            found = json.loads(page["text"])
            for key in provider.results:
                found = found[key]
            return _results(provider, found)
        except (ValueError, LookupError, TypeError, RecursionError):
            raise request.refuse("The search service gave an answer that cannot be read.") from None

    def fetch(self, url: str, context: ToolContext, private_texts: Iterable[str]) -> ContextSegment:
        """Needs `permissions.approve(actor, session, "fetch", url)` for exactly this URL. Reaches only its host."""
        request = self._checked("fetch", url, context, private_texts)
        page = request.send()
        try:
            return extract.segment(page["text"], page["type"], request.host)
        except Exception:  # whatever a hostile page provokes in the parser
            raise request.refuse("The page cannot be read.") from None


class _Request:
    """One request on its way through the steps."""

    def __init__(self, permissions: Permissions, kind: str, text: str, context: ToolContext):
        self._permissions, self._kind, self._text, self._context = permissions, kind, text, context
        self._url = self.host = ""
        self._approved = False

    def check(self, private_texts: Iterable[str], shown: str, limit: int, build_url) -> None:
        """Everything but the approval. Raises PolicyDenied. `shown` is the text to screen."""
        context = self._context
        decision = policy.feature_allowed(context.profile, Feature.WEB_SEARCH)
        if not decision.allowed:
            raise self.refuse(decision.reason)
        if not self._permissions.status(context.profile)["on"]:
            raise self.refuse("Web search is off. The owner can turn it on for a limited time.")
        try:
            decision = screen(shown, private_texts, limit=limit)
        except Exception:  # private texts that cannot be read: nothing can be said about the query
            raise self.refuse("The query could not be compared with your documents.") from None
        if not decision.allowed:
            raise self.refuse(decision.reason)
        try:
            url = build_url()
            self._url, self.host = url, broker.check_url(url)[0]
        except broker.Refused as refusal:
            raise self.refuse(str(refusal)) from None

    def send(self) -> dict:
        """Uses up the approval, writes the audit entry and asks the broker."""
        self._approved = self._permissions.use(self._context.actor, self._context.session_id, self._kind, self._text)
        if not self._approved:
            raise self.refuse("This exact text has not been approved, or the approval was used or has expired.")
        try:
            self._log("allowed", "Approved by the user.")
        except Exception:  # no entry, no request
            raise PolicyDenied("The audit log cannot be written, so nothing was sent.") from None
        try:
            return _ask_broker(self._url, self.host)
        except broker.Refused as refusal:
            raise self.refuse(str(refusal)) from None
        except Exception:  # crashed, killed, not started, or it answered nonsense
            raise self.refuse("The web broker failed.") from None

    def refuse(self, reason: str) -> PolicyDenied:
        try:
            self._log("refused", reason)
        except Exception:
            pass  # refused either way
        return PolicyDenied(reason)

    def _log(self, outcome: str, reason: str) -> None:
        # The host stays empty until the user has approved it: a model could write private words into a host name.
        event = "search.query" if self._kind == "search" else "search.fetch"
        details = {"session": self._context.session_id}
        if isinstance(self._text, str):
            details["sha256"] = fingerprint(self._text)
        audit.record(event, actor=self._context.actor, outcome=outcome, target=self.host if self._approved else "",
                     reason=reason, details=details)


def _decoded(url: str) -> str:
    """The URL as a person would read it, also when it was encoded more than once."""
    for _ in range(5):
        if not isinstance(url, str) or unquote(url) == url:
            break
        url = unquote(url)
    return url


def _results(provider: Provider, found: list) -> list[Result]:
    if not isinstance(found, list):
        raise TypeError("not a list")
    results = []
    for item in found[:MAX_RESULTS]:
        try:
            url = item[provider.url]
            host, _ = broker.check_url(url)
            text = f"{item[provider.title]}<br>{item.get(provider.snippet) or ''}"  # services mark matches with <b>
        except (broker.Refused, LookupError, TypeError, AttributeError):
            continue
        results.append(Result(url, extract.segment(text, "text/html", host)))
    return results


def _ask_broker(url: str, host: str) -> dict:
    """A new process for each request, so nothing is left over from the one before."""
    # Windows cannot open a socket without SYSTEMROOT. Nothing else is passed on, so no proxy and no key either.
    environment = {name: os.environ[name] for name in ("SYSTEMROOT",) if name in os.environ}
    with egress.starting_child():
        process = subprocess.Popen(
            _COMMAND, env=environment, cwd=Path(broker.__file__).resolve().parent,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    timer = threading.Timer(_KILL_AFTER, process.kill)
    timer.start()
    try:
        with process.stdin as stream:
            stream.write(json.dumps({"hosts": [host]}).encode() + b"\n" + json.dumps({"url": url}).encode() + b"\n")
        raw = process.stdout.read(MAX_REPLY + 1)
    finally:
        timer.cancel()
        process.kill()
        process.stdout.close()
        process.wait()
    reply = json.loads(raw) if len(raw) <= MAX_REPLY else {}
    if reply["ok"] is not True:
        raise broker.Refused(reply["error"])  # KeyError for a code that does not exist
    if reply["type"] not in broker.TYPES or not isinstance(reply["text"], str):
        raise ValueError("not an answer")
    return reply
