"""
Every known way around the outbound firewall, one test each (docs/THREAT_MODEL.md, threats 1 and 2).

A refused call never reaches the network, so these run offline. The API tests at the end need the
whole app; everything above them needs only the standard library.
"""

import asyncio
import json
import os
import socket
import subprocess
import sys
import threading
import time

import pytest

from backend import egress

PUBLIC = "8.8.8.8"


@pytest.fixture
def firewall(tmp_path, monkeypatch):
    monkeypatch.setenv("SOVEREIGN_DB_PATH", str(tmp_path / "test.db"))
    assert egress.install()
    yield tmp_path / "egress.jsonl"
    egress.uninstall()


def entries(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def assert_refused(path, target):
    assert [e["target"] for e in entries(path) if e["action"] == "blocked"] == [target]


# ------------------------------------------------------- the server process

def test_asyncio_tcp_is_refused(firewall):
    async def go():
        await asyncio.wait_for(asyncio.open_connection(PUBLIC, 443), 5)

    with pytest.raises(egress.OutboundBlocked):
        asyncio.run(go())
    assert_refused(firewall, f"{PUBLIC}:443")


@pytest.mark.parametrize("connected", [True, False])
def test_asyncio_udp_is_refused(firewall, connected):
    async def go():
        loop = asyncio.get_running_loop()
        failed = loop.create_future()

        class Protocol(asyncio.DatagramProtocol):
            def error_received(self, error):
                failed.done() or failed.set_exception(error)

        remote = {"remote_addr": (PUBLIC, 53)} if connected else {"local_addr": ("0.0.0.0", 0)}
        transport, _ = await loop.create_datagram_endpoint(Protocol, **remote)
        try:
            transport.sendto(b"secret", (PUBLIC, 53))
            await asyncio.wait_for(failed, 5)
        finally:
            transport.close()

    with pytest.raises(egress.OutboundBlocked):
        asyncio.run(go())
    assert_refused(firewall, f"{PUBLIC}:53")


def test_asyncio_still_reaches_this_computer(firewall):
    async def go():
        server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
        reader, writer = await asyncio.open_connection(*server.sockets[0].getsockname())
        assert await reader.read() == b""
        writer.close()
        server.close()

    asyncio.run(go())
    assert not entries(firewall)


@pytest.mark.parametrize("send", ["sendto", "sendto_flags", "sendmsg", "connect", "connect_ex", "c_socket"])
def test_plain_sockets_are_refused(firewall, send):
    import _socket

    kind = _socket.socket if send == "c_socket" else socket.socket  # the C class under socket.socket
    sock = kind(socket.AF_INET, socket.SOCK_DGRAM)
    if send == "sendmsg" and not hasattr(sock, "sendmsg"):
        pytest.skip("not on Windows")
    call = {
        "sendto": lambda: sock.sendto(b"x", (PUBLIC, 53)),
        "sendto_flags": lambda: sock.sendto(b"x", 0, (PUBLIC, 53)),
        "sendmsg": lambda: sock.sendmsg([b"x"], [], 0, (PUBLIC, 53)),
        "connect": lambda: sock.connect((PUBLIC, 53)),
        "connect_ex": lambda: sock.connect_ex((PUBLIC, 53)),
        "c_socket": lambda: sock.connect((PUBLIC, 53)),
    }[send]
    try:
        with pytest.raises(egress.OutboundBlocked):
            call()
    finally:
        sock.close()
    assert_refused(firewall, f"{PUBLIC}:53")


def test_local_udp_still_works(firewall):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as inbox, \
            socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as out:
        inbox.bind(("127.0.0.1", 0))
        inbox.settimeout(5)
        out.sendto(b"hello", inbox.getsockname())
        assert inbox.recv(10) == b"hello"
    assert not entries(firewall)


@pytest.mark.parametrize("lookup", [
    lambda: socket.getaddrinfo("example.com", 443),
    lambda: socket.gethostbyname("example.com"),
    lambda: socket.gethostbyname_ex("example.com"),
    lambda: socket.gethostbyaddr("example.com"),
    lambda: socket.getnameinfo(("example.com", 443), 0),
])
def test_dns_lookups_are_refused(firewall, lookup):
    with pytest.raises(socket.gaierror):
        lookup()
    assert_refused(firewall, "example.com")


def test_an_event_loop_the_firewall_cannot_see_is_refused(firewall):
    async def go():
        egress.require_guarded_loop()

    asyncio.run(go())  # asyncio's own loops are fine
    uvloop = pytest.importorskip("uvloop")  # Linux only; ChromaDB installs it there
    with pytest.raises(RuntimeError, match="--loop asyncio"):
        uvloop.run(go())


# ---------------------------------------------------------- child processes

@pytest.mark.parametrize("start", [
    lambda: subprocess.run([sys.executable, "-c", "pass"], check=False),
    lambda: subprocess.run("exit 0", shell=True, check=False),
    lambda: os.system("exit 0"),
    lambda: os.spawnv(os.P_WAIT, sys.executable, [sys.executable, "-c", "pass"]),
])
def test_unapproved_child_processes_do_not_start(firewall, start):
    try:
        assert start() == 127  # os.spawnv on Linux forks first, then reports "could not run"
    except egress.ProcessBlocked:
        pass
    assert [e["action"] for e in entries(firewall)] == ["blocked"]


def test_reading_the_system_version_is_not_a_false_alarm(firewall):
    import platform

    assert platform.platform() and platform.system()
    assert not entries(firewall)


def _child():
    pass


def test_multiprocessing_cannot_start_an_unguarded_child(firewall):
    import multiprocessing

    with pytest.raises(egress.ProcessBlocked):
        multiprocessing.get_context("spawn").Process(target=_child).start()


def test_our_own_launcher_works_and_does_not_leave_the_door_open(firewall):
    result = egress.run([sys.executable, "-c", "print('ok')"], capture_output=True, text=True, check=False)
    assert result.stdout.strip() == "ok"
    with pytest.raises(egress.ProcessBlocked):
        subprocess.run([sys.executable, "-c", "pass"], check=False)


# ------------------------------------------------------------ log and window

def test_a_refusal_is_saved_with_its_details_and_survives_a_restart(firewall):
    with socket.socket() as sock, pytest.raises(OSError):
        sock.connect((PUBLIC, 443))
    (entry,) = entries(firewall)
    assert entry["target"] == f"{PUBLIC}:443"
    assert str(os.getpid()) in entry["process"]
    assert entry["at"] and entry["reason"]

    code = "import json; from backend import egress; egress.install(); print(json.dumps(egress.status()))"
    restarted = egress.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    status = json.loads(restarted.stdout)
    assert status["blocked_attempts"] == 1
    assert status["recent_blocked"][0]["target"] == f"{PUBLIC}:443"


def test_log_size_is_limited(firewall, monkeypatch):
    monkeypatch.setattr(egress, "MAX_LOG_BYTES", 500)
    for _ in range(20):
        with pytest.raises(OSError):
            socket.gethostbyname("example.com")
    assert firewall.stat().st_size < 1000
    assert firewall.with_suffix(".jsonl.1").exists()


def test_the_download_window_closes_by_itself_and_is_recorded(firewall):
    with egress.allowed("test download", seconds=0.2):
        assert egress._window_open() == "test download"
        time.sleep(0.3)
        assert egress._window_open() is None
        with pytest.raises(OSError):
            socket.create_connection((PUBLIC, 443), timeout=2)
    assert [(e["action"], e["reason"]) for e in entries(firewall)][0] == ("window opened", "test download")
    assert entries(firewall)[-1]["action"] == "blocked"


def test_the_window_does_not_reach_other_threads(firewall):
    seen = []

    def other():
        try:
            socket.gethostbyname("example.com")
        except OSError as error:
            seen.append(error)

    with egress.allowed("test"):
        thread = threading.Thread(target=other)
        thread.start()
        thread.join()
    assert len(seen) == 1


def test_no_connection_is_kept_after_the_window(monkeypatch):
    from huggingface_hub import get_session

    from backend.hf_hub import hf_manager

    sessions = []
    monkeypatch.setattr(hf_manager.api, "list_repo_files", lambda **kw: sessions.append(get_session()) or [])
    hf_manager.get_model_files("any/model")
    assert sessions[0].is_closed


# ------------------------------------------------------------------ sandbox

def test_a_timed_out_container_is_removed(monkeypatch):
    from backend.tools import docker_sandbox

    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        if command[1] == "run":
            raise subprocess.TimeoutExpired(command, 1)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    names = []
    for _ in range(2):
        calls.clear()
        result = docker_sandbox.execute_code("while True: pass", timeout_seconds=1)
        assert "timed out" in result["stderr"]
        started = next(c for c in calls if c[1] == "run")
        names.append(started[started.index("--name") + 1])
        assert ["docker", "rm", "--force", names[-1]] in calls
        assert started[started.index("--pull") + 1] == "never"
    assert names[0] != names[1]


# ---------------------------------------------------------------------- API

def test_privacy_needs_a_sign_in_and_destinations_are_for_the_host():
    from fastapi.testclient import TestClient

    from backend.api import app
    from conftest import TEST_PASSWORD, TEST_USER

    with TestClient(app) as client:
        assert client.get("/privacy").status_code == 401
        client.post("/auth/login", json={"username": TEST_USER, "password": TEST_PASSWORD})
        info = client.get("/privacy").json()
        role = client.get("/auth/me").json()["user"]["role"]
    assert ("recent_blocked" in info) == (role == "owner")
    assert info["blocked_attempts"] >= 0
