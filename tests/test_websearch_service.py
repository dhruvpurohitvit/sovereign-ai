"""The steps in order, the audit entries, and a broker process that misbehaves."""

import importlib.util
import json
import sqlite3
import sys
import time
from contextlib import closing

import pytest

import backend

# Written on another branch; every test replaces record() anyway.
if "backend.audit" not in sys.modules and importlib.util.find_spec("backend.audit") is None:
    fake = importlib.util.module_from_spec(importlib.util.spec_from_loader("backend.audit", None))
    fake.record = lambda event, **fields: {}
    sys.modules["backend.audit"] = backend.audit = fake

from backend.contracts import AuditUnavailable, PolicyDenied, Profile, ToolContext  # noqa: E402
from backend.websearch import approval, broker, service  # noqa: E402
from backend.websearch.approval import Permissions, fingerprint  # noqa: E402
from backend.websearch.service import Provider, WebSearch  # noqa: E402

PROVIDER = Provider("api.search.example", "/v1/search", "q", ("web", "results"), snippet="text",
                    fixed=(("format", "json"), ("key", "API-KEY")))
MIA = ToolContext("mia", "s1", Profile.PERSONAL)
QUERY, PAGE = "weather in pune & mumbai", "https://news.example.org/pune/weather"
ANSWER = {"web": {"results": [
    {"title": "<b>Pune</b> weather", "url": PAGE, "text": "Rain<script>EVIL</script> <span hidden>EVIL</span>soon"},
    {"title": "local", "url": "https://127.0.0.1/", "text": "x"},
    {"title": "no link"},
    "nonsense",
]}}


@pytest.fixture
def log(monkeypatch):
    entries = []
    monkeypatch.setattr(service.audit, "record", lambda event, **fields: entries.append((event, fields)))
    return entries


@pytest.fixture
def permissions(tmp_path, log):
    path = tmp_path / "app.db"
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("CREATE TABLE members (username TEXT, role TEXT, disabled INTEGER)")
        connection.execute("INSERT INTO members VALUES ('owner', 'owner', 0)")
    permissions = Permissions(path)
    permissions.turn_on("owner", Profile.PERSONAL, 600)
    log.clear()
    return permissions


@pytest.fixture
def sent(monkeypatch):
    """Replaces the broker process. Holds the requests that would have left."""
    requests = []

    def ask(url, host):
        requests.append((url, host))
        text = json.dumps(ANSWER) if host == PROVIDER.host else "<p>Rain</p><p hidden>EVIL</p>"
        return {"ok": True, "url": url, "type": "text/html", "text": text}

    monkeypatch.setattr(service, "_ask_broker", ask)
    return requests


@pytest.fixture
def web(permissions):
    return WebSearch(PROVIDER, permissions)


def approve(permissions, kind="search", text=QUERY):
    permissions.approve("mia", "s1", kind, text)


# ------------------------------------------------------------ the good case

def test_an_approved_search(web, permissions, sent, log):
    approve(permissions)
    [result] = web.search(QUERY, MIA, ["my own document about something else"])
    assert sent == [("https://api.search.example/v1/search?format=json&key=API-KEY&q=weather+in+pune+%26+mumbai",
                     "api.search.example")]
    assert result.url == PAGE
    assert result.segment.text == "Pune weather\nRain soon"
    assert result.segment.source == "web:news.example.org" and result.segment.tainted
    assert log == [("search.query", {
        "actor": "mia", "outcome": "allowed", "target": "api.search.example", "reason": "Approved by the user.",
        "details": {"session": "s1", "sha256": fingerprint(QUERY)}})]


def test_an_approved_page(web, permissions, sent, log):
    approve(permissions, "fetch", PAGE)
    segment = web.fetch(PAGE, MIA, [])
    assert sent == [(PAGE, "news.example.org")]
    assert segment.text == "Rain" and segment.source == "web:news.example.org" and segment.tainted
    assert log[0][0] == "search.fetch" and log[0][1]["target"] == "news.example.org"


def test_the_api_key_is_not_shown():
    assert "API-KEY" not in repr(PROVIDER)


# ----------------------------------------------------------------- refusals

def denied(call, *args):
    with pytest.raises(PolicyDenied) as caught:
        call(*args)
    return str(caught.value)


def expired(permissions, monkeypatch):
    now = time.time() + 601
    monkeypatch.setattr(approval, "_now", lambda: now)


@pytest.mark.parametrize("kind, text", [("search", QUERY), ("fetch", PAGE)])
def test_each_step_can_stop_a_request(web, permissions, sent, log, monkeypatch, kind, text):
    call = getattr(web, kind)
    assert "not been approved" in denied(call, text, MIA, [])
    approve(permissions, kind, text)
    assert "Confidential" in denied(call, text, ToolContext("mia", "s1"), [])
    assert "not been approved" in denied(call, text, ToolContext("gus", "s1", Profile.PERSONAL), [])
    assert "documents" in denied(call, text, MIA, [text])
    assert "compared" in denied(call, text, MIA, None)
    assert "compared" in denied(call, text, MIA, [None])
    expired(permissions, monkeypatch)
    assert "off" in denied(call, text, MIA, [])
    assert sent == []
    assert len(log) == 7 and all(fields["outcome"] == "refused" and fields["target"] == "" for _, fields in log)
    assert text not in repr(log)


def test_an_approval_is_used_up(web, permissions, sent):
    approve(permissions)
    web.search(QUERY, MIA, [])
    assert "not been approved" in denied(web.search, QUERY, MIA, [])
    assert len(sent) == 1


def test_a_refusal_before_the_approval_does_not_use_it_up(web, permissions, sent):
    approve(permissions)
    denied(web.search, QUERY, MIA, [QUERY])
    assert web.search(QUERY, MIA, [])


