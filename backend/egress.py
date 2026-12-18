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
`allowed(...)` window on its own thread. Nothing else, including any library
that tries to send telemetry, gets out.

    SOVEREIGN_OFFLINE_GUARD=0   turn the firewall off (not recommended)
"""

from __future__ import annotations

import ipaddress
import os
import socket
import threading
import time
from contextlib import contextmanager
from urllib.parse import urlparse

_local = threading.local()
_lock = threading.Lock()
_installed = False
_originals: dict = {}
_blocked: list[dict] = []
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
    return getattr(_local, "reason", None)


def _record(target: str) -> None:
    entry = {"target": target, "at": time.strftime("%Y-%m-%d %H:%M:%S"), "thread": threading.current_thread().name}
    with _lock:
        _blocked.append(entry)
        del _blocked[:-MAX_BLOCKED_LOG]
    try:
        from backend.logger import get_logger

        get_logger("egress").warning(f"Blocked an outbound connection to {target}")
    except Exception:
        pass


class OutboundBlocked(ConnectionRefusedError):
    pass


def _refuse(target: str):
    _record(target)
    return OutboundBlocked(
        f"Sovereign blocked an outbound connection to {target}: "
        "this server only talks to models on this computer."
    )


def _check_address(family, address) -> None:
    if family not in (socket.AF_INET, socket.AF_INET6) or _window_open():
        return
    host = address[0] if isinstance(address, tuple) and address else None
    if not _host_allowed(host):
        raise _refuse(f"{host}:{address[1] if len(address) > 1 else ''}")


def _guarded_connect(self, address):
    _check_address(self.family, address)
    return _originals["connect"](self, address)


def _guarded_connect_ex(self, address):
    _check_address(self.family, address)
    return _originals["connect_ex"](self, address)


def _guarded_getaddrinfo(host, *args, **kwargs):
    # Refusing the lookup itself keeps hostnames from leaking through DNS too.
    if not _window_open() and not _host_allowed(host):
        raise socket.gaierror(socket.EAI_NONAME, str(_refuse(str(host))))
    return _originals["getaddrinfo"](host, *args, **kwargs)


def enabled_by_config() -> bool:
    return os.environ.get("SOVEREIGN_OFFLINE_GUARD", "1").strip().lower() not in ("0", "false", "no", "off")


def install() -> bool:
    """Turn the firewall on for this process. Safe to call more than once."""
    global _installed
    with _lock:
        if _installed:
            return True
        if not enabled_by_config():
            return False
        _allowed_hosts.update(_configured_hosts())
        _originals["connect"] = socket.socket.connect
        _originals["connect_ex"] = socket.socket.connect_ex
        _originals["getaddrinfo"] = socket.getaddrinfo
        socket.socket.connect = _guarded_connect
        socket.socket.connect_ex = _guarded_connect_ex
        socket.getaddrinfo = _guarded_getaddrinfo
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
    with _lock:
        if not _installed:
            return
        socket.socket.connect = _originals["connect"]
        socket.socket.connect_ex = _originals["connect_ex"]
        socket.getaddrinfo = _originals["getaddrinfo"]
        _installed = False


def is_installed() -> bool:
    return _installed


@contextmanager
def allowed(reason: str):
    """Let the current thread reach the internet while the block runs (owner actions only)."""
    previous = getattr(_local, "reason", None)
    _local.reason = reason
    try:
        yield
    finally:
        _local.reason = previous


def status() -> dict:
    with _lock:
        blocked = list(_blocked)
    return {
        "firewall_on": _installed,
        "allowed_destinations": "this computer and your private network only",
        "blocked_attempts": len(blocked),
        "recent_blocked": blocked[-10:],
    }
