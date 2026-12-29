"""
Moving the app's data between SQLite and PostgreSQL, for the Set-up page and for backups.

A move happens in one transaction on each side while nobody else can write. Every row is read back and compared before
the new place is used. The old place is not emptied, but it no longer accepts changes: a request that was still waiting
to write there gets an error, and is not lost silently. The owner deletes the old copy with a button of its own.
"""

from __future__ import annotations

import base64
import hashlib
import getpass
import hmac
import secrets
import sqlite3
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path

from backend import audit, store
from backend.store import SCHEMA, Connection, Link

ROLE = "sovereign_ai"  # the user and the database that make_database() creates
MARK = "Made by Sovereign AI"
MIN_VERSION = 12
BATCH = 200

# Chats before what belongs to them.
TABLES = ("users", "members", "invites", "server_settings", "auth_sessions", "sessions", "messages", "artifacts",
          "network_logs", "projects", "retention", "jobs", "tool_grants", "mcp_servers", "mcp_tools", "sandbox_blocks",
          "table_examples", "desktop_programs")
NUMBERED = ("messages", "artifacts", "network_logs", "projects", "table_examples")


class MoveError(Exception):
    """The message can be shown to the owner. The data in use has not been changed."""


def _modules() -> tuple:
    """All that have tables. Asked for before a transaction begins: some write to the database when they are loaded."""
    from backend import db, desktop, jobs, routes_sandbox, sharing, table_examples
    from backend.mcp import servers
    from backend.tools import registry

    return db, jobs, sharing, registry, servers, routes_sandbox, table_examples, desktop


def _create_tables(connection) -> None:
    for module in _modules():
        module.create_tables(connection)


# ------------------------------------------------------------------ copying

def _fit(value, column: str):
    """SQLite keeps text in a number column and the other way round. PostgreSQL wants the kind of the column."""
    if value is None or column not in _KINDS:
        return store._value(value)
    return _KINDS[column](value)


def _text(value) -> str:
    return store._value(value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value))


_KINDS = {"text": _text, "bigint": int, "double precision": float}


def _kinds(connection, table: str) -> dict[str, str]:
    if not isinstance(connection, Connection):
        return {}
    return dict(tuple(row) for row in connection.execute(
        "SELECT column_name, data_type FROM information_schema.columns WHERE table_schema = ? AND table_name = ?",
        (connection.schema, table)))


def _digest(rows) -> list[bytes]:
    return sorted(hashlib.sha256(repr(tuple(row)).encode("utf-8", "surrogatepass")).digest() for row in rows)


def _last_id(connection, table: str) -> int:
    """Also of rows that were deleted since, so that an old number never means something new."""
    (highest,) = connection.execute(f"SELECT COALESCE(MAX(id), 0) FROM {table}").fetchone()
    if isinstance(connection, Connection):
        row = connection.execute("SELECT last_value FROM pg_sequences WHERE schemaname = ? AND sequencename = ?",
                                 (connection.schema, f"{table}_id_seq")).fetchone()
    else:
        row = connection.execute("SELECT seq FROM sqlite_sequence WHERE name = ?", (table,)).fetchone()
    return max(highest, row[0] or 0 if row else 0)


