"""Backup and restore: everything comes back, nothing is readable or changeable without the passphrase, and a
restore that fails at any point leaves the data that was in use."""

import json
import os
import sqlite3
import subprocess
import sys
import tracemalloc
from contextlib import closing
from pathlib import Path

import pytest

from backend import audit, backup, rag_engine, store, workspace
from backend.backup import ENTRY, HEADER, PIECE, TAG, BackupError
from backend.db import MIGRATIONS, PROJECT_ROOT, DatabaseManager
from test_retention import SmallEmbedder

# With PostgreSQL there is one test, in test_move.py. These replace and damage the SQLite file itself.
pytestmark = pytest.mark.skipif(store.postgres is not None, reason="about the SQLite file")

PASSPHRASE = "correct horse battery"


@pytest.fixture(autouse=True)
def fast_key(monkeypatch):
    monkeypatch.setattr(backup, "LOG_N", 10)  # the real setting takes a third of a second for each key


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A server with one chat, one upload, one generated file, an indexed document and an audit log."""
    use_folder(monkeypatch, tmp_path / "home")
    monkeypatch.setattr(rag_engine, "SentenceTransformer", SmallEmbedder)
    store = DatabaseManager(backup.db.db_path)
    store.create_user("anna", "Anna", "", "hash")
    store.create_auth_session("a" * 64, "anna", "2999-01-01T00:00:00+00:00")
    store.save_message("chat", "user", "very secret words")
    folder = tmp_path / "home" / "workspace" / "session_chat"
    (folder / "sub").mkdir(parents=True)
    (folder / "notes.txt").write_text("the rent is 900 euros", encoding="utf-8")
    (folder / "sub" / "größe.csv").write_bytes(b"")
    (folder / "big.docx").write_bytes(os.urandom(2 * PIECE + 5))
    os.utime(folder / "notes.txt", (1_600_000_000, 1_600_000_000))
    store.register_artifact("chat", "big.docx", str(folder / "big.docx"), "word")
    engine = rag_engine.LocalRAGEngine(rag_engine.INDEX_FOLDER, str(tmp_path))
    engine.ingest_document(str(folder / "notes.txt"), "anna", "chat")
    monkeypatch.setattr(rag_engine, "rag_engine", engine)
    audit.record("test.first", actor="anna", outcome="info")
    return tmp_path / "home"


def use_folder(monkeypatch, folder):
    folder.mkdir()
    monkeypatch.setenv("SOVEREIGN_DB_PATH", str(folder / "storage" / "test.db"))
    monkeypatch.setattr(backup, "db", DatabaseManager(str(folder / "storage" / "test.db")))
    monkeypatch.setattr(workspace, "WORKSPACE_DIR", str(folder / "workspace"))
    monkeypatch.setattr(rag_engine, "INDEX_FOLDER", str(folder / "chroma_db"))
    monkeypatch.setattr(rag_engine, "rag_engine", None)


@pytest.fixture
def saved(home, tmp_path):
    file = tmp_path / "saved.backup"
    assert backup.create(file, PASSPHRASE) == file.stat().st_size
    return file


@pytest.fixture
def new_computer(saved, tmp_path, monkeypatch):
    use_folder(monkeypatch, tmp_path / "new")
    return tmp_path / "new"


def content(folder):
    """Every file with its bytes, except locks, the log (which records the attempt) and SQLite's helpers."""
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in sorted(folder.rglob("*"))
            if path.is_file() and not path.name.startswith("audit") and path.suffix != ".lock"
            and not path.name.endswith(("-wal", "-shm"))}


def refused(file, passphrase=PASSPHRASE, match="damaged"):
    """The restore fails, and neither changes the data nor leaves anything behind."""
    before = content(Path(backup.db.db_path).parents[1])
    with pytest.raises(BackupError, match=match):
        backup.restore(file, passphrase)
    assert content(Path(backup.db.db_path).parents[1]) == before
    assert not list(Path(backup.db.db_path).parent.glob("*restore*"))


# ------------------------------------------------------------- there and back

