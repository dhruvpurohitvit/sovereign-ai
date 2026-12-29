"""
The sandbox with a fake docker command, so these run on every computer.
The fake starts the mounted source with this Python as a separate process, the "container".
Like the real one, it outlives the docker command until `docker rm` stops it.
"""

import json
import os
import subprocess
import sys
import threading
import time
import tracemalloc
import types

import pytest

import backend
from backend.contracts import AuditUnavailable
from backend.tools import docker_sandbox, sandbox

FAKE_DOCKER = r"""
import json, os, pathlib, signal, subprocess, sys
state, args = pathlib.Path(sys.argv[1]), sys.argv[2:]
with (state / "calls").open("a") as file:
    file.write(json.dumps(args) + "\n")
if (state / args[0]).exists():  # a prepared answer: exit code, then the error text
    code, _, text = (state / args[0]).read_text().partition(" ")
    sys.stderr.write(text)
    sys.exit(int(code))
if args[0] == "run":
    folder = pathlib.Path(args[args.index("--volume") + 1].rsplit(":", 2)[0])
    program = subprocess.Popen([sys.executable, str(folder / "main.py")], stdout=sys.stdout, stderr=sys.stderr)
    (state / args[args.index("--name") + 1]).write_text(str(program.pid))
    code = program.wait()
    (state / args[args.index("--name") + 1]).unlink(missing_ok=True)
    sys.exit(code if code >= 0 else 128 - code)
if args[0] == "rm":
    try:
        os.kill(int((state / args[-1]).read_text()), signal.SIGTERM)
        (state / args[-1]).unlink(missing_ok=True)
    except OSError:
        sys.stderr.write("Error response from daemon: No such container: " + args[-1])
"""


