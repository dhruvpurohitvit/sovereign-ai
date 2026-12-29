"""Retention: nothing goes until the owner chooses, then exactly what the preview counted, and nothing else."""

import os
import re
import sqlite3
import sys
import time
import zlib
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

from backend import audit, rag_engine, retention, store, workspace
from backend.contracts import AuditUnavailable
from backend.db import DatabaseManager
from backend.jobs import JobQueue

sqlite_only = pytest.mark.skipif(store.postgres is not None, reason="about the SQLite file")
NOTHING = {"chats": 0, "uploads": 0, "generated": 0, "jobs": 0}


class SmallEmbedder:
    """Stands in for the model, which is a large download. Everything else of the document index is real."""

    def __init__(self, *_, **__):
        pass

    def encode(self, texts, **_):
        vectors = np.ones((len(texts), 16), dtype=np.float32)
        for row, text in zip(vectors, texts):
            for word in re.findall(r"\w+", text.lower()):
                row[zlib.crc32(word.encode()) % 16] += 1
        return vectors


class World:
    """A database, a workspace and a document index of its own."""

    def __init__(self, folder: Path):
        self.db = DatabaseManager(str(folder / "test.db"))
        self.queue = JobQueue(self.db.db_path, handler=None)
        if store.postgres:  # sql() may break the rule that a message has a chat, as it may in SQLite
            for table in ("messages", "artifacts"):
                self.sql(f"ALTER TABLE {table} DROP CONSTRAINT {table}_session_id_fkey")
        self.workspace = folder / "workspace"
        self.workspace.mkdir()
        self.index = rag_engine.LocalRAGEngine(str(folder / "chroma_db"), str(folder))

    def indexed(self):
        """The chats whose upload can still be found."""
        paths = {row["file_path"] for row in self.index.collection.get(include=["metadatas"])["metadatas"]}
        return sorted(Path(path).parent.name.removeprefix("session_") for path in paths)

    def sql(self, statement, *values):
        with closing(store.connect(self.db.db_path)) as connection, connection:
            return connection.execute(statement, values).fetchall()

    def chat(self, name, days_old, owner="anna"):
        """A chat with a message, an upload, a generated file and a finished job, all equally old."""
        local = (datetime.now() - timedelta(days=days_old)).isoformat()
        utc = (datetime.now(timezone.utc) - timedelta(days=days_old)).isoformat()
        self.db.create_session_with_id(name, owner)
        self.db.save_message(name, "user", f"text of {name}")
        upload, made = self.file(name, "report.txt", days_old), self.file(name, "slides.pptx", days_old)
        rag_engine.ingest_document(str(upload), owner, name)
        self.db.register_artifact(name, "slides.pptx", str(made), "powerpoint")
        job = self.queue.submit(owner, name, "text", {"file_path": str(upload)}, "report.txt")["job_id"]
        self.sql("UPDATE sessions SET created_at = ? WHERE session_id = ?", local, name)
        self.sql("UPDATE messages SET timestamp = ? WHERE session_id = ?", local, name)
        self.sql("UPDATE artifacts SET created_at = ? WHERE session_id = ?", local, name)
        self.sql("UPDATE jobs SET status = 'done', created_at = ?, finished_at = ? WHERE job_id = ?", utc, utc, job)
        return job

    def file(self, chat, name, days_old=0.0):
        path = self.workspace / f"session_{chat}" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"content of {chat}/{name}")
        moment = time.time() - days_old * 86400
        os.utime(path, (moment, moment))
        return path

    def files(self, chat):
        folder = self.workspace / f"session_{chat}"
        return sorted(item.name for item in folder.iterdir()) if folder.exists() else None

    def count(self, table):
        return self.sql(f"SELECT COUNT(*) FROM {table}")[0][0]


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(rag_engine, "SentenceTransformer", SmallEmbedder)
    monkeypatch.setattr(rag_engine, "INDEX_FOLDER", str(tmp_path / "chroma_db"))
    monkeypatch.setattr(workspace, "WORKSPACE_DIR", str(tmp_path / "workspace"))
    world = World(tmp_path)
    monkeypatch.setattr(rag_engine, "rag_engine", world.index)
    monkeypatch.setenv("SOVEREIGN_DB_PATH", world.db.db_path)  # the audit log goes beside it
    monkeypatch.setattr(retention, "db", world.db)
    return world