def test_everything_comes_back_on_another_computer(new_computer, home, tmp_path):
    before = backup.restore(tmp_path / "saved.backup", PASSPHRASE)
    store = DatabaseManager(backup.db.db_path)
    assert store.get_session_history("chat")[0]["content"] == "very secret words"
    assert store.get_user("anna")["password_hash"] == "hash"
    assert store.list_auth_sessions("anna") == []  # signed-out devices do not come back to life
    folder = new_computer / "workspace" / "session_chat"
    for name in ("notes.txt", "sub/größe.csv", "big.docx"):
        assert (folder / name).read_bytes() == (home / "workspace" / "session_chat" / name).read_bytes()
    assert (folder / "notes.txt").stat().st_mtime == 1_600_000_000
    assert store.get_session_artifacts("chat")[0]["file_path"] == str(folder / "big.docx")
    engine = rag_engine.LocalRAGEngine(rag_engine.INDEX_FOLDER, str(tmp_path))
    assert "900 euros" in engine.query_rag("rent", "anna")
    assert audit.verify().ok and audit.read(event="test.first") and audit.read(event="backup.restore")
    assert (before / "database.db").exists() and (before / "audit" / "audit.jsonl").exists()


def test_a_restore_on_the_same_computer_keeps_the_newer_data_aside_and_can_be_undone(home, saved, monkeypatch):
    monkeypatch.setattr(rag_engine, "rag_engine", None)
    store = DatabaseManager(backup.db.db_path)
    store.save_message("later", "user", "written after the backup")
    (home / "workspace" / "session_later").mkdir()
    (home / "workspace" / "session_later" / "new.txt").write_text("new")
    audit.record("test.later", actor="anna", outcome="info")
    monkeypatch.setattr(backup, "_index_folder", lambda: home / "no_index")  # Chroma keeps the real one open

    before = backup.restore(saved, PASSPHRASE)
    assert not store.session_exists("later") and store.session_exists("chat")
    assert not (home / "workspace" / "session_later").exists()
    assert audit.read(event="test.later") and audit.verify().ok  # the log never becomes shorter

    backup.activate(before)
    assert store.session_exists("later") and (home / "workspace" / "session_later" / "new.txt").exists()
    assert audit.verify().ok


def test_a_backup_without_files_or_index(tmp_path, monkeypatch):
    use_folder(monkeypatch, tmp_path / "empty")
    backup.create(tmp_path / "b", PASSPHRASE)
    backup.restore(tmp_path / "b", PASSPHRASE)
    assert (tmp_path / "empty" / "workspace").is_dir()


def test_writers_do_not_disturb_the_copy(home, tmp_path):
    with closing(sqlite3.connect(backup.db.db_path)) as writer:
        writer.execute("INSERT INTO messages (session_id, content) VALUES ('chat', 'not committed')")
        backup.create(tmp_path / "b", PASSPHRASE)
        writer.rollback()
    folder = backup.unpack(tmp_path / "b", PASSPHRASE)
    with closing(sqlite3.connect(folder / "database.db")) as connection:
        assert connection.execute("SELECT content FROM messages").fetchall() == [("very secret words",)]


def test_the_real_key_settings(home, tmp_path, monkeypatch):
    monkeypatch.setattr(backup, "LOG_N", 17)
    backup.create(tmp_path / "b", PASSPHRASE)
    assert HEADER.unpack((tmp_path / "b").read_bytes()[:HEADER.size])[1:4] == (17, 8, 1)
    assert backup.unpack(tmp_path / "b", PASSPHRASE).is_dir()


def test_a_large_file_does_not_fill_the_memory(home, tmp_path):
    with (home / "workspace" / "session_chat" / "large.bin").open("wb") as file:
        file.truncate(40 * PIECE)
    tracemalloc.start()
    try:
        backup.create(tmp_path / "b", PASSPHRASE)
        backup.unpack(tmp_path / "b", PASSPHRASE)
        assert tracemalloc.get_traced_memory()[1] < 12 * PIECE
    finally:
        tracemalloc.stop()


# ------------------------------------------------------------ the file itself