@pytest.fixture
def docker(tmp_path, monkeypatch):
    script = tmp_path / "fake_docker.py"
    script.write_text(FAKE_DOCKER)
    state = tmp_path / "state"
    state.mkdir()
    real_run = subprocess.run

    def run(command, **kwargs):
        assert command[0] == "docker"
        return real_run([sys.executable, str(script), str(state), *command[1:]], **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(docker_sandbox, "is_docker_available", lambda: True)
    return types.SimpleNamespace(
        state=state,
        calls=lambda: [json.loads(line) for line in (state / "calls").read_text().splitlines()],
        containers=lambda: [path.name for path in state.glob("sovereign-sandbox-*")],
    )


@pytest.fixture
def audit(monkeypatch):
    entries = []
    module = types.ModuleType("backend.audit")
    module.record = lambda event, **fields: entries.append((event, fields))
    monkeypatch.setitem(sys.modules, "backend.audit", module)
    monkeypatch.setattr(docker_sandbox.isolation, "stopped", lambda: False)  # it looks beside the audit log
    monkeypatch.setattr(backend, "audit", module, raising=False)
    return types.SimpleNamespace(entries=entries, module=module)


def option(call, name):
    return [call[i + 1] for i, word in enumerate(call) if word == name]


def test_a_program_runs_and_its_output_comes_back(docker, audit):
    code = "import sys; print('héllo'); print('oops', file=sys.stderr)"
    result = docker_sandbox.execute_code(code, timeout_seconds=30)
    assert result["success"] and result["language"] == "python" and result["sandbox"] == "docker"
    assert "llo" in result["stdout"] and "oops" in result["stderr"]
    assert audit.entries == []


def test_a_failing_program_is_reported_and_not_counted_as_a_kill(docker, audit):
    result = sandbox.execute_python_code("1 / 0", timeout_seconds=30)
    assert not result["success"] and "ZeroDivisionError" in result["stderr"]
    assert audit.entries == []


@pytest.mark.parametrize("language", sorted(docker_sandbox.LANGUAGES))
def test_every_language_gets_all_the_limits(docker, language):
    (docker.state / "run").write_text("0 ")
    assert docker_sandbox.execute_code("x", language)["success"]
    call = next(c for c in docker.calls() if c[0] == "run")
    assert "--rm" in call and "--read-only" in call and "--privileged" not in call
    for name, value in {
        "--pull": "never", "--network": "none", "--user": "65534:65534", "--cap-drop": "ALL",
        "--security-opt": "no-new-privileges", "--memory": "256m", "--memory-swap": "256m", "--cpus": "1",
        "--pids-limit": "64", "--log-driver": "none",
    }.items():
        assert option(call, name) == [value], name
    assert any(limit.startswith("nofile=") for limit in option(call, "--ulimit"))
    (volume,) = option(call, "--volume")
    assert volume.endswith(":/workspace:ro")
    # Docker copies the proxies of the user's config.json, passwords included, unless the variable is already set.
    for kind in ("HTTP", "HTTPS", "FTP", "NO", "ALL"):
        assert {f"{kind}_PROXY=", f"{kind.lower()}_proxy="} <= set(option(call, "--env"))
    folders = [folder.split(":")[0] for folder in option(call, "--tmpfs")]
    assert folders == (["/tmp", "/build"] if language in ("java", "c", "cpp") else ["/tmp"])
    assert all("size=64m" in folder for folder in option(call, "--tmpfs"))
    assert docker_sandbox.image_reference(language) in call
    assert not os.path.exists(volume.rsplit(":", 2)[0])  # the source is deleted afterwards


def test_every_image_is_pinned():
    for image, *_ in docker_sandbox.LANGUAGES.values():
        kind, digest = docker_sandbox.IMAGES[image].split(":")
        assert kind == "sha256" and len(bytes.fromhex(digest)) == 32


def test_a_missing_image_names_the_exact_command(docker):
    (docker.state / "run").write_text("125 docker: Error response from daemon: No such image: python@sha256:0")
    result = docker_sandbox.execute_code("print(1)")
    assert not result["success"]
    assert result["stderr"].endswith(f"docker pull {docker_sandbox.image_reference('python')}")


def test_a_timeout_stops_the_container_and_keeps_the_output(docker, audit):
    result = docker_sandbox.execute_code("print('before', flush=True)\nwhile True: pass", timeout_seconds=5)
    assert not result["success"] and "timed out after 5 seconds" in result["stderr"]
    assert "before" in result["stdout"]
    assert docker.containers() == []
    ((event, fields),) = audit.entries
    assert event == "sandbox.kill" and fields["reason"] == "time limit" and "before" not in str(fields)


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_endless_output_is_cut_off_without_filling_memory(docker, audit, stream):
    tracemalloc.start()
    started = time.monotonic()
    try:
        result = docker_sandbox.execute_code(
            f"import sys\nwhile True: sys.{stream}.write('x' * 10000)", timeout_seconds=60
        )
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert time.monotonic() - started < 50  # stopped by the output limit, not by the clock
    assert not result["success"] and "printed more than" in result["stderr"]
    assert len(result[stream]) <= docker_sandbox.MAX_OUTPUT_BYTES + 200
    assert peak < 5_000_000
    assert docker.containers() == []
    assert audit.entries[0][1]["reason"] == "output limit"


def test_output_is_still_read_while_the_container_is_being_removed():
    # Docker waits for the reader before it removes a container, so a reader that waits for Docker blocks both.
    written = threading.Event()
    waited = []
    pipe = docker_sandbox._CappedPipe(lambda: waited.append(written.wait(10)))
    for _ in range(100):
        os.write(pipe.write_end, b"x" * 50_000)
    written.set()
    assert len(pipe.finish()) == docker_sandbox.MAX_OUTPUT_BYTES
    assert waited == [True]


def test_a_memory_kill_is_explained_and_recorded(docker, audit):
    (docker.state / "run").write_text("137 ")
    result = docker_sandbox.execute_code("x")
    assert not result["success"] and "256 MB of memory" in result["stderr"]
    assert "memory" in audit.entries[0][1]["reason"]


def test_an_error_while_starting_still_removes_the_container(monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if command[1] == "run":
            raise OSError("no more handles")
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(subprocess, "run", run)
    result = docker_sandbox.execute_code("print(1)")
    assert not result["success"] and "no more handles" in result["stderr"]
    assert calls[-1][:3] == ["docker", "rm", "--force"]


def test_output_is_withheld_when_the_kill_cannot_be_recorded(docker, audit):
    def refuse(event, **fields):
        raise AuditUnavailable("disk full")

    audit.module.record = refuse
    result = docker_sandbox.execute_code("print('before', flush=True)\nwhile True: pass", timeout_seconds=3)
    assert not result["success"] and result["stdout"] == ""
    assert "timed out" in result["stderr"] and "audit log" in result["stderr"]
    assert docker.containers() == []


@pytest.mark.parametrize("given, expected", [
    (None, "python"), ("", "python"), (" PY ", "python"), ("python3", "python"), ("js", "javascript"),
    ("node", "javascript"), ("nodejs", "javascript"), ("c++", "cpp"), ("cxx", "cpp"), ("C plus plus", "cpp"),
    ("java", "java"), ("c", "c"), ("ruby", "ruby"),
])
def test_language_names(given, expected):
    assert docker_sandbox.normalize_language(given) == expected


def test_unknown_language_and_stopped_docker_are_refused(monkeypatch):
    def run(command, **kwargs):
        assert command[1] != "run"
        return subprocess.CompletedProcess(command, 1, b"", b"cannot connect")

    monkeypatch.setattr(subprocess, "run", run)
    assert "Unsupported language: ruby" in docker_sandbox.execute_code("x", "ruby")["stderr"]
    assert "Docker is not available" in docker_sandbox.execute_code("x")["stderr"]
