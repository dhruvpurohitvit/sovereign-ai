"""
Keeps Sovereign's own Ollama off the network on Windows.

backend/egress.py cannot see what another program does, so Windows Firewall has
to block Ollama itself. Sovereign runs a private copy of it (.sovereign/ollama,
on its own port): the block then never affects the Ollama you use elsewhere.

    1. The administrator approves one firewall rule per program, once.
    2. Before every start the rules are read back, and the private copy tries to
       reach a public address. If that is not refused, Ollama does not start.
    3. Downloading a model uses a second, temporary Ollama that is stopped
       afterwards. The one that sees chats never goes online.

Still open: Windows looks up names through its own DNS service, which a rule on
Ollama does not cover. Linux and macOS are not isolated yet.

SOVEREIGN_OFFLINE_GUARD=0 turns this off together with the outbound firewall.
Only the standard library is needed here, plus psutil: the launcher uses it too.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

ACTIVE = sys.platform == "win32" and os.environ.get("SOVEREIGN_OFFLINE_GUARD", "1").strip().lower() not in (
    "0", "false", "no", "off")
FOLDER = Path(__file__).resolve().parent.parent / ".sovereign" / "ollama"
PROGRAM = FOLDER / "ollama.exe"
ADDRESS = "127.0.0.1:11500" if ACTIVE else "127.0.0.1:11434"
URL = f"http://{ADDRESS}"

# Everything except this computer (127.0.0.0/8 and ::1), so the local network is blocked as well.
BLOCKED_V4 = ("0.0.0.0-126.255.255.255", "128.0.0.0-255.255.255.255")
BLOCKED_V6 = ("::", "::2-ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff")
_POLICY = r"SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters\FirewallPolicy"
_NO_WINDOW = {"creationflags": 0x08000000} if sys.platform == "win32" else {}


def is_this_computer(ollama_host: str | None) -> bool:
    """False only when OLLAMA_HOST names another machine, which is then the operator's own choice."""
    if not ollama_host:
        return True
    host = urlparse(ollama_host if "://" in ollama_host else "http://" + ollama_host).hostname
    return host in (None, "localhost", "::1", "::", "0.0.0.0") or host.startswith("127.")


# ------------------------------------------------------------ the private copy

def refresh(installed: str) -> None:
    """Build the private copy, or rebuild it after Ollama was updated."""
    source = Path(installed).resolve()
    libraries = source.parent / "lib" / "ollama"
    if not libraries.is_dir():
        raise RuntimeError(f"{source} is not a complete Ollama installation. Install it from https://ollama.com/download")
    info = source.stat()
    stamp = json.dumps([str(source), info.st_size, info.st_mtime_ns])
    stamp_file = FOLDER / "source.json"
    if stamp_file.exists() and stamp_file.read_text(encoding="utf-8") == stamp:
        return
    for process in _our_processes():
        process.kill()
        process.wait(10)
    shutil.rmtree(FOLDER, ignore_errors=True)
    FOLDER.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, PROGRAM)
    shutil.copytree(libraries, FOLDER / "lib" / "ollama", copy_function=_link_or_copy, dirs_exist_ok=True)
    stamp_file.write_text(stamp, encoding="utf-8")  # last, so an interrupted copy is redone


def _link_or_copy(source, target):
    """The libraries take 3 GB. A hard link needs no space; programs are real copies with their own path."""
    if not str(source).lower().endswith(".exe"):
        try:
            os.link(source, target)
            return target
        except OSError:  # another drive
            pass
    return shutil.copy2(source, target)


def _our_processes() -> list:
    import psutil

    return [p for p in psutil.process_iter(["exe"]) if p.info["exe"] and Path(p.info["exe"]).is_relative_to(FOLDER)]


# ---------------------------------------------------------- the firewall rules

def _rule_blocks(rule: str, program: Path) -> bool:
    """Does this stored rule block all outgoing traffic of the program, with no extra condition that narrows it?"""
    fields: dict[str, list[str]] = {}
    for part in rule.split("|")[1:]:
        if part:
            key, _, value = part.partition("=")
            fields.setdefault(key, []).append(value)
    if set(fields) - {"Action", "Active", "Dir", "RA4", "RA6", "App", "Name", "Desc", "EmbedCtxt"}:
        return False
    return (
        fields.get("Action") == ["Block"] and fields.get("Active") == ["TRUE"] and fields.get("Dir") == ["Out"]
        and [app.lower() for app in fields.get("App", [])] == [str(program).lower()]
        and set(fields.get("RA4", [])) == set(BLOCKED_V4) and set(fields.get("RA6", [])) == set(BLOCKED_V6)
    )


def _stored_rules() -> list[str]:
    import winreg

    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _POLICY + r"\FirewallRules") as key:
        return [str(winreg.EnumValue(key, index)[1]) for index in range(winreg.QueryInfoKey(key)[1])]


