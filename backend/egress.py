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
and every window is written to the audit log (backend/audit.py).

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
import re
import platform
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from contextlib import contextmanager
from urllib.parse import urlparse

from backend import audit
from backend.contracts import AuditUnavailable

_local = threading.local()
_lock = threading.RLock()  # a finalizer can be refused while its own thread holds this
_installed = False
_hooked = False
_blocked: list[dict] = []
_blocked_count = 0
_allowed_hosts: set[str] = {"localhost", "localhost.localdomain", "ip6-localhost", ""}
MAX_BLOCKED_LOG = 50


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


# Python calls these private, but they are not a home or office network. Teredo even leads to the internet.
_NOT_LOCAL = tuple(map(ipaddress.ip_network, ("240.0.0.0/4", "198.18.0.0/15", "2001::/32")))


def is_local_ip(value: str) -> bool:
    address, percent, zone = value.partition("%")
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if percent and (ip.version == 4 or not re.fullmatch(r"[\w-]+(\.\d+)?", zone)):  # "127.0.0.1%.example.com" is a name
        return False
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if any(ip in network for network in _NOT_LOCAL if network.version == ip.version):
        return False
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


def _shown(entry: dict) -> dict:
    """A refusal as status() reports it. An imported entry keeps its original time, process and thread."""
    details = entry["details"]
    return {
        "at": details.get("at", entry["at"]),
        "action": "blocked",
        "process": details.get("process", entry["process"]),
        "thread": details.get("thread", ""),
        "target": entry["target"],
        "reason": entry["reason"],
    }


def _record(event: str, target: str, reason: str) -> None:
    """Write to the audit log. Raises AuditUnavailable when an allowed action cannot be recorded."""
    global _blocked_count
    refused = event == "egress.blocked"
    details = {"thread": threading.current_thread().name}
    failure = None
    try:
        entry = audit.record(event, actor="system", outcome="refused" if refused else "allowed",
                             target=target, reason=reason, details=details)
    except AuditUnavailable as error:
        if not refused:
            raise
        failure = error  # a full disk must not turn a refusal into a pass
        entry = {"at": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()), "target": target, "reason": reason,
                 "process": f"{os.path.basename(sys.executable)} ({os.getpid()})", "details": details}
    if refused:
        with _lock:
            _blocked_count += 1
            _blocked.append(_shown(entry))
            del _blocked[:-MAX_BLOCKED_LOG]
    try:
        if failure:
            print(f"Outbound firewall: could not write a refusal to the audit log: {failure}", file=sys.stderr)
        from backend.logger import get_logger

        get_logger("egress").warning(f"Outbound firewall: {event}: {target} ({reason})")
    except Exception:
        pass


# What earlier versions wrote to egress.jsonl
_OLD_ACTIONS = {
    "blocked": ("egress.blocked", "refused"),
    "allowed": ("egress.allowed", "allowed"),
    "window opened": ("egress.window", "allowed"),
}


def _import_old_log() -> None:
    """
    Copy the entries of an egress.jsonl from an earlier version into the audit log, once. The old file is
    kept under another name, so lines that cannot be read are not lost either.
    """
    folder = audit.path().parent
    old_files = [folder / "egress.jsonl.1", folder / "egress.jsonl"]  # oldest first
    if not any(file.exists() for file in old_files):
        return
    lock = folder / "egress.import.lock"
    with audit.file_lock(lock):  # another process may be starting too
        # An import that was interrupted goes on where it stopped.
        done = {(entry["details"].get("file"), entry["details"].get("line"), entry["details"].get("at"))
                for entry in audit.entries() if entry["details"].get("imported") is True}
        for file in old_files:
            if not file.exists():
                continue
            items = []
            for number, line in enumerate(file.read_bytes().splitlines(), 1):
                try:
                    old = json.loads(line)
                    event, outcome = _OLD_ACTIONS[old["action"]]
                except (ValueError, KeyError, TypeError):  # half a line after a power cut
                    continue
                if (file.name, number, old.get("at")) in done:
                    continue
                details = {"imported": True, "file": file.name, "line": number,
                           **{key: old.get(key) for key in ("at", "process", "thread")}}
                items.append({"event": event, "actor": "system", "outcome": outcome, "details": details,
                              "target": old.get("target", ""), "reason": old.get("reason", "")})
            for start in range(0, len(items), 1000):
                audit.record_many(items[start:start + 1000])
            file.rename(file.with_name(f"{file.name}.imported-{time.time_ns()}"))
    try:
        lock.unlink()  # nothing is left to import, so it does not matter who still waits for it
    except OSError:
        pass


def _load_log() -> None:
    """Read back what earlier runs refused."""
    global _blocked_count
    count, recent = 0, deque(maxlen=MAX_BLOCKED_LOG)
    try:
        _import_old_log()
    except (OSError, AuditUnavailable) as error:  # tried again at the next start
        print(f"Outbound firewall: could not import egress.jsonl: {error}", file=sys.stderr)
    try:
        for entry in audit.entries(event="egress.blocked"):
            count += 1
            recent.append(_shown(entry))
    except AuditUnavailable as error:  # the firewall itself must still start
        print(f"Outbound firewall: could not read the audit log: {error}", file=sys.stderr)
    _blocked_count = count
    _blocked[:] = recent


class OutboundBlocked(ConnectionRefusedError):
    pass


class ProcessBlocked(PermissionError):
    pass


def _permitted(host, target: str, what: str) -> bool:
    if _host_allowed(host):
        return True
    window = _window_open()
    if window:
        _record("egress.allowed", target, f"{what} during: {window}")
        return True
    _record("egress.blocked", target, f"{what} to an address outside this computer and the private network")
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
    _record("egress.blocked", name or "unknown program", "child process not started by Sovereign's own launcher")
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


def open_app(key: str) -> None:
    """
    Open an app of the user as a click in the Start menu would. backend/desktop.py calls this for apps the owner has
    allowed. It is not a child of ours that we could confine: the app has the network access it always has.
    """
    _record("desktop.open", key, "an app the owner has allowed was opened")
    with starting_child():
        os.startfile(key if os.path.isabs(key) else f"shell:AppsFolder\\{key}")


def open_browser(command: list[str]) -> None:
    """Chrome with its own empty profile, for desktop control. Like open_app: it has network access, and is not confined."""
    _record("desktop.open", "separate Chrome", "the owner has allowed the separate browser")
    with starting_child():
        subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def open_docker(command: list[str]) -> None:
    """Docker Desktop, after the owner chose it on the Set-up page. It is the user's own program and has network access."""
    _record("docker.open", "Docker", "the owner has chosen Docker for running code")
    environment = {name: value for name, value in os.environ.items() if not name.startswith("SOVEREIGN_")}
    with starting_child():
        subprocess.Popen(command, env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)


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
    _record("egress.window", "internet", reason)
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
