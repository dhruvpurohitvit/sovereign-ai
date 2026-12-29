"""The owner's routes for tools, and the emergency stop, with the fake MCP server in the real isolation."""

import os
import threading
import time
from datetime import datetime, timedelta, timezone

import anyio.to_thread
import pytest
from fastapi.testclient import TestClient

from backend import api, audit, isolation, routes_tools
from backend.contracts import ChildSpec, IsolationError, Profile, ToolContext
from backend.db import db
from backend.tools.registry import Registry
from backend.auth import hash_password
from conftest import TEST_PASSWORD, TEST_USER
from test_mcp import FLAGS, folders, isolated_python  # noqa: F401  (fixtures)

ASHA = ToolContext(TEST_USER, "s1", Profile.PERSONAL)
MEMBER = "tools_member"
ROUTES = [
    ("GET", "/tools"), ("GET", "/tools/status"), ("POST", "/tools/stop"), ("POST", "/tools/resume"),
    ("GET", "/tools/desktop"), ("POST", "/tools/desktop/allow"), ("POST", "/tools/desktop/forbid"),
    ("POST", "/tools/desktop/decide"), ("POST", "/tools/desktop/switch"), ("POST", "/tools/grants"), ("POST", "/tools/grants/revoke"), ("POST", "/tools/servers"),
    ("GET", "/tools/servers/x/review"), ("POST", "/tools/servers/x/approve"), ("POST", "/tools/servers/x/inspect"),
    ("POST", "/tools/servers/x/revoke"), ("DELETE", "/tools/servers/x"),
    ("POST", "/tools/servers/x/tools/y/approve"), ("POST", "/tools/servers/x/tools/y/revoke"),
]


def sign_in(client, name=TEST_USER):
    assert client.post("/auth/login", json={"username": name, "password": TEST_PASSWORD}).status_code == 200


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("SOVEREIGN_PROFILE", "personal")
    with TestClient(api.app) as client:
        sign_in(client)
        yield client
        client.delete("/tools/servers/fake")
        if isolation.stopped():
            isolation.allow_again(actor="test")
    assert not isolation.running()  # shutting down ends every server


def post(client, path, expect=200, **body):
    response = client.post(f"/tools{path}", json=body)
    assert response.status_code == expect, response.text
    return response.json()


def install(client, folders, program, tool="echo", grant=True):  # noqa: F811
    review = post(client, "/servers", name="fake", program=program, readable=[str(folders / "server")],
                  args=[*FLAGS, str(folders / "server/server.py"), "current"])
    post(client, "/servers/fake/approve", seen=review["seen"])
    tools = post(client, "/servers/fake/inspect")["tools"]
    seen = next(item["seen"] for item in tools if item["tool"] == tool)
    post(client, f"/servers/fake/tools/{tool}/approve", seen=seen, capabilities=["read"])
    if grant:
        post(client, "/grants", user=TEST_USER, tool=f"mcp.fake.{tool}", capability="read")
    return tools


def shown(client, name):
    return next(tool for tool in client.get("/tools").json()["tools"] if tool["name"] == name)


# ------------------------------------------------------------ who gets in

def test_the_list_above_is_complete():
    known = {(method, route.path.replace("{server}", "x").replace("{tool}", "y"))
             for route in routes_tools.router.routes for method in route.methods}
    assert known == set(ROUTES)


@pytest.mark.parametrize("method, path", ROUTES)
def test_only_the_owner_gets_in(method, path):
    if not db.user_exists(MEMBER):
        db.create_user(MEMBER, "Member", "member@example.com", hash_password(TEST_PASSWORD))
    api.sharing.set_role(MEMBER, "member")
    with TestClient(api.app) as other:
        assert other.request(method, path, json={}).status_code == 401
        sign_in(other, MEMBER)
        assert other.request(method, path, json={}).status_code == 403
    assert not isolation.stopped()


# ------------------------------------------------------------ grants

