"""
Real programs under backend/isolation.py (docs/THREAT_MODEL.md, threat 2). They only try to reach listeners that
the tests open themselves. Where a system cannot isolate programs, the tests that need it are skipped.
"""

import contextlib
import json
import os
import select
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from backend import audit, egress, isolation
from backend.contracts import ChildSpec, IsolationError

WINDOWS = sys.platform == "win32"
SYSTEM32 = os.path.join(os.environ.get("SystemRoot", ""), "System32")
SHELL = os.path.join(SYSTEM32, "cmd.exe") if WINDOWS else os.path.realpath("/bin/sh")
SORT = os.path.join(SYSTEM32, "sort.exe") if WINDOWS else os.path.realpath("/usr/bin/sort")
ROOT = str(Path(isolation.__file__).resolve().parent.parent)
PYTHON = getattr(sys, "_base_executable", None) or sys.executable  # not the venv's launcher, which has a child


def _why_not() -> str:
    try:
        isolation.prove(ChildSpec("check", SHELL))
    except IsolationError as error:
        return str(error)
    return ""


WHY_NOT = _why_not()
# Every Windows since 10 can do it, so there a failure is a failure and not a reason to skip.
isolated = pytest.mark.skipif(bool(WHY_NOT) and not WINDOWS, reason=WHY_NOT or "isolation works")


@pytest.fixture(autouse=True)
def log(monkeypatch):
    """The audit entries of a test, which are also written to the test's own log."""
    entries, write = [], audit.record

    def record(event, **fields):
        entries.append({"event": event, **fields})
        return write(event, **fields)

    monkeypatch.setattr(audit, "record", record)
    return entries


@pytest.fixture
def folders(tmp_path):
    for name in ("readable", "writable", "secret", "with space"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "file.txt").write_text(f"from {name}")
    return tmp_path


def shell(command, **spec):
    return ChildSpec("test", SHELL, ("/d", "/c", *command.split(" ")) if WINDOWS else ("-c", command), **spec)


def output(spec, **popen):
    with isolation.start(spec, stderr=subprocess.STDOUT, text=True, **popen) as child:
        return child.communicate(timeout=30)[0]


# -------------------------------------------------------------- the network

@isolated
def test_a_child_cannot_reach_a_listener_on_this_computer():
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        if WINDOWS:
            spec = ChildSpec("test", os.path.join(SYSTEM32, "curl.exe"),
                             ("-q", "-sS", "--noproxy", "*", "-m", "2", f"http://127.0.0.1:{port}/"))
        else:
            bash = "/usr/bin/bash"
            spec = ChildSpec("test", bash, ("-c", f"echo hello > /dev/tcp/127.0.0.1/{port}"))
        said = output(spec)
        assert not select.select([server], [], [], 0.2)[0]
        assert ("curl: (" if WINDOWS else "unreachable") in said  # it really tried

        socket.create_connection(("127.0.0.1", port), 2).close()  # and the listener was there
        assert select.select([server], [], [], 2)[0]


@pytest.mark.skipif(sys.platform != "linux", reason="vsock is a Linux socket")
@isolated
def test_a_child_cannot_use_sockets_that_a_network_namespace_does_not_cover():
    python = os.path.realpath(sys.executable)
    if not python.startswith("/usr/"):
        pytest.skip("needs the system's Python")
    said = output(ChildSpec("test", python, ("-I", "-S", "-c", "import socket\ntry: socket.socket(40, 1)\n"
                                             "except OSError as error: print(error.errno)")))
    assert said.strip() == "97"  # EAFNOSUPPORT


def test_the_probe_notices_when_it_is_not_isolated(monkeypatch):
    """The same test program without isolation: it must be caught, or a pass means nothing."""
    monkeypatch.setattr(isolation, "PUBLIC", ("127.0.0.1", 9))  # nothing leaves this computer here
    if WINDOWS:
        monkeypatch.setattr(isolation, "_launch", lambda spec, **popen: subprocess.Popen(
            [spec.program, *spec.args], stdout=subprocess.PIPE, **popen))
    else:
        monkeypatch.setattr(isolation, "_probe", lambda tcp, udp: isolation._try_to_get_out(
            tcp, udp, isolation.PUBLIC))
        monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(IsolationError, match="reached this computer"):
        isolation.prove(ChildSpec("test", SHELL))


