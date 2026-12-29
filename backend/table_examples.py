"""
Questions about tables that a person has approved together with the SQL that answered them. The Data agent gets the
closest ones as examples. They belong to one person and stay until they delete them.

The page names only a chat and a query. Both texts are read from the saved chat, and a chat with web text is refused:
otherwise a web page could write something that a later chat, which may do more, takes for the person's own example.
"""

import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from backend import store
from backend.contracts import ContextSegment
from backend.db import DEFAULT_DB_PATH, db
from backend.websearch import chat as web_chat

MAX_EXAMPLES = 200  # per person
MAX_GIVEN = 3
MAX_QUESTION = 1000  # characters
# Needed in the system message: marked only as data, the model ignored the examples. It holds no text of the examples.
HOW_TO_USE = ("You are given earlier questions with SQL the user approved. That SQL is the user's definition of the words in the "
              "question. When the new question uses one of these words, copy all WHERE conditions of that SQL, then add the new "
              "ones. Otherwise ignore the examples.")

router = APIRouter(prefix="/table-examples")


def _connect() -> closing[sqlite3.Connection]:
    return closing(store.connect(DEFAULT_DB_PATH, each_saved=True))


def create_tables(connection: sqlite3.Connection) -> None:
    connection.execute("CREATE TABLE IF NOT EXISTS table_examples (id INTEGER PRIMARY KEY, username TEXT NOT NULL, "
                       "question TEXT NOT NULL, sql TEXT NOT NULL, at TEXT NOT NULL, UNIQUE (username, question, sql))")


with _connect() as _connection:
    create_tables(_connection)


def examples(username: str) -> list[dict]:
    with _connect() as connection:
        return [dict(row) for row in connection.execute(
            "SELECT id, question, sql FROM table_examples WHERE username = ? ORDER BY id DESC", (username,))]


_COMMON = {"what", "which", "many", "much", "have", "does", "were", "with", "without", "from", "that", "this", "there", "show",
           "list", "give", "each", "table", "column"}


def _words(text: str) -> set[str]:
    return {word for word in re.findall(r"\w+", text.casefold()) if len(word) > 3} - _COMMON


def segments(username: str, prompt: str) -> list[ContextSegment]:
    """The examples that share the most words with the question, as outside text."""
    asked = _words(prompt)
    scored = [(len(asked & _words(one["question"])), one) for one in examples(username)]
    best = sorted((pair for pair in scored if pair[0]), key=lambda pair: -pair[0])[:MAX_GIVEN]
    return [ContextSegment(f"Question: {one['question']}\nSQL: {one['sql']}\n"
                           "The tables and columns may have other names now.",
                           "document:an earlier question whose SQL the user approved") for _, one in best]


class Remember(BaseModel):
    session_id: str
    sql: str


def _question(session_id: str, sql: str) -> str | None:
    """What the person had asked when an agent ran this query in this chat."""
    question = None
    for row in db.get_session_history(session_id, limit=100_000):
        if row["role"] == "user":
            question = row["content"]
        elif row["role"] == "tool" and (row["model_used"] or "").startswith("agent-"):
            if any(step.get("sql") == sql for step in json.loads(row["content"])["tool_steps"]):
                return question
    return None


@router.get("")
def list_examples(request: Request):
    return {"examples": examples(request.state.user["username"])}


@router.post("")
def remember(body: Remember, request: Request):
    username = request.state.user["username"]
    if not db.session_belongs_to_user(body.session_id, username):
        raise HTTPException(status_code=404, detail="Session not found")
    if web_chat.has_web(body.session_id):
        raise HTTPException(status_code=403, detail="This chat contains text from the web, so nothing is remembered from it.")
    question = _question(body.session_id, body.sql)
    if not question:
        raise HTTPException(status_code=404, detail="This chat has no such query")
    if len(examples(username)) >= MAX_EXAMPLES:
        raise HTTPException(status_code=409, detail="Too many remembered questions. Delete some in Settings first.")
    with _connect() as connection:
        connection.execute("INSERT INTO table_examples (username, question, sql, at) VALUES (?, ?, ?, ?) "
                           "ON CONFLICT DO NOTHING",
                           (username, question[:MAX_QUESTION], body.sql, datetime.now(timezone.utc).isoformat()))
    return {"remembered": True}


@router.delete("/{example_id}")
def forget(example_id: int, request: Request):
    with _connect() as connection:
        connection.execute("DELETE FROM table_examples WHERE id = ? AND username = ?",
                           (example_id, request.state.user["username"]))
    return {"remembered": False}
