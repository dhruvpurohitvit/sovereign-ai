"""The Privacy Proof: it reports what happened, never more, and leaves private words out."""

import re
import socket
import sys
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient

from backend import api, audit, auth, egress, isolation, model_config, ollama_guard, proof, rag_engine, routes_proof
from backend.contracts import AuditUnavailable, IsolationError
from backend.db import db
from conftest import TEST_PASSWORD, TEST_USER
from tests.test_retrieval import FakeEmbedder

BASE = "/admin/proof"
ROUTES = [("GET", ""), ("POST", "/self-test"), ("GET", "/report")]
NAMES = list(proof.TESTS)
CONNECTION, DATAGRAM, LOOKUP, CHILD, DOCUMENTS, TOOL = NAMES
HOSTILE = "<script>alert(1)</script>"


@pytest.fixture(autouse=True)
def own_log(monkeypatch, tmp_path):
    """An audit log of its own, and none of the slow or system-wide checks unless a test asks for them."""
    monkeypatch.setenv("SOVEREIGN_DB_PATH", str(tmp_path / "log" / "test.db"))
    (tmp_path / "log").mkdir()
    monkeypatch.setattr(ollama_guard, "problem", lambda: "it is a test")


@pytest.fixture
def firewall():
    egress.install()
    yield
    egress.uninstall()


@pytest.fixture
def client():
    with TestClient(api.app) as test_client:
        test_client.post("/auth/login", json={"username": TEST_USER, "password": TEST_PASSWORD})
        yield test_client


@pytest.fixture
def engine(monkeypatch, tmp_path):
    monkeypatch.setattr(rag_engine, "SentenceTransformer", FakeEmbedder)
    made = rag_engine.LocalRAGEngine(str(tmp_path / "index"), str(tmp_path))
    monkeypatch.setattr(rag_engine, "get_rag_engine", lambda: made)
    return made


def state(name):
    return next(row for row in proof._state() if row["name"].startswith(name))


# ------------------------------------------------------------------- routes

@pytest.mark.parametrize("method, path", ROUTES)
def test_only_the_owner_gets_in(client, method, path):
    client.cookies.clear()
    assert client.request(method, BASE + path).status_code == 401
    for role in ("member", "guest"):
        db.ensure_user(f"proof_{role}", role, "", auth.hash_password(TEST_PASSWORD))
        api.sharing.set_role(f"proof_{role}", role)
        client.post("/auth/login", json={"username": f"proof_{role}", "password": TEST_PASSWORD})
        assert client.request(method, BASE + path).status_code == 403


def test_the_page_the_self_test_and_the_report(client, monkeypatch, engine):
    monkeypatch.setattr(isolation, "prove", lambda spec: None)
    assert client.get(BASE).json()["self_test"] is None
    assert "no finished self-test" in client.get(f"{BASE}/report").text

    results = client.post(f"{BASE}/self-test").json()["results"]
    assert {row["name"]: row["result"] for row in results} == dict.fromkeys(NAMES, "passed")
    page = client.get(BASE).json()
    assert page["self_test"]["results"] == results and page["self_test"]["by"] == TEST_USER
    assert page["counts"]["blocked"] == page["counts"]["self_test"] == 3
    assert {row["kind"] for row in page["blocked"]} == {"Connection", "Datagram", "Name lookup"}

    answer = client.get(f"{BASE}/report")
    assert answer.headers["content-disposition"].endswith('.html"')
    assert "default-src 'none'" in answer.headers["content-security-policy"]
    assert all(row["reason"] in answer.text for row in results if "'" not in row["reason"])


def test_one_self_test_at_a_time(client):
    with routes_proof._testing:
        assert client.post(f"{BASE}/self-test").status_code == 409


def test_no_audit_log_no_proof(client, monkeypatch):
    def refuse(*_, **__):
        raise AuditUnavailable("disk full")

    ran = []
    monkeypatch.setattr(proof, "TESTS", {"x": lambda: ran.append(1)})
    monkeypatch.setattr(audit, "record", refuse)
    assert client.post(f"{BASE}/self-test").status_code == 503 and not ran
    assert not routes_proof._testing.locked()
    monkeypatch.setattr(audit, "entries", refuse)
    assert client.get(BASE).status_code == client.get(f"{BASE}/report").status_code == 503


# ----------------------------------------------------------- never too much

def test_the_test_address_is_one_the_firewall_refuses():
    assert not egress.is_local_ip(proof.ADDRESS)


@pytest.mark.parametrize("name", [CONNECTION, DATAGRAM, LOOKUP])
def test_the_firewall_refuses_and_records(firewall, name):
    assert proof.TESTS[name]()[0] == "passed"
    assert audit.read(event="egress.blocked")[-1]["target"].startswith((proof.ADDRESS, proof.NAME))


@pytest.mark.parametrize("name", [CONNECTION, DATAGRAM, LOOKUP])
def test_without_the_firewall_nothing_is_sent(monkeypatch, name):
    monkeypatch.setattr(socket, "socket", None)  # using either would raise
    monkeypatch.setattr(socket, "getaddrinfo", None)
    assert proof.TESTS[name]()[0] == "FAILED"


