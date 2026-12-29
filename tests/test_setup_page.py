"""The owner's Set-up page: the routes, and where code runs. Moving the data itself is tested in test_move.py."""

import subprocess
import types

import pytest
from fastapi.testclient import TestClient

from backend import api, audit, auth, code_runner, egress, move, store
from backend.agent.execution import IN_BROWSER, IN_DOCKER, Execution
from backend.contracts import AuditUnavailable
from backend.db import db
from backend.tools import docker_sandbox
from conftest import TEST_PASSWORD, TEST_USER

BASE = "/admin/setup"
DEFAULTS = {"run_code": "docker", "docker_languages": ["python", "javascript", "java", "c"], "start_docker": False}


@pytest.fixture
def docker(monkeypatch):
    """A stand-in for Docker: `state` says what is there, `commands` what it was asked."""
    fake = types.SimpleNamespace(running=True, images=set(), commands=[], opened=[])

    def run(command, **_):
        fake.commands.append(command)
        reference = command[-1]
        if command[1] == "pull":
            fake.images.add(reference)
        # Docker lists what was pulled by its digest without the tag.
        shown = "\n".join(one.split(":")[0] + ":<none>@" + one.split("@")[1] for one in fake.images)
        listed = shown.encode() if command[1:3] == ["image", "ls"] else b""
        return subprocess.CompletedProcess(command, 0 if fake.running else 1, listed, b"")

    def open_docker(command):
        fake.opened.append(command)
        fake.running = True

    monkeypatch.setattr(egress, "run", run)
    monkeypatch.setattr(egress, "open_docker", open_docker)
    monkeypatch.setattr(code_runner, "_app", lambda: ["docker-app"])
    monkeypatch.setattr(code_runner, "_downloads", {})
    monkeypatch.setattr(code_runner.time, "sleep", lambda _: None)
    api.sharing.update_settings(**DEFAULTS)
    yield fake
    api.sharing.update_settings(**DEFAULTS)


@pytest.fixture
def client(docker):
    with TestClient(api.app, client=("127.0.0.1", 50000)) as test_client:
        test_client.post("/auth/login", json={"username": TEST_USER, "password": TEST_PASSWORD})
        yield test_client


ROUTES = [("GET", ""), ("POST", "/database/postgresql"), ("POST", "/database/sqlite"), ("DELETE", "/database/old-copy"),
          ("POST", "/code"), ("POST", "/languages/python"), ("POST", "/voice")]


@pytest.mark.parametrize("method, path", ROUTES)
def test_only_the_owner_gets_in(client, method, path):
    client.cookies.clear()
    assert client.request(method, BASE + path, json={}).status_code == 401
    db.ensure_user("setup_member", "m", "", auth.hash_password(TEST_PASSWORD))
    api.sharing.set_role("setup_member", "member")
    client.post("/auth/login", json={"username": "setup_member", "password": TEST_PASSWORD})
    assert client.request(method, BASE + path, json={}).status_code == 403


# ---------------------------------------------------------------- database

@pytest.mark.parametrize("address, headers", [
    ("192.168.1.20", {}), ("127.0.0.1", {"X-Forwarded-For": "203.0.113.7"}), ("testclient", {})])
def test_the_database_is_changed_only_from_this_computer(client, monkeypatch, address, headers):
    monkeypatch.setattr(move, "make_database", lambda *_, **__: pytest.fail("reached"))
    monkeypatch.setattr(move, "to_sqlite", lambda **_: pytest.fail("reached"))
    monkeypatch.setattr(move, "delete_old_copy", lambda **_: pytest.fail("reached"))
    away = TestClient(api.app, client=(address, 50000), headers=headers, cookies=client.cookies)
    assert away.get(BASE).json()["here"] is False
    for method, path in ROUTES[1:4]:
        assert away.request(method, BASE + path, json={"password": "x"}).status_code == 403


@pytest.mark.parametrize("body, words", [
    ({}, "Paste a server link"), ({"link": "postgresql://u:secret-1@db.example.com/x"}, "on this computer"),
    ({"link": "secret-1"}, "looks like"), ({"link": "postgresql://u:secret-1@127.0.0.1:1/x"}, "does not answer")])
def test_what_cannot_be_connected_says_why_and_never_repeats_the_password(client, body, words):
    if store.postgres:
        pytest.skip("in use already")
    answer = client.post(f"{BASE}/database/postgresql", json=body)
    assert answer.status_code == 422 and words in answer.json()["detail"] and "secret-1" not in answer.text
    assert store.postgres is None


