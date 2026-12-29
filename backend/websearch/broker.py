"""
The only part of Sovereign that fetches from the internet. It runs as a separate process.

The rule is that no child process runs without proven network isolation. This is the single exception, because the
network is its job. What limits it instead:

* It gets nothing worth stealing. The server sends it one list of hosts and one URL that a person approved. It has no
  documents, history, database path or keys of other services, and its environment is almost empty.
* It lives for one request, and the server kills it when the time is up.
* It only sends GET over https to port 443 of a host on the list, without cookies, credentials, referrer or proxy.
* It looks the name up once, refuses if ANY address is not on the public internet, and connects to the address
  it checked. TLS still verifies the host name, so a DNS answer that changes in between achieves nothing.
* Every redirect goes through all these checks again.
* Time, size, unpacked size and content type are limited. The page comes back as text and is never run or saved.
* It answers with a code from REASONS or a page, so it cannot put words of its own into an error message.

What does NOT limit it: the operating system. It runs as the same user, so if it were taken over (through a fault in
Python or OpenSSL) it could read that user's files and connect anywhere. Only a rule in the operating system can
close that.

Protocol, one JSON object per line: first {"hosts": ["example.org"]}, then {"url": "https://example.org/"}.
Each URL gets {"ok": true, "url", "type", "text"} or {"ok": false, "error": "<code>"}.

Standard library only and nothing from backend: it is started with `python -I -S`.
"""

from __future__ import annotations

import http.client
import io
import ipaddress
import json
import re
import socket
import ssl
import sys
import time
import zlib
from collections.abc import Callable, Collection
from urllib.parse import urljoin, urlsplit

SECONDS = 20.0  # for everything together, redirects included
CONNECT_SECONDS = 5.0  # per address
MAX_URL = 2048
MAX_BODY = 3_000_000  # bytes, before and after unpacking
MAX_REDIRECTS = 3
TYPES = ("text/html", "text/plain", "application/json")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible)",  # the same for everyone, and does not name Sovereign
    "Accept": ", ".join(TYPES),
    "Accept-Encoding": "gzip",
    "Connection": "close",
}

REASONS = {
    "url": "The address is not a plain https address.",
    "host": "The address leads to a site that was not approved.",
    "name": "The site was not found.",
    "private": "The address leads to a private or reserved network.",
    "certificate": "The site could not prove its identity.",
    "connection": "The connection failed.",
    "timeout": "The site took too long.",
    "redirects": "The site redirected too often.",
    "status": "The site did not return the page.",
    "type": "The page is not text.",
    "encoding": "The page is packed in a way that is not supported.",
    "size": "The page is too large.",
}

# The last label starts with a letter, so no spelling of an IP address fits: 127.0.0.1, 2130706433, 0x7f.1, 127.0.0.0x1.
_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])")

_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_PUBLIC_V6 = ipaddress.ip_network("2000::/3")
# Public by number and still refused. `is_global` differs between Python versions, so nothing here relies on it.
_REFUSED = [ipaddress.ip_network(text) for text in (
    "192.0.0.0/24",  # protocol assignments, includes Oracle's metadata address
    "192.88.99.0/24",  # old 6to4 relays
    "100.64.0.0/10",  # carrier NAT, Tailscale, and Alibaba's metadata address
    "168.63.129.16/32",  # Azure's metadata address
    "2001::/23",  # Teredo and others that wrap another address
    "2001:db8::/32",
    "2002::/16",  # 6to4 wraps an IPv4 address
    "3fff::/20",
)]

# bytes.decode accepts odd codecs such as punycode, which is very slow on purpose-made input.
_CHARSETS = frozenset("utf-8 windows-1250 windows-1251 windows-1252 windows-1253 windows-1254 windows-1256 iso-8859-2 "
                      "iso-8859-15 koi8-r shift_jis euc-jp euc-kr gb18030 gbk gb2312 big5".split())


class Refused(Exception):
    """`code` is a key of REASONS."""

    def __init__(self, code: str):
        super().__init__(REASONS[code])
        self.code = code


def check_url(url: str) -> tuple[str, str]:
    """(host, path with query) of an acceptable URL. Raises Refused."""
    # Printable ASCII only: a space, line break or backslash is read differently by different parsers.
    if not isinstance(url, str) or len(url) > MAX_URL or not re.fullmatch(r"[!-\[\]-~]+", url):
        raise Refused("url")
    try:
        parts = urlsplit(url)
    except ValueError:
        raise Refused("url") from None
    host = parts.netloc.lower().removesuffix(":443")  # anything else around the name, such as user@, fails below
    if parts.scheme != "https" or len(host) > 253 or not _HOST.fullmatch(host):
        raise Refused("url")
    return host, (parts.path or "/") + (f"?{parts.query}" if parts.query else "")


def is_public(text: str) -> bool:
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return False
    if address.version == 6:
        if address in _NAT64:  # how an IPv6-only network reaches an IPv4 site: what counts is the address inside
            return is_public(str(ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)))
        if address not in _PUBLIC_V6:  # leaves out loopback, link-local, private, multicast and IPv4-mapped
            return False
    return not (address.is_private or address.is_loopback or address.is_link_local or address.is_multicast
                or address.is_reserved or address.is_unspecified
                or any(address in network for network in _REFUSED if network.version == address.version))