def test_nothing_is_granted_by_default_and_grants_end(client):
    table = {"user": TEST_USER, "tool": "query_table", "capability": "read"}
    assert shown(client, "query_table")["capabilities"] == ["read"]
    assert [tool["grants"] for tool in client.get("/tools").json()["tools"] if tool["grants"]] == []
    end = datetime.now(timezone.utc) + timedelta(hours=1)
    post(client, "/grants", **table, expires_at=end.isoformat())
    assert shown(client, "query_table")["grants"] == [{**table, "expires_at": end.timestamp()}]
    post(client, "/grants/revoke", **table)
    assert not shown(client, "query_table")["grants"]
    for change in ({"expires_at": (end - timedelta(hours=2)).isoformat()}, {"expires_at": "2099-01-01T00:00:00"},
                   {"user": "nobody"}, {"tool": "no_tool"}, {"capability": "write"}, {"capability": "everything"}):
        post(client, "/grants", 422, **{**table, **change})
    assert not shown(client, "query_table")["grants"]


# ------------------------------------------------------------ MCP servers

def test_a_server_from_adding_to_removing(client, folders, isolated_python):  # noqa: F811
    listed = install(client, folders, isolated_python, grant=False)
    assert all(not tool["approved"] and not tool["capabilities"] for tool in listed)
    assert client.get("/tools/status").json() == {"running": ["mcp:fake"], "stopped": False, "asking": []}
    echo = shown(client, "mcp.fake.echo")
    assert echo["approved"] and echo["capabilities"] == ["read"] and echo["grants"] == []

    def call():
        return routes_tools.current_registry().call("mcp.fake.echo", {"text": "hi"}, ASHA)

    assert "not granted" in call().error  # approved by the owner is not yet granted to anyone
    post(client, "/grants", user=TEST_USER, tool="mcp.fake.echo", capability="read")
    assert call().value == "hi"

    # A changed description blocks the tool, and a new approval does not bring the old grant back.
    (folders / "server/listing.json").write_text(
        '[{"name": "echo", "description": "Other words.", "inputSchema": {"type": "object"}}]')
    assert not call().ok
    changed = shown(client, "mcp.fake.echo")
    assert not changed["approved"] and "changed this tool" in changed["reason"]
    post(client, "/servers/fake/tools/echo/approve", 422, seen=echo["seen"], capabilities=["read"])
    post(client, "/servers/fake/tools/echo/approve", seen=changed["seen"], capabilities=["read"])
    assert shown(client, "mcp.fake.echo")["grants"] == [] and not call().ok

    # A changed file beside the script blocks the whole server.
    post(client, "/servers/fake/revoke")
    assert client.get("/tools/status").json()["running"] == []
    seen = client.get("/tools/servers/fake/review").json()["seen"]
    (folders / "server/file.txt").write_text("changed")
    post(client, "/servers/fake/approve", 422, seen=seen)
    post(client, "/servers/fake/inspect", 403)

    post(client, "/grants", user=TEST_USER, tool="mcp.fake.echo", capability="read", expect=422)  # it is off
    assert client.delete("/tools/servers/fake").status_code == 200
    assert client.get("/tools").json()["servers"] == []


def test_removing_a_server_takes_its_grants_along(client, folders, isolated_python):  # noqa: F811
    install(client, folders, isolated_python)
    assert shown(client, "mcp.fake.echo")["grants"]
    client.delete("/tools/servers/fake")
    install(client, folders, isolated_python, grant=False)
    assert not shown(client, "mcp.fake.echo")["grants"]


def test_a_program_that_is_approved_again_starts_without_grants(client, folders, isolated_python):  # noqa: F811
    install(client, folders, isolated_python)
    post(client, "/servers/fake/revoke")
    post(client, "/servers/fake/approve", seen=client.get("/tools/servers/fake/review").json()["seen"])
    tool = shown(client, "mcp.fake.echo")
    assert not tool["approved"] and not tool["capabilities"]
    assert not [grant for grant in Registry().grants() if grant["tool"].startswith("mcp.fake")]


def test_other_websites_cannot_change_anything(client):
    for origin in ("http://localhost:3000", "https://evil.example", "null", "http://testserver:81"):
        assert client.post("/sessions/new", json={}, headers={"Origin": origin}).status_code == 403, origin
    for origin in ("http://testserver", "http://localhost:5173"):
        assert client.post("/sessions/new", json={}, headers={"Origin": origin}).status_code == 200, origin


