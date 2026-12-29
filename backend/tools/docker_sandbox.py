"""
Runs code written by the model inside a throwaway Docker container.

The container has no network, no root user, no capabilities and a read-only
file system. It sees one read-only folder with its own source file and can write
only to small in-memory folders. Memory, CPU, processes, open files, output and
time are limited, and the container is removed whatever happens.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

from backend import code_runner, egress, isolation
from backend.contracts import AuditUnavailable
from backend.logger import get_logger

log = get_logger("sandbox")

TIMEOUT_SECONDS = 10
MEMORY_LIMIT_MB = 256
PROCESS_LIMIT = 64
MAX_OUTPUT_BYTES = 200_000  # for stdout and for stderr

# Only these exact images may run. To update one: docker pull <tag>, then copy the
# digest from: docker image inspect <tag> --format "{{.RepoDigests}}"
IMAGES = {
    "python:3.12-alpine": "sha256:b64631e04e4920160c50fbe8d8df828f7f35f06f425cb44aa09bca53e708a35a",
    "node:22-alpine": "sha256:c610fcdfb1d5b4740dd70c284ed3cb16bb857e0f7166196e36a5501df7a3aa32",
    "eclipse-temurin:21-jdk-alpine": "sha256:6ea5548706b60ac0a602eaf48af74792cbab012d90e811ca8db6184b16b5c3d6",
    "gcc:14": "sha256:3ae7320d7dd41f446a48930e1edf4e7a41c7be5ae43a5ddbf017c53fe6495738",
}

# language: image, source file, shell command, needs a folder to build in
LANGUAGES = {
    "python": ("python:3.12-alpine", "main.py", "exec python /workspace/main.py", False),
    "javascript": ("node:22-alpine", "main.js", "exec node /workspace/main.js", False),
    "java": (
        "eclipse-temurin:21-jdk-alpine", "Main.java",
        "javac -d /build /workspace/Main.java && exec java -cp /build Main", True,
    ),
    "c": ("gcc:14", "main.c", "gcc /workspace/main.c -o /build/program && exec /build/program", True),
    "cpp": ("gcc:14", "main.cpp", "g++ /workspace/main.cpp -o /build/program && exec /build/program", True),
}

# The docker command copies the proxies of the user's config.json, with their password, into every container,
# but not over a variable that is already set. Empty values keep them out.
NO_PROXIES = [
    word for kind in ("HTTP", "HTTPS", "FTP", "NO", "ALL")
    for word in ("--env", f"{kind}_PROXY=", "--env", f"{kind.lower()}_proxy=")
]

ALIASES = {
    "py": "python", "python3": "python",
    "js": "javascript", "node": "javascript", "nodejs": "javascript",
    "c++": "cpp", "cxx": "cpp", "c plus plus": "cpp",
}


def normalize_language(language: str) -> str:
    name = (language or "python").strip().lower()
    return ALIASES.get(name, name)


def is_docker_available() -> bool:
    """True when the Docker engine answers. The docker command alone also exists while the engine is stopped."""
    try:
        return egress.run(["docker", "version"], capture_output=True, timeout=5).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def image_reference(language: str) -> str:
    tag = LANGUAGES[language][0]
    return f"{tag}@{IMAGES[tag]}"


def _command(name: str, language: str, source: Path, timeout_seconds: float) -> list[str]:
    _, _, script, builds = LANGUAGES[language]
    build_folder = ["--tmpfs", "/build:rw,exec,nosuid,nodev,size=64m,mode=1777"] if builds else []
    return [
        "docker", "run", "--rm", "--name", name,
        "--pull", "never",  # the server never downloads an image by itself
        "--network", "none",
        "--user", "65534:65534",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--read-only",
        "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777",
        *build_folder,
        "--shm-size", "16m",
        "--memory", f"{MEMORY_LIMIT_MB}m",
        "--memory-swap", f"{MEMORY_LIMIT_MB}m",  # the same number means no swap on top
        "--cpus", "1",
        "--pids-limit", str(PROCESS_LIMIT),
        "--ulimit", "nofile=1024:1024",
        "--ulimit", "core=0:0",
        "--log-driver", "none",  # otherwise Docker also writes all output to its own disk
        "--volume", f"{source}:/workspace:ro",
        "--workdir", "/tmp",  # programs that write to the current or home folder still work
        "--env", "HOME=/tmp",
        *NO_PROXIES,
        "--init",
        "--entrypoint", "timeout",  # a second clock inside, in case this server dies while the code runs
        image_reference(language),
        "-s", "KILL", str(int(timeout_seconds) + 10), "sh", "-c", script,
    ]


def _remove(name: str, attempts: int = 1) -> None:
    """Stopping the docker command does not stop its container, so remove it by name."""
    problem = ""
    for attempt in range(attempts):
        if attempt:
            time.sleep(1)
        try:
            result = egress.run(["docker", "rm", "--force", name], capture_output=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as error:
            problem = str(error)
            continue
        message = os.fsdecode(result.stderr or b"").strip()
        if "No such container" in message:  # already gone, or Docker is still busy creating it
            problem = ""
        elif result.returncode == 0:
            return
        else:
            problem = message
    if problem:
        log.error(f"Container {name} may still be running: {problem}")


class _CappedPipe:
    """Reads one output stream while the program runs and keeps only the first MAX_OUTPUT_BYTES."""

    def __init__(self, on_overflow):
        # On its own thread: Docker cannot remove a container while nobody reads its output.
        self._stopper = threading.Thread(target=on_overflow, name="sandbox-stop", daemon=True)
        self._kept = bytearray()
        self.overflowed = False
        self._read_end, self.write_end = os.pipe()
        self._thread = threading.Thread(target=self._drain, name="sandbox-output", daemon=True)
        self._thread.start()

    def _drain(self) -> None:
        with open(self._read_end, "rb", buffering=0) as stream:
            while chunk := stream.read(65536):
                room = MAX_OUTPUT_BYTES - len(self._kept)
                self._kept += chunk[:room]
                if len(chunk) > room and not self.overflowed:
                    self.overflowed = True
                    self._stopper.start()
                # Keep reading and throwing away, so that the docker command can end.

    def finish(self) -> str:
        os.close(self.write_end)
        self._thread.join(timeout=10)
        if self.overflowed:
            self._stopper.join(timeout=40)
        return self._kept.decode("utf-8", errors="replace")


def _run_container(name: str, command: list[str], timeout_seconds: float) -> tuple[int | None, str, str, bool]:
    """Returns exit code (None after a timeout), stdout, stderr and whether there was too much output."""
    pipes = []
    returncode, finished = None, False
    ended = threading.Event()

    def watch() -> None:  # Docker's containers are not our children, so the emergency stop cannot end them itself
        while not ended.wait(0.3):
            if isolation.stopped():
                _remove(name)
                return

    threading.Thread(target=watch, name="sandbox-emergency-stop", daemon=True).start()
    try:
        for _ in range(2):
            pipes.append(_CappedPipe(lambda: _remove(name)))
        try:
            returncode = egress.run(
                command, stdin=subprocess.DEVNULL, stdout=pipes[0].write_end, stderr=pipes[1].write_end,
                timeout=timeout_seconds,
            ).returncode
            finished = returncode == 0
        except subprocess.TimeoutExpired:
            pass
    finally:
        ended.set()
        if not finished:  # before reading the rest: a live container keeps the pipes open
            _remove(name, attempts=3 if returncode is None else 1)
        texts = [pipe.finish() for pipe in pipes]
    return returncode, texts[0], texts[1], any(pipe.overflowed for pipe in pipes)


def _audit_kill(name: str, language: str, reason: str) -> bool:
    try:
        from backend import audit

        audit.record(
            "sandbox.kill", actor="sandbox", outcome="info", target=name, reason=reason, details={"language": language}
        )
        return True
    except (ImportError, AuditUnavailable) as error:
        log.error(f"The audit log did not record that {name} was stopped ({reason}): {error}")
        return False


def execute_code(
    code: str,
    language: str = "python",
    timeout_seconds: int = TIMEOUT_SECONDS,
    working_directory: str | None = None,
) -> dict:
    """
    Run source code and return success, stdout, stderr and language, plus "sandbox" once Docker was used.

    `working_directory` is accepted for older callers and ignored: the code never sees a folder of this computer.
    """
    language = normalize_language(language)

    def result(success: bool, stdout: str, stderr: str, **extra) -> dict:
        return {"success": success, "stdout": stdout, "stderr": stderr, "language": language, **extra}

    if language not in LANGUAGES:
        return result(
            False, "", f"Unsupported language: {language}. Supported languages: python, java, javascript, c, cpp"
        )
    if isolation.stopped():
        return result(False, "", "The emergency stop is on, so no program is started.")
    if refused := code_runner.refusal(language):
        return result(False, "", refused)
    if not is_docker_available():
        problem = "Docker is not available. Please install Docker Desktop and make sure it is running."
        if code_runner.settings()["start_docker"]:
            problem = code_runner.open_docker()
        if problem:
            return result(False, "", problem)

    name = f"sovereign-sandbox-{uuid.uuid4().hex}"
    if not code_runner.record_run(name, language):
        return result(False, "", "The audit log cannot be written, so the code was not run.")
    try:
        with tempfile.TemporaryDirectory(prefix="sovereign_sandbox_", ignore_cleanup_errors=True) as private:
            # Other users of this computer cannot enter `private`. The container's user must be able to read `source`.
            source = Path(private).resolve() / "source"
            source.mkdir()
            source.chmod(0o755)
            file = source / LANGUAGES[language][1]
            file.write_bytes(code.encode("utf-8"))
            file.chmod(0o644)
            command = _command(name, language, source, timeout_seconds)
            returncode, stdout, stderr, overflowed = _run_container(name, command, timeout_seconds)
    except Exception as error:
        log.error(f"The sandbox failed: {error}")
        return result(False, "", str(error), sandbox="docker")

    if returncode == 125 and "No such image" in stderr:
        stderr = (
            "The sandbox image is not on this computer yet. "
            "The owner can download it on the Set-up page, or with: "
            f"docker pull {image_reference(language)}"
        )

    if isolation.stopped():
        reason, message = "emergency stop", "Stopped: the emergency stop was pressed."
    elif overflowed:
        reason, message = "output limit", f"Stopped: the program printed more than {MAX_OUTPUT_BYTES} bytes."
    elif returncode is None:
        reason, message = "time limit", f"Execution timed out after {timeout_seconds} seconds."
    elif returncode == 137:  # SIGKILL. Docker does not say who sent it once the container is removed.
        reason = "killed, most likely by the memory limit"
        message = f"The program was killed, most likely because it needed more than {MEMORY_LIMIT_MB} MB of memory."
    else:
        return result(returncode == 0, stdout, stderr, sandbox="docker")

    if not _audit_kill(name, language, reason):
        return result(
            False, "", f"{message}\nThe audit log could not be written, so the output is withheld.", sandbox="docker"
        )
    return result(False, stdout, f"{message}\n{stderr}", sandbox="docker")


def execute_python_code(
    code_string: str, timeout_seconds: int = TIMEOUT_SECONDS, working_directory: str | None = None
) -> dict:
    return execute_code(code_string, "python", timeout_seconds, working_directory)