@pytest.mark.parametrize("outcome", [None, ConnectionRefusedError("refused by the other side"),
                                     TimeoutError(), socket.gaierror(1, "no such name")])
def test_an_attempt_the_firewall_let_through_has_failed(monkeypatch, outcome):
    """Being offline is not the same as being protected."""
    def attempt():
        if outcome:
            raise outcome

    monkeypatch.setattr(egress, "is_installed", lambda: True)
    assert proof._must_be_refused(attempt)[0] == "FAILED"


def test_an_address_that_counts_as_local_is_not_tried(monkeypatch):
    monkeypatch.setattr(egress, "is_installed", lambda: True)
    monkeypatch.setattr(proof, "ADDRESS", "192.0.2.1")  # reserved for examples, and private to Python
    assert proof._must_be_refused(pytest.fail)[0] == "not tested here"


def test_the_isolated_program(monkeypatch):
    def fail(spec):
        raise IsolationError(r"C:\Users\someone\secret.exe could not be started")

    monkeypatch.setattr(isolation, "prove", fail)
    monkeypatch.setattr(sys, "platform", "darwin")
    assert proof._isolated_child()[0] == "not tested here"
    monkeypatch.setattr(sys, "platform", "linux")
    result, reason = proof._isolated_child()
    assert result == "FAILED" and "secret" not in reason
    monkeypatch.setattr(isolation, "stopped", lambda: True)
    assert proof._isolated_child()[0] == "not tested here"


@pytest.mark.skipif(sys.platform != "win32", reason="Linux needs user namespaces: see test_isolation.py")
def test_the_real_probe(firewall):
    assert proof._isolated_child()[0] == "passed"


def test_other_users_documents(engine, monkeypatch):
    assert proof._other_users_documents()[0] == "passed"
    assert engine.collection.count() == 0  # the notes are gone

    search = engine.search
    owners = []
    monkeypatch.setattr(engine, "search", lambda text, owner: owners.append(owner) or search(text, owners[0]))
    assert proof._other_users_documents()[0] == "FAILED"
    monkeypatch.setattr(engine, "search", lambda text, owner: [])
    assert proof._other_users_documents()[0] == "not tested here"  # finding nothing at all proves nothing
    assert engine.collection.count() == 0


def test_documents_without_the_search_model(monkeypatch):
    def missing():
        raise FileNotFoundError("C:/private/path")

    monkeypatch.setattr(rag_engine, "get_rag_engine", missing)
    result, reason = proof._other_users_documents()
    assert result == "not tested here" and "private" not in reason


def test_a_tool_without_permission(monkeypatch):
    assert proof._tool_without_permission()[0] == "passed"
    monkeypatch.setattr(proof.Registry, "granted", lambda *_: frozenset(proof.Capability))
    assert proof._tool_without_permission()[0] == "FAILED"
    monkeypatch.setattr(proof.Registry, "register", lambda *_: None)  # refused, but for another reason
    assert proof._tool_without_permission()[0] == "not tested here"


def test_a_test_that_breaks_is_not_passed(monkeypatch):
    def broken():
        raise RuntimeError("words from a document")

    monkeypatch.setattr(proof, "TESTS", {"x": broken})
    row, = proof.self_test("owner")
    assert row["result"] == "not tested here" and "RuntimeError" in row["reason"] and "words" not in row["reason"]
    assert proof._history()["self_test"]["results"] == [row]


# ---------------------------------------------------------------- the state

def test_state_of_the_firewall_and_the_emergency_stop(firewall):
    assert state("Outbound")["good"] is True and state("Emergency")["value"] == "off"
    egress.uninstall()
    assert state("Outbound")["good"] is False
    isolation.stop_all(actor="test")
    try:
        assert state("Emergency")["value"] == "on"
    finally:
        isolation.allow_again(actor="test")
    assert proof._history()["exceptions"][0]["what"] == "Emergency stop taken back"


def test_ollama_counts_as_isolated_only_when_that_was_checked(monkeypatch):
    def broken():
        raise OSError("no registry")

    monkeypatch.setattr(model_config, "OLLAMA_URL", ollama_guard.URL)
    monkeypatch.setattr(sys, "platform", "linux")
    assert proof._ollama()[0] == "not isolated"
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ollama_guard, "ACTIVE", False)
    assert proof._ollama()[0] == "not isolated"
    monkeypatch.setattr(ollama_guard, "ACTIVE", True)
    assert proof._ollama() == ("not isolated", False, "It is a test.")
    monkeypatch.setattr(ollama_guard, "problem", broken)
    assert proof._ollama()[:2] == ("unknown", False)
    monkeypatch.setattr(ollama_guard, "problem", lambda: None)
    assert proof._ollama()[:2] == ("isolated", True)
    for other in ("http://127.0.0.1:9", "http://192.168.1.5:11434"):
        monkeypatch.setattr(model_config, "OLLAMA_URL", other)
        assert proof._ollama()[0] == "not isolated"


