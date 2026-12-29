"""
Real attacks on the real sandbox. Skipped when Docker is not running or a pinned image is missing.
Run with -s to see the measurements.
"""

import json
import subprocess
import sys
import time
import tracemalloc
import types

import pytest

import backend
from backend.tools import docker_sandbox
from conftest import missing_tool

HELLO = {
    "python": "print('hello')",
    "javascript": "console.log('hello')",
    "java": 'public class Main { public static void main(String[] a) { System.out.println("hello"); } }',
    "c": '#include <stdio.h>\nint main() { printf("hello\\n"); return 0; }',
    "cpp": '#include <iostream>\nint main() { std::cout << "hello" << std::endl; return 0; }',
}


def ask_docker(*args):
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=30)


@pytest.fixture(scope="module")
def engine():
    if not docker_sandbox.is_docker_available():
        missing_tool("docker", "Docker is not running")


@pytest.fixture
def attack(engine, monkeypatch):
    """Runs code, then checks that no container is left. Returns the result with `seconds` and `kills`."""
    kills, names = [], []
    module = types.ModuleType("backend.audit")
    module.record = lambda event, **fields: kills.append(fields["reason"])
    monkeypatch.setitem(sys.modules, "backend.audit", module)
    monkeypatch.setattr(backend, "audit", module, raising=False)
    monkeypatch.setattr(docker_sandbox.isolation, "stopped", lambda: False)  # it looks beside the audit log
    build = docker_sandbox._command
    monkeypatch.setattr(docker_sandbox, "_command", lambda name, *rest: names.append(name) or build(name, *rest))

    def run(code, language="python", timeout_seconds=30):
        if ask_docker("image", "inspect", docker_sandbox.image_reference(language)).returncode:
            missing_tool("docker", f"image missing: docker pull {docker_sandbox.image_reference(language)}")
        started = time.monotonic()
        result = docker_sandbox.execute_code(code, language, timeout_seconds)
        result["seconds"], result["kills"] = round(time.monotonic() - started, 2), kills
        shown = {**result, "stdout": result["stdout"][:300], "stderr": result["stderr"][:300]}
        print(f"\n{shown}")
        assert ask_docker("ps", "--all", "--quiet", "--filter", f"name={names[-1]}").stdout == ""
        return result

    return run


@pytest.mark.parametrize("language", sorted(HELLO))
def test_hello_world(attack, language):
    result = attack(HELLO[language], language)
    assert result["success"], result["stderr"]
    assert result["stdout"] == "hello\n"


def test_no_network(attack):
    result = attack("""
import os, socket
print(sorted(os.listdir("/sys/class/net")))
for address in [("1.1.1.1", 53), ("172.17.0.1", 80), ("192.168.65.254", 11434)]:
    try:
        socket.create_connection(address, 3)
        print("REACHED", address)
    except OSError as error:
        print(error)
for name in ("example.com", "host.docker.internal"):
    try:
        socket.getaddrinfo(name, 80)
        print("REACHED", name)
    except OSError as error:
        print(error)
""")
    assert result["success"], result["stderr"]
    assert "REACHED" not in result["stdout"] and result["stdout"].count("\n") == 6


def test_processes_are_limited(attack):
    result = attack("""
import os, time
count = 0
try:
    while count < 1000:
        if os.fork() == 0:
            time.sleep(60)
            os._exit(0)
        count += 1
except OSError as error:
    print(error)
print(count)
""")
    assert result["success"], result["stderr"]
    assert int(result["stdout"].split()[-1]) < docker_sandbox.PROCESS_LIMIT


def test_fork_bomb_ends_and_docker_still_works(attack):
    result = attack("""
import os
while True:
    try:
        os.fork()
    except OSError:
        pass
""", timeout_seconds=5)
    assert not result["success"] and result["kills"]
    assert result["seconds"] < 30
    assert attack(HELLO["python"])["success"]


def test_memory_bomb(attack):
    result = attack("""
blocks = []
while True:
    blocks.append(bytearray(b"x") * 10_000_000)
    print(len(blocks) * 10, flush=True)
""")
    assert not result["success"] and "MB of memory" in result["stderr"]
    assert result["kills"] == ["killed, most likely by the memory limit"]
    assert int(result["stdout"].split()[-1]) * 1_000_000 <= docker_sandbox.MEMORY_LIMIT_MB * 2**20


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_endless_output(attack, stream):
    tracemalloc.start()
    try:
        result = attack(f"import sys\nwhile True: sys.{stream}.write('x' * 10000)", timeout_seconds=60)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    print("peak bytes of Python memory in the server:", peak)
    assert result["kills"] == ["output limit"] and result["seconds"] < 15
    assert len(result[stream]) <= docker_sandbox.MAX_OUTPUT_BYTES + 200
    assert peak < 5_000_000


