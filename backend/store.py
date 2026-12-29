"""
The one door to the app's own database: SQLite, a file, or PostgreSQL on this computer.

The rest of the code writes one kind of SQL, which both understand, and gets the same kind of connection. For
PostgreSQL this module hides four things: the "?" for a value, the names of column types, the one writer at a time that
SQLite has (here a lock of the same effect), and the errors, which arrive as those of sqlite3.

pg8000 is written in Python only. So its connections pass the outbound firewall in egress.py, which could not see those
of a compiled driver. Only a PostgreSQL on this computer is accepted.

Not here: the throwaway databases for questions about tables, the word index and websearch.db. They stay SQLite.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DB_PATH = os.getenv("SOVEREIGN_DB_PATH") or os.path.join(PROJECT_ROOT, "storage", "app_state.db")
SCHEMA = "sovereign"
HOSTS = ("localhost", "127.0.0.1", "::1")
START_SECONDS = 60  # after the computer started, PostgreSQL may need a while
MAX_IDLE = 8
_LOCK = 0x50F7E1  # any number, the same for every server


@dataclass(frozen=True)
class Link:
    host: str
    port: int
    user: str
    password: str
    database: str

    @classmethod
    def parse(cls, text: str) -> Link:
        """postgresql://user:password@localhost:5432/database. Raises ValueError with words for the owner."""
        try:
            parts = urlsplit(text.strip())
            port = parts.port or 5432
        except ValueError:
            raise ValueError("This is not a server link.") from None
        if parts.scheme not in ("postgresql", "postgres") or not parts.username or not parts.path.strip("/"):
            raise ValueError("A server link looks like postgresql://user:password@localhost:5432/database")
        if (parts.hostname or "") not in HOSTS:
            raise ValueError("Only a PostgreSQL on this computer can be used, so that chats never leave it. "
                             "The link must name localhost.")
        return cls(parts.hostname, port, unquote(parts.username), unquote(parts.password or ""),
                   unquote(parts.path.strip("/")))

    def text(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"postgresql://{quote(self.user, safe='')}:{quote(self.password, safe='')}@{host}:{self.port}/" \
               f"{quote(self.database, safe='')}"

    def shown(self) -> str:
        """Without the password."""
        return f"{self.database} on {self.host}, port {self.port}, as {self.user}"


# ----------------------------------------------------------- which database

def link_file() -> Path:
    """Exists only when PostgreSQL is in use. It holds a password, so only this account of the computer may read it."""
    return Path(DEFAULT_DB_PATH).absolute().with_name("postgresql.json")


def _chosen() -> Link | None:
    if text := os.getenv("SOVEREIGN_DATABASE_URL"):
        return Link.parse(text)
    try:
        return read_link(link_file())
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError) as error:
        # Not SQLite instead: chats would then lie in two places, and an empty file would offer the owner's account.
        raise RuntimeError(f"{link_file()} cannot be read, so it is not known where the chats are.") from error


def read_link(file: Path) -> Link:
    stored = json.loads(file.read_text(encoding="utf-8"))["link"]
    return Link.parse(_dpapi("CryptUnprotectData", bytes.fromhex(stored)).decode() if os.name == "nt" else stored)


def write_link(link: Link) -> None:
    """Windows seals it, so that only this Windows account can open it. Elsewhere the file's permissions do that."""
    text = _dpapi("CryptProtectData", link.text().encode()).hex() if os.name == "nt" else link.text()
    new = link_file().with_suffix(".new")
    with open(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as file:
        json.dump({"link": text}, file)
        file.flush()
        os.fsync(file.fileno())
    os.replace(new, link_file())


def _dpapi(function: str, data: bytes) -> bytes:
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]

    buffer = ctypes.create_string_buffer(data, len(data))
    given, made = Blob(len(data), ctypes.addressof(buffer)), Blob()
    if not getattr(ctypes.windll.crypt32, function)(
            ctypes.byref(given), None, None, None, None, 1, ctypes.byref(made)):  # 1: never show a window
        raise OSError("Windows could not open this. It was made by another Windows account.")
    try:
        return ctypes.string_at(made.data, made.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(made.data))


postgres: Link | None = _chosen()
_every_path = "SOVEREIGN_TEST_SCHEMAS" in os.environ  # set by the tests: every database file has a schema of its own


def use(link: Link | None) -> None:
    """From now on, for every new connection of this server."""
    global postgres
    postgres = link
    with _idle_lock:
        waiting = [raw for many in _idle.values() for raw in many]
        _idle.clear()
    for raw in waiting:
        raw.close()


def in_postgres(path: str) -> bool:
    return postgres is not None and (_every_path or os.path.abspath(path) == os.path.abspath(DEFAULT_DB_PATH))


def _schema(path: str) -> str:
    if not _every_path:
        return SCHEMA
    return "t" + hashlib.sha256(os.path.abspath(path).encode()).hexdigest()[:20]