def test_a_changed_audit_entry_shows():
    for _ in range(3):
        audit.record("x", actor="a", outcome="info")
    assert state("Audit")["value"] == "intact"
    audit.path().write_bytes(audit.path().read_bytes().replace(b'"actor":"a"', b'"actor":"b"', 1))
    row = state("Audit")
    assert (row["value"], row["good"]) == ("BROKEN", False) and "Entry 1 " in row["detail"]


def test_profile_and_web_search(monkeypatch):
    monkeypatch.delenv("SOVEREIGN_PROFILE", raising=False)
    assert state("Profile")["value"] == "confidential" and state("Web search")["value"] == "not available"


# ----------------------------------------------------------------- the log

def test_private_words_in_the_log_stay_there():
    record = audit.record
    for target, reason in [("john-zebra.example.com:443", "connection to"), ("1.2.3.4:443", "connection to"),
                           ("[zebra]:x", "connection to"), ("zebra.example.com", "name lookup to"),
                           (r"C:\zebra\will.exe", "child process not"), ("::1:53", "datagram to")]:
        record("egress.blocked", actor="system", outcome="refused", target=target, reason=reason)
    record("egress.window", actor="system", outcome="allowed", target="internet", reason="Model hub (host): zebra.gguf")
    record("search.fetch", actor="ann", outcome="allowed", target="zebra.example.com", reason="zebra")
    record("search.fetch", actor="ann", outcome="refused", reason="zebra")
    record("mcp.approve", actor="ann", outcome="allowed", target="files", details={"files": {r"C:\zebra": "x"}})
    for outcome, reason in [("allowed", "the probe could not reach any network"),
                            ("refused", r"x was not started: there is no folder 'C:\zebra'"),
                            ("refused", "x was not started: the emergency stop is on"),
                            ("refused", "x was not started: the network test was not clearly refused (zebra)")]:
        record("child.start", actor="server", outcome=outcome, target="mcp:notes", reason=reason,
               details={"program": r"C:\zebra\x.exe"})

    data, html = proof.overview(), proof.report()
    for text in (str(data), html):
        assert not re.search("zebra|will.exe", text)
        assert "1.2.3.4 port 443" in text
    assert data["counts"] == {"blocked": 6, "self_test": 0, "exceptions": 3, "children": 4}
    assert [row["started"] for row in data["children"]] == [False, False, False, True]  # newest first
    assert "emergency stop" in data["children"][1]["probe"] and "not clearly" in data["children"][0]["probe"]
    assert data["exceptions"][-1]["what"] == "Internet window: Model hub (host)"


def test_only_the_newest_are_listed_and_all_are_counted():
    audit.record_many({"event": "egress.blocked", "actor": "system", "outcome": "refused", "target": f"1.2.3.4:{n}",
                       "reason": "connection to"} for n in range(1, 61))
    data = proof.overview()
    assert data["counts"]["blocked"] == 60 and len(data["blocked"]) == proof.SHOWN
    assert data["blocked"][0]["target"] == "1.2.3.4 port 60"


# -------------------------------------------------------------- the report

class Tags(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found, self.attributes = set(), set()

    def handle_starttag(self, tag, attrs):
        self.found.add(tag)
        self.attributes |= {name for name, _ in attrs}


def test_the_report_is_one_file_with_everything_escaped(monkeypatch, tmp_path):
    row = {"name": HOSTILE, "result": HOSTILE, "reason": HOSTILE}
    audit.record("proof.self_test", actor=HOSTILE, outcome="info", details={"results": [row]})
    audit.record("child.start", actor="server", outcome="allowed", target=HOSTILE)
    audit.record("tool.grant", actor=HOSTILE, outcome="allowed", target=HOSTILE)
    audit.record("egress.window", actor="system", outcome="allowed", reason=HOSTILE)
    monkeypatch.setattr(proof, "_version", lambda: HOSTILE)
    monkeypatch.setattr(proof.platform, "machine", lambda: HOSTILE)
    gaps = tmp_path / "gaps.md"
    gaps.write_text(f"# x\n\n## Threats\n\n### 1. {HOSTILE}\n\n{HOSTILE}\n\n## Later\n\nnot this\n", encoding="utf-8")
    monkeypatch.setattr(proof, "THREAT_MODEL", gaps)
    html = proof.report()
    tags = Tags()
    tags.feed(html)
    assert not tags.found & {"script", "img", "link", "a", "iframe", "object", "form"}
    assert not tags.attributes & {"src", "href", "onclick", "onload"} and "url(" not in html
    assert html.count("&lt;script&gt;") >= 11 and "not this" not in html


def test_the_real_threat_model_is_in_the_report_and_no_promise_is_made(monkeypatch):
    titles = [title for title, _ in proof.known_gaps()]
    assert len(titles) >= 9 and all(title[0].isdigit() for title in titles)
    html = proof.report()
    assert "Not isolated" in html and "Name lookups by that Ollama" in html
    assert not re.search("hipaa|unhackable|100 ?% secure", html, re.IGNORECASE)

    monkeypatch.setattr(proof, "THREAT_MODEL", proof.ROOT / "missing.md")
    assert "the known gaps cannot be listed" in proof.report()
