"""The owner's routes for retention, the audit log and backups."""

import json

import pytest
from fastapi.testclient import TestClient

from backend import api, audit, auth, backup, retention, routes_store
from backend.contracts import AuditUnavailable
from backend.db import db
from conftest import TEST_PASSWORD, TEST_USER

PASSPHRASE = "correct horse battery"
BASE = "/admin/store"


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(backup, "LOG_N", 10)  # quick keys
    monkeypatch.setattr(routes_store, "_folder", lambda: tmp_path / "backups")
    monkeypatch.setattr(backup, "_add_index", lambda out: None)  # tested in test_backup.py
    monkeypatch.setattr(retention, "_load_index", lambda: None)
    with TestClient(api.app) as test_client:
        login = test_client.post("/auth/login", json={"username": TEST_USER, "password": TEST_PASSWORD})
        assert login.json()["user"]["role"] == "owner"
        yield test_client
    retention.set_days(dict.fromkeys(retention.KINDS), actor="test")


ROUTES = [("GET", "/retention"), ("PATCH", "/retention"), ("POST", "/retention/purge"), ("GET", "/audit"),
          ("GET", "/backups"), ("POST", "/backups"), ("GET", "/backups/x.backup"), ("POST", "/backups/x.backup/unpack")]


@pytest.mark.parametrize("method, path", ROUTES)
def test_only_the_owner_gets_in(client, method, path):
    client.cookies.clear()
    assert client.request(method, BASE + path, json={}).status_code == 401
    for role in ("member", "guest"):
        db.ensure_user(f"store_{role}", role, "", auth.hash_password(TEST_PASSWORD))
        api.sharing.set_role(f"store_{role}", role)
        client.post("/auth/login", json={"username": f"store_{role}", "password": TEST_PASSWORD})
        assert client.request(method, BASE + path, json={}).status_code == 403


def test_the_table_of_roles_is_asked_as_well(client, monkeypatch):
    monkeypatch.setattr(routes_store, "role_allows", lambda role, action: False)
    for method, path in ROUTES:
        body = {"passphrase": PASSPHRASE} if method == "POST" and "backups" in path else {}
        assert client.request(method, BASE + path, json=body).status_code == 403


def test_retention(client):
    first = client.get(f"{BASE}/retention").json()
    assert first["days"] == dict.fromkeys(["chats", "uploads", "generated", "jobs"])
    assert not any(first["preview"].values())

    chat = db.create_session(user_id=TEST_USER)
    with db._writing() as connection:
        connection.execute("UPDATE sessions SET created_at = '2020-01-01T00:00:00' WHERE session_id = ?", (chat,))
    changed = client.patch(f"{BASE}/retention", json={"chats": 365}).json()
    assert changed["days"]["chats"] == 365 and changed["preview"]["chats"] == 1
    assert client.post(f"{BASE}/retention/purge").json()["deleted"]["chats"] == 1
    assert not db.session_exists(chat)
    assert audit.read(event="retention.purge", limit=10_000)[-1]["actor"] == TEST_USER


@pytest.mark.parametrize("days", [{"chats": 0}, {"chats": "7"}, {"chats": True}, {"audit": 7}, {"chats": 1.5}])
def test_unusable_days_are_refused(client, days):
    assert client.patch(f"{BASE}/retention", json=days).status_code == 422
    assert not any(retention.get_days().values())


def test_the_audit_log_as_a_file(client):
    answer = client.get(f"{BASE}/audit")
    assert "attachment" in answer.headers["content-disposition"]
    first, *lines = answer.text.splitlines()
    result = audit.verify()
    assert json.loads(first)["export"]["ok"] == result.ok and json.loads(first)["export"]["entries"] == len(lines)
    assert json.loads(lines[-1])["event"] == "audit.export"


def test_a_backup_is_made_downloaded_and_unpacked_beside_the_data(client, caplog):
    made = client.post(f"{BASE}/backups", json={"passphrase": PASSPHRASE}).json()
    listed = client.get(f"{BASE}/backups").json()["backups"]
    assert [(item["name"], item["bytes"]) for item in listed] == [(made["name"], made["bytes"])]
    assert len(client.get(f"{BASE}/backups/{made['name']}").content) == made["bytes"]

    assert client.post(f"{BASE}/backups/{made['name']}/unpack", json={"passphrase": "wrong"}).status_code == 422
    later = db.create_session(user_id=TEST_USER)
    answer = client.post(f"{BASE}/backups/{made['name']}/unpack", json={"passphrase": PASSPHRASE}).json()
    assert db.session_exists(later)  # the running server keeps its data
    assert answer["folder"] in answer["command"]
    audit_text = json.dumps(audit.read(limit=10_000))
    for text in (json.dumps(answer), audit_text, caplog.text):
        assert PASSPHRASE not in text

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(audit, "LOCK_SECONDS", 0.2)
        with pytest.raises(backup.BackupError, match="still running"):
            backup.activate(answer["folder"])


def test_what_the_backup_routes_refuse(client, tmp_path):
    short = client.post(f"{BASE}/backups", json={"passphrase": "short"})
    assert short.status_code == 422 and "12 characters" in short.json()["detail"]
    (tmp_path / "secret.txt").write_text("x")
    for name in ("missing.backup", "..%2Fsecret.txt", "..%5Csecret.backup", ".backup"):
        answer = client.get(f"{BASE}/backups/{name}")  # an encoded slash is no backup route: the web app answers
        assert answer.status_code == 404 or "<html" in answer.text.lower()


def test_nothing_happens_without_the_audit_log(client, monkeypatch, tmp_path):
    def refuse(*_, **__):
        raise AuditUnavailable("disk full")

    monkeypatch.setattr(audit, "record", refuse)
    assert client.post(f"{BASE}/backups", json={"passphrase": PASSPHRASE}).status_code == 503
    assert client.get(f"{BASE}/audit").status_code == 503
    assert client.patch(f"{BASE}/retention", json={"chats": 3}).status_code == 503
    assert not list((tmp_path / "backups").iterdir()) and not any(retention.get_days().values())
    monkeypatch.undo()