def connect(path: str = "", *, timeout: float = 30, each_saved: bool = False, rows: bool = True):
    """
    A connection in the style of sqlite3. The caller commits, or uses `with`, and closes it. `each_saved`: every
    statement is its own transaction. `rows`: a row can be asked by column name as well.
    """
    path = path or DEFAULT_DB_PATH
    if in_postgres(path):
        return Connection(postgres, _schema(path), each_saved)
    connection = sqlite3.connect(path, timeout=timeout, **({"isolation_level": None} if each_saved else {}))
    if rows:
        connection.row_factory = sqlite3.Row
    return connection


def columns(connection, table: str) -> set[str]:
    """The names of a table's columns. Empty when there is no such table."""
    if isinstance(connection, Connection):
        return {name for (name,) in connection.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = ? AND table_name = ?",
            (connection.schema, table))}
    return {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}


def prepare(path: str) -> None:
    """At the start of the server: wait until PostgreSQL has started, and look whether the chats are there."""
    schema = _schema(path)
    raw = _open(postgres, patient=True)
    try:
        cursor = raw.cursor()
        cursor.execute(f"SELECT 1 FROM pg_namespace WHERE nspname = '{schema}'")
        if not cursor.fetchall():
            if link_file().exists():  # an empty one would offer the owner's account to the first visitor
                raise RuntimeError(f"PostgreSQL answers, but Sovereign's data is not in {postgres.shown()}. "
                                   "Nothing was changed.")
            _create_schema(cursor, schema)
    finally:
        raw.close()


def _create_schema(cursor, schema: str) -> None:
    """IF NOT EXISTS alone fails when two servers start at the same moment."""
    cursor.execute(f"BEGIN; SELECT pg_advisory_xact_lock({_LOCK}); CREATE SCHEMA IF NOT EXISTS {schema}; COMMIT")


def get_version(connection) -> int:
    """How many of the MIGRATIONS in db.py this database has seen."""
    if not isinstance(connection, Connection):
        return connection.execute("PRAGMA user_version").fetchone()[0]
    connection.execute("CREATE TABLE IF NOT EXISTS schema_version (number INTEGER NOT NULL)")
    row = connection.execute("SELECT number FROM schema_version").fetchone()
    return row[0] if row else 0


def set_version(connection, number: int) -> None:
    if not isinstance(connection, Connection):
        connection.execute(f"PRAGMA user_version = {number}")
        return
    connection.execute("DELETE FROM schema_version")
    connection.execute("INSERT INTO schema_version VALUES (?)", (number,))


def compact(path: str) -> bool:
    """Write PostgreSQL's tables anew without the deleted rows. Its journal keeps older text until it is overwritten."""
    connection = connect(path, each_saved=True)
    try:
        for (table,) in connection.execute("SELECT tablename FROM pg_tables WHERE schemaname = ?",
                                           (connection.schema,)).fetchall():
            connection.execute(f"VACUUM FULL {table}")
        return True
    except sqlite3.Error:
        return False
    finally:
        connection.close()


# --------------------------------------------------------------- PostgreSQL

class Row(tuple):
    """Like sqlite3.Row: by number, by name, and dict(row) works."""

    names: tuple[str, ...]

    def __new__(cls, values, names):
        row = super().__new__(cls, values)
        row.names = names
        return row

    def keys(self):
        return list(self.names)

    def __getitem__(self, key):
        return tuple.__getitem__(self, self.names.index(key) if isinstance(key, str) else key)


class Cursor:
    def __init__(self, rows: list[Row], rowcount: int):
        self._rows, self.rowcount = iter(rows), rowcount

    def __iter__(self):
        return self._rows

    def fetchone(self):
        return next(self._rows, None)

    def fetchall(self):
        return list(self._rows)


_TYPES = (
    (r"INTEGER PRIMARY KEY( AUTOINCREMENT)?(?! CHECK)", "BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY"),
    (r"\bTIMESTAMP\b", "TEXT"),
    (r"\bTEXT\b", 'TEXT COLLATE "C"'),  # sorted like in SQLite, whatever language the server was installed in
    (r"\bREAL\b", "DOUBLE PRECISION"), (r"\bINTEGER\b", "BIGINT"))


def _translate(query: str) -> str:
    if re.match(r"\s*(CREATE TABLE|ALTER TABLE)", query):
        for old, new in _TYPES:
            query = re.sub(old, new, query)
    return query


def _value(value):
    if isinstance(value, bool):  # SQLite keeps 0 and 1
        return int(value)
    if isinstance(value, str) and ("\0" in value or not value.isascii()):
        # PostgreSQL stores neither of the two: a zero character, and half of a surrogate pair.
        return value.replace("\0", "\ufffd").encode("utf-8", "replace").decode("utf-8")
    return value


def _error(error: Exception) -> Exception:
    """The same fault as the class that SQLite would have raised."""
    details = error.args[0] if error.args and isinstance(error.args[0], dict) else {}
    code, message = details.get("C", ""), details.get("M") or str(error)
    if code.startswith("23"):
        return sqlite3.IntegrityError(message)
    if code == "42P01":
        return sqlite3.OperationalError(f"no such table: {message}")
    if not details or code[:2] in ("08", "40", "53", "55", "57"):
        return sqlite3.OperationalError(message)
    return sqlite3.DatabaseError(message)