def test_nothing_readable_is_in_the_file(saved):
    data = saved.read_bytes()
    for text in (b"very secret", b"900 euros", b"notes.txt", b"anna", b"workspace", b"SQLite", PASSPHRASE.encode()):
        assert text not in data


def test_the_same_data_never_gives_the_same_bytes(home, tmp_path):
    backup.create(tmp_path / "one", PASSPHRASE)
    backup.create(tmp_path / "two", PASSPHRASE)
    one, two = (tmp_path / "one").read_bytes(), (tmp_path / "two").read_bytes()
    assert one[:HEADER.size] != two[:HEADER.size] and one[HEADER.size:][:64] != two[HEADER.size:][:64]


def test_a_wrong_passphrase(saved):
    refused(saved, "correct horse batterx", match="passphrase is wrong")
    refused(saved, "", match="passphrase is wrong")


def test_the_same_letters_from_another_keyboard_open_it(home, tmp_path):
    backup.create(tmp_path / "b", "Gr\u00fc\u00dfe aus K\u00f6ln")
    assert backup.unpack(tmp_path / "b", "Gru\u0308\u00dfe aus Ko\u0308ln").is_dir()


@pytest.mark.parametrize("place", [0, 11, 28, HEADER.size,
                                   HEADER.size + PIECE + 3, HEADER.size + 2 * (PIECE + TAG) - 1, -1])
def test_one_flipped_byte(saved, place):
    data = bytearray(saved.read_bytes())
    data[place] ^= 1
    saved.write_bytes(data)
    refused(saved, match="damaged|not a Sovereign backup")


@pytest.mark.parametrize("length", [0, 5, HEADER.size, HEADER.size + 10, HEADER.size + PIECE + TAG,
                                    HEADER.size + 2 * (PIECE + TAG), -1, -TAG])
def test_a_cut_off_file(saved, length):
    saved.write_bytes(saved.read_bytes()[:length])
    refused(saved, match="damaged|not a Sovereign backup")


def pieces(file):
    data = file.read_bytes()
    body = data[HEADER.size:]
    return data[:HEADER.size], [body[i:i + PIECE + TAG] for i in range(0, len(body), PIECE + TAG)]


@pytest.mark.parametrize("change", [
    lambda p: [p[1], p[0], *p[2:]], lambda p: [p[0], *p[2:]], lambda p: [p[0], p[0], *p[1:]],
    lambda p: [*p, p[-1]], lambda p: [*p, b"x"], lambda p: [p[0], p[-1]]],
    ids=["swapped", "one missing", "one twice", "last twice", "added bytes", "middle missing"])
def test_pieces_in_another_order(saved, change):
    header, sealed = pieces(saved)
    assert len(sealed) >= 3
    saved.write_bytes(header + b"".join(change(sealed)))
    refused(saved)


def test_pieces_of_another_backup_do_not_fit(home, saved, tmp_path):
    backup.create(tmp_path / "other", PASSPHRASE)
    header, sealed = pieces(saved)
    saved.write_bytes(header + sealed[0] + b"".join(pieces(tmp_path / "other")[1][1:]))
    refused(saved)


@pytest.mark.parametrize("log_n, r, p", [(63, 8, 1), (19, 8, 1), (9, 8, 1), (10, 255, 1), (10, 8, 255), (10, 8, 0)])
def test_a_file_cannot_ask_for_endless_memory_or_a_weak_key(saved, monkeypatch, log_n, r, p):
    data = bytearray(saved.read_bytes())
    data[8:11] = bytes((log_n, r, p))
    saved.write_bytes(data)
    monkeypatch.setattr(backup.hashlib, "scrypt", lambda *_, **__: pytest.fail("the key was calculated"))
    refused(saved, match="out of range")


# -------------------------------------------- a hostile file with a known passphrase

def crafted(file, *entries, end=True):
    with file.open("wb") as raw:
        out = backup._Writer(raw, PASSPHRASE)
        for name, data in entries:
            out.write(ENTRY.pack(len(name.encode()), len(data), 0) + name.encode() + data)
        if end:
            out.write(ENTRY.pack(0, 0, 0))
        out.finish()


