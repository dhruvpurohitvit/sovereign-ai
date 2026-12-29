"""
The app's database: accounts, signed-in devices, chats, generated files, network checks and projects.

It is a SQLite file, or PostgreSQL when the owner chose that (backend/store.py).

Every method opens its own connection, so any thread or process may call any of them at any time. Changes
run in one short transaction that takes the write lock at its start: what a method checked first is still
true when it writes. Readers do not wait for writers (write-ahead log).

The schema is in MIGRATIONS below and nowhere else. jobs.py, sharing.py and tools/registry.py keep tables of
their own in the same file. To change the schema, add a function at the end of MIGRATIONS and never edit an
earlier one: the file remembers in `user_version` how many of them it has seen.
"""

from __future__ import annotations

import os
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from typing import Iterator

from backend import store
from backend.store import DEFAULT_DB_PATH, PROJECT_ROOT  # noqa: F401  (others take them from here)

LOCK_SECONDS = 30  # how long to wait for another writer
USER_SETTINGS = frozenset({
    "name", "theme", "default_model", "default_temperature", "default_num_ctx", "default_system_prompt",
    "default_landing_page", "session_retention_days",
})


# ------------------------------------------------------------------- schema

_FIRST_TABLES = {
    "sessions": {
        "session_id": "TEXT PRIMARY KEY",
        "created_at": "TIMESTAMP",
        "user_id": "TEXT",
    },
    "users": {
        "username": "TEXT PRIMARY KEY",
        "name": "TEXT",
        "email": "TEXT",
        "password_hash": "TEXT",
        "theme": "TEXT DEFAULT 'dark'",
        "default_model": "TEXT DEFAULT 'auto'",
        "default_temperature": "REAL DEFAULT 0.0",
        "default_num_ctx": "INTEGER DEFAULT 8192",
        "default_system_prompt": "TEXT DEFAULT ''",
        "default_landing_page": "TEXT DEFAULT 'chat'",
        "session_retention_days": "INTEGER DEFAULT 30",
        "created_at": "TIMESTAMP",
    },
    "auth_sessions": {
        "token_hash": "TEXT PRIMARY KEY",
        "username": "TEXT NOT NULL",
        "expires_at": "TIMESTAMP NOT NULL",
        "created_at": "TIMESTAMP NOT NULL",
        "device_name": "TEXT",
        "last_seen_at": "TIMESTAMP",
    },
    "messages": {
        "id": "INTEGER PRIMARY KEY AUTOINCREMENT",
        "session_id": "TEXT REFERENCES sessions(session_id)",
        "role": "TEXT",
        "content": "TEXT",
        "model_used": "TEXT",
        "timestamp": "TIMESTAMP",
    },
    "artifacts": {
        "id": "INTEGER PRIMARY KEY AUTOINCREMENT",
        "session_id": "TEXT REFERENCES sessions(session_id)",
        "file_name": "TEXT",
        "file_path": "TEXT",
        "file_type": "TEXT",
        "created_at": "TIMESTAMP",
    },
    "network_logs": {
        "id": "INTEGER PRIMARY KEY AUTOINCREMENT",
        "timestamp": "TIMESTAMP",
        "workbench_airgapped": "INTEGER",
        "workbench_status": "TEXT",
        "workbench_external_socket_count": "INTEGER",
        "system_airgapped": "INTEGER",
        "system_status": "TEXT",
        "system_external_socket_count": "INTEGER",
    },
    "projects": {
        "id": "INTEGER PRIMARY KEY",
        "name": "TEXT",
        "description": "TEXT",
        "created_at": "TIMESTAMP",
        "user_id": "TEXT",
    },
}


def _first_schema(connection: sqlite3.Connection) -> None:
    """
    Files from before the numbering may have any subset of these tables and columns, so only what is
    missing is added. The indexes serve the foreign keys and the chat list, which searched whole tables.
    """
    for table, columns in _FIRST_TABLES.items():
        present = store.columns(connection, table)
        if not present:
            definition = ", ".join(f"{name} {kind}" for name, kind in columns.items())
            connection.execute(f"CREATE TABLE {table} ({definition})")
            continue
        for name, kind in columns.items():
            if name not in present:
                connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    for table in ("messages", "artifacts"):
        connection.execute(f"CREATE INDEX IF NOT EXISTS {table}_session_id ON {table}(session_id)")


def _retention_days(connection: sqlite3.Connection) -> None:
    """For backend/retention.py. A kind without a row is kept for ever."""
    connection.execute("CREATE TABLE retention (kind TEXT PRIMARY KEY, days INTEGER NOT NULL CHECK (days >= 1))")


