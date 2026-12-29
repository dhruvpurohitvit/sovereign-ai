"""The sandbox page's headers, and the block after a breach."""

import re

import pytest
from fastapi.testclient import TestClient

from backend import api, audit, routes_sandbox
from backend.contracts import AuditUnavailable
from conftest import TEST_PASSWORD, TEST_USER

SOURCE = routes_sandbox.PAGE.parents[1] / "public" / "sandbox.html"


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(routes_sandbox, "PAGE", SOURCE)  # the same file as in the build, which tests cannot expect
    monkeypatch.setattr(routes_sandbox, "_allows", type(routes_sandbox._allows)(routes_sandbox.deque))
    api.sharing.delete_account("sandbox_guest")
    with routes_sandbox._connect() as connection:
        connection.execute("DELETE FROM sandbox_blocks")


@pytest.fixture
def anonymous():
    return TestClient(api.app)


@pytest.fixture
def user():
    test_client = TestClient(api.app)
    assert test_client.post("/auth/login", json={"username": TEST_USER, "password": TEST_PASSWORD}).status_code == 200
    return test_client


@pytest.fixture
def log():
    start = max((entry["seq"] for entry in audit.entries()), default=0)
    return lambda: [(e["event"], e["actor"], e["outcome"], e["reason"], e["details"])
                    for e in audit.entries(after=start) if e["event"].startswith("sandbox.")]


def blocked(client):
    return client.get("/sandbox/state").json()["blocked"]


def test_only_the_sandbox_page_may_be_framed(anonymous):
    page = anonymous.get("/sandbox.html")
    policy = re.search(r'Content-Security-Policy" content="([^"]*)"', page.text)[1]
    assert policy.startswith("default-src 'none'; script-src 'sha256-")
    assert page.headers["content-security-policy"] == f"{policy}; frame-ancestors 'self'; sandbox allow-scripts"
    assert page.headers["x-frame-options"] == "SAMEORIGIN"
    assert page.headers["cache-control"] == "no-cache"
    assert page.headers["x-content-type-options"] == "nosniff"
    assert page.headers["referrer-policy"] == "no-referrer"
    for path in ("/", "/api/health", "/sandbox/state", "/index.html"):
        other = anonymous.get(path)
        assert other.headers["x-frame-options"] == "DENY" and "content-security-policy" not in other.headers, path


def test_a_missing_page_is_not_replaced_by_the_app(anonymous, monkeypatch, tmp_path):
    monkeypatch.setattr(routes_sandbox, "PAGE", tmp_path / "sandbox.html")
    assert anonymous.get("/sandbox.html").status_code == 404


def test_reports_need_a_sign_in(anonymous, log):
    assert anonymous.get("/sandbox/state").status_code == 401
    assert anonymous.post("/sandbox/violations", json={"reason": "timeout"}).status_code == 401
    assert anonymous.post("/sandbox/allow").status_code == 401
    assert log() == []


def test_a_breach_blocks_until_the_user_allows_again(user, log):
    assert blocked(user) == ""
    assert user.post("/sandbox/violations", json={"reason": "memory"}).json() == {"user": TEST_USER, "blocked": "memory"}
    assert blocked(user) == "memory"
    assert user.post("/sandbox/allow").json()["blocked"] == ""
    assert blocked(user) == ""
    assert log() == [("sandbox.breach", TEST_USER, "refused", "memory", {}), ("sandbox.allow", TEST_USER, "allowed", "memory", {})]


@pytest.mark.parametrize("body", [{}, {"reason": "print(1)"}, {"reason": ["memory"]}, {"reason": ""}])
def test_only_listed_reasons_are_accepted(user, log, body):
    assert user.post("/sandbox/violations", json=body).status_code == 422
    assert blocked(user) == "" and log() == []


def test_code_sent_along_is_not_stored(user, log):
    user.post("/sandbox/violations", json={"reason": "output", "code": "SECRET"})
    assert "SECRET" not in str(log()) and len(log()) == 1


def test_the_log_cannot_be_flooded(user, log, monkeypatch):
    monkeypatch.setattr(routes_sandbox, "MAX_ALLOWS_PER_HOUR", 2)
    for _ in range(5):
        for _ in range(5):
            assert user.post("/sandbox/violations", json={"reason": "timeout"}).status_code == 200
        user.post("/sandbox/allow")
    assert [event for event, *_ in log()] == ["sandbox.breach", "sandbox.allow"] * 2 + ["sandbox.breach"]
    assert user.post("/sandbox/allow").status_code == 429 and blocked(user) == "timeout"
    now = routes_sandbox.time.monotonic()
    monkeypatch.setattr(routes_sandbox.time, "monotonic", lambda: now + 3601)
    assert user.post("/sandbox/allow").status_code == 200 and blocked(user) == ""


def test_without_an_audit_log_it_stays_blocked(user, monkeypatch):
    def fail(*_args, **_fields):
        raise AuditUnavailable("full disk")

    monkeypatch.setattr(audit, "record", fail)
    assert user.post("/sandbox/violations", json={"reason": "violation"}).status_code == 503
    assert blocked(user) == "violation"
    assert user.post("/sandbox/allow").status_code == 503
    assert blocked(user) == "violation"


def test_a_guest_is_blocked_alone_and_the_block_ends_with_the_account(user):
    code = user.post("/admin/invites", json={"label": "x"}).json()["code"]
    guest = TestClient(api.app)
    joined = guest.post("/auth/join", json={
        "code": code, "username": "sandbox_guest", "name": "G", "password": "guest-pass-1", "accept_privacy": True})
    assert joined.status_code == 200, joined.text
    guest.post("/sandbox/violations", json={"reason": "timeout"})
    user.post("/sandbox/allow")
    assert blocked(guest) == "timeout" and blocked(user) == ""
    api.sharing.delete_account("sandbox_guest")
    assert routes_sandbox._state("sandbox_guest")["blocked"] == ""


def test_code_from_a_chat_with_web_text_does_not_run(user):
    from backend.db import db
    from backend.websearch import chat

    username = user.get("/sandbox/state").json()["user"]
    mine, other = db.create_session(user_id=username), db.create_session(user_id="somebody-else")
    assert user.get("/sandbox/state", params={"session_id": mine}).json()["refused"] == ""
    chat.save(mine, "search", "python loop", [])
    assert user.get("/sandbox/state", params={"session_id": mine}).json()["refused"] == chat.NOTE
    assert user.get("/sandbox/state", params={"session_id": other}).status_code == 404