def _fill(source, target) -> dict[str, int]:
    """Replace everything in the target's tables. Both sides are in a transaction of the caller."""
    _create_tables(source)
    _create_tables(target)
    for table in reversed(TABLES):
        target.execute(f"DELETE FROM {table}")
    counts = {}
    for table in TABLES:
        kinds = _kinds(target, table)
        names = sorted(store.columns(source, table) & store.columns(target, table))
        listed = ", ".join(names)
        try:
            rows = [tuple(_fit(value, kinds.get(name, "")) for name, value in zip(names, row))
                    for row in source.execute(f"SELECT {listed} FROM {table}")]
        except (ValueError, TypeError, OverflowError):
            raise MoveError(f"The table {table} holds a value of the wrong kind. Nothing was moved.") from None
        if table == "sessions":  # very old versions could leave messages behind without their chat
            known = {row[names.index("session_id")] for row in rows}
            lost = {row[0] for part in ("messages", "artifacts") for row in source.execute(
                f"SELECT DISTINCT session_id FROM {part} WHERE session_id IS NOT NULL")} - known
            rows += [tuple(one if name == "session_id" else None for name in names) for one in sorted(lost)]
        marks = "(" + ", ".join("?" * len(names)) + ")"
        for start in range(0, len(rows), BATCH):
            some = rows[start:start + BATCH]
            target.execute(f"INSERT INTO {table} ({listed}) VALUES {', '.join([marks] * len(some))}",
                           [value for row in some for value in row])
        if _digest(rows) != _digest(target.execute(f"SELECT {listed} FROM {table}")):
            raise MoveError(f"The copy of the table {table} is not the same as the original. Nothing was moved.")
        if table in NUMBERED:
            last = _last_id(source, table)
            if isinstance(target, Connection) and last:
                target.execute("SELECT setval(CAST(? AS regclass), ?)", (f"{target.schema}.{table}_id_seq", last))
            elif last and target.execute("SELECT 1 FROM sqlite_sequence WHERE name = ?", (table,)).fetchone():
                target.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = ?", (last, table))
        counts[table] = len(rows)
    return counts


def _sqlite(path: str | Path):
    connection = sqlite3.connect(path, timeout=30, isolation_level=None)
    connection.execute("PRAGMA secure_delete = ON")
    return closing(connection)


# ---------------------------------------------------------------- PostgreSQL

def _words(action, *arguments):
    try:
        return action(*arguments)
    except sqlite3.Error as error:
        raise MoveError(str(error)) from None


def check(link: Link) -> dict:
    """Raises MoveError when Sovereign could not use this database."""
    with closing(_words(Connection, link, SCHEMA)) as connection:
        (version, encoding, listens, may) = _words(connection.execute, """
            SELECT CAST(current_setting('server_version_num') AS BIGINT) / 10000, current_setting('server_encoding'),
                   current_setting('listen_addresses'),
                   has_database_privilege(current_database(), 'CREATE')""").fetchone()
    if version < MIN_VERSION:
        raise MoveError(f"This is PostgreSQL {version}. Sovereign needs {MIN_VERSION} or newer.")
    if encoding != "UTF8":
        raise MoveError(f"This database stores text as {encoding}. Sovereign needs UTF8.")
    if not may:
        raise MoveError(f"The user {link.user} may not make tables in the database {link.database}.")
    return {"version": version, "database": link.shown(),
            "open_to_network": listens.strip() not in ("", "localhost", "127.0.0.1", "::1")}


def make_database(password: str, host: str = "localhost", port: int = 5432, admin: str = "postgres") -> Link:
    """A user and a database only for Sovereign, with a password nobody has to know. `password` is not kept."""
    secret = secrets.token_urlsafe(32)
    raw = _words(store._open, Link(host, port, admin, password, "postgres"))
    try:
        def ask(query: str):
            cursor = raw.cursor()
            try:
                cursor.execute(query)
            except Exception as error:
                raise MoveError(str(store._error(error))) from None
            return cursor.fetchall() if cursor.description else []

        found = ask(f"SELECT shobj_description(oid, 'pg_authid') FROM pg_roles WHERE rolname = '{ROLE}'")
        if found and found[0][0] != MARK:
            raise MoveError(f"There already is a user {ROLE} that Sovereign did not make.")
        if not found:
            ask(f"CREATE ROLE {ROLE} NOSUPERUSER NOCREATEDB NOCREATEROLE")
            ask(f"COMMENT ON ROLE {ROLE} IS '{MARK}'")
        ask(f"ALTER ROLE {ROLE} LOGIN PASSWORD '{_verifier(secret)}'")
        owner = ask("SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = " f"'{ROLE}'")
        if owner and owner[0][0] != ROLE:
            raise MoveError(f"There already is a database {ROLE} that Sovereign did not make.")
        if not owner:
            ask(f"CREATE DATABASE {ROLE} OWNER {ROLE} TEMPLATE template0 ENCODING 'UTF8'")
        ask(f"REVOKE ALL ON DATABASE {ROLE} FROM PUBLIC")
    finally:
        raw.close()
    return Link(host, port, ROLE, secret, ROLE)