MIGRATIONS = (_first_schema, _retention_days)


def create_tables(connection: sqlite3.Connection) -> None:
    """Whatever this version adds to the database, inside the caller's transaction."""
    version = store.get_version(connection)
    if version > len(MIGRATIONS):
        raise RuntimeError("The database was written by a newer version of Sovereign. Update Sovereign to open it. "
                           "Nothing was changed.")
    for number, migrate in enumerate(MIGRATIONS[version:], start=version + 1):
        migrate(connection)
        store.set_version(connection, number)


# ----------------------------------------------------------------- database

def _now() -> str:
    return datetime.now().isoformat()  # local time without a zone, like the rows that are already there


class DatabaseManager:

    def __init__(self, db_path: str = DEFAULT_DB_PATH):
        self.db_path = db_path
        folder = os.path.dirname(db_path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        self.initialize_database()

    def get_connection(self) -> sqlite3.Connection:
        """A new connection. The caller commits and closes it."""
        connection = store.connect(self.db_path, timeout=LOCK_SECONDS)
        if store.in_postgres(self.db_path):
            return connection
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA secure_delete = ON")  # overwrite deleted text instead of only forgetting it
        return connection

    @contextmanager
    def _writing(self) -> Iterator[sqlite3.Connection]:
        """One transaction: everything in it is stored, or nothing when it raises."""
        with closing(self.get_connection()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            yield connection

    def _rows(self, query: str, *values) -> list[dict]:
        with closing(self.get_connection()) as connection:
            return [dict(row) for row in connection.execute(query, values)]

    def _row(self, query: str, *values) -> dict | None:
        return next(iter(self._rows(query, *values)), None)

    def _write(self, query: str, *values) -> int:
        """One statement in its own transaction. Returns how many rows it changed."""
        with self._writing() as connection:
            return connection.execute(query, values).rowcount

    def _insert(self, query: str, *values) -> int:
        """Returns the id of the new row."""
        with self._writing() as connection:
            return _new_id(connection, query, values)

    def initialize_database(self) -> None:
        if store.in_postgres(self.db_path):
            store.prepare(self.db_path)
        else:
            with closing(self.get_connection()) as connection:
                _use_write_ahead_log(connection)
        with self._writing() as connection:  # the lock lets only one process migrate
            create_tables(connection)

    # --------------------------------------------------------------- chats

    def create_session(self, user_id: str | None = None) -> str:
        return self.create_session_with_id(str(uuid.uuid4()), user_id)

    def create_session_with_id(self, session_id: str, user_id: str | None = None) -> str:
        """A chat that exists already keeps its owner."""
        with self._writing() as connection:
            _add_session(connection, session_id, user_id)
        return session_id

    def session_exists(self, session_id: str) -> bool:
        return self._row("SELECT 1 FROM sessions WHERE session_id = ?", session_id) is not None

    def get_session_owner(self, session_id: str) -> str | None:
        """The username that owns a chat. None when it has no owner or does not exist."""
        row = self._row("SELECT user_id FROM sessions WHERE session_id = ?", session_id)
        return row["user_id"] if row else None

    def session_belongs_to_user(self, session_id: str, user_id: str | None) -> bool:
        row = self._row("SELECT user_id FROM sessions WHERE session_id = ?", session_id)
        return row is not None and row["user_id"] == user_id

    def get_all_sessions(self, limit: int = 100, user_id: str | None = None) -> list[dict]:
        """The chats used last come first. Without a user: everybody's."""
        return self._rows(
            """
            SELECT * FROM (SELECT session_id, created_at,
                   (SELECT content FROM messages WHERE session_id = chat.session_id AND role = 'user'
                    ORDER BY id LIMIT 1) AS first_message,
                   (SELECT MAX(timestamp) FROM messages WHERE session_id = chat.session_id) AS last_activity
            FROM sessions AS chat
            WHERE CAST(? AS TEXT) IS NULL OR user_id = ?) AS listed
            ORDER BY COALESCE(last_activity, created_at) DESC NULLS LAST
            LIMIT ?
            """,
            user_id, user_id, limit,
        )

    def cleanup_expired_sessions(self, username: str, retention_days: int) -> list[str]:
        """Delete this user's chats that were started longer ago. Returns their ids, so the caller can remove files."""
        cutoff = (datetime.now() - timedelta(days=int(retention_days))).isoformat()
        with self._writing() as connection:
            expired = [row["session_id"] for row in connection.execute(
                "SELECT session_id FROM sessions WHERE user_id = ? AND created_at < ?", (username, cutoff))]
            for session_id in expired:
                delete_session_rows(connection, session_id)
        return expired

    # ------------------------------------------------------------ messages

    def save_message(self, session_id: str, role: str, content: str | None, model_used: str | None = None) -> None:
        with self._writing() as connection:
            _add_session(connection, session_id)
            connection.execute(
                "INSERT INTO messages (session_id, role, content, model_used, timestamp) VALUES (?, ?, ?, ?, ?)",
                (session_id, role, content, model_used, _now()),
            )

    def save_to_existing(self, session_id: str, role: str, content: str) -> bool:
        """Like save_message, but False when the chat was deleted meanwhile, instead of making it again."""
        with self._writing() as connection:
            return connection.execute(
                "INSERT INTO messages (session_id, role, content, timestamp) SELECT session_id, ?, ?, ? FROM sessions "
                "WHERE session_id = ?", (role, content, _now(), session_id)).rowcount == 1

    def get_session_history(self, session_id: str, limit: int = 100) -> list[dict]:
        """The first `limit` messages, oldest first."""
        return self._rows(
            "SELECT id, role, content, model_used, timestamp FROM messages WHERE session_id = ? ORDER BY id LIMIT ?",
            session_id, limit,
        )

    def get_recent_messages(self, session_id: str, limit: int = 12) -> list[dict]:
        """The last `limit` messages, oldest first: what the model remembers."""
        newest_first = self._rows(
            "SELECT role, content FROM messages WHERE session_id = ? ORDER BY id DESC LIMIT ?", session_id, limit)
        return newest_first[::-1]

    # ----------------------------------------------------- generated files

    def register_artifact(self, session_id: str, file_name: str, file_path: str, file_type: str) -> int:
        with self._writing() as connection:
            _add_session(connection, session_id)
            return _new_id(
                connection, "INSERT INTO artifacts (session_id, file_name, file_path, file_type, created_at) "
                "VALUES (?, ?, ?, ?, ?)", (session_id, file_name, file_path, file_type, _now()))

    def get_session_artifacts(self, session_id: str) -> list[dict]:
        return self._rows(
            "SELECT id, session_id, file_name, file_path, file_type, created_at FROM artifacts "
            "WHERE session_id = ? ORDER BY id", session_id)

    def get_artifact_by_id(self, artifact_id: int) -> dict | None:
        return self._row(
            "SELECT id, session_id, file_name, file_path, file_type, created_at FROM artifacts WHERE id = ?",
            artifact_id)

    # --------------------------------------------------------------- users

    def count_users(self) -> int:
        return self._row("SELECT COUNT(*) AS n FROM users")["n"]

    def user_exists(self, username: str) -> bool:
        return self._row("SELECT 1 FROM users WHERE username = ?", username) is not None

    def get_user(self, username: str) -> dict | None:
        return self._row("SELECT * FROM users WHERE username = ?", username)

    def create_user(self, username: str, name: str, email: str, password_hash: str | None) -> None:
        """Raises sqlite3.IntegrityError when the name is taken."""
        self._write(
            "INSERT INTO users (username, name, email, password_hash, created_at) VALUES (?, ?, ?, ?, ?)",
            username, name, email, password_hash, _now())

    def ensure_user(self, username: str, name: str, email: str, password_hash: str | None = None) -> None:
        """Create the account if it is missing. A password that is already set is never replaced."""
        with self._writing() as connection:
            connection.execute(
                "INSERT INTO users (username, name, email, created_at) VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING",
                (username, name, email, _now()))
            if password_hash:
                connection.execute(
                    "UPDATE users SET name = ?, email = ?, password_hash = COALESCE(password_hash, ?) "
                    "WHERE username = ?",
                    (name, email, password_hash, username))

    def update_user_settings(self, username: str, values: dict) -> dict | None:
        """Names that are not a setting are ignored. Returns the whole user row."""
        known = {name: value for name, value in values.items() if name in USER_SETTINGS}
        if known:
            columns = ", ".join(f"{name} = ?" for name in known)  # only names from USER_SETTINGS
            self._write(f"UPDATE users SET {columns} WHERE username = ?", *known.values(), username)
        return self.get_user(username)

    def update_user_password(self, username: str, password_hash: str) -> None:
        self._write("UPDATE users SET password_hash = ? WHERE username = ?", password_hash, username)

    # --------------------------------------------------- signed-in devices

    def create_auth_session(self, token_hash: str, username: str, expires_at: str,
                            device_name: str | None = None) -> None:
        now = _now()
        self._write(
            "INSERT INTO auth_sessions (token_hash, username, expires_at, created_at, device_name, last_seen_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            token_hash, username, expires_at, now, device_name, now)

    def get_auth_session(self, token_hash: str) -> dict | None:
        """None, and the row is deleted, when it has expired or its date cannot be read."""
        session = self._row("SELECT username, expires_at FROM auth_sessions WHERE token_hash = ?", token_hash)
        if session is None:
            return None
        try:
            valid = datetime.fromisoformat(session["expires_at"].replace("Z", "+00:00")) > datetime.now(timezone.utc)
        except (ValueError, TypeError):  # TypeError: a date without a time zone
            valid = False
        if not valid:
            self.delete_auth_session(token_hash)
            return None
        return session

    def touch_auth_session(self, token_hash: str) -> None:
        self._write("UPDATE auth_sessions SET last_seen_at = ? WHERE token_hash = ?", _now(), token_hash)

    def list_auth_sessions(self, username: str) -> list[dict]:
        return self._rows(
            "SELECT token_hash, device_name, created_at, last_seen_at, expires_at FROM auth_sessions "
            "WHERE username = ? ORDER BY COALESCE(last_seen_at, created_at) DESC", username)

    def delete_auth_session(self, token_hash: str) -> None:
        self._write("DELETE FROM auth_sessions WHERE token_hash = ?", token_hash)

    def delete_auth_session_for_user(self, username: str, token_hash_prefix: str) -> int:
        """Sign out one of the user's own devices, named by the start of its hash. Returns how many were removed."""
        if len(token_hash_prefix) < 12:  # too short to mean one device
            return 0
        return self._write(
            "DELETE FROM auth_sessions WHERE username = ? AND substr(token_hash, 1, length(?)) = ?",
            username, token_hash_prefix, token_hash_prefix)

    def delete_other_auth_sessions(self, username: str, token_hash: str) -> int:
        """Sign out every device of the user but this one."""
        return self._write("DELETE FROM auth_sessions WHERE username = ? AND token_hash != ?", username, token_hash)

    # --------------------------------------------- network checks, projects

    def save_network_log(self, workbench_airgapped, workbench_status, workbench_external_count, system_airgapped,
                         system_status, system_external_count, details=None) -> int:
        """`details` is accepted for the caller's sake and not stored."""
        return self._insert(
            "INSERT INTO network_logs (timestamp, workbench_airgapped, workbench_status, "
            "workbench_external_socket_count, system_airgapped, system_status, system_external_socket_count) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            _now(), int(workbench_airgapped), workbench_status, workbench_external_count, int(system_airgapped),
            system_status, system_external_count)

    def create_project(self, name: str, description: str = "", user_id: str | None = None) -> int:
        return self._insert("INSERT INTO projects (name, description, created_at, user_id) VALUES (?, ?, ?, ?)",
                            name, description, _now(), user_id)

    def get_projects(self, user_id: str | None = None) -> list[dict]:
        """Newest first. Without a user: everybody's."""
        return self._rows("SELECT * FROM projects WHERE CAST(? AS TEXT) IS NULL OR user_id = ? ORDER BY id DESC", user_id, user_id)


def _new_id(connection: sqlite3.Connection, query: str, values: tuple) -> int:
    return connection.execute(f"{query} RETURNING id", values).fetchall()[0][0]  # all: SQLite commits only then


def _add_session(connection: sqlite3.Connection, session_id: str, user_id: str | None = None) -> None:
    connection.execute("INSERT INTO sessions (session_id, created_at, user_id) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                       (session_id, _now(), user_id))


def delete_session_rows(connection: sqlite3.Connection, session_id: str) -> None:
    """The chat with its messages and its list of files, inside the caller's transaction."""
    for table in ("messages", "artifacts", "sessions"):  # the chat last: the others refer to it
        connection.execute(f"DELETE FROM {table} WHERE session_id = ?", (session_id,))


def _use_write_ahead_log(connection: sqlite3.Connection) -> None:
    """
    The setting stays in the file. Changing it needs the file for a moment without any other user, and SQLite
    does not always wait for that. If it stays busy, the old mode is only slower, so the next start tries again.
    """
    deadline = time.monotonic() + 5
    while connection.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
        try:
            connection.execute("PRAGMA journal_mode = WAL")
            return
        except sqlite3.OperationalError:
            if time.monotonic() > deadline:
                return
            time.sleep(0.05)


db = DatabaseManager()