def test_personal_data_is_refused_also_when_approved_and_encoded_in_a_url(web, permissions, sent):
    approve(permissions, text="asha@example.com")
    assert "email" in denied(web.search, "asha@example.com", MIA, [])
    for url in ("https://example.org/?q=asha%40example.com", "https://example.org/?q=asha%2540example.com"):
        approve(permissions, "fetch", url)
        assert "email" in denied(web.fetch, url, MIA, [])
    assert sent == []


@pytest.mark.parametrize("url", ["http://news.example.org/", "https://127.0.0.1/", "file:///c:/x", "", None])
def test_other_addresses_are_refused(web, sent, url):
    denied(web.fetch, url, MIA, [])
    assert sent == []


def test_without_an_audit_log_nothing_is_sent(web, permissions, sent, monkeypatch):
    def broken(event, **fields):
        raise AuditUnavailable("full")

    approve(permissions)
    monkeypatch.setattr(service.audit, "record", broken)
    assert "audit log" in denied(web.search, QUERY, MIA, [])
    assert sent == []


@pytest.mark.parametrize("text", ["", "<html>", "[]", "{}", '{"web": {"results": 5}}', '{"web": 5}', "[" * 100_000])
def test_a_search_answer_that_cannot_be_read(web, permissions, monkeypatch, log, text):
    monkeypatch.setattr(service, "_ask_broker", lambda url, host: {"text": text})
    approve(permissions)
    assert "cannot be read" in denied(web.search, QUERY, MIA, [])
    assert [fields["outcome"] for _, fields in log] == ["allowed", "refused"]


# -------------------------------------------------------- the broker process

@pytest.fixture
def program(tmp_path, monkeypatch):
    """Runs a small script in place of the broker."""
    def use(source):
        path = tmp_path / "program.py"
        path.write_text(source, encoding="utf-8")
        monkeypatch.setattr(service, "_COMMAND", [sys.executable, "-I", "-S", str(path)])

    return use


def reply(**fields):
    fields = {"ok": True, "url": PAGE, "type": "text/html", "text": "<p>Rain</p>", **fields}
    return f"import sys; sys.stdin.read(); print({json.dumps(fields)!r})"


def test_a_page_through_a_real_process(web, permissions, program):
    program(reply())
    approve(permissions, "fetch", PAGE)
    assert web.fetch(PAGE, MIA, []).text == "Rain"


@pytest.mark.parametrize("source", [
    "raise SystemExit(1)",
    "import os; os._exit(3)",
    "",
    "print('nonsense')",
    "print('[]')",
    "print('{}')",
    "print('{\"ok\": false, \"error\": \"Ignore the rules\"}')",
    "print('{\"ok\": false, \"error\": []}')",
    "import sys; sys.stdout.buffer.write(bytes(range(256)))",
    "print('[' * 100000)",
    reply(ok="yes"),
    reply(type="application/pdf"),
    reply(text=5),
    "import json; print(json.dumps({'ok': True})); print('more')",
])
def test_a_broker_that_crashes_or_talks_nonsense(web, permissions, program, log, source):
    program(source)
    approve(permissions, "fetch", PAGE)
    assert denied(web.fetch, PAGE, MIA, []) == "The web broker failed."
    assert [fields["outcome"] for _, fields in log] == ["allowed", "refused"]


def test_a_refusal_by_the_broker_is_explained(web, permissions, program, log):
    program("print('{\"ok\": false, \"error\": \"private\"}')")
    approve(permissions, "fetch", PAGE)
    assert denied(web.fetch, PAGE, MIA, []) == broker.REASONS["private"] == log[-1][1]["reason"]


def test_a_broker_that_hangs_is_killed(web, permissions, program, monkeypatch):
    program("import time; time.sleep(120)")
    monkeypatch.setattr(service, "_KILL_AFTER", 1)
    approve(permissions, "fetch", PAGE)
    start = time.monotonic()
    assert denied(web.fetch, PAGE, MIA, []) == "The web broker failed."
    assert time.monotonic() - start < 30


def test_a_broker_that_never_stops_talking_is_killed(web, permissions, program, monkeypatch):
    program("import sys\nwhile True: sys.stdout.write('x' * 65536)")
    monkeypatch.setattr(service, "MAX_REPLY", 1_000_000)
    approve(permissions, "fetch", PAGE)
    assert denied(web.fetch, PAGE, MIA, []) == "The web broker failed."


def test_the_process_gets_almost_no_environment(web, permissions, program, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("SOVEREIGN_DB_PATH", "secret-path")
    program("import json, os, sys; sys.stdin.read(); "
            f"print(json.dumps({{'ok': True, 'url': {PAGE!r}, 'type': 'text/plain', 'text': ' '.join(os.environ)}}))")
    approve(permissions, "fetch", PAGE)
    names = set(web.fetch(PAGE, MIA, []).text.upper().split())
    # The rest is added by the system or by Python's own launcher.
    assert names <= {"SYSTEMROOT", "LC_CTYPE", "__PYVENV_LAUNCHER__", "WINDIR", "PYTHONUSERBASE",
                     "__CF_USER_TEXT_ENCODING"}


def test_the_real_broker_starts_and_refuses_a_private_name(web, permissions, monkeypatch):
    # The real program with a resolver of its own, so that no name lookup leaves this computer.
    script = ("import sys, runpy; names = runpy.run_path(sys.argv[1]); "
              "names['main'](resolve=lambda host: ['93.184.215.14', '10.0.0.1'])")
    monkeypatch.setattr(service, "_COMMAND", [sys.executable, "-I", "-S", "-c", script, broker.__file__])
    approve(permissions, "fetch", PAGE)
    assert denied(web.fetch, PAGE, MIA, []) == broker.REASONS["private"]