def _verifier(password: str) -> str:
    """What PostgreSQL stores instead of a password (RFC 5803). Sent like this, the password cannot reach its log."""
    salt, rounds = secrets.token_bytes(16), 4096
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, rounds)
    stored = hashlib.sha256(hmac.digest(salted, b"Client Key", "sha256")).digest()
    server = hmac.digest(salted, b"Server Key", "sha256")
    return "SCRAM-SHA-256${}:{}${}:{}".format(rounds, *(base64.b64encode(part).decode() for part in (salt, stored, server)))


# ------------------------------------------------------------------ the move

def to_postgres(link: Link, *, actor: str) -> dict[str, int]:
    """Copy everything to PostgreSQL and use it from now on. Returns the number of rows of each table."""
    if store.postgres is not None:
        raise MoveError("PostgreSQL is in use already.")
    check(link)
    _modules()
    audit.record("database.move", actor=actor, outcome="allowed", target="PostgreSQL", details={"to": link.shown()})
    try:
        with _sqlite(store.DEFAULT_DB_PATH) as source, closing(Connection(link, SCHEMA)) as target:
            source.execute("BEGIN IMMEDIATE")  # from here on nobody writes; closing without COMMIT undoes everything
            target.execute("BEGIN")
            if target.execute("SELECT 1 FROM pg_namespace WHERE nspname = ?", (SCHEMA,)).fetchone():
                target.execute(f"ALTER SCHEMA {SCHEMA} RENAME TO {_before()}")  # from an earlier move
            target.execute(f"CREATE SCHEMA {SCHEMA}")
            counts = _fill(source, target)
            target.commit()
            for table in TABLES:
                for change in ("INSERT", "UPDATE", "DELETE"):
                    source.execute(f"CREATE TRIGGER moved_{table}_{change} BEFORE {change} ON {table} BEGIN "
                                   "SELECT RAISE(ABORT, 'The data has moved to PostgreSQL.'); END")
            store.write_link(link)
            store.use(link)
            source.execute("COMMIT")
    except (sqlite3.Error, OSError) as error:
        raise MoveError(f"Nothing was moved: {error}") from error
    audit.record("database.move", actor=actor, outcome="info", target="PostgreSQL", reason="In use now",
                 details={"rows": sum(counts.values())})
    return counts


def to_sqlite(*, actor: str) -> dict[str, int]:
    """Copy everything back into the file and use it from now on."""
    if store.postgres is None:
        raise MoveError("SQLite is in use already.")
    if not store.link_file().exists():
        raise MoveError("PostgreSQL was chosen with SOVEREIGN_DATABASE_URL. Remove that setting first.")
    _modules()
    audit.record("database.move", actor=actor, outcome="allowed", target="SQLite")
    try:
        with closing(Connection(store.postgres, SCHEMA)) as source, _sqlite(store.DEFAULT_DB_PATH) as target:
            source.execute("BEGIN")
            target.execute("BEGIN IMMEDIATE")
            for (name,) in target.execute("SELECT name FROM sqlite_master WHERE type = 'trigger' "
                                          "AND name LIKE 'moved#_%' ESCAPE '#'").fetchall():
                target.execute(f"DROP TRIGGER {name}")
            counts = _fill(source, target)
            target.execute("COMMIT")
            store.link_file().replace(_old_link())  # needed to delete the old copy
            store.use(None)
            source.execute(f"ALTER SCHEMA {SCHEMA} RENAME TO {_before()}")
            source.commit()
    except (sqlite3.Error, OSError) as error:
        raise MoveError(f"The move did not finish: {error}") from error
    audit.record("database.move", actor=actor, outcome="info", target="SQLite", reason="In use now",
                 details={"rows": sum(counts.values())})
    return counts


