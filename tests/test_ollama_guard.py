"""Ollama may only start while Windows Firewall really blocks it (backend/ollama_guard.py)."""

import subprocess
import sys
from pathlib import Path

import pytest

from backend import ollama_guard as guard

EXE = Path(r"C:\Sovereign\.sovereign\ollama\ollama.exe")
GOOD = (
    "v2.33|Action=Block|Active=TRUE|Dir=Out|RA4=0.0.0.0-126.255.255.255|RA4=128.0.0.0-255.255.255.255|RA6=::"
    f"|RA6=::2-ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff|App={EXE}|Name=Sovereign AI|EmbedCtxt=Sovereign AI|"
)


def test_a_complete_rule_counts():
    assert guard._rule_blocks(GOOD, EXE)
    assert guard._rule_blocks(GOOD.replace("C:\\Sov", "c:\\sov"), EXE)


@pytest.mark.parametrize("old, new", [
    ("Action=Block", "Action=Allow"),
    ("Active=TRUE", "Active=FALSE"),
    ("Dir=Out", "Dir=In"),
    ("ollama.exe", "other.exe"),
    ("Dir=Out|", "Dir=Out|Protocol=6|"),        # TCP only: UDP would still get out
    ("Dir=Out|", "Dir=Out|Profile=Public|"),    # not at home
    ("RA4=128.0.0.0-255.255.255.255|", ""),     # half the internet
    ("RA6=::2-ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff|", ""),
])
def test_a_rule_that_leaves_a_gap_does_not_count(old, new):
    assert old in GOOD
    assert not guard._rule_blocks(GOOD.replace(old, new), EXE)


@pytest.fixture
def ready(tmp_path, monkeypatch):
    program = tmp_path / "ollama.exe"
    program.write_bytes(b"")
    monkeypatch.setattr(guard, "PROGRAM", program)
    monkeypatch.setattr(guard, "_firewall_is_on", lambda: True)
    monkeypatch.setattr(guard, "unblocked_programs", lambda: [])
    monkeypatch.setattr(guard, "_probe", lambda exe: (
        "Error: connectex: An attempt was made to access a socket in a way forbidden by its access permissions."))


def test_isolated_ollama_may_start(ready):
    assert guard.problem() is None


def test_an_offline_computer_may_start(ready, monkeypatch):
    monkeypatch.setattr(guard, "_probe", lambda exe: "connectex: ... attempted to an unreachable network.")
    assert guard.problem() is None


@pytest.mark.parametrize("name, value, reason", [
    ("_firewall_is_on", lambda: False, "turned off"),
    ("unblocked_programs", lambda: [EXE], "no Windows Firewall rule"),
    ("_probe", lambda exe: "Error: something went wrong", "not refused"),  # it reached a web server
    ("_probe", lambda exe: "timed out", "not refused"),
    ("PROGRAM", EXE, "missing"),
])
def test_anything_less_does_not_start(ready, monkeypatch, name, value, reason):
    monkeypatch.setattr(guard, name, value)
    assert reason in guard.problem()


def test_the_launcher_does_not_start_an_ollama_that_can_get_out(monkeypatch):
    import sovereign

    monkeypatch.setattr(guard, "ACTIVE", True)
    monkeypatch.setattr(guard, "refresh", lambda installed: None)
    monkeypatch.setattr(guard, "problem", lambda: "no rule")
    monkeypatch.setattr(sovereign, "detach", lambda *a, **k: pytest.fail("Ollama was started"))
    with pytest.raises(RuntimeError, match="not cut off"):
        sovereign.start_ollama("ollama")


def test_a_local_proxy_is_not_passed_on(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:8888")
    monkeypatch.setenv("OLLAMA_HOST", "0.0.0.0")
    env = guard.environment()
    assert not any("proxy" in key.lower() for key in env if key.lower() != "no_proxy")
    assert env["OLLAMA_HOST"] == guard.ADDRESS


def test_only_another_machine_counts_as_the_operators_choice():
    for local in (None, "", "0.0.0.0", "127.0.0.1:11434", "http://localhost:11434"):
        assert guard.is_this_computer(local), local
    assert not guard.is_this_computer("http://192.168.1.50:11434")


def test_the_temporary_download_server_is_always_stopped(monkeypatch):
    class Server:
        stopped = False

        def kill(self):
            self.stopped = True

        def wait(self, timeout):
            pass

    server = Server()
    monkeypatch.setattr(guard, "ACTIVE", True)
    monkeypatch.setattr(guard, "_answers", lambda address: True)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: server)

    def too_slow(command, **kwargs):
        raise subprocess.TimeoutExpired(command, 1)

    monkeypatch.setattr(subprocess, "run", too_slow)
    with pytest.raises(subprocess.TimeoutExpired):
        guard.pull("ollama", "some-model", timeout=1)
    assert server.stopped


@pytest.mark.skipif(sys.platform != "win32", reason="hard links and copies as the launcher makes them")
def test_the_private_copy_follows_updates(tmp_path, monkeypatch):
    installed = tmp_path / "installed" / "ollama.exe"
    libraries = installed.parent / "lib" / "ollama"
    libraries.mkdir(parents=True)
    installed.write_bytes(b"one")
    (libraries / "llama-server.exe").write_bytes(b"server")
    (libraries / "ggml.dll").write_bytes(b"library")
    monkeypatch.setattr(guard, "FOLDER", tmp_path / "private")
    monkeypatch.setattr(guard, "PROGRAM", tmp_path / "private" / "ollama.exe")

    guard.refresh(str(installed))
    copied = tmp_path / "private" / "lib" / "ollama"
    assert (copied / "ggml.dll").stat().st_nlink == 2         # no extra space
    assert (copied / "llama-server.exe").stat().st_nlink == 1  # its own file, so its own firewall rule
    installed.write_bytes(b"version two")
    guard.refresh(str(installed))
    assert guard.PROGRAM.read_bytes() == b"version two"
