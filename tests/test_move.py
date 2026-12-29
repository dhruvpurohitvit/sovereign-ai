"""
Moving between SQLite and PostgreSQL. It needs a PostgreSQL that may be used for tests, with an administrator:

    SOVEREIGN_TEST_POSTGRES=postgresql://postgres:password@127.0.0.1:55432/postgres

Without it, only what needs no server is tested.
"""

import json
import os
import sqlite3
import threading
import uuid
from contextlib import closing
from pathlib import Path

import pytest

from backend import backup, move, store, workspace
from backend.db import DatabaseManager
from backend.store import Connection, Link

ADMIN = os.getenv("SOVEREIGN_TEST_POSTGRES")
needs_server = pytest.mark.skipif(not ADMIN or store.postgres is not None, reason="needs a PostgreSQL for tests")


# ------------------------------------------------------------------- links

@pytest.mark.parametrize("text", [
    "", "localhost", "https://localhost/x", "postgresql://localhost/x", "postgresql://u:p@localhost",
    "postgresql://u:p@localhost:none/x", "postgresql://u:p@db.example.com/x", "postgresql://u:p@192.168.1.5/x",
    "postgresql://u:p@localhost.example.com/x", "postgresql://u:p@/x"])
def test_only_a_link_to_this_computer_is_accepted(text):
    with pytest.raises(ValueError):
        Link.parse(text)


def test_a_link_survives_odd_passwords_and_never_shows_them():
    link = Link("::1", 5433, "me", "p@ss/w:rd?#%", "my db")
    assert Link.parse(link.text()) == link
    assert "p@ss" not in link.shown()
    assert Link.parse("postgres://me:x@localhost/db").port == 5432


def test_the_link_is_sealed_in_its_file(place):
    link = Link("localhost", 5432, "me", "very-secret", "db")
    store.write_link(link)
    assert store.read_link(store.link_file()) == link and store._chosen() == link
    if os.name == "nt":
        assert b"very-secret" not in store.link_file().read_bytes()
    else:
        assert store.link_file().stat().st_mode & 0o077 == 0


def test_an_unreadable_link_never_means_sqlite(place):
    store.link_file().write_text(json.dumps({"link": "00"}))
    with pytest.raises(RuntimeError):
        store._chosen()


# ------------------------------------------------------------------ moving

@pytest.fixture
def place(tmp_path, monkeypatch):
    """An own data folder, with SQLite in use."""
    path = str(tmp_path / "app_state.db")
    for module in ("store", "db"):
        monkeypatch.setattr(f"backend.{module}.DEFAULT_DB_PATH", path)
    monkeypatch.delenv("SOVEREIGN_DATABASE_URL", raising=False)
    monkeypatch.setattr(store, "_every_path", False)
    monkeypatch.setattr(store, "postgres", None)
    yield path
    store.use(None)


@pytest.fixture
def server(monkeypatch):
    """The administrator's link, and names of our own so that tests do not meet each other."""
    name = f"sovereign_test_{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(move, "ROLE", name)
    admin = Link.parse(ADMIN)
    yield admin
    store.use(None)
    raw = store._open(admin)
    for command in (f"DROP DATABASE IF EXISTS {name} WITH (FORCE)", f"DROP ROLE IF EXISTS {name}"):
        raw.cursor().execute(command)
    raw.close()


@pytest.fixture
def full(place):
    """Every table with rows, and values that the two databases treat differently."""
    db = DatabaseManager(place)
    with closing(sqlite3.connect(place)) as connection:
        move._create_tables(connection)
        connection.commit()
    db.create_user("anna", "Anna Ünal 😀", "a@example.com", "hash")
    db.create_user("ben", "", "", None)
    chat = db.create_session("anna")
    for number in range(450):  # more than two batches
        db.save_message(chat, "user" if number % 2 else "assistant", f"text {number}\nquote ' \" ? $1 % \\ ;", "m")
    db.save_message(chat, "user", "zero \0 character")
    first = db.register_artifact(chat, "a.csv", "/x/a.csv", "csv")
    last = db.register_artifact(chat, "b.csv", "/x/b.csv", "csv")
    with closing(sqlite3.connect(place)) as connection, connection:
        connection.execute("DELETE FROM artifacts WHERE id = ?", (last,))
        connection.execute("INSERT INTO tool_grants VALUES ('anna', 'w', 'write', 'anna', 1790000000.123456, NULL)")
        connection.execute("INSERT INTO messages (session_id, role, content) VALUES ('lost', 'user', 12)")  # as text
        connection.execute("INSERT INTO retention VALUES ('chats', 30)")
    return db, chat, first, last


def connect_with_password(admin):
    return move.make_database(admin.password, admin.host, admin.port, admin.user)