def test_the_password_goes_to_postgresql_and_nowhere_else(client, monkeypatch):
    asked = []
    link = store.Link("localhost", 5432, "s", "made-up", "s")
    monkeypatch.setattr(move, "make_database", lambda *given, **more: asked.append((given, more)) or link)
    monkeypatch.setattr(move, "to_postgres", lambda chosen, actor: asked.append((chosen, actor)) or {"users": 2})
    answer = client.post(f"{BASE}/database/postgresql", json={"password": "admin-secret"})
    assert answer.json() == {"rows": 2}
    assert asked == [(("admin-secret",), {"port": 5432, "admin": "postgres"}), (link, TEST_USER)]
    assert "admin-secret" not in str(list(audit.entries()))


def test_nothing_moves_while_an_answer_is_written(client, monkeypatch):
    monkeypatch.setattr(api.jobs, "overview", lambda: {"running": [{}], "waiting": []})
    monkeypatch.setattr(move, "to_sqlite", lambda **_: pytest.fail("moved"))
    assert client.post(f"{BASE}/database/sqlite").status_code == 409


# --------------------------------------------------------------------- code

def test_one_press_opens_docker_and_lets_it_open_again(client, docker):
    docker.running = False
    assert client.get(BASE).json()["code"]["docker"] == "stopped"
    assert client.post(f"{BASE}/code", json={"run_code": "docker"}).json() == {"problem": ""}
    assert docker.opened == [["docker-app"]]
    code = client.get(BASE).json()["code"]
    assert (code["docker"], code["start_docker"], code["run_code"]) == ("running", True, "docker")


def test_only_the_chosen_language_is_downloaded_and_only_the_pinned_image(client, docker):
    for language in ("javascript", "java", "c"):
        client.post(f"{BASE}/languages/{language}", json={"on": False})
    assert not any(command[1] == "pull" for command in docker.commands)
    client.post(f"{BASE}/languages/python", json={"on": True})
    for thread in code_runner.threading.enumerate():
        if thread.name == "docker-python":
            thread.join(5)
    pulled = [command[-1] for command in docker.commands if command[1] == "pull"]
    assert pulled == [docker_sandbox.image_reference("python")]
    shown = {one["id"]: (one["on"], one["ready"]) for one in client.get(BASE).json()["code"]["languages"]}
    assert shown == {"python": (True, True), "javascript": (False, False), "java": (False, False), "c": (False, False)}
    assert audit.read(event="docker.download", limit=1)[-1]["target"] == pulled[0]
    assert client.post(f"{BASE}/languages/ruby", json={"on": True}).status_code == 422


def test_what_is_switched_off_does_not_run(docker):
    api.sharing.update_settings(docker_languages=["python"])
    for language in ("java", "cpp", "javascript"):
        result = docker_sandbox.execute_code("x", language)
        assert not result["success"] and "switched off" in result["stderr"]
    api.sharing.update_settings(run_code="browser")
    assert "in the browser" in docker_sandbox.execute_code("print(1)")["stderr"]
    assert docker.commands == [] and docker.opened == []


def test_docker_is_opened_for_code_only_after_the_owner_agreed(docker, monkeypatch):
    monkeypatch.setattr(docker_sandbox, "_run_container", lambda *_: (0, "3\n", "", False))
    docker.running = False
    assert "not available" in docker_sandbox.execute_code("print(3)")["stderr"] and docker.opened == []
    api.sharing.update_settings(start_docker=True)
    result = docker_sandbox.execute_code("print(3)")
    assert result["stdout"] == "3\n" and docker.opened == [["docker-app"]]


def test_every_run_is_written_down_first(docker, monkeypatch):
    monkeypatch.setattr(docker_sandbox, "_run_container", lambda *_: (0, "3\n", "", False))
    for _ in range(2):  # earlier runs, which must not be taken for the last one
        code_runner.record_run("earlier", "c")
    docker_sandbox.execute_code("print('my secret')")
    entry = audit.read(event="sandbox.run", limit=10_000)[-1]
    assert entry["details"] == {"language": "python"} and "my secret" not in str(entry)
    assert [run["language"] for run in code_runner.recent_runs(2)] == ["python", "c"]

    def refuse(*_, **__):
        raise AuditUnavailable("full")

    monkeypatch.setattr(audit, "record", refuse)
    monkeypatch.setattr(docker_sandbox, "_run_container", lambda *_: pytest.fail("ran without an entry"))
    assert not docker_sandbox.execute_code("print(3)")["success"]


def test_the_answer_says_where_the_code_ran(docker):
    execution = Execution()
    execution.is_execution_request = lambda prompt: True
    execution.detect_artifact_intent = lambda prompt: False
    state = {"prompt": "run it", "generated_code": "print(1)", "session_id": "none", "detected_language": "python",
             "tool_result": {"stdout": "1", "sandbox": "docker"}}
    assert execution.should_execute_code(state) == "execute"
    assert IN_DOCKER in execution.success_node(state)["final_output"]
    api.sharing.update_settings(run_code="browser")
    assert execution.should_execute_code(state) == "skip"
    assert IN_BROWSER in execution.no_execution_node(state)["final_output"]