def _before() -> str:
    return f"{SCHEMA}_before_{datetime.now():%Y%m%d_%H%M%S}_{secrets.token_hex(2)}"


def _old_link() -> Path:
    return store.link_file().with_name("postgresql-old.json")


# -------------------------------------------------------------- the old copy

def old_copy() -> str:
    """Where a copy from before the last move still lies, or "". Chats deleted since are still in it."""
    if store.postgres is not None:
        return str(store.DEFAULT_DB_PATH) if Path(store.DEFAULT_DB_PATH).exists() else ""
    return "PostgreSQL" if _old_link().exists() else ""


def delete_old_copy(*, actor: str) -> None:
    where = old_copy()
    if not where:
        raise MoveError("There is no old copy.")
    audit.record("database.delete_old", actor=actor, outcome="allowed", target=Path(where).name)
    try:
        link = store.postgres or store.read_link(_old_link())
        with closing(Connection(link, SCHEMA)) as connection:
            for (name,) in connection.execute("SELECT nspname FROM pg_namespace WHERE starts_with(nspname, ?)",
                                              (f"{SCHEMA}_before_",)).fetchall():
                connection.execute(f"DROP SCHEMA {name} CASCADE")
            connection.commit()
        _old_link().unlink(missing_ok=True)
        if store.postgres is not None:
            for ending in ("-wal", "-shm", ""):
                Path(store.DEFAULT_DB_PATH + ending).unlink(missing_ok=True)
    except (sqlite3.Error, OSError, ValueError) as error:
        raise MoveError(f"The old copy could not be deleted: {error}") from error


# ------------------------------------------------------------------- backups

def export(file: Path) -> None:
    """All of PostgreSQL's data as a SQLite file, so that a backup can be restored with either of the two."""
    _modules()
    with closing(store.connect()) as source, _sqlite(file) as target:
        source.execute("BEGIN")
        target.execute("BEGIN")
        _fill(source, target)
        target.execute("COMMIT")


def load(file: Path) -> None:
    """The other way round: everything in PostgreSQL is replaced, or nothing."""
    _modules()
    with _sqlite(file) as source, closing(store.connect()) as target:
        source.execute("BEGIN")
        target.execute("BEGIN")
        _fill(source, target)
        target.commit()
        source.execute("ROLLBACK")


# ------------------------------------------------------------- command line

def main(arguments: list[str]) -> None:
    """
    python -m backend.move postgresql [link]   or   python -m backend.move sqlite

    The same as the switch on the Set-up page, for a computer without a screen. Sovereign must be stopped.
    """
    from backend import backup

    try:
        with audit.file_lock(backup.server_lock(), backup.SERVERS):
            if arguments[:1] == ["sqlite"]:
                counts = to_sqlite(actor="command line")
            elif arguments[:1] == ["postgresql"]:
                if arguments[1:]:
                    link = Link.parse(arguments[1])
                else:
                    print("The password of PostgreSQL's administrator. It is used once and not kept.")
                    link = make_database(getpass.getpass("Password of postgres: "))
                counts = to_postgres(link, actor="command line")
            else:
                sys.exit(main.__doc__)
    except TimeoutError:
        sys.exit("Sovereign is running. Use its Set-up page, or stop it first with: python sovereign.py stop")
    except (MoveError, ValueError, audit.AuditUnavailable) as error:
        sys.exit(str(error))
    print(f"Done. {sum(counts.values())} rows were copied, read back and compared.")


if __name__ == "__main__":
    main(sys.argv[1:])