def reach(tcp, udp):
    socket.create_connection(("127.0.0.1", tcp), 2).close()
    return "cut off"  # a probe that lies


def send(tcp, udp):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as out:
        out.sendto(b"x", ("127.0.0.1", udp))
    return "cut off"


@pytest.mark.skipif(sys.platform not in ("win32", "linux"), reason="nothing starts on this system")
@pytest.mark.parametrize("probe", [reach, send, lambda tcp, udp: "timed out", lambda tcp, udp: ""])
def test_nothing_starts_when_the_probe_gets_out_or_is_not_sure(monkeypatch, log, probe):
    monkeypatch.setattr(isolation, "_probe", probe)
    monkeypatch.setattr(isolation, "_launch", lambda *_, **__: pytest.fail("it was started"))
    with pytest.raises(IsolationError):
        isolation.start(ChildSpec("test", SHELL))
    assert [(e["event"], e["outcome"], e["target"]) for e in log] == [("child.start", "refused", "test")]


@isolated
def test_every_start_is_proven_again(monkeypatch):
    probes = []
    real = isolation._probe
    monkeypatch.setattr(isolation, "_probe", lambda *ports: probes.append(ports) or real(*ports))
    for program in (SHELL, SHELL, SORT):
        with isolation.start(ChildSpec("test", program)) as child:
            child.kill()
    assert len(probes) == 3


# ---------------------------------------------------------------- the files

@isolated
def test_a_child_uses_only_the_folders_it_was_given(folders):
    show = "type" if WINDOWS else "cat"
    readable, writable, secret = (folders / name for name in ("readable", "writable", "secret"))
    end = " & " if WINDOWS else "; "
    said = output(shell(end.join([
        f"{show} {readable / 'file.txt'}", f"{show} {secret / 'file.txt'}", f"echo new> {writable / 'new.txt'}",
        f"echo new> {readable / 'new.txt'}", f"{show} {Path(__file__)}",
    ]), readable=(str(readable),), writable=(str(writable),)))
    assert "from readable" in said
    assert "from secret" not in said
    assert "Real programs under" not in said  # this very file
    assert (writable / "new.txt").read_text().strip() == "new"
    assert not (readable / "new.txt").exists()


@isolated
def test_an_argument_with_a_space_arrives_whole(folders):
    folder = folders / "with space"
    said = output(ChildSpec("test", SORT, (str(folder / "file.txt"),), readable=(str(folder),)))
    assert said.strip() == "from with space"


@pytest.mark.skipif(not WINDOWS, reason="Linux grants nothing on the files themselves")
def test_permissions_are_taken_back_when_the_program_ends(folders):
    def permissions():
        return {path: rights(path) for path in [folders, *folders.rglob("*")]}

    def rights(path):
        said = subprocess.run([os.path.join(SYSTEM32, "icacls.exe"), str(path)], capture_output=True, text=True).stdout
        # Who may do what on each file. Windows may newly mark a right as inherited, "(I)", or list it twice,
        # and neither changes anything.
        entries = said.split("\n\n")[0].removeprefix(str(path)).replace("(I)", "").splitlines()
        return {entry.strip() for entry in entries}

    def differences():
        now = permissions()
        return [(path, before[path], now[path]) for path in before if now[path] != before[path]]

    before = permissions()
    child = isolation.start(ChildSpec("test", SORT, readable=(str(folders / "readable"),),
                                      writable=(str(folders / "writable"),)))
    assert permissions() != before
    child.stdin.close()  # it ends by itself, and nobody calls wait()
    deadline = time.monotonic() + 10
    while differences() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert differences() == []
    child.wait(5)
    child.stdout.close()