@pytest.mark.parametrize("name", [
    "../evil", "/etc/evil", "workspace/../../evil", "workspace/session_a/../../../evil", "workspace/evil.txt",
    "workspace/session_a b/x", "workspace/session_/x", "index/../evil", "index//x", "index/.", "audit/evil.jsonl",
    "audit/../test.db", "database.db/x", "test.db", "server.lock", "index/a\0b", "audit/audit.jsonl\n",
    *(["index/C:\\evil", "index/..\\..\\evil", "index/x:stream", "index/NUL", "index/x."] if os.name == "nt" else [])])
def test_names_that_do_not_belong_are_refused(home, tmp_path, name):
    crafted(tmp_path / "evil", (name, b"evil"))
    refused(tmp_path / "evil", match="holds a file")
    assert not [path for path in tmp_path.rglob("evil*") if path != tmp_path / "evil"]


def test_other_wrong_contents_are_refused(home, tmp_path):
    file = tmp_path / "evil"
    crafted(file)
    refused(file, match="no database")
    crafted(file, ("database.db", b"not a database" * 100))
    refused(file, match="could not be unpacked")
    crafted(file, ("index/x", b"1"), ("index/x", b"2"))
    refused(file, match="could not be unpacked")
    crafted(file, ("index/x", b"1"), end=False)
    refused(file, match="incomplete")


def test_a_backup_from_a_newer_version_is_refused(home, tmp_path):
    with closing(sqlite3.connect(backup.db.db_path)) as connection:
        connection.execute(f"PRAGMA user_version = {len(MIGRATIONS) + 1}")
    backup.create(tmp_path / "b", PASSPHRASE)
    refused(tmp_path / "b", match="newer version")


# ------------------------------------------------------- a restore that is interrupted

def test_unpacking_alone_changes_nothing_that_is_in_use(new_computer, tmp_path):
    before = content(new_computer)
    folder = backup.unpack(tmp_path / "saved.backup", PASSPHRASE)
    assert folder.parent == new_computer / "storage"
    assert {name: data for name, data in content(new_computer).items() if "restored-" not in name} == before


@pytest.mark.parametrize("error", [OSError(28, "No space left on device"), KeyboardInterrupt()])
def test_a_failure_while_unpacking(new_computer, tmp_path, monkeypatch, error):
    def full(*_, **__):
        raise error

    before = content(new_computer)
    monkeypatch.setattr(backup.os, "utime", full)
    with pytest.raises((BackupError, KeyboardInterrupt)):
        backup.restore(tmp_path / "saved.backup", PASSPHRASE)
    assert content(new_computer) == before


@pytest.fixture
def two_versions(new_computer, tmp_path):
    """The new computer already has data of its own, and the backup is unpacked beside it."""
    DatabaseManager(backup.db.db_path).save_message("own", "user", "mine")
    for name in ("workspace/session_own", "chroma_db"):
        (new_computer / name).mkdir(parents=True)
        (new_computer / name / "own.txt").write_text("mine")
    return new_computer, backup.unpack(tmp_path / "saved.backup", PASSPHRASE)


def stop_at(monkeypatch, number, error):
    """Every move of a file counts; the given one fails."""
    count = [0]
    for owner, name in ((Path, "rename"), (backup.os, "replace"), (backup.shutil, "copy2")):
        def step(*arguments, real=getattr(owner, name)):
            count[0] += 1
            if count[0] == number:
                raise error
            return real(*arguments)
        monkeypatch.setattr(owner, name, step)


@pytest.mark.parametrize("number", range(1, 11))
def test_a_move_that_fails_puts_everything_back(two_versions, monkeypatch, number):
    home, folder = two_versions
    before, log = content(home), audit.path().read_bytes()
    with monkeypatch.context() as patch:
        stop_at(patch, number, PermissionError(13, "in use"))
        with pytest.raises(BackupError, match="Nothing was replaced"):
            backup.activate(folder)
    assert content(home) == before
    assert audit.path().read_bytes().startswith(log) and audit.verify().ok
    backup.activate(folder)  # and it works once the cause is gone
    assert DatabaseManager(backup.db.db_path).session_exists("chat")


