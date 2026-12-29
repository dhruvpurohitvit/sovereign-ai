"""
Web text that belongs to a chat. It is kept on the server as a message with the role "web", so it goes away with the
chat, and the page cannot take the mark off. From the first such message on, the chat may not run code or make files.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from contextlib import closing

from backend.contracts import ContextSegment, PolicyDenied
from backend.db import db

ROLE = "web"
MAX_CONTEXT = 6_000  # characters of web text given to the model, newest first
NOTE = ("This chat contains text from the web or another program, so Sovereign does not run code or create files in it. "
        "Start a new chat for that.")


def save(session_id: str, kind: str, text: str, results: Iterable[tuple[str, ContextSegment]]) -> dict:
    """Store what one approved request brought, as {"kind", "text", "results": [{"url", "source", "text"}]}."""
    entry = {"kind": kind, "text": text, "results": [
        {"url": url, "source": segment.source, "text": segment.text} for url, segment in results]}
    if not db.save_to_existing(session_id, ROLE, json.dumps(entry)):
        raise PolicyDenied("This chat was deleted, so what the web answered was thrown away.")
    return entry


def has_web(session_id: str) -> bool:
    """Read from the database each time. When that fails, the answer is yes."""
    try:
        with closing(db.get_connection()) as connection:
            return connection.execute("SELECT 1 FROM messages WHERE session_id = ? AND role = ? LIMIT 1",
                                      (session_id, ROLE)).fetchone() is not None
    except sqlite3.Error:
        return True


def entries(session_id: str) -> list[dict]:
    """What `save` stored for this chat, oldest first."""
    with closing(db.get_connection()) as connection:
        rows = connection.execute("SELECT content FROM messages WHERE session_id = ? AND role = ? ORDER BY id",
                                  (session_id, ROLE)).fetchall()
    return [json.loads(row[0]) for row in rows]


def segments(session_id: str) -> list[ContextSegment]:
    """The chat's web text for the model: tainted, the newest request first, as much as MAX_CONTEXT allows."""
    found, room = [], MAX_CONTEXT
    for entry in reversed(entries(session_id)):
        for result in entry["results"]:
            text = f"{result['url']}\n{result['text']}"[:room]
            room -= len(text)
            if text:
                found.append(ContextSegment(text, result["source"], tainted=True))
    return found