def _resolve(host: str) -> list[str]:
    return [info[4][0] for info in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)]


def _addresses(host: str, resolve: Callable[[str], list[str]]) -> list[str]:
    try:
        found = list(dict.fromkeys(resolve(host)))
    except (OSError, UnicodeError):
        raise Refused("name") from None
    if not found:
        raise Refused("name")
    if not all(is_public(address) for address in found):
        raise Refused("private")
    return found


def _left(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise Refused("timeout")
    return left


class _Reader(io.RawIOBase):
    """Counts down one deadline. A socket's own timeout starts again with each byte, so a slow drip would never end."""

    def __init__(self, connection, deadline: float):
        self._connection, self._deadline = connection, deadline

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        self._connection.settimeout(_left(self._deadline))
        return self._connection.recv_into(buffer)


class _Socket:
    """As much of a socket as http.client needs."""

    def __init__(self, connection, deadline: float):
        self._connection, self._deadline = connection, deadline

    def sendall(self, data) -> None:
        self._connection.settimeout(_left(self._deadline))
        self._connection.sendall(data)

    def makefile(self, *_) -> io.BufferedReader:
        return io.BufferedReader(_Reader(self._connection, self._deadline))

    def close(self) -> None:
        pass  # http.client calls this before the body is read; _get closes the real one


def _connect(addresses: list[str], connect, deadline: float) -> socket.socket:
    for address in addresses:
        try:
            return connect((address, 443), min(CONNECT_SECONDS, _left(deadline)))
        except OSError:
            continue
    raise Refused("connection")


def _get(host: str, target: str, addresses: list[str], connect, context: ssl.SSLContext, deadline: float):
    """One request. Returns (location, None) for a redirect and (None, (type, text)) for a page."""
    with _connect(addresses, connect, deadline) as raw:
        raw.settimeout(_left(deadline))
        with context.wrap_socket(raw, server_hostname=host) as secure:
            client = http.client.HTTPConnection(host)
            client.auto_open = 0  # it must never connect by itself
            client.sock = _Socket(secure, deadline)
            client.putrequest("GET", target, skip_accept_encoding=True)
            for name, value in HEADERS.items():
                client.putheader(name, value)
            client.endheaders()
            response = client.getresponse()
            if response.status in (301, 302, 303, 307, 308):
                return response.headers.get("Location", ""), None
            if response.status != 200:
                raise Refused("status")
            return None, _page(response)


def _page(response: http.client.HTTPResponse) -> tuple[str, str]:
    # Not get_content_type(): it answers text/plain when the header is missing or broken.
    kind = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
    if kind not in TYPES:
        raise Refused("type")
    packing = response.headers.get("Content-Encoding", "identity").strip().lower()
    if packing not in ("identity", "gzip"):
        raise Refused("encoding")
    body = response.read(MAX_BODY + 1)
    if len(body) > MAX_BODY:
        raise Refused("size")
    if packing == "gzip":
        unpacker = zlib.decompressobj(wbits=31)
        try:
            body = unpacker.decompress(body, MAX_BODY + 1)  # stops there, however much the rest would become
        except zlib.error:
            raise Refused("encoding") from None
        if len(body) > MAX_BODY:
            raise Refused("size")
    charset = response.headers.get_content_charset("utf-8")
    return kind, body.decode(charset if charset in _CHARSETS else "utf-8", "replace")


def fetch(url: str, hosts: Collection[str], *, resolve=_resolve, connect=socket.create_connection,
          context: ssl.SSLContext | None = None, seconds: float = SECONDS) -> dict:
    """The page as {"url", "type", "text"}. Raises Refused. The keyword arguments are for tests."""
    deadline = time.monotonic() + seconds
    context = context or ssl.create_default_context()
    try:
        for _ in range(MAX_REDIRECTS + 1):
            host, target = check_url(url)
            if host not in hosts:
                raise Refused("host")
            location, page = _get(host, target, _addresses(host, resolve), connect, context, deadline)
            if page:
                return {"url": url, "type": page[0], "text": page[1]}
            try:
                url = urljoin(url, location)
            except ValueError:
                raise Refused("url") from None
    except TimeoutError:
        raise Refused("timeout") from None
    except ssl.SSLCertVerificationError:
        raise Refused("certificate") from None
    except (OSError, http.client.HTTPException, ValueError):
        raise Refused("connection") from None
    raise Refused("redirects")


def main(**options) -> None:
    hosts = frozenset(json.loads(sys.stdin.buffer.readline())["hosts"])
    for line in sys.stdin.buffer:
        try:
            reply = {"ok": True, **fetch(json.loads(line)["url"], hosts, **options)}
        except Refused as refusal:
            reply = {"ok": False, "error": refusal.code}
        sys.stdout.write(json.dumps(reply) + "\n")  # ASCII, whatever the console's encoding is
        sys.stdout.flush()


if __name__ == "__main__":
    main()