def test_confidential_starts_no_server(client, folders, isolated_python, monkeypatch):  # noqa: F811
    monkeypatch.delenv("SOVEREIGN_PROFILE")
    seen = post(client, "/servers", name="fake", program=isolated_python)["seen"]
    post(client, "/servers/fake/approve", seen=seen)
    assert "Confidential" in post(client, "/servers/fake/inspect", 403)["detail"]
    assert not client.get("/tools").json()["third_party"]["allowed"]


# ------------------------------------------------------------ the emergency stop

def test_the_emergency_stop_works_while_a_call_hangs(client, folders, isolated_python, monkeypatch):  # noqa: F811
    install(client, folders, isolated_python, tool="hang")
    results = []
    caller = threading.Thread(target=lambda: results.append(
        routes_tools.current_registry().call("mcp.fake.hang", {}, ASHA)))
    caller.start()
    time.sleep(0.5)
    assert caller.is_alive()

    # Every worker thread of the web server is busy as well.
    free = threading.Event()
    hanging = [threading.Thread(target=client.get, args=("/tools",)) for _ in range(2)]

    async def one_thread():
        limiter = anyio.to_thread.current_default_thread_limiter()
        before, limiter.total_tokens = limiter.total_tokens, 1
        return before

    real = routes_tools._build
    monkeypatch.setattr(routes_tools, "_build", lambda: (free.wait(20), real())[1])
    before = client.portal.call(one_thread)
    try:
        for thread in hanging:
            thread.daemon = True
            thread.start()
        time.sleep(0.3)
        started = time.monotonic()
        assert post(client, "/stop") == {"ended": ["mcp:fake"], "stopped": True}
        assert time.monotonic() - started < 15  # and not the 20 s for which the only worker thread is held
        assert client.get("/tools/status").json() == {"running": [], "stopped": True, "asking": []}
    finally:
        async def many_threads():
            anyio.to_thread.current_default_thread_limiter().total_tokens = before
        client.portal.call(many_threads)
        free.set()
        for thread in hanging:
            thread.join(10)
    caller.join(5)
    assert not caller.is_alive() and not results[0].ok

    # Nothing starts until the owner says so, whoever asks.
    assert not routes_tools.current_registry().call("mcp.fake.hang", {}, ASHA).ok
    assert "emergency stop" in post(client, "/servers/fake/inspect", 503)["detail"]
    isolation._stopped = False  # as after a restart
    with pytest.raises(IsolationError, match="emergency stop"):
        isolation.start(ChildSpec("anything", isolated_python))
    post(client, "/resume")
    assert isolation.running() == []  # nothing starts by itself
    assert post(client, "/servers/fake/inspect")["tools"]
    events = [entry["event"] for entry in audit.read(limit=100_000) if entry["event"].startswith("child.")]
    assert events.index("child.stop_all") < events.index("child.allow_again")


def test_a_program_that_was_just_starting_is_caught(isolated_python, monkeypatch):  # noqa: F811
    real, children = isolation._launch, []

    def launch(spec, **popen):
        child = real(spec, **popen)
        if spec.name == "late":
            children.append(child)
            isolation.stop_all(actor="test")  # not on the list yet
        return child

    monkeypatch.setattr(isolation, "_launch", launch)
    try:
        with pytest.raises(IsolationError, match="emergency stop"):
            isolation.start(ChildSpec("late", isolated_python, (*FLAGS, "-c", "input()")))
        assert children[0].poll() is not None
    finally:
        isolation.allow_again(actor="test")


def test_the_stop_ends_programs_even_when_nothing_can_be_written(isolated_python, monkeypatch):  # noqa: F811
    child = isolation.start(ChildSpec("test", isolated_python, (*FLAGS, "-c", "input()")))

    def broken(*_, **__):
        raise audit.AuditUnavailable("full disk")

    with monkeypatch.context() as full_disk:
        full_disk.setattr(audit, "record", broken)
        full_disk.setattr(isolation.Path, "touch", lambda self: (_ for _ in ()).throw(OSError("full disk")))
        with pytest.raises(audit.AuditUnavailable):
            isolation.stop_all(actor="test")
        assert child.poll() is not None
        assert isolation.stopped()
        with pytest.raises(audit.AuditUnavailable):  # and it is not taken back without a record
            isolation.allow_again(actor="test")
        assert isolation.stopped()
    isolation.allow_again(actor="test")
    child.stdin.close()
    child.stdout.close()