@pytest.mark.skipif(not WINDOWS, reason="Linux leaves nothing behind")
def test_what_a_killed_sovereign_left_behind_is_cleaned_up(folders, monkeypatch):
    monkeypatch.setenv("SOVEREIGN_DB_PATH", str(folders / "test.db"))
    code = ("import sys, os; sys.path.insert(0, sys.argv[1])\n"
            "from backend import isolation; from backend.contracts import ChildSpec\n"
            "child = isolation._launch(ChildSpec('test', sys.argv[2], readable=(sys.argv[3],)))\n"
            "print(child._sid_text, flush=True); os._exit(1)\n")
    readable = str(folders / "readable")
    sid = subprocess.run([PYTHON, "-c", code, ROOT, SORT, readable], capture_output=True, text=True).stdout.strip()
    shown = [os.path.join(SYSTEM32, "icacls.exe"), readable]
    assert sid and sid in subprocess.run(shown, capture_output=True, text=True, errors="replace").stdout
    with isolation._launch(ChildSpec("test", SORT)) as child:  # a running one keeps its note
        assert len(list((folders / "isolation").iterdir())) == 1
        assert sid not in subprocess.run(shown, capture_output=True, text=True, errors="replace").stdout
        child.kill()
    assert not list((folders / "isolation").iterdir())


@isolated
def test_it_has_a_place_for_temporary_files():
    said = output(shell("echo kept> %TEMP%\\t.txt & type %TEMP%\\t.txt" if WINDOWS else
                        "echo kept > /tmp/t; cat /tmp/t"))
    assert said.strip() == "kept"


@pytest.mark.skipif(sys.platform not in ("win32", "linux"), reason="nothing starts on this system")
def test_a_spec_that_asks_for_too_much_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(isolation, "_probe", lambda tcp, udp: "cut off")
    monkeypatch.setattr(isolation, "_launch", lambda *_, **__: pytest.fail("it was started"))
    script = tmp_path / "run.cmd"
    script.write_text("echo hi")
    root = Path(SHELL).anchor
    refused = [
        dict(readable=(root,)), dict(readable=(str(Path.home()),)), dict(readable=(str(Path.home().parent),)),
        dict(readable=("relative",)), dict(readable=(str(tmp_path / "missing"),)),
        dict(writable=(os.path.dirname(SHELL),)), dict(args=("a\0b",)), dict(env={"A=B": "c"}), dict(program="sh"),
        dict(program=str(script)) if WINDOWS else dict(readable=("/run",)),
    ]
    for change in refused:
        with pytest.raises(IsolationError):
            isolation.start(ChildSpec(**{"name": "test", "program": SHELL, **change}))
    with pytest.raises(TypeError, match="env"):
        isolation.start(ChildSpec("test", SHELL), env={})


# -------------------------------------------------------------- the process

@isolated
def test_it_talks_over_stdin_and_stdout(log):
    with isolation.start(ChildSpec("test", SORT), text=True) as child:
        assert child.poll() is None and child.pid > 0
        assert child.communicate("b\na\n", timeout=30)[0].split() == ["a", "b"]
    assert child.returncode == 0
    assert [(e["event"], e["outcome"], e["target"]) for e in log] == [("child.start", "allowed", "test")]


@isolated
def test_the_exit_code_comes_back():
    with isolation.start(shell("exit 7")) as child:
        assert child.wait(30) == 7


@isolated
def test_the_environment_is_minimal(monkeypatch):
    monkeypatch.setenv("SOVEREIGN_TEST_SECRET", "do not pass on")
    said = output(shell("set" if WINDOWS else "env", env={"GIVEN": "ä value"}), encoding="utf-8", errors="replace")
    assert "GIVEN=" in said and "SOVEREIGN_TEST_SECRET" not in said


def closes(stream):
    """Every program that was started holds this pipe, so it closes only when all of them are gone."""
    reader = threading.Thread(target=stream.read, daemon=True)
    reader.start()
    reader.join(10)
    return not reader.is_alive()


@isolated
def test_kill_ends_the_whole_tree():
    # A second program inside the first. Its input stays open, so it does not end by itself.
    child = isolation.start(shell("cmd /d /c sort" if WINDOWS else "sleep 60 & wait"))
    time.sleep(0.5)
    assert child.poll() is None
    child.kill()
    assert child.wait(10) != 0
    assert closes(child.stdout)
    child.stdin.close()
    child.stdout.close()