def _firewall_is_on() -> bool:
    import winreg

    for profile in ("DomainProfile", "StandardProfile", "PublicProfile"):
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"{_POLICY}\{profile}") as key:
            if winreg.QueryValueEx(key, "EnableFirewall")[0] != 1:
                return False
    return True


def unblocked_programs() -> list[Path]:
    rules = _stored_rules()
    return [exe for exe in sorted(FOLDER.rglob("*.exe")) if not any(_rule_blocks(rule, exe) for rule in rules)]


def rules_script(programs: list[Path]) -> str:
    quote = lambda text: "'" + str(text).replace("'", "''") + "'"  # noqa: E731
    addresses = ",".join(quote(a) for a in BLOCKED_V4 + BLOCKED_V6)
    lines = ["$ErrorActionPreference='Stop'"]
    for exe in programs:
        name = quote("SovereignAI-" + hashlib.sha256(str(exe).lower().encode()).hexdigest()[:16])
        lines += [
            f"Remove-NetFirewallRule -Name {name} -ErrorAction SilentlyContinue",
            f"New-NetFirewallRule -Name {name} -DisplayName {quote('Sovereign AI: keep ' + exe.name + ' offline')} "
            f"-Group 'Sovereign AI' -Direction Outbound -Action Block -Program {quote(exe)} "
            f"-RemoteAddress {addresses} | Out-Null",
        ]
    return "\n".join(lines)


def ask_administrator() -> None:
    """
    Windows shows its own approval window. The commands travel inside the call,
    not in a script file that another program could change while you decide.
    """
    encoded = base64.b64encode(rules_script(unblocked_programs()).encode("utf-16-le")).decode()
    subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         "Start-Process powershell -Verb RunAs -Wait -WindowStyle Hidden "
         f"-ArgumentList '-NoProfile','-EncodedCommand','{encoded}'"],
        capture_output=True, check=False, timeout=300, **_NO_WINDOW,
    )


# --------------------------------------------------------------- proving it

def _probe(program: Path) -> str:
    """Make the program itself try to reach a public address, and return what it says."""
    try:
        result = subprocess.run(
            [str(program), "ls"], env=environment("http://1.1.1.1:443"), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=10, check=False, **_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return "timed out"
    return result.stdout + result.stderr


def problem() -> str | None:
    """Why the private Ollama may not start, or None when it is really cut off."""
    if not PROGRAM.exists():
        return "Sovereign's private copy of Ollama is missing"
    if not _firewall_is_on():
        return "Windows Firewall is turned off"
    missing = unblocked_programs()
    if missing:
        return "no Windows Firewall rule blocks " + ", ".join(exe.name for exe in missing)
    said = _probe(PROGRAM).lower()
    # "forbidden": the firewall refused it. "unreachable": this computer is offline, and the rules are in place.
    if "forbidden by its access permissions" in said or "unreachable" in said:
        return None
    return "a test connection to the internet was not refused, although the firewall rules exist"


# ------------------------------------------------------------------- running

def environment(address: str = ADDRESS) -> dict:
    # A local proxy would carry traffic past the firewall rule.
    env = {k: v for k, v in os.environ.items() if k.lower() not in ("http_proxy", "https_proxy", "all_proxy")}
    # NOPRUNE: two Ollamas share the model folder, so neither may tidy up the other's downloads.
    return dict(env, OLLAMA_HOST=address, OLLAMA_NOPRUNE="1")


def running() -> bool:
    """Is it our copy that answers on the port? Another program there must never receive a chat."""
    import psutil

    host, port = ADDRESS.split(":")
    listeners = [c.pid for c in psutil.net_connections("tcp")
                 if c.status == psutil.CONN_LISTEN and c.laddr.port == int(port) and c.laddr.ip in (host, "0.0.0.0")]
    if not listeners:
        return False
    if not {p.pid for p in _our_processes()}.issuperset(listeners):
        raise RuntimeError(f"another program is using port {port}, which Sovereign needs for its models")
    return _answers(ADDRESS)


def _answers(address: str) -> bool:
    try:
        with urllib.request.urlopen(f"http://{address}/api/version", timeout=2):
            return True
    except OSError:
        return False


def pull(installed: str, model: str, timeout: float, **kwargs) -> subprocess.CompletedProcess:
    """Download a model with a temporary Ollama that is stopped when it is done or out of time."""
    if not ACTIVE:
        return subprocess.run([installed, "pull", model], timeout=timeout, check=False, **kwargs)
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        address = "127.0.0.1:%d" % free.getsockname()[1]
    env = dict(os.environ, OLLAMA_HOST=address, OLLAMA_NOPRUNE="1")
    server = subprocess.Popen([installed, "serve"], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, **_NO_WINDOW)
    try:
        for _ in range(60):
            if _answers(address):
                break
            time.sleep(0.5)
        else:
            raise subprocess.TimeoutExpired([installed, "serve"], 30)
        return subprocess.run([installed, "pull", model], env=env, timeout=timeout, check=False, **kwargs)
    finally:
        server.kill()
        server.wait(10)
