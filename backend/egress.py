"""
Outbound firewall for the Sovereign server process.

Everything a user types is answered by models on this machine. This module
makes that a rule the code enforces, not a promise: once installed, the
server process cannot open a network connection to anything except this
computer and the private network (Ollama on localhost, a LAN vLLM box).

Guests' messages arrive over the tunnel as *incoming* connections, which are
not affected. Only connections the server itself starts are checked.

The single exception is the host's Model hub: downloading model weights from
Hugging Face is an owner action, and the code that does it opens an explicit
`allowed(...)` window on its own thread, which closes by itself. Every refusal
and every window is written to storage/egress.jsonl.

This is the inner layer. It covers Python code, and it stops this process from
starting programs other than its own. It cannot see compiled libraries that open
connections themselves, or what an approved program (docker, ollama) does. Those
need a rule in the operating system: see docs/THREAT_MODEL.md.

    SOVEREIGN_OFFLINE_GUARD=0   turn the firewall off (not recommended)
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import platform
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlparse

_local = threading.local()
_lock = threading.Lock()
_installed = False
_hooked = False
_blocked: list[dict] = []
_blocked_count = 0
_allowed_hosts: set[str] = {"localhost", "localhost.localdomain", "ip6-localhost", ""}
MAX_BLOCKED_LOG = 50
MAX_LOG_BYTES = 5_000_000  # then it becomes egress.jsonl.1, replacing the older one


def _host_of(url: str | None) -> str | None:
    if not url:
        return None
    if "://" not in url:
        url = "http://" + url
    return (urlparse(url).hostname or "").lower() or None


def _configured_hosts() -> set[str]:
    """Hosts the operator pointed us at on purpose (a LAN Ollama or vLLM server)."""
    hosts = set()
    for name in ("OLLAMA_HOST", "OLLAMA_BASE_URL", "VLLM_BASE_URL"):
        host = _host_of(os.environ.get(name))
        if host and host not in ("0.0.0.0", "::"):
            hosts.add(host)
    return hosts


def is_local_ip(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_unspecified


def _host_allowed(host) -> bool:
    if host is None:
        return True
    if isinstance(host, bytes):
        host = host.decode("ascii", "ignore")
    host = str(host).strip("[]").lower()
    if host in _allowed_hosts or is_local_ip(host):
        return True
    return False


def _window_open() -> str | None:
    reason, deadline = getattr(_local, "window", (None, 0.0))
    return reason if time.monotonic() < deadline else None


def _log_path() -> Path:
    database = os.environ.get("SOVEREIGN_DB_PATH")
    folder = Path(database).parent if database else Path(__file__).resolve().parent.parent / "storage"
    return folder / "egress.jsonl"


def _record(action: str, target: str, reason: str) -> None:
    """Append one line to storage/egress.jsonl, so the history survives a restart."""
    global _blocked_count
    entry = {
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "action": action,
        "process": f"{os.path.basename(sys.executable)} ({os.getpid()})",
        "thread": threading.current_thread().name,
        "target": target,
        "reason": reason,
    }
    with _lock:
        if action == "blocked":
            _blocked_count += 1
            _blocked.append(entry)
            del _blocked[:-MAX_BLOCKED_LOG]
        try:
            path = _log_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size > MAX_LOG_BYTES:
                path.replace(path.with_suffix(".jsonl.1"))
            with path.open("a", encoding="utf-8") as file:
                file.write(json.dumps(entry) + "\n")
        except OSError as error:  # a full disk must not turn a refusal into a pass
            print(f"Outbound firewall: could not write its log: {error}", file=sys.stderr)
    try:
        from backend.logger import get_logger

        get_logger("egress").warning(f"Outbound firewall: {action}: {target} ({reason})")
    except Exception:
        pass


def _load_log() -> None:
    """Read back what earlier runs refused."""
    global _blocked_count
    found = []
    for path in (_log_path().with_suffix(".jsonl.1"), _log_path()):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                entry = json.loads(line)
            except ValueError:  # half a line after a power cut
                continue
            if entry.get("action") == "blocked":
                found.append(entry)
    _blocked_count = len(found)
    _blocked[:] = found[-MAX_BLOCKED_LOG:]


class OutboundBlocked(ConnectionRefusedError):
    pass


class ProcessBlocked(PermissionError):
    pass


def _permitted(host, target: str, what: str) -> bool:
    if _host_allowed(host):
        return True
    window = _window_open()
    if window:
        _record("allowed", target, f"{what} during: {window}")
        return True
    _record("blocked", target, f"{what} to an address outside this computer and the private network")
    return False


def _text(host) -> str:
    return host.decode("ascii", "replace") if isinstance(host, (bytes, bytearray)) else str(host)


def _check_address(sock, address) -> None:
    if sock.family not in (socket.AF_INET, socket.AF_INET6) or not address:
        return
    target = f"{_text(address[0])}:{address[1]}"
    if not _permitted(address[0], target, "connection" if sock.type == socket.SOCK_STREAM else "datagram"):
        raise OutboundBlocked(
            f"Sovereign blocked an outbound connection to {target}: "
            "this server only talks to models on this computer."
        )


def _check_lookup(host, *_) -> None:
    # Refusing the lookup itself keeps hostnames from leaking through DNS too.
    if isinstance(host, tuple):  # getnameinfo passes a whole address
        host = host[0]
    if not _permitted(host, _text(host), "name lookup"):
        raise socket.gaierror(socket.EAI_NONAME, f"Sovereign blocked a name lookup for {_text(host)}")


def _check_process(program, *details) -> None:
    if getattr(_local, "starting_child", False):
        return
    # subprocess.Popen passes (executable, args). The arguments can hold private text, so log only the program.
    command = program or (details[0] if details else "")
    if isinstance(command, (list, tuple)):
        command = command[0] if command else ""
    command = os.fsdecode(command) if isinstance(command, (bytes, os.PathLike)) else str(command)
    name = command.split('"')[1] if command.startswith('"') else command.split(" ")[0]
    _record("blocked", name or "unknown program", "child process not started by Sovereign's own launcher")
    raise ProcessBlocked(
        f"Sovereign did not start {name!r}: a child process has its own network access, "
        "so only backend.egress.run may start one."
    )


# Python reports these calls itself, from C, before they happen. Unlike replacing
# socket.socket.connect, this cannot be avoided by using another class or function.
_CHECKS = {
    "socket.connect": _check_address,  # also connect_ex
    "socket.sendto": _check_address,
    "socket.sendmsg": _check_address,
    "socket.getaddrinfo": _check_lookup,
    "socket.gethostbyname": _check_lookup,  # also gethostbyname_ex
    "socket.gethostbyaddr": _check_lookup,
    "socket.getnameinfo": _check_lookup,
    "subprocess.Popen": _check_process,
    "os.system": _check_process,
    "os.exec": _check_process,
    "os.posix_spawn": _check_process,
    "os.spawn": lambda mode, path, *_: _check_process(path),
    "os.startfile": _check_process,
    "_winapi.CreateProcess": _check_process,  # multiprocessing on Windows
}


def _audit_hook(event, args) -> None:
    check = _CHECKS.get(event)
    if check and _installed:
        check(*args)


def _guard_the_calls_python_does_not_report() -> None:
    """asyncio on Windows and multiprocessing on Linux go straight to C without an audit event."""

    def guard(owner, name, check):
        original = getattr(owner, name)

        def guarded(*args, **kwargs):
            if _installed:
                check(*args, **kwargs)
            return original(*args, **kwargs)

        setattr(owner, name, guarded)

    if sys.platform == "win32":
        from asyncio.windows_events import IocpProactor

        guard(IocpProactor, "connect", lambda self, conn, address: _check_address(conn, address))
        guard(IocpProactor, "sendto", lambda self, conn, buf, flags=0, addr=None: _check_address(conn, addr))
    else:
        from multiprocessing import util

        guard(util, "spawnv_passfds", lambda path, args, passfds: _check_process(path))


def require_guarded_loop() -> None:
    """
    uvloop connects from C, where no Python check can see it. ChromaDB installs
    it on Linux and uvicorn then prefers it, so refuse to run on it at all.
    """
    if not isinstance(asyncio.get_running_loop(), asyncio.BaseEventLoop):
        raise RuntimeError(
            "The outbound firewall cannot guard this event loop. Start the server with: uvicorn --loop asyncio"
        )


@contextmanager
def starting_child():
    """Let the current thread start one of Sovereign's own programs (docker, ollama). All others are refused."""
    _local.starting_child = True
    try:
        yield
    finally:
        _local.starting_child = False