@isolated
@pytest.mark.parametrize("from_a_thread", [False, True])
def test_the_child_dies_with_its_parent_and_not_with_a_thread(from_a_thread):
    """A second Sovereign is killed the hard way, with no chance to clean up."""
    parent = (
        "import sys, threading, time\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "from backend import audit, isolation\n"
        "audit.record = lambda *_, **__: None\n"
        "from backend.contracts import ChildSpec\n"
        "def run():\n"
        "    global child\n"
        "    child = isolation.start(ChildSpec('test', sys.argv[2]), stdin=sys.stdin, stdout=sys.stdout)\n"
        + ("t = threading.Thread(target=run); t.start(); t.join(); time.sleep(0.5)\n" if from_a_thread else "run()\n")
        + "print('running' if child.poll() is None else 'ended', file=sys.stderr, flush=True)\n"
        "time.sleep(60)\n"
    )
    with subprocess.Popen([PYTHON, "-c", parent, ROOT, SORT], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True) as second:
        assert second.stderr.readline().strip() == "running"
        second.kill()
        assert closes(second.stdout)  # while its input is still open
    if WINDOWS:
        isolation._undo_leftovers()


def refusals(folder):
    """What the outbound firewall refused, read from the audit log."""
    lines = (folder / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    return [entry for entry in map(json.loads, lines) if entry["event"].startswith("egress") and entry["outcome"] == "refused"]


@isolated
def test_the_firewall_sees_the_start(tmp_path, monkeypatch):
    monkeypatch.setenv("SOVEREIGN_DB_PATH", str(tmp_path / "test.db"))
    assert egress.install()
    try:
        assert output(shell("echo hi")).strip() == "hi"
        assert refusals(tmp_path) == []
        # Without Sovereign's own launcher it is refused like every other program.
        monkeypatch.setattr(egress, "starting_child", contextlib.nullcontext)
        with pytest.raises(egress.ProcessBlocked):
            isolation._launch(ChildSpec("test", SHELL))
    finally:
        egress.uninstall()
    assert len(refusals(tmp_path)) == 1


def test_nothing_starts_where_isolation_is_impossible(monkeypatch):
    # The log module chose its file lock for this system, so it cannot write while the platform is faked.
    monkeypatch.setattr(audit, "record", lambda *_, **__: {})
    monkeypatch.setattr(sys, "platform", "darwin")
    with pytest.raises(IsolationError, match="on this system"):
        isolation.start(ChildSpec("test", SHELL))


def test_the_folder_with_accounts_and_audit_log_is_never_shared(tmp_path, monkeypatch):
    storage = tmp_path / "project" / "storage"
    (storage / "inner").mkdir(parents=True)
    (tmp_path / "project" / "other").mkdir()
    monkeypatch.setenv("SOVEREIGN_DB_PATH", str(storage / "app.db"))
    for folder in (storage, storage.parent):
        with pytest.raises(IsolationError, match="accounts"):
            isolation._check(ChildSpec("test", SORT, readable=(str(folder),)))
    if WINDOWS or sys.platform == "linux":
        isolation._check(ChildSpec("test", SORT, readable=(str(tmp_path / "project" / "other"),)))


GRANTS = """
import sys
from backend import isolation
for number in range(12):
    isolation._icacls(sys.argv[1], "/grant", f"*S-1-15-2-{sys.argv[2]}-{number}-1-1-1-1-1:(OI)(CI)RX")
"""


@pytest.mark.skipif(not WINDOWS, reason="only Windows changes the permissions of folders")
def test_two_sovereigns_do_not_undo_each_others_permissions(tmp_path):
    others = [subprocess.Popen([sys.executable, "-c", GRANTS, str(tmp_path), str(who)], cwd=ROOT) for who in (1, 2, 3)]
    assert [other.wait(120) for other in others] == [0, 0, 0]
    icacls = os.path.join(SYSTEM32, "icacls.exe")
    assert subprocess.run([icacls, str(tmp_path)], capture_output=True, text=True).stdout.count("S-1-15-2-") == 36
