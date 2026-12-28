"""A chat id comes from the browser and becomes a folder name. It must never name another folder."""
import pytest
from fastapi.testclient import TestClient

from backend import api, auth, workspace
from backend.db import db
from conftest import TEST_PASSWORD, TEST_USER

HOSTILE = ["x/../../pwn", "..", "../x", "x\\..\\..\\pwn", "a/b", "a b", "a:b", "C:\\x", "a.b", "id\n", "é", "a" * 65]


@pytest.fixture
def folder(monkeypatch, tmp_path):
    monkeypatch.setattr(workspace, "WORKSPACE_DIR", str(tmp_path / "project" / "workspace"))
    (tmp_path / "project" / "workspace").mkdir(parents=True)
    return tmp_path


@pytest.fixture
def client(folder, monkeypatch):
    monkeypatch.setattr(api.jobs, "handler", lambda job, emit: {"session_id": job["session_id"], "final_output": "ok"})
    with TestClient(api.app) as test_client:
        login = test_client.post("/auth/login", json={"username": TEST_USER, "password": TEST_PASSWORD})
        assert login.status_code == 200
        yield test_client


def files(folder):
    return [path for path in folder.rglob("*") if path.is_file()]


@pytest.mark.parametrize("session_id", HOSTILE)
def test_an_upload_cannot_leave_the_workspace(client, folder, session_id):
    response = client.post("/jobs", data={"prompt": "hi", "session_id": session_id},
                           files={"file": ("evil.py", b"print(1)", "text/plain")})
    assert response.status_code == 422
    assert files(folder) == []
    assert not db.session_exists(session_id)


@pytest.mark.parametrize("session_id", HOSTILE + [""])
def test_a_hostile_id_has_no_folder(session_id):
    with pytest.raises(ValueError):
        workspace.session_folder(session_id)


def test_a_normal_upload_stays_in_the_chat_folder(client, folder):
    response = client.post("/jobs", data={"prompt": "hi", "session_id": "chat-1_a"},
                           files={"file": ("fine.py", b"print(1)", "text/plain")})
    assert response.status_code == 200
    assert files(folder) == [folder / "project" / "workspace" / "session_chat-1_a" / "fine.py"]


def test_deleting_an_account_ignores_hostile_ids_stored_earlier(folder, monkeypatch):
    precious = folder / "project" / "backend"
    precious.mkdir()
    (precious / "api.py").write_text("keep")
    (folder / "project" / "workspace" / "session_x").mkdir()
    monkeypatch.setattr(api.sharing, "delete_account", lambda name: {"session_ids": ["x/../../backend"]})
    api._delete_account_everywhere("nobody-with-this-name")
    assert (precious / "api.py").read_text() == "keep"


def test_signing_in_ignores_hostile_ids_stored_earlier(folder, monkeypatch):
    precious = folder / "project" / "backend"
    precious.mkdir()
    (precious / "api.py").write_text("keep")
    (folder / "project" / "workspace" / "session_x").mkdir()
    monkeypatch.setattr(db, "cleanup_expired_sessions", lambda *args: ["x/../../backend"])
    assert auth.authenticate(TEST_USER, TEST_PASSWORD)
    assert (precious / "api.py").read_text() == "keep"