def run(command: list[str], **kwargs) -> subprocess.CompletedProcess:
    with starting_child():
        return subprocess.run(command, **kwargs)


def enabled_by_config() -> bool:
    return os.environ.get("SOVEREIGN_OFFLINE_GUARD", "1").strip().lower() not in ("0", "false", "no", "off")


def install() -> bool:
    """Turn the firewall on for this process. Safe to call more than once."""
    global _installed, _hooked
    with _lock:
        if _installed:
            return True
        if not enabled_by_config():
            return False
        _allowed_hosts.update(_configured_hosts())
        platform.platform()  # runs "cmd /c ver" on Windows, then remembers the answer: no false alarm later
        _load_log()
        if not _hooked:  # an audit hook can never be removed, so add it once and switch it with _installed
            sys.addaudithook(_audit_hook)
            _guard_the_calls_python_does_not_report()
            _hooked = True
        _installed = True
    # Ask libraries that phone home to stay quiet as well (belt and braces).
    for name, value in {
        "ANONYMIZED_TELEMETRY": "False",
        "CHROMA_TELEMETRY": "False",
        "HF_HUB_DISABLE_TELEMETRY": "1",
        "DO_NOT_TRACK": "1",
        "LANGCHAIN_TRACING_V2": "false",
        "LANGSMITH_TRACING": "false",
        "TOKENIZERS_PARALLELISM": "false",
    }.items():
        os.environ[name] = value
    return True


def uninstall() -> None:
    global _installed
    _installed = False


def is_installed() -> bool:
    return _installed


@contextmanager
def allowed(reason: str, seconds: float = 60):
    """
    Let the current thread open connections to the internet (owner actions only).
    It ends with the block or after `seconds`, whichever comes first. A transfer
    that is already running may finish.
    """
    previous = getattr(_local, "window", (None, 0.0))
    _record("window opened", "internet", reason)
    _local.window = (reason, time.monotonic() + seconds)
    try:
        yield
    finally:
        _local.window = previous


def status() -> dict:
    with _lock:
        blocked, count = _blocked[-10:], _blocked_count
    return {
        "firewall_on": _installed,
        "allowed_destinations": "this computer and your private network only",
        "blocked_attempts": count,
        "recent_blocked": blocked,
    }