@needs_server
def test_there_and_back_again(full, server, place):
    db, chat, first, last = full
    history, users = db.get_session_history(chat, 1000), db.get_user("anna")
    counts = move.to_postgres(connect_with_password(server), actor="anna")
    assert store.in_postgres(place) and store.link_file().exists()
    assert (counts["users"], counts["messages"], counts["sessions"]) == (2, 452, 2)

    assert db.get_user("anna") == users
    moved = db.get_session_history(chat, 1000)
    assert moved[:450] == history[:450]
    assert moved[450]["content"] == "zero \ufffd character"  # PostgreSQL cannot store that character
    assert db.register_artifact(chat, "c.csv", "/x/c.csv", "csv") == last + 1  # the deleted number is not used again
    with closing(store.connect()) as connection:
        assert connection.execute("SELECT granted_at FROM tool_grants").fetchone()[0] == 1790000000.123456
    db.save_message(chat, "user", "written in PostgreSQL")

    # A program that still has the old file open is told, instead of writing what nobody would see again.
    with closing(sqlite3.connect(place)) as late, pytest.raises(sqlite3.Error, match="moved to PostgreSQL"):
        late.execute("INSERT INTO messages (session_id, role) VALUES (?, 'user')", (chat,))
    assert move.old_copy() == place

    store.use(store._chosen())  # as after a restart
    DatabaseManager(place)
    move.to_sqlite(actor="anna")
    assert not store.in_postgres(place) and not store.link_file().exists()
    assert db.get_session_history(chat, 1000)[-1]["content"] == "written in PostgreSQL"
    db.save_message(chat, "user", "and in SQLite again")
    assert db.register_artifact(chat, "d.csv", "/x/d.csv", "csv") == last + 2

    assert move.old_copy() == "PostgreSQL"
    move.delete_old_copy(actor="anna")
    assert move.old_copy() == ""


@needs_server
def test_a_second_move_starts_from_the_newest_data(full, server, place):
    db, chat, *_ = full
    move.to_postgres(connect_with_password(server), actor="anna")
    move.to_sqlite(actor="anna")
    db.save_message(chat, "user", "newest")
    move.to_postgres(connect_with_password(server), actor="anna")
    assert db.get_session_history(chat, 1000)[-1]["content"] == "newest"
    move.delete_old_copy(actor="anna")
    assert not Path(place).exists()
    assert db.get_session_history(chat, 1000)[-1]["content"] == "newest"
    move.to_sqlite(actor="anna")  # also when there is no file any more
    assert db.get_session_history(chat, 1000)[-1]["content"] == "newest"


@needs_server
def test_nothing_changes_when_the_copy_differs(full, server, place, monkeypatch):
    db, chat, *_ = full
    link, real = connect_with_password(server), move._digest
    monkeypatch.setattr(move, "_digest", lambda rows: [os.urandom(4)] if not isinstance(rows, list) else real(rows))
    with pytest.raises(move.MoveError, match="not the same"):
        move.to_postgres(link, actor="anna")
    assert not store.in_postgres(place) and not store.link_file().exists() and move.old_copy() == ""
    db.save_message(chat, "user", "still SQLite")
    with closing(Connection(link, store.SCHEMA)) as connection:
        assert not connection.execute("SELECT 1 FROM pg_namespace WHERE nspname = 'sovereign'").fetchone()


@needs_server
def test_nothing_written_during_the_move_is_lost(full, server):
    db, chat, *_ = full
    saved, refused, stop = [], [], threading.Event()

    def write():
        while not stop.is_set():
            try:
                db.save_message(chat, "user", f"busy {len(saved)}")
                saved.append(f"busy {len(saved)}")
            except sqlite3.Error as error:
                refused.append(str(error))

    writer = threading.Thread(target=write)
    writer.start()
    try:
        move.to_postgres(connect_with_password(server), actor="anna")
    finally:
        threading.Event().wait(0.3)
        stop.set()
        writer.join()
    found = [row["content"] for row in db.get_session_history(chat, 100_000) if row["content"].startswith("busy")]
    assert set(saved) <= set(found) and len(refused) <= 1


@needs_server
def test_words_for_what_goes_wrong(place, server):
    wrong = Link(server.host, server.port, server.user, "wrong", "postgres")
    with pytest.raises(move.MoveError, match="password") as error:
        move.check(wrong)
    assert "wrong" not in str(error.value)
    with pytest.raises(move.MoveError, match="does not answer"):
        move.check(Link("127.0.0.1", 1, "a", "b", "c"))
    with pytest.raises(move.MoveError, match="does not exist"):
        move.check(Link(server.host, server.port, server.user, server.password, "nothing_here"))


@needs_server
def test_somebody_elses_user_is_left_alone(place, server):
    raw = store._open(server)
    raw.cursor().execute(f"CREATE ROLE {move.ROLE}")
    raw.close()
    with pytest.raises(move.MoveError, match="did not make"):
        connect_with_password(server)


@needs_server
def test_an_empty_postgresql_is_not_taken_for_a_new_start(place, server):
    link = connect_with_password(server)
    store.write_link(link)
    store.use(link)
    with pytest.raises(RuntimeError, match="not in"):
        DatabaseManager(place)


@needs_server
def test_a_backup_from_postgresql_is_an_ordinary_one(full, server, place, tmp_path, monkeypatch):
    db, chat, *_ = full
    monkeypatch.setattr(backup, "db", db)
    monkeypatch.setattr(workspace, "WORKSPACE_DIR", str(tmp_path / "workspace"))
    monkeypatch.setattr(backup, "_index_folder", lambda: tmp_path / "index")
    monkeypatch.setattr("backend.audit.path", lambda: tmp_path / "audit" / "audit.jsonl")
    move.to_postgres(connect_with_password(server), actor="anna")
    db.save_message(chat, "user", "in the backup")
    file = tmp_path / "one.backup"
    backup.create(file, "a long passphrase")
    db.save_message(chat, "user", "after the backup")
    before = backup.restore(file, "a long passphrase")
    assert store.in_postgres(place)
    assert db.get_session_history(chat, 1000)[-1]["content"] == "in the backup"
    with closing(sqlite3.connect(before / "database.db")) as connection:
        assert connection.execute("SELECT content FROM messages ORDER BY id DESC").fetchone()[0] == "after the backup"