_idle: dict[tuple[Link, str], list] = {}
_idle_lock = threading.Lock()


def _open(link: Link, schema: str = "", patient: bool = False):
    """A connection of pg8000. sqlite3.OperationalError when there is none to be had."""
    import pg8000.dbapi

    end = time.monotonic() + (START_SECONDS if patient else 0)
    while True:
        try:
            raw = pg8000.dbapi.connect(link.user, host=link.host, port=link.port, database=link.database,
                                       password=link.password, timeout=120, application_name="Sovereign AI")
            break
        except (pg8000.dbapi.Error, OSError) as error:
            details = error.args[0] if error.args and isinstance(error.args[0], dict) else {}
            if details.get("C", "57P03") != "57P03" or time.monotonic() > end:  # 57P03: it is still starting
                raise _error(error) if details else sqlite3.OperationalError(
                    f"PostgreSQL does not answer on {link.host}, port {link.port}. Is it running?") from None
            time.sleep(1)
    raw.autocommit = True  # this module says when a transaction begins and ends
    if schema:
        cursor = raw.cursor()
        if _every_path:
            _create_schema(cursor, schema)
        cursor.execute(f"SET search_path TO {schema}")
        cursor.execute("SET lock_timeout TO '30s'")
    return raw


class Connection:
    """What the callers use of sqlite3.Connection, on PostgreSQL. A closed one is kept for the next caller."""

    def __init__(self, link: Link, schema: str, each_saved: bool = False):
        self.schema, self._key, self._each_saved = schema, (link, schema), each_saved
        self._raw, self._open = None, False
        with _idle_lock:
            waiting = _idle.get(self._key)
            self._raw = waiting.pop() if waiting else None
        self._reused = self._raw is not None
        if self._raw is None:
            self._raw = _open(link, schema)

    def execute(self, query: str, values=()) -> Cursor:
        if self._raw is None:
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
        word = query.split(None, 1)[0].upper()
        if word == "BEGIN":
            self._begin(alone=True)
            return Cursor([], -1)
        if word in ("COMMIT", "ROLLBACK"):
            self._end(word)
            return Cursor([], -1)
        if word in ("CREATE", "ALTER") and not self._open:
            self._begin(alone=True)  # two servers that start together would both make the table
            try:
                done = self._run(query, values)
            except BaseException:
                self._end("ROLLBACK")
                raise
            if self._each_saved:
                self._end("COMMIT")
            return done
        if word != "SELECT" and not self._each_saved and not self._open:
            self._begin(alone=True)
        return self._run(query, values)

    def _begin(self, alone: bool) -> None:
        self._run("BEGIN")
        self._open = True
        if alone:
            # SQLite has one writer at a time. The code relies on it: what it read first is still true when it writes.
            self._run("SELECT pg_advisory_xact_lock(?, hashtext(?))", (_LOCK, self.schema))

    def _end(self, word: str) -> None:
        if self._open:
            self._open = False
            self._run(word)

    def _run(self, query: str, values=()) -> Cursor:
        import pg8000.dbapi

        pg8000.dbapi.paramstyle = "qmark"  # nothing else here uses pg8000
        cursor = self._raw.cursor()
        try:
            cursor.execute(_translate(query), tuple(map(_value, values)))
            names = tuple(column[0] for column in cursor.description or ())
            rows = [Row(row, names) for row in cursor.fetchall()] if names else []
        except (pg8000.dbapi.Error, OSError) as error:
            broken = not (error.args and isinstance(error.args[0], dict)) or error.args[0].get("C", "")[:2] in ("08", "57")
            if broken:
                self._drop()
                if self._reused and not self._open:  # PostgreSQL was restarted while this one waited
                    self._reused = False
                    self._raw = _open(*self._key)
                    return self._run(query, values)
            raise _error(error) from None
        self._reused = False
        return Cursor(rows, cursor.rowcount)

    def executemany(self, query: str, many) -> None:
        for values in many:
            self.execute(query, values)

    def commit(self) -> None:
        self._end("COMMIT")

    def rollback(self) -> None:
        self._end("ROLLBACK")

    def __enter__(self):
        return self

    def __exit__(self, kind, *_) -> None:
        if self._raw is not None:
            self._end("ROLLBACK" if kind else "COMMIT")

    def close(self) -> None:
        if self._raw is None:
            return
        try:
            self._end("ROLLBACK")
        except sqlite3.Error:
            self._drop()
            return
        raw, self._raw = self._raw, None
        with _idle_lock:
            waiting = _idle.setdefault(self._key, [])
            if len(waiting) < MAX_IDLE:
                waiting.append(raw)
                return
        raw.close()

    def _drop(self) -> None:
        raw, self._raw = self._raw, None
        try:
            raw.close()
        except Exception:  # it is broken already
            pass

    def __del__(self):  # sqlite3 closes a forgotten connection too, and some callers rely on it
        try:
            self.close()
        except Exception:
            pass
