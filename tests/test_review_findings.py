"""One test for each fault that the reviewers of 29 December 2026 found."""

import sqlite3
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from backend import api, audit, auth, backup, desktop, desktop_agent, desktop_windows, egress, isolation, proof, retention
from backend.contracts import PolicyDenied
from backend.db import db
from backend.jobs import JobCancelled, JobQueue
from backend.tools import docker_sandbox
from test_chat_agents import MEMBER, OWNER, new_chat, world  # noqa: F401

PASSWORD = "test-password-123"  # of the invented users in test_chat_agents


@pytest.fixture
def queue(tmp_path):
    made = []

    def make(handler, **options):
        made.append(JobQueue(str(tmp_path / "jobs.db"), handler, **options))
        return made[-1]

    yield make
    for one in made:
        one.stop()


def test_a_busy_database_does_not_end_the_worker(queue):
    failures = [sqlite3.OperationalError("database is locked")]

    def gate():
        if failures:
            raise failures.pop()

    jobs = queue(lambda job, emit: {"ok": True}, gate=gate)
    jobs.start()
    job = jobs.submit("anna", "s", "x", {})
    assert jobs.wait(job["job_id"], "anna", timeout=15)["status"] == "done" and not failures


def test_a_cancel_before_the_handler_said_how_is_not_lost(queue):
    started, go = threading.Event(), threading.Event()

    def handler(job, emit):
        started.set()
        go.wait(10)
        stopped = threading.Event()
        job["on_cancel"](stopped.set)
        if stopped.is_set():
            raise JobCancelled
        return {}

    jobs = queue(handler)
    jobs.start()
    job = jobs.submit("anna", "s", "x", {})["job_id"]
    assert started.wait(10)
    jobs.cancel(job, "bert")  # somebody else's wish does not count
    jobs.cancel(job, "anna")
    go.set()
    assert jobs.wait(job, "anna", timeout=15)["status"] == "cancelled"


def test_the_emergency_stop_ends_a_container(monkeypatch):
    removed, stopped = [], []
    monkeypatch.setattr(isolation, "stopped", lambda: bool(stopped))
    monkeypatch.setattr(docker_sandbox, "is_docker_available", lambda: True)
    monkeypatch.setattr(docker_sandbox, "_remove", lambda name, attempts=1: removed.append(name))

    def run(command, **_):
        stopped.append(True)
        end = time.monotonic() + 5
        while not removed and time.monotonic() < end:
            time.sleep(0.05)
        return SimpleNamespace(returncode=137)

    monkeypatch.setattr(docker_sandbox.egress, "run", run)
    result = docker_sandbox.execute_code("print(1)")
    assert removed and not result["success"] and "emergency stop" in result["stderr"]
    assert "emergency stop is on" in docker_sandbox.execute_code("print(1)")["stderr"]  # and no new one starts


def test_a_password_change_signs_out_the_other_devices(world):  # noqa: F811
    here, other = world.clients[MEMBER], auth.create_session(MEMBER)
    body = {"current_password": PASSWORD, "new_password": "Another-horse-2"}
    assert here.post("/users/me/password", json=body).status_code == 200
    assert db.get_auth_session(auth.token_hash(other)) is None and here.get("/auth/me").status_code == 200
    db.update_user_password(MEMBER, auth.hash_password(PASSWORD))  # other tests sign in with it


def test_projects_do_not_pass_to_the_next_holder_of_a_name(world):  # noqa: F811
    db.create_user("leaving", "L", "l@example.test", "x")
    db.create_project("Secret plan", "x", "leaving")
    api.sharing.delete_account("leaving")
    assert db.get_projects("leaving") == []


def test_an_expired_chat_leaves_the_search_too(world, monkeypatch):  # noqa: F811
    session_id, forgotten = new_chat(world, OWNER), []
    folder = auth.session_folder(session_id)
    auth.os.makedirs(folder, exist_ok=True)
    open(auth.os.path.join(folder, "note.txt"), "w").close()
    monkeypatch.setattr(retention, "_forget_document", lambda path, owner: forgotten.append((path, owner)))
    with db.get_connection() as connection:
        connection.execute("UPDATE sessions SET created_at = '2020-01-01' WHERE session_id = ?", (session_id,))
    assert auth.authenticate(OWNER, PASSWORD)
    assert (auth.os.path.join(folder, "note.txt"), OWNER) in forgotten


@pytest.mark.parametrize(("host", "local"), [
    ("127.0.0.1", True), ("192.168.1.4", True), ("::1", True), ("fe80::1%eth0", True), ("fe80::1%12", True),
    ("127.0.0.1%.secret.example.com", False), ("fe80::1%.example.com", False),
    ("2001:0:4136:e378::1", False), ("240.0.0.1", False), ("198.18.0.1", False), ("8.8.8.8", False)])
def test_what_counts_as_this_network(host, local):
    assert egress.is_local_ip(host) is local


@pytest.mark.parametrize("command", ["\\\\data.example.com\\s\\x.exe", "//data.example.com/s/x.exe", "\\\\.\\pipe\\x",
                                     "\\/data.example.com/x"])
