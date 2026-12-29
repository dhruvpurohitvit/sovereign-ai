"""
The broker against a real TLS server on this computer. Nothing here reaches the internet: the resolver is injected
and answers with public addresses, and the injected `connect` notes the address and dials the local server instead.
"""

import gzip
import json
import shutil
import socket
import socketserver
import ssl
import sys
import threading
import time
from pathlib import Path

import pytest

from backend import egress
from backend.websearch import broker
from backend.websearch.broker import Refused, check_url, fetch, is_public

PUBLIC, PUBLIC_2 = "93.184.215.14", "2606:2800:21f:cb07:6820:80da:af6b:8b2c"
HOSTS = {"www.example.org", "other.example.net"}
HTML = b"Content-Type: text/html; charset=utf-8\r\n"


def openssl():
    program = shutil.which("openssl")
    git = shutil.which("git")
    if not program and git:  # Git for Windows brings one, but not on the PATH
        root = Path(git).resolve().parents[1]
        program = next((str(path) for path in (root / "mingw64/bin/openssl.exe", root / "usr/bin/openssl.exe",
                                               root.parent / "mingw64/bin/openssl.exe") if path.exists()), None)
    return program or pytest.skip("openssl is needed to make the test certificate")


class Server(socketserver.ThreadingTCPServer):
    """Answers every request with the bytes of `routes[path]`, or lets a function write them."""

    daemon_threads = True

    def __init__(self, context):
        super().__init__(("127.0.0.1", 0), None)
        self.context, self.routes, self.requests = context, {}, []

    def finish_request(self, request, client_address):
        try:
            with self.context.wrap_socket(request, server_side=True) as secure:
                head = b""
                while b"\r\n\r\n" not in head:
                    head += secure.recv(4096) or b"\r\n\r\n"
                self.requests.append(head.decode())
                answer = self.routes[head.split(b" ")[1].decode()]
                answer(secure) if callable(answer) else secure.sendall(answer)
                secure.unwrap()
        except (OSError, LookupError):
            pass  # the client gave up, which is what several tests want


def ok(body, headers=HTML):
    return b"HTTP/1.1 200 OK\r\n" + headers + b"Content-Length: %d\r\n\r\n" % len(body) + body


def redirect(location):
    return f"HTTP/1.1 302 Found\r\nLocation: {location}\r\nContent-Length: 0\r\n\r\n".encode()


@pytest.fixture(scope="module")
def certificate(tmp_path_factory):
    folder = tmp_path_factory.mktemp("tls")
    egress.run([
        openssl(), "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "2",
        "-subj", "/CN=test", "-addext", "subjectAltName=DNS:www.example.org,DNS:other.example.net",
        "-keyout", str(folder / "key.pem"), "-out", str(folder / "cert.pem"),
    ], check=True, capture_output=True, timeout=60)
    return folder


@pytest.fixture
def server(certificate):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate / "cert.pem", certificate / "key.pem")
    with Server(context) as server:
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        yield server
        server.shutdown()


@pytest.fixture
def web(server, certificate):
    """Calls fetch with a resolver from a table. `web.dialled` lists the addresses it connected to."""
    trust = ssl.create_default_context(cafile=str(certificate / "cert.pem"))

    def connect(address, timeout):
        call.dialled.append(address)
        return socket.create_connection(server.server_address, timeout)

    def resolve(host):
        call.lookups.append(host)
        answer = call.names[host]
        return answer(host) if callable(answer) else answer

    def call(url="https://www.example.org/", hosts=HOSTS, **options):
        return fetch(url, hosts, **{"resolve": resolve, "connect": connect, "context": trust, **options})

    call.names = {"www.example.org": [PUBLIC], "other.example.net": [PUBLIC_2]}
    call.dialled, call.lookups, call.routes, call.requests = [], [], server.routes, server.requests
    return call


def code(call, *args, **options):
    with pytest.raises(Refused) as caught:
        call(*args, **options)
    return caught.value.code


# --------------------------------------------------------------- a request