KILLED = """
import os, sys
from pathlib import Path
from backend import backup, workspace, rag_engine
home, folder, number = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])
workspace.WORKSPACE_DIR, rag_engine.INDEX_FOLDER = str(home / "workspace"), str(home / "chroma_db")
count = 0
for owner, name in ((Path, "rename"), (os, "replace")):
    def step(*arguments, real=getattr(owner, name)):
        global count
        count += 1
        if count == number:
            os._exit(9)  # like a power cut: nothing is cleaned up
        return real(*arguments)
    setattr(owner, name, step)
backup.activate(folder)
"""


@pytest.mark.parametrize("number", range(1, 10))
def test_a_restore_that_is_killed_can_be_finished(two_versions, number):
    home, folder = two_versions
    result = subprocess.run([sys.executable, "-c", KILLED, str(home), str(folder), str(number)], cwd=PROJECT_ROOT)
    assert result.returncode == 9
    assert DatabaseManager(backup.db.db_path).session_exists("own")  # the database is there at every moment
    kept = b"".join(content(home).values())
    assert b"mine" in kept

    backup.activate(folder)
    store = DatabaseManager(backup.db.db_path)
    assert store.session_exists("chat") and not store.session_exists("own")
    assert audit.verify().ok and "test.first" in [entry["event"] for entry in audit.read()]
    assert (home / "workspace" / "session_chat" / "notes.txt").exists()
    assert [path.read_text() for path in (home / "storage").glob("before-restore-*/workspace/*/own.txt")] == ["mine"]
    with pytest.raises(BackupError, match="nothing to restore"):
        backup.activate(folder)


def test_a_running_server_is_never_replaced(two_versions, monkeypatch):
    home, folder = two_versions
    before = content(home)
    monkeypatch.setattr(audit, "LOCK_SECONDS", 0.2)
    with audit.file_lock(backup.server_lock()), pytest.raises(BackupError, match="still running"):
        backup.activate(folder)
    assert content(home) == before


def test_a_server_that_started_while_another_was_ending_counts_too(two_versions, monkeypatch):
    home, folder = two_versions
    monkeypatch.setattr(audit, "LOCK_SECONDS", 0.2)
    first, second = backup.server_running(), backup.server_running()
    with first:
        second.__enter__()
    with pytest.raises(BackupError, match="still running"):
        backup.activate(folder)
    second.__exit__(None, None, None)
    with audit.file_lock(backup.server_lock(), backup.SERVERS), pytest.raises(BackupError, match="being restored"):
        with backup.server_running():
            pass
    backup.activate(folder)


# --------------------------------------------------------------------- refusals

def test_what_create_refuses(home, saved, tmp_path):
    with pytest.raises(BackupError, match="12 characters"):
        backup.create(tmp_path / "b", "too short")
    with pytest.raises(BackupError, match="already"):
        backup.create(saved, PASSPHRASE)
    with pytest.raises(BackupError, match="outside"):
        backup.create(home / "workspace" / "session_chat" / "b", PASSPHRASE)
    with pytest.raises(BackupError, match="could not be written"):
        backup.create(tmp_path / "missing" / "b", PASSPHRASE)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["home", "saved.backup"]
    assert not list((home / "storage").glob("*.tmp"))


def test_the_audit_log_names_neither_passphrase_nor_files(home, saved):
    backup.unpack(saved, PASSPHRASE)
    text = json.dumps(audit.read())
    assert "backup.create" in text and "backup.unpack" in text
    assert PASSPHRASE not in text and "saved.backup" not in text and "notes" not in text


def test_links_are_not_followed(home, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "private.txt").write_text("mine")
    link = home / "workspace" / "session_chat" / "link"
    if sys.platform == "win32":
        import _winapi
        _winapi.CreateJunction(str(outside), str(link))
    else:
        link.symlink_to(outside, target_is_directory=True)
    backup.create(tmp_path / "b", PASSPHRASE)
    assert not list(backup.unpack(tmp_path / "b", PASSPHRASE).rglob("private.txt"))