def test_the_coding_agent_cannot_call_another_computer(monkeypatch, command):
    from backend import coder

    touched = []
    monkeypatch.setattr(coder.os.path, "isfile", lambda path: touched.append(path))
    session = SimpleNamespace(repository=SimpleNamespace(root=None, folder=None))
    commands = next(one for one in vars(coder).values() if hasattr(one, "_run_command"))
    with pytest.raises(PolicyDenied, match="another computer"):
        commands._run_command(session, {"command": command})
    assert touched == []


def test_a_lost_end_of_the_log_stays_visible():
    for number in range(4):
        audit.record("x", actor="t", outcome="info", target=str(number))
    lines = audit.path().read_bytes().splitlines(keepends=True)
    audit.path().write_bytes(b"".join(lines[:-2]))
    audit.path().with_name("audit.head").unlink()
    audit.record("x", actor="t", outcome="info")
    assert audit.verify().ok and proof._audit_chain()[:2] == ("UNSURE", False)


def test_the_proof_page_opens_when_the_log_was_changed(monkeypatch):
    broken = [{"event": "egress.blocked", "target": None}, {"event": "child.start"}, {}]
    monkeypatch.setattr(audit, "entries", lambda *_, **__: iter(broken))
    assert proof._history()["counts"]["blocked"] == 0


def test_no_server_on_a_half_finished_restore(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, "_data_folder", lambda: tmp_path)
    monkeypatch.setattr(backup, "server_lock", lambda: tmp_path / "server.lock")
    (tmp_path / backup.UNFINISHED).write_text("restore-1")
    with pytest.raises(backup.BackupError, match="Activate restore-1 again"), backup.server_running():
        pass
    (tmp_path / backup.UNFINISHED).unlink()
    with backup.server_running():
        pass


@pytest.mark.parametrize("program", ["librewolf", "python3.12", "warp", "Code - Insiders", "NordVPN", "SomeFirewall"])
def test_more_programs_that_are_never_allowed(program):
    assert desktop._never(f"C:\\Apps\\{program}.exe")


def test_what_is_not_harmless():
    def one(name, kind="button"):
        return SimpleNamespace(name=name, kind=kind)

    spotify, other = "C:\\Spotify.exe", "C:\\Other.exe"
    assert not desktop._harmless(other, one("Research notes", "text box"), "x")
    assert desktop._harmless(other, one("Search notes", "text box"), "x")
    assert desktop._harmless(spotify, one("Play Yellow"), None) and not desktop._harmless(other, one("Play and delete"), None)
    for name in ("Power off", "Shut-down", "Restart computer"):
        assert desktop._FORBIDDEN.search(name)
    assert not desktop._FORBIDDEN.search("Restart song")


def test_only_the_named_app_and_only_the_right_song():
    assert desktop_agent._meant("What is playing in Spotify?", ["Spotify", "WhatsApp"]) == ["Spotify"]
    assert desktop_agent._meant("use the calculator", ["CalculatorApp", "Spotify"]) == ["CalculatorApp"]
    controls = [{"id": 0, "name": "Play Love"}, {"id": 1, "name": "Play Yellow"}]
    assert desktop_agent._named(controls, "Play Love Story") is None
    assert desktop_agent._named(controls, "Play Yellow by Coldplay") == 1


@pytest.mark.parametrize(("kind", "saw", "now", "text", "works"), [
    ("text box", "old", "edited meanwhile", "new", False), ("text box", "old", "old", "new", True),
    ("text box", "", "Body", "new", True),  # some apps give the name as the text
    ("link", "https://a.example/", "https://b.example/", None, False), ("link", "https://a.example/", "https://a.example/", None, True),
    ("check box", "on", "off", None, True)])
def test_what_the_user_saw_is_checked_again(monkeypatch, kind, saw, now, text, works):
    pytest.importorskip("comtypes")
    number = next(key for key, value in desktop_windows.KINDS.items() if value == kind)
    names = SimpleNamespace(UIA_ValueValuePropertyId=1, UIA_ValuePatternId=2, IUIAutomationValuePattern=0, UIA_InvokePatternId=3,
                            IUIAutomationInvokePattern=0)
    monkeypatch.setattr(desktop_windows, "_client", lambda: (None, names))
    done = []
    found = SimpleNamespace(QueryInterface=lambda _: SimpleNamespace(SetValue=done.append, Invoke=lambda: done.append(None)))
    element = SimpleNamespace(CurrentProcessId=7, CurrentName="Body", CurrentControlType=number, CurrentIsEnabled=True,
                              CurrentIsPassword=False, GetCurrentPropertyValue=lambda _: now, GetCurrentPattern=lambda _: found)
    control = desktop_windows.Control(kind, "Body", saw, "w", True, True, 7, element)
    if works:
        assert desktop_windows._operate(control, text) and done == [text]
    else:
        with pytest.raises(desktop_windows.Gone):
            desktop_windows._operate(control, text)
        assert done == []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_desktop_control_works_when_another_thread_loaded_comtypes_first():
    code = "import comtypes; from backend import desktop_windows as d; assert d._in_thread(d._client)"
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)