def test_a_page_comes_back(web):
    web.routes["/a?q=1"] = ok("Grüße".encode())
    assert web("https://www.example.org/a?q=1#part") == {
        "url": "https://www.example.org/a?q=1#part", "type": "text/html", "text": "Grüße"}
    assert web.dialled == [(PUBLIC, 443)]


def test_the_request_says_nothing_about_the_user(web, monkeypatch):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "https_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://user:pass@127.0.0.1:9")
    web.routes["/"] = redirect("https://other.example.net/b")
    web.routes["/b"] = ok(b"x", HTML + b"Set-Cookie: id=1\r\n")
    web()
    assert web.requests[1].split("\r\n") == [
        "GET /b HTTP/1.1", "Host: other.example.net", "User-Agent: Mozilla/5.0 (compatible)",
        "Accept: text/html, text/plain, application/json", "Accept-Encoding: gzip", "Connection: close", "", ""]


# ------------------------------------------------------------------- URLs

@pytest.mark.parametrize("url", [
    "http://www.example.org/", "ftp://www.example.org/", "file:///etc/passwd", "//www.example.org/", "www.example.org",
    "",
    "https://user@www.example.org/", "https://user:pw@www.example.org/", "https://www.example.org@evil.example/",
    "https://www.example.org:8443/", "https://www.example.org:80/", "https://www.example.org:/",
    "https://www.example.org\\@evil.example/", "https://www.example.org/ x", "https://www.example.org/\r\nX: 1",
    "https://www.example.org/\u00e9", "https://ex\u0430mple.org/", "https://localhost/", "https://example.org./",
    "https://127.0.0.1/", "https://127.1/", "https://2130706433/", "https://0x7f000001/", "https://0x7f.0.0.0x1/",
    "https://0177.0.0.1/", "https://169.254.169.254/latest/meta-data/", "https://[::1]/", "https://[::ffff:127.0.0.1]/",
    "https://[fe80::1%25eth0]/", "https://[/", "https://-a.example.org/", "https://a_b.example.org/", None, 5,
    "https://www.example.org/" + "a" * broker.MAX_URL,
])
def test_an_address_that_is_not_plain_https_is_refused(web, url):
    assert code(check_url, url) == code(web, url) == "url"
    assert not web.lookups and not web.dialled


def test_acceptable_addresses():
    assert check_url("HTTPS://WWW.Example.org:443") == ("www.example.org", "/")
    assert check_url("https://xn--bcher-kva.example/a/../b?c=d&e#f") == ("xn--bcher-kva.example", "/a/../b?c=d&e")


def test_a_host_that_is_not_on_the_list_is_not_even_looked_up(web):
    assert code(web, "https://sub.www.example.org/") == "host"
    assert code(web, hosts=set()) == "host"
    assert not web.lookups


# -------------------------------------------------------------- addresses

@pytest.mark.parametrize("address", [
    "127.0.0.1", "127.9.9.9", "0.0.0.0", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.100.100.200",
    "192.0.0.192", "168.63.129.16", "224.0.0.1", "239.1.1.1", "240.0.0.1", "255.255.255.255", "192.0.2.1", "198.18.0.1",
    "198.51.100.1", "203.0.113.1", "192.88.99.1",
    "::", "::1", "::ffff:127.0.0.1", "::ffff:93.184.215.14", "::127.0.0.1", "fe80::1", "fe80::1%eth0", "fc00::1",
    "fd00:ec2::254", "fec0::1", "ff02::1", "2002:7f00:1::", "2001::1", "2001:db8::1", "64:ff9b::7f00:1",
    "64:ff9b::a9fe:a9fe", "64:ff9b:1::1", "100::1", "not an address", "",
    "2130706433", "0177.0.0.1", "0x7f.0.0.1", "127.1",
])
def test_addresses_that_are_not_public_are_refused(web, address):
    assert not is_public(address)
    web.names["www.example.org"] = [PUBLIC, address]  # one is enough, wherever it stands
    assert code(web) == "private"
    assert not web.dialled


@pytest.mark.parametrize("address", [PUBLIC, PUBLIC_2, "8.8.8.8", "2a00:1450:4001:800::200e", "64:ff9b::808:808"])
def test_public_addresses_pass(address):
    assert is_public(address)