def purge_after(**days):
    """Choose, check that the preview and the purge agree, and return the purge's answer."""
    retention.set_days(days, actor="owner")
    expected = retention.preview()
    result = retention.purge(actor="owner")
    assert result["deleted"] == expected and result["failed"] == 0
    assert retention.preview() == NOTHING
    return result["deleted"]


# ---------------------------------------------------------------- settings

def test_everything_is_kept_until_the_owner_chooses(world):
    world.chat("ancient", 5000)
    assert retention.get_days() == {"chats": None, "uploads": None, "generated": None, "jobs": None}
    assert retention.preview() == NOTHING
    assert retention.purge(actor="owner") == {"deleted": NOTHING, "failed": 0, "compacted": False}
    assert world.files("ancient") == ["report.txt", "slides.pptx"] and world.count("jobs") == 1


def test_settings_are_stored_and_can_be_taken_back(world):
    assert retention.set_days({"chats": 30, "jobs": 7}, actor="owner")["chats"] == 30
    assert retention.set_days({"chats": None}, actor="owner") == {
        "chats": None, "uploads": None, "generated": None, "jobs": 7}
    entries = audit.read(event="retention.settings")
    assert [entry["details"] for entry in entries] == [{"chats": 30, "jobs": 7}, {"chats": None}]


@pytest.mark.parametrize("days", [{"chats": 0}, {"chats": -1}, {"jobs": True}, {"jobs": 1.5}, {"jobs": "7"},
                                  {"jobs": 36501}, {"audit": 7}])
def test_unusable_settings_are_refused_whole(world, days):
    with pytest.raises(ValueError):
        retention.set_days({"uploads": 3, **days}, actor="owner")
    assert not any(retention.get_days().values())


# ------------------------------------------------------------- what goes

def test_an_old_chat_goes_with_everything_in_it(world):
    world.chat("old", 40)
    world.chat("fresh", 3)
    (world.workspace / "session_old" / "output").mkdir()
    (world.workspace / "session_old" / "output" / "plot.png").write_text("x")
    assert purge_after(chats=30) == {"chats": 1, "uploads": 1, "generated": 1, "jobs": 1}
    assert world.files("old") is None and world.files("fresh") == ["report.txt", "slides.pptx"]
    assert not world.db.session_exists("old") and world.db.session_exists("fresh")
    assert world.count("messages") == world.count("artifacts") == world.count("jobs") == 1
    assert world.indexed() == ["fresh"]
    assert "content of old" not in rag_engine.query_rag("content of old", "anna")


@pytest.mark.parametrize("kind, left, counts", [
    ("uploads", ["slides.pptx"], {"uploads": 1}),
    ("generated", ["report.txt"], {"generated": 1}),
    ("jobs", ["report.txt", "slides.pptx"], {"jobs": 1}),
])
def test_each_kind_goes_alone(world, kind, left, counts):
    world.chat("old", 40)
    world.chat("fresh", 3)
    assert purge_after(**{kind: 30}) == NOTHING | counts
    assert world.files("old") == left and world.files("fresh") == ["report.txt", "slides.pptx"]
    assert world.db.get_session_history("old")[0]["content"] == "text of old"
    assert world.count("artifacts") == (1 if kind == "generated" else 2)
    assert world.count("jobs") == (1 if kind == "jobs" else 2)
    assert world.indexed() == (["fresh"] if kind == "uploads" else ["fresh", "old"])


@pytest.mark.parametrize("recent", ["message", "upload", "job", "generated"])
def test_anything_recent_keeps_an_old_chat(world, recent):
    job = world.chat("old", 40)
    if recent == "message":
        world.db.save_message("old", "user", "still here")
    elif recent == "upload":
        world.file("old", "new.txt")
    elif recent == "generated":
        world.db.register_artifact("old", "b.csv", "elsewhere", "csv")
    else:
        world.sql("UPDATE jobs SET finished_at = ? WHERE job_id = ?", datetime.now(timezone.utc).isoformat(), job)
    assert purge_after(chats=30) == NOTHING


