"""
Where code runs, as the owner chose it on the Set-up page: in Docker, or in the browser (Python only).

In Docker every run gets a throwaway container without network and without the user's files (tools/docker_sandbox.py).
This module holds the choice, opens Docker when it is needed, and downloads the language boxes the owner switched on.
Docker is opened only after the owner switched that on, and it is never stopped or restarted from here.
"""

from collections import deque
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time

from backend import audit, egress, isolation
from backend.contracts import AuditUnavailable
from backend.logger import get_logger

log = get_logger("code_runner")

# language: its name on the page, the image, and about how much of the disk it takes in megabytes
LANGUAGES = {
    "python": ("Python", "python:3.12-alpine", 83),
    "javascript": ("JavaScript", "node:22-alpine", 232),
    "java": ("Java", "eclipse-temurin:21-jdk-alpine", 552),
    "c": ("C and C++", "gcc:14", 2140),
}
START_SECONDS = 150
DOWNLOAD_SECONDS = 3600

_downloads: dict[str, str] = {}  # language: "working", or why it failed
_lock = threading.Lock()


def settings() -> dict:
    """{"run_code": "docker" or "browser", "docker_languages": [...], "start_docker": bool}"""
    from backend.sharing import Sharing
    from backend.store import DEFAULT_DB_PATH

    stored = Sharing(DEFAULT_DB_PATH).settings()
    return {key: stored[key] for key in ("run_code", "docker_languages", "start_docker")}


def refusal(language: str) -> str:
    """Why this language does not run on the server, or ""."""
    chosen = settings()
    if chosen["run_code"] == "browser":
        return ("Code runs in the browser here, with the button under the code, and only Python can do that. "
                "The owner can switch to Docker on the Set-up page.")
    group = "c" if language == "cpp" else language
    if group not in chosen["docker_languages"]:
        return f"{LANGUAGES[group][0]} is switched off. The owner can switch it on on the Set-up page."
    return ""


# ------------------------------------------------------------------- Docker

def _app() -> list[str]:
    """The command that opens Docker, or [] when it is not installed or needs an administrator."""
    if sys.platform == "win32":
        program = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Docker", "Docker", "Docker Desktop.exe")
        return [program] if os.path.isfile(program) else []
    if sys.platform == "darwin":
        return ["open", "-g", "-a", "Docker"] if os.path.isdir("/Applications/Docker.app") else []
    return []


def docker_state() -> str:
    from backend.tools import docker_sandbox

    if docker_sandbox.is_docker_available():
        return "running"
    return "stopped" if shutil.which("docker") or _app() else "missing"


def open_docker() -> str:
    """Open Docker Desktop and wait until it answers. Returns why that did not work, or ""."""
    from backend.tools import docker_sandbox

    with _lock:  # two runs at once must not open it twice
        if docker_sandbox.is_docker_available():
            return ""
        command = _app()
        if not command:
            return ("Docker is not installed." if not shutil.which("docker") else
                    "Docker is not running, and on this computer only an administrator can start it.")
        try:
            egress.open_docker(command)
        except OSError as error:
            return f"Docker could not be opened: {error.strerror or type(error).__name__}"
        end = time.monotonic() + START_SECONDS
        while time.monotonic() < end:
            if isolation.stopped():
                return "The emergency stop is on, so no program is started."
            if docker_sandbox.is_docker_available():
                return ""
            time.sleep(2)
    return "Docker was opened, but it does not answer yet. Look at its window, then try again."


# ---------------------------------------------------------------- languages

def _reference(language: str) -> str:
    from backend.tools.docker_sandbox import IMAGES

    tag = LANGUAGES[language][1]
    return f"{tag}@{IMAGES[tag]}"


def ready() -> set[str]:
    """The languages whose box is on this computer."""
    wanted = {_reference(language): language for language in LANGUAGES}
    try:
        found = egress.run(["docker", "image", "ls", "--digests", "--format", "{{.Repository}}:{{.Tag}}@{{.Digest}}"],
                           capture_output=True, timeout=10).stdout or b""
    except (OSError, subprocess.TimeoutExpired):
        return set()
    # An image pulled by its digest has no tag, so only the name and the digest count.
    have = {_untagged(line) for line in os.fsdecode(found).split()}
    return {language for reference, language in wanted.items() if _untagged(reference) in have}


def _untagged(reference: str) -> str:
    name, _, digest = reference.partition("@")
    return f"{name.rsplit(':', 1)[0]}@{digest}"


def download(language: str, *, actor: str) -> None:
    """Fetch one language's box in the background, after the owner's click. Docker checks it against its digest."""
    with _lock:
        if _downloads.get(language) == "working":
            return
        audit.record("docker.download", actor=actor, outcome="allowed", target=_reference(language))
        _downloads[language] = "working"
    threading.Thread(target=_download, args=(language,), name=f"docker-{language}", daemon=True).start()


def _download(language: str) -> None:
    problem = "The download failed."
    try:
        done = egress.run(["docker", "pull", "--quiet", _reference(language)], capture_output=True, timeout=DOWNLOAD_SECONDS)
        problem = "" if done.returncode == 0 else os.fsdecode(done.stderr or b"").strip()[-300:] or problem
    except subprocess.TimeoutExpired:
        problem = "The download took too long. Switch it on again to continue."
    except OSError:
        problem = "Docker is not installed."
    finally:
        with _lock:
            _downloads[language] = problem


def languages(chosen: list[str], running: bool) -> list[dict]:
    """For the page."""
    here = ready() if running else set()
    found = []
    for language, (label, _, megabytes) in LANGUAGES.items():
        state = _downloads.get(language, "")
        found.append({"id": language, "label": label, "megabytes": megabytes, "on": language in chosen, "ready": language in here,
                      "downloading": state == "working", "problem": "" if language in here or state == "working" else state})
    return found


# ------------------------------------------------------------------ the log

def record_run(name: str, language: str) -> bool:
    """Every run is written down before it starts. False: it could not be, so the code must not run."""
    try:
        audit.record("sandbox.run", actor="sandbox", outcome="allowed", target=name,
                     reason="In Docker, without network and without the user's files", details={"language": language})
        return True
    except AuditUnavailable as error:
        log.error(f"The audit log cannot be written, so {name} was not started: {error}")
        return False


def recent_runs(limit: int = 10) -> list[dict]:
    """Newest first. The code itself is not in the log."""
    return [{"at": entry["at"], "language": entry["details"].get("language", "")}
            for entry in deque(audit.entries(event="sandbox.run"), maxlen=limit)][::-1]