def test_the_real_resolver_refuses_this_computer():
    assert broker._resolve("localhost")
    assert code(broker._addresses, "localhost", broker._resolve) == "private"


def test_a_name_that_changes_between_check_and_connect_changes_nothing(web):
    answers = iter([[PUBLIC], ["127.0.0.1"], ["127.0.0.1"]])
    web.names["www.example.org"] = lambda host: next(answers)
    web.routes["/"] = ok(b"fine")
    assert web()["text"] == "fine"
    assert web.lookups == ["www.example.org"] and web.dialled == [(PUBLIC, 443)]  # one lookup, and that address
    assert code(web) == "private"  # the next request checks again


def test_an_unknown_name(web):
    def missing(host):
        raise socket.gaierror("no such name")

    web.names["www.example.org"] = missing
    assert code(web) == "name"
    web.names["www.example.org"] = []
    assert code(web) == "name"


def test_the_next_checked_address_is_tried_when_one_fails(web, server):
    web.routes["/"] = ok(b"fine")
    web.names["www.example.org"] = [PUBLIC_2, PUBLIC]
    dialled = []

    def connect(address, timeout):
        dialled.append(address[0])
        if address[0] == PUBLIC_2:
            raise ConnectionRefusedError
        return socket.create_connection(server.server_address, timeout)

    assert web(connect=connect)["text"] == "fine"
    assert dialled == [PUBLIC_2, PUBLIC]


def test_tls_verifies_the_name_and_the_issuer(web):
    web.routes["/"] = ok(b"secret")
    web.names["wrong.example.com"] = [PUBLIC]
    assert code(web, "https://wrong.example.com/", hosts={"wrong.example.com"}) == "certificate"
    assert code(web, context=ssl.create_default_context()) == "certificate"
    assert web.requests == []


# -------------------------------------------------------------- redirects

def test_a_redirect_is_followed_and_checked_from_the_start(web):
    web.routes["/"] = redirect("next")
    web.routes["/next"] = redirect("https://other.example.net/last")
    web.routes["/last"] = ok(b"end")
    assert web()["url"] == "https://other.example.net/last"
    assert web.lookups == ["www.example.org", "www.example.org", "other.example.net"]
    assert web.dialled == [(PUBLIC, 443), (PUBLIC, 443), (PUBLIC_2, 443)]


@pytest.mark.parametrize("location, expected", [
    ("https://127.0.0.1/", "url"),
    ("https://169.254.169.254/latest/meta-data/", "url"),
    ("https://2852039166/", "url"),
    ("https://0251.0376.0251.0376/", "url"),
    ("https://[::ffff:169.254.169.254]/", "url"),
    ("http://www.example.org/", "url"),
    ("http://127.0.0.1/", "url"),
    ("https://user@other.example.net/", "url"),
    ("file:///etc/passwd", "url"),
    ("https://[/", "url"),
    ("https://evil.example.com/", "host"),
    ("https://other.example.net/", "private"),
])
def test_a_redirect_to_a_forbidden_place_is_refused(web, location, expected):
    web.names["other.example.net"] = ["169.254.169.254"]
    web.routes["/"] = redirect(location)
    assert code(web) == expected
    assert web.dialled == [(PUBLIC, 443)]


def test_the_number_of_redirects_is_limited(web):
    web.routes["/"] = redirect("/")
    assert code(web) == "redirects"
    assert len(web.dialled) == broker.MAX_REDIRECTS + 1


# --------------------------------------------------------- what comes back

@pytest.mark.parametrize("headers", [
    b"Content-Type: application/pdf\r\n", b"Content-Type: image/svg+xml\r\n", b"Content-Type: text/css\r\n",
    b"Content-Type: nonsense\r\n", b"",
])
def test_other_content_types_are_refused(web, headers):
    web.routes["/"] = ok(b"x", headers)
    assert code(web) == "type"


@pytest.mark.parametrize("kind", broker.TYPES)
def test_text_types_pass(web, kind):
    web.routes["/"] = ok(b"{}", f"Content-Type: {kind}\r\n".encode())
    assert web()["type"] == kind


def test_other_status_codes_are_refused(web):
    web.routes["/"] = b"HTTP/1.1 404 Not Found\r\n" + HTML + b"\r\nx"
    assert code(web) == "status"