@pytest.mark.parametrize("status", ["queued", "running"])
def test_a_chat_with_a_waiting_or_running_job_is_left_alone(world, status):
    job = world.chat("busy", 40)
    world.sql("UPDATE jobs SET status = ?, finished_at = NULL WHERE job_id = ?", status, job)
    assert purge_after(chats=1, uploads=1, generated=1, jobs=1) == NOTHING
    assert world.files("busy") == ["report.txt", "slides.pptx"]


def test_an_unreadable_or_missing_date_keeps_the_item(world):
    world.chat("a", 40)
    world.chat("b", 40)
    world.sql("UPDATE sessions SET created_at = 'someday' WHERE session_id = 'a'")
    world.sql("UPDATE jobs SET finished_at = NULL")
    world.sql("DELETE FROM sessions WHERE session_id = 'b'")
    assert purge_after(chats=1, jobs=1) == NOTHING


def test_jobs_whose_chat_is_gone_still_expire(world):
    world.chat("gone", 40)
    with world.db._writing() as connection:
        retention.delete_session_rows(connection, "gone")
    assert purge_after(jobs=30) == NOTHING | {"jobs": 1}


def test_a_file_made_again_under_the_same_name_stays(world):
    world.chat("old", 40)
    world.db.register_artifact("old", "slides.pptx", str(world.workspace / "session_old" / "slides.pptx"), "powerpoint")
    assert purge_after(generated=30) == NOTHING | {"generated": 1}  # the older entry in the list
    assert "slides.pptx" in world.files("old") and world.count("artifacts") == 1


def test_the_tables_copied_from_uploads_go_with_them(world):
    world.chat("old", 40)
    world.file("old", ".tables.sqlite3")
    assert purge_after(uploads=30) == NOTHING | {"uploads": 1}
    assert world.files("old") == ["slides.pptx"]


def test_a_database_without_a_jobs_table(world):
    world.chat("old", 40)
    world.sql("DROP TABLE jobs")
    assert purge_after(chats=30, jobs=30)["chats"] == 1


# ------------------------------------------------------------ staying inside

def test_nothing_outside_the_workspace_is_touched(world, tmp_path):
    outside = tmp_path / "session_x"
    outside.mkdir()
    (outside / "private.txt").write_text("mine")
    for name in ("a/../../session_x", "..", "x.", "x:y"):
        world.chat("tmp", 40)
        for table in ("sessions", "messages", "artifacts", "jobs"):
            world.sql(f"UPDATE {table} SET session_id = ? WHERE session_id = 'tmp'", name)
    world.db.create_session_with_id("ok", "anna")
    world.db.register_artifact("ok", "private.txt", str(outside / "private.txt"), "word")
    world.sql("UPDATE artifacts SET created_at = '2020-01-01T00:00:00'")

    retention.set_days({"chats": 1, "generated": 1}, actor="owner")
    assert retention.purge(actor="owner")["failed"] == 4  # their files cannot be found, so their rows stay
    assert world.count("sessions") == 5
    assert (outside / "private.txt").read_text() == "mine"


def test_a_linked_folder_is_not_followed(world, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "private.txt").write_text("mine")
    world.chat("old", 40)
    for item in (world.workspace / "session_old").iterdir():
        item.unlink()
    (world.workspace / "session_old").rmdir()
    if sys.platform == "win32":  # a junction, which needs no special rights
        import _winapi
        _winapi.CreateJunction(str(outside), str(world.workspace / "session_old"))
    else:
        (world.workspace / "session_old").symlink_to(outside, target_is_directory=True)
    retention.set_days({"chats": 1, "uploads": 1}, actor="owner")
    assert retention.purge(actor="owner")["failed"] == 1
    assert (outside / "private.txt").exists()


# ------------------------------------------------------------- when it fails

