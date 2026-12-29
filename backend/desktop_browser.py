"""
The one browser that desktop control may use: Chrome with an empty profile of its own.

The user's own Chrome stays out of reach. It holds their sign-ins, and shows Sovereign itself, where an agent could press
"Allow". Which window is which is read from the command line of its process, every time.
What a page says is outside text, like everything in a window. Whoever signs in to a site in this browser gives the
agent that sign-in too.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
from pathlib import Path
from urllib.parse import quote

from backend.contracts import PolicyDenied
from backend.db import DEFAULT_DB_PATH

KEY = "Sovereign.SeparateChrome"
PROGRAM = "Separate Chrome.exe"  # what the user sees; no such file exists
ADDRESS_BAR = "Address and search bar"
SEARCH = "https://duckduckgo.com/?q="
_FOLDER = f"--user-data-dir={Path(DEFAULT_DB_PATH).absolute().parent / 'browser'}"
_PRIVATE = ("localhost", "*.localhost", "*.local", "*.internal", "127.*", "10.*", "192.168.*", "169.254.*", "0.0.0.0",
            *(f"172.{number}.*" for number in range(16, 32)), "*:*:*")  # the last one is every IPv6 address
_OUTER = {"co", "com", "org", "net", "ac", "gov", "edu"}  # as in example.co.uk


def find() -> str:
    """Where Chrome is, or ""."""
    for name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        path = os.path.join(os.environ.get(name) or "?", "Google", "Chrome", "Application", "chrome.exe")
        if os.path.isfile(path):
            return path
    return ""


def is_ours(command_line: list[str]) -> bool:
    return _FOLDER in command_line[1:]


def is_public(url: str) -> bool:
    """Whether a link leads to an ordinary site, and not to this computer or network."""
    found = re.match(r"https?://([^/?#@\\:]+)(:\d+)?([/?#]|$)", url)
    return bool(found) and _public_name(found[1])


def _public_name(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        # The last part of a real name has a letter first, so 127.1 and 0x7f.1 are out as well.
        return re.fullmatch(r"([\w-]+\.)+[^\W\d_][\w-]+", host) is not None and \
            not host.lower().endswith((".local", ".localhost", ".internal", ".home", ".lan"))


def address(target: str, prompt: str) -> str:
    """The site, when the user named it. Everything else is searched for, so that no invented address is opened."""
    found = re.fullmatch(r"(?:https?://)?((?:[\w-]+\.)+[\w-]+)(/\S*)?", target.strip())
    if found:
        parts = found[1].lower().split(".")
        if not _public_name(found[1]):
            raise PolicyDenied("Addresses on this computer or network are not opened.")
        name = parts[-3] if len(parts) > 2 and parts[-2] in _OUTER else parts[-2]
        path = found[2] or ""
        if name in re.findall(r"[\w-]+", prompt.lower()) and path in prompt:
            return f"https://{found[1]}{path}"
    return SEARCH + quote(target.strip()[:300])


def command(url: str = "about:blank") -> list[str]:
    folder = Path(_FOLDER.partition("=")[2])
    settings = folder / "Default" / "Preferences"
    if not settings.exists():
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(json.dumps({"credentials_enable_service": False, "download": {"prompt_for_download": True},
                                        "profile": {"password_manager_enabled": False}}))
    rules = ", ".join(f"MAP {name} ~NOTFOUND" for name in _PRIVATE)
    return [find(), _FOLDER, "--no-first-run", "--no-default-browser-check", "--disable-sync", "--disable-extensions",
            f"--host-resolver-rules={rules}", url]