def test_a_large_page_is_refused(web):
    web.routes["/"] = ok(b"a" * broker.MAX_BODY)
    assert len(web()["text"]) == broker.MAX_BODY
    web.routes["/"] = ok(b"a" * (broker.MAX_BODY + 1))
    assert code(web) == "size"


def test_a_page_without_a_length_that_never_ends_is_refused(web):
    def endless(connection):
        connection.sendall(b"HTTP/1.1 200 OK\r\n" + HTML + b"\r\n")
        while True:
            connection.sendall(b"a" * 65536)

    web.routes["/"] = endless
    assert code(web) == "size"


def test_packed_pages_and_a_gzip_bomb(web):
    packed = HTML + b"Content-Encoding: gzip\r\n"
    web.routes["/"] = ok(gzip.compress(b"hello"), packed)
    assert web()["text"] == "hello"
    bomb = gzip.compress(b"\0" * (50 * broker.MAX_BODY))
    assert len(bomb) < broker.MAX_BODY  # so only the limit on the unpacked size can stop it
    web.routes["/"] = ok(bomb, packed)
    assert code(web) == "size"
    web.routes["/"] = ok(b"not gzip", packed)
    assert code(web) == "encoding"
    for name in (b"br", b"deflate", b"gzip, gzip"):
        web.routes["/"] = ok(b"x", HTML + b"Content-Encoding: " + name + b"\r\n")
        assert code(web) == "encoding"


def test_an_odd_charset_is_not_used(web):
    web.routes["/"] = ok("é".encode("windows-1252"), b"Content-Type: text/plain; charset=windows-1252\r\n")
    assert web()["text"] == "é"
    web.routes["/"] = ok(b"\\u0041", b"Content-Type: text/plain; charset=unicode_escape\r\n")
    assert web()["text"] == "\\u0041"


@pytest.mark.parametrize("start", [
    b"HTTP/1.1 200 OK\r\n" + HTML + b"Content-Length: 1000\r\n\r\n",
    b"HTTP/1.1 200 OK\r\nX: ",
    b"",
])
def test_a_slow_drip_is_cut_off(web, start):
    def drip(connection):
        connection.sendall(start)
        while True:
            connection.sendall(b"a")  # each byte arrives well before a normal socket timeout
            time.sleep(0.05)

    web.routes["/"] = drip
    begin = time.monotonic()
    assert code(web, seconds=1) == "timeout"
    assert time.monotonic() - begin < 10


def test_the_time_covers_all_redirects_together(web):
    def slow(connection):
        time.sleep(0.5)
        connection.sendall(redirect("/"))

    web.routes["/"] = slow
    assert code(web, seconds=1.2) == "timeout"


def test_a_server_that_talks_nonsense(web):
    web.routes["/"] = b"SSH-2.0-OpenSSH\r\n\r\n"
    assert code(web) == "connection"
    web.routes["/"] = lambda connection: None
    assert code(web) == "connection"


# ------------------------------------------------------------- the process

def start(command, lines, **options):
    return egress.run(command, input="".join(json.dumps(line) + "\n" for line in lines), text=True, timeout=60,
                      capture_output=True, **options)


def test_the_protocol_of_the_real_process():
    # Only requests that are refused before a name lookup, so that nothing is sent.
    done = start([sys.executable, "-I", "-S", broker.__file__], [
        {"hosts": ["example.org"]},
        {"url": "http://example.org/"}, {"url": "https://169.254.169.254/"}, {"url": "https://example.com/"},
    ])
    assert [json.loads(line) for line in done.stdout.splitlines()] == [
        {"ok": False, "error": "url"}, {"ok": False, "error": "url"}, {"ok": False, "error": "host"}]


def test_it_needs_nothing_from_sovereign():
    program = ("import sys, runpy; runpy.run_path(sys.argv[1]); "
               "print([name for name in sys.modules if name.split('.')[0] in ('backend', 'sqlite3', 'requests')])")
    done = start([sys.executable, "-I", "-S", "-c", program, broker.__file__], [])
    assert done.stdout.strip() == "[]"