def test_what_cannot_be_removed_keeps_its_rows_and_is_tried_again(world, monkeypatch):
    world.chat("one", 40)
    world.chat("two", 40)
    real = retention.shutil.rmtree

    def rmtree(path):
        if path.endswith("session_one"):
            raise PermissionError("open in another program")
        real(path)

    monkeypatch.setattr(retention.shutil, "rmtree", rmtree)
    retention.set_days({"chats": 30}, actor="owner")
    result = retention.purge(actor="owner")
    assert result["failed"] == 1 and result["deleted"]["chats"] == 1
    assert world.db.get_session_history("one") and not world.db.session_exists("two")
    assert audit.read(event="retention.purge")[-1]["details"]["failed"] == 1

    monkeypatch.setattr(retention.shutil, "rmtree", real)
    assert retention.purge(actor="owner")["deleted"]["chats"] == 1
    assert world.count("sessions") == 0


@pytest.mark.parametrize("index_exists, failed", [(True, 1), (False, 0)])
def test_without_the_embedding_model(world, monkeypatch, tmp_path, index_exists, failed):
    world.chat("old", 40)
    monkeypatch.setattr(rag_engine, "rag_engine", None)
    monkeypatch.setattr(rag_engine, "rag_engine_error", FileNotFoundError("The embedding model is missing"))
    if not index_exists:
        monkeypatch.setattr(rag_engine, "INDEX_FOLDER", str(tmp_path / "never-made"))
    retention.set_days({"uploads": 30}, actor="owner")
    assert retention.purge(actor="owner")["failed"] == failed  # passages that stay searchable are not a success
    assert ("report.txt" in world.files("old")) == index_exists


def test_another_users_copy_stays_in_the_index(world):
    world.chat("old", 40)
    world.chat("bens", 3, owner="ben")
    assert purge_after(uploads=30)["uploads"] == 1
    assert world.indexed() == ["bens"] and "content of bens" in rag_engine.query_rag("content", "ben")


def test_a_chat_used_after_the_preview_is_kept(world, monkeypatch):
    world.chat("old", 40)
    retention.set_days({"chats": 30}, actor="owner")
    monkeypatch.setattr(retention, "_load_index", lambda: world.db.save_message("old", "user", "wait"))
    assert retention.purge(actor="owner")["deleted"] == NOTHING
    assert len(world.db.get_session_history("old")) == 2 and world.files("old") == ["report.txt", "slides.pptx"]


# ----------------------------------------------------------- audit and traces

def test_the_audit_entry_holds_counts_only_and_the_log_is_never_purged(world):
    world.chat("secret-chat", 40)
    audit.record("test.before", actor="owner", outcome="info")
    purge_after(chats=1, uploads=1, generated=1, jobs=1)
    [entry] = audit.read(event="retention.purge")
    assert entry["details"] == {"chats": 1, "uploads": 1, "generated": 1, "jobs": 1}
    assert (entry["actor"], entry["outcome"], entry["target"]) == ("owner", "allowed", "")
    assert audit.read(event="test.before") and audit.verify().ok


def test_nothing_is_deleted_when_the_audit_log_cannot_be_written(world, monkeypatch):
    world.chat("old", 40)
    retention.set_days({"chats": 30}, actor="owner")

    def refuse(*_, **__):
        raise AuditUnavailable("disk full")

    monkeypatch.setattr(audit, "record", refuse)
    with pytest.raises(AuditUnavailable):
        retention.purge(actor="owner")
    assert world.db.session_exists("old") and world.files("old") == ["report.txt", "slides.pptx"]


@sqlite_only
def test_deleted_text_is_gone_from_the_database_files(world):
    world.chat("old", 40)
    assert retention.set_days({"chats": 30}, actor="owner")
    assert retention.purge(actor="owner")["compacted"]
    for file in Path(world.db.db_path).parent.glob("test.db*"):
        assert b"text of old" not in file.read_bytes()


@sqlite_only
def test_a_reader_only_prevents_the_rebuild(world, monkeypatch):
    monkeypatch.setattr("backend.db.LOCK_SECONDS", 0.2)
    world.chat("old", 40)
    retention.set_days({"chats": 30}, actor="owner")
    with closing(sqlite3.connect(world.db.db_path)) as reader:
        reader.execute("BEGIN")
        reader.execute("SELECT * FROM messages").fetchall()
        result = retention.purge(actor="owner")
    assert result["deleted"]["chats"] == 1 and result["compacted"] is False
