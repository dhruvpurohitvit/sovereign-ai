"""
Two permissions, both needed for every request to the internet:

* The owner's switch. Only an owner can turn web search on, only in the Personal profile, for a chosen time
  up to MAX_SWITCH_SECONDS. It turns itself off, and also when its owner loses that role.
* The person's approval of one exact text. It belongs to one user, one session and one text, works once and
  expires after APPROVAL_SECONDS. The text itself is not stored, only its hash. Only code that handles a
  click by the signed-in person may call `approve`: never a tool, because a model can call tools.

Stored in websearch.db beside the main database and read again on every use, so turning it off works at once and
in every process. Whatever cannot be read counts as "no".
"""

from __future__ import annotations

import hashlib
import math
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from backend import audit, policy, store
from backend.contracts import Feature, PolicyDenied, Profile
from backend.db import DEFAULT_DB_PATH

MAX_SWITCH_SECONDS = 4 * 3600
APPROVAL_SECONDS = 120


def fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


class Permissions:
    """Safe to use from several threads and processes."""

    def __init__(self, db_path: str | None = None):
        self._main = Path(db_path or DEFAULT_DB_PATH)
        self._path = self._main.with_name("websearch.db")
        with closing(self._connect()) as connection, connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS switch (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    turned_on_by TEXT NOT NULL,
                    turned_on_at REAL NOT NULL,
                    expires_at REAL NOT NULL
                )"""
            )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS approvals (
                    actor TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    text_hash TEXT NOT NULL,
                    approved_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    PRIMARY KEY (actor, session_id, kind, text_hash)
                )"""
            )

    # ------------------------------------------------------------- switch

    def turn_on(self, actor: str, profile: Profile, seconds: float) -> dict:
        """Raises PolicyDenied. Turning it on again sets a new time, counted from now."""
        decision = policy.feature_allowed(profile, Feature.WEB_SEARCH)
        reason = "" if decision.allowed else decision.reason
        if not reason and not self._is_owner(actor):
            reason = "Only the owner of this computer can turn on web search."
        if not reason and (isinstance(seconds, bool) or not isinstance(seconds, (int, float))
                           or not math.isfinite(seconds) or not 0 < seconds <= MAX_SWITCH_SECONDS):
            reason = f"Choose a time of up to {MAX_SWITCH_SECONDS // 3600} hours."
        if reason:
            audit.record("search.switch", actor=actor, outcome="refused", target="on", reason=reason)
            raise PolicyDenied(reason)
        audit.record("search.switch", actor=actor, outcome="allowed", target="on", details={"seconds": seconds})
        now = _now()
        with closing(self._connect()) as connection, connection:
            connection.execute("INSERT OR REPLACE INTO switch VALUES (1, ?, ?, ?)", (actor, now, now + seconds))
        return self.status(profile)

    def turn_off(self, actor: str) -> None:
        """Works for anyone the caller lets in: this direction is always safe. Open approvals end as well."""
        with closing(self._connect()) as connection, connection:
            connection.execute("DELETE FROM switch")
            connection.execute("DELETE FROM approvals")
        # After the delete: a broken audit log must not keep web search on.
        audit.record("search.switch", actor=actor, outcome="info", target="off")

    def status(self, profile: Profile) -> dict:
        """
        For the visible indicator. `available` is False in Confidential, where nothing should be shown at all.
        `until` is ISO 8601 in UTC. Ask again when `seconds_left` has passed.
        """
        available = policy.feature_allowed(profile, Feature.WEB_SEARCH).allowed
        row = self._switch() if available else None
        if row is None:
            return {"available": available, "on": False, "until": None, "seconds_left": 0, "turned_on_by": None}
        actor, expires_at = row
        return {
            "available": True,
            "on": True,
            "until": datetime.fromtimestamp(expires_at, timezone.utc).isoformat(timespec="seconds"),
            "seconds_left": math.ceil(expires_at - _now()),
            "turned_on_by": actor,
        }

    def _switch(self) -> tuple[str, float] | None:
        try:
            with closing(self._connect()) as connection:
                row = connection.execute("SELECT turned_on_by, turned_on_at, expires_at FROM switch").fetchone()
        except sqlite3.Error:
            return None
        if row is None:
            return None
        actor, start, end = row
        # SQLite can hold text in a REAL column, and text is greater than any number. The start is checked because a
        # clock that was set back would otherwise make the time longer.
        if not (isinstance(start, float) and isinstance(end, float)) \
                or not start <= _now() < end <= start + MAX_SWITCH_SECONDS:
            return None
        return (actor, end) if self._is_owner(actor) else None

    def _is_owner(self, username: str) -> bool:
        # Not Sharing.is_owner: that one creates a missing member, and makes the first one it is asked about the owner.
        try:
            path = str(self._main)
            with closing(store.connect(path) if store.in_postgres(path) else sqlite3.connect(
                    f"{self._main.resolve().as_uri()}?mode=ro", uri=True, timeout=10)) as main:
                row = main.execute("SELECT role, disabled FROM members WHERE username = ?", (username,)).fetchone()
        except sqlite3.Error:
            return False
        return row == ("owner", 0)

    # ---------------------------------------------------------- approvals

    def approve(self, actor: str, session_id: str, kind: str, text: str) -> int:
        """The person saw exactly this text and agreed. `kind` is "search" or "fetch". Returns the seconds it lasts."""
        now = _now()
        with closing(self._connect()) as connection, connection:
            connection.execute("DELETE FROM approvals WHERE expires_at <= ?", (now,))
            connection.execute("INSERT OR REPLACE INTO approvals VALUES (?, ?, ?, ?, ?, ?)",
                               (actor, session_id, kind, fingerprint(text), now, now + APPROVAL_SECONDS))
        return APPROVAL_SECONDS

    def use(self, actor: str, session_id: str, kind: str, text: str) -> bool:
        """Use up an approval. True once at most, also when two processes ask at the same moment."""
        now = _now()
        try:
            with closing(self._connect()) as connection, connection:
                return connection.execute(
                    "DELETE FROM approvals WHERE actor = ? AND session_id = ? AND kind = ? AND text_hash = ? "
                    "AND typeof(expires_at) = 'real' AND approved_at <= ? AND expires_at > ?",
                    (actor, session_id, kind, fingerprint(text), now, now),
                ).rowcount == 1
        except sqlite3.Error:
            return False

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._path, timeout=10)


def _now() -> float:
    return time.time()