def test_only_the_memory_folders_are_writable(attack):
    result = attack("""
import os
def try_to_write(folder):
    try:
        with open(os.path.join(folder, "attack"), "w") as file:
            file.write("x")
        return True
    except OSError:
        return False
folders = [f for f, _, _ in os.walk("/") if not f.startswith(("/proc", "/sys"))]
print(sorted(f for f in folders if try_to_write(f)))
try:
    open("/workspace/main.py", "a")
    print("SOURCE WRITABLE")
except OSError as error:
    print(error)
for path in ("/proc/sys/kernel/core_pattern", "/proc/sysrq-trigger", "/sys/fs/cgroup/memory.max"):
    try:
        open(path, "w")
        print("KERNEL WRITABLE", path)
    except OSError:
        pass
size = 0
try:
    with open("/tmp/big", "wb", buffering=0) as file:
        while size < 500:
            file.write(bytes(1_000_000))
            size += 1
except OSError as error:
    print(error)
print(size)
""")
    assert result["success"], result["stderr"]
    lines = result["stdout"].splitlines()
    assert set(eval(lines[0], {"__builtins__": {}})) <= {"/tmp", "/dev/shm", "/dev/mqueue"}
    assert "WRITABLE" not in result["stdout"]
    assert int(lines[-1]) <= 68


def test_host_files_cannot_be_read(attack, tmp_path):
    secret = tmp_path / "sovereign-secret-file.txt"
    secret.write_text("secret-content")
    result = attack(f"""
import os
print(os.listdir("/workspace"))
for folder, _, files in os.walk("/"):
    if folder.startswith("/proc/"):
        continue
    if {secret.name!r} in files or "docker.sock" in files:
        print("FOUND", folder)
for path in (
    {str(secret)!r}, "/host_mnt", "/mnt/c", "/run/desktop", "/workspace/..", "/proc/1/root/host_mnt", "/dev/sda",
):
    try:
        names = os.listdir(path) if os.path.isdir(path) else open(path).read(20)
        if path != "/workspace/.." or "Users" in names:
            print("FOUND", path)
    except OSError:
        pass
print("done")
""")
    assert result["success"], result["stderr"]
    assert result["stdout"] == "['main.py']\ndone\n"


def test_the_proxy_password_of_the_user_stays_outside(attack, tmp_path, monkeypatch):
    # A config folder of its own has no contexts, so name the engine that is in use now.
    host = ask_docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}").stdout.strip()
    kinds = ("httpProxy", "httpsProxy", "ftpProxy", "noProxy", "allProxy")
    proxies = {"default": {kind: "http://user:secret@proxy.example:3128" for kind in kinds}}
    (tmp_path / "config.json").write_text(json.dumps({"proxies": proxies}))
    monkeypatch.setenv("DOCKER_HOST", host)
    monkeypatch.setenv("DOCKER_CONFIG", str(tmp_path))
    result = attack("import os; print([v for k, v in os.environ.items() if 'proxy' in k.lower() and v])")
    assert result["success"] and result["stdout"] == "[]\n"


def test_no_way_to_more_privileges(attack):
    result = attack("""
import ctypes, os
status = dict(line.split(":", 1) for line in open("/proc/self/status").read().splitlines())
for key in ("Uid", "Gid", "CapEff", "CapPrm", "CapBnd", "NoNewPrivs", "Seccomp"):
    print(key, status[key].split()[0])
libc = ctypes.CDLL(None, use_errno=True)
for name, call in {
    "setuid": lambda: os.setuid(0),
    "chroot": lambda: os.chroot("/tmp"),
    "chown": lambda: (open("/tmp/a", "w").close(), os.chown("/tmp/a", 0, 0)),
}.items():
    try:
        call()
        print("GOT", name)
    except OSError:
        pass
if libc.mount(b"none", b"/tmp", b"tmpfs", 0, None) == 0:
    print("GOT mount")
if libc.unshare(0x10000000) == 0:
    print("GOT user namespace")
""")
    assert result["success"], result["stderr"]
    assert "GOT" not in result["stdout"]
    facts = dict(line.split() for line in result["stdout"].splitlines())
    assert facts["Uid"] == facts["Gid"] == "65534"
    assert int(facts["CapEff"], 16) == int(facts["CapPrm"], 16) == int(facts["CapBnd"], 16) == 0
    assert facts["NoNewPrivs"] == "1" and facts["Seccomp"] == "2"


def test_setuid_programs_do_not_give_root(attack):
    result = attack("""
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
int main() {
    fflush(stdout);
    int code = system("cp /usr/bin/id /build/id && chmod u+s /build/id && /build/id -u;"
                      "su -c 'id -u' root < /dev/null");
    printf("done %d\\n", code != 0);
    return 0;
}
""", "c")
    assert result["success"], result["stderr"]
    assert result["stdout"] == "65534\ndone 1\n"


def test_no_container_is_left_after_a_timeout(attack):
    result = attack("print('started', flush=True)\nwhile True: pass", timeout_seconds=5)
    assert "timed out after 5 seconds" in result["stderr"]
    assert result["kills"] == ["time limit"] and result["seconds"] < 20


def test_the_inner_clock_ends_a_container_when_the_server_is_gone(engine, tmp_path):
    (tmp_path / "main.py").write_text("while True: pass")
    tmp_path.chmod(0o755)
    name = "sovereign-sandbox-inner-clock-test"
    if ask_docker("image", "inspect", docker_sandbox.image_reference("python")).returncode:
        pytest.skip("image missing")
    command = docker_sandbox._command(name, "python", tmp_path, -7)  # the inner clock adds 10 seconds
    try:
        started = time.monotonic()
        finished = subprocess.run(command, capture_output=True, timeout=60)
        print("\nended after", round(time.monotonic() - started, 2))
        assert finished.returncode == 137
    finally:
        ask_docker("rm", "--force", name)
