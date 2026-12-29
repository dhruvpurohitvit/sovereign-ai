"""The owner's switch and the one-time approval."""

import importlib.util
import sqlite3
import sys

import pytest

import backend

# Written on another branch; every test replaces record() anyway.
if "backend.audit" not in sys.modules and importlib.util.find_spec("backend.audit") is None:
    fake = importlib.util.module_from_spec(importlib.util.spec_from_loader("backend.audit", None))
    fake.record = lambda event, **fields: {}
    sys.modules["backend.audit"] = backend.audit = fake

from backend import store  # noqa: E402
from backend.contracts import AuditUnavailable, PolicyDenied, Profile  # noqa: E402
from backend.websearch import approval  # noqa: E402
from backend.websearch.approval import APPROVAL_SECONDS, MAX_SWITCH_SECONDS, Permissions  # noqa: E402

PERSONAL, CONFIDENTIAL = Profile.PERSONAL, Profile.CONFIDENTIAL
QUERY = "weather in pune"


@pytest.fixture
def log(monkeypatch):
    entries = []
    monkeypatch.setattr(approval.audit, "record", lambda event, **fields: entries.append((event, fields)))
    return entries


@pytest.fixture
def clock(monkeypatch):
    now = [1_800_000_000.0]
    monkeypatch.setattr(approval, "_now", lambda: now[0])
    return now


@pytest.fixture
def main_db(tmp_path):
    path = tmp_path / "app.db"
    execute(path, "CREATE TABLE members (username TEXT PRIMARY KEY, role TEXT, disabled INTEGER NOT NULL DEFAULT 0)")
    execute(path, "INSERT INTO members (username, role) VALUES ('owner', 'owner'), ('mia', 'member'), ('gus', 'guest')")
    return path


@pytest.fixture
def permissions(main_db, log, clock):
    return Permissions(main_db)


def execute(path, statement):
    connection = sqlite3.connect(path) if path.name == "websearch.db" else store.connect(str(path))
    with connection:
        connection.execute(statement)
    connection.close()


# ------------------------------------------------------------------ switch

def test_it_is_off_until_the_owner_turns_it_on(permissions, log):
    assert permissions.status(PERSONAL) == {
        "available": True, "on": False, "until": None, "seconds_left": 0, "turned_on_by": None}
    assert permissions.turn_on("owner", PERSONAL, 600) == permissions.status(PERSONAL) == {
        "available": True, "on": True, "until": "2027-01-15T08:10:00+00:00", "seconds_left": 600,
        "turned_on_by": "owner"}
    assert log == [("search.switch", {"actor": "owner", "outcome": "allowed", "target": "on",
                                      "details": {"seconds": 600}})]


def test_it_turns_itself_off(permissions, clock):
    permissions.turn_on("owner", PERSONAL, 600)
    clock[0] += 599
    assert permissions.status(PERSONAL)["seconds_left"] == 1
    clock[0] += 1
    assert not permissions.status(PERSONAL)["on"]


@pytest.mark.parametrize("actor", ["mia", "gus", "nobody", "", "OWNER"])
def test_only_the_owner_can_turn_it_on(permissions, log, actor):
    with pytest.raises(PolicyDenied, match="owner"):
        permissions.turn_on(actor, PERSONAL, 60)
    assert not permissions.status(PERSONAL)["on"]
    assert log[0][1]["outcome"] == "refused"


def test_confidential_has_no_switch(permissions):
    with pytest.raises(PolicyDenied, match="Confidential"):
        permissions.turn_on("owner", CONFIDENTIAL, 60)
    permissions.turn_on("owner", PERSONAL, 60)
    status = permissions.status(CONFIDENTIAL)
    assert not status["available"] and not status["on"]


@pytest.mark.parametrize("seconds", [0, -1, MAX_SWITCH_SECONDS + 1, float("inf"), float("nan"), True, "60", None])
def test_the_time_has_limits(permissions, seconds):
    with pytest.raises(PolicyDenied, match="hours"):
        permissions.turn_on("owner", PERSONAL, seconds)
    assert not permissions.status(PERSONAL)["on"]


def test_turning_it_off_works_at_once_in_every_process_and_ends_approvals(permissions, main_db):
    other = Permissions(main_db)
    permissions.turn_on("owner", PERSONAL, 600)
    permissions.approve("mia", "s1", "search", QUERY)
    assert other.status(PERSONAL)["on"]
    other.turn_off("owner")
    assert not permissions.status(PERSONAL)["on"]
    assert not permissions.use("mia", "s1", "search", QUERY)


@pytest.mark.parametrize("change", ["role = 'member'", "disabled = 1"])
def test_it_ends_when_its_owner_loses_the_role(permissions, main_db, change):
    permissions.turn_on("owner", PERSONAL, 600)
    execute(main_db, f"UPDATE members SET {change} WHERE username = 'owner'")
    assert not permissions.status(PERSONAL)["on"]


def test_setting_the_clock_back_does_not_extend_it(permissions, clock):
    permissions.turn_on("owner", PERSONAL, 600)
    clock[0] -= 3600
    assert not permissions.status(PERSONAL)["on"]


@pytest.mark.parametrize("change", ["expires_at = 'never'", "expires_at = 9e12", "turned_on_at = 'x'"])
def test_a_changed_row_counts_as_off(permissions, main_db, change):
    permissions.turn_on("owner", PERSONAL, 600)
    execute(main_db.with_name("websearch.db"), f"UPDATE switch SET {change}")
    assert not permissions.status(PERSONAL)["on"]


@pytest.mark.parametrize("name", ["websearch.db"] if store.postgres else ["app.db", "websearch.db"])
def test_an_unreadable_database_counts_as_off(permissions, main_db, name):
    permissions.turn_on("owner", PERSONAL, 600)
    permissions.approve("mia", "s1", "search", QUERY)
    main_db.with_name(name).write_bytes(b"not a database" * 100)
    assert not permissions.status(PERSONAL)["on"]
    if name == "websearch.db":
        assert not permissions.use("mia", "s1", "search", QUERY)


def test_without_an_audit_log_it_stays_off_but_can_still_be_turned_off(permissions, monkeypatch):
    def broken(event, **fields):
        raise AuditUnavailable("full")

    permissions.turn_on("owner", PERSONAL, 60)
    monkeypatch.setattr(approval.audit, "record", broken)
    with pytest.raises(AuditUnavailable):
        permissions.turn_off("owner")
    assert not permissions.status(PERSONAL)["on"]
    with pytest.raises(AuditUnavailable):
        permissions.turn_on("owner", PERSONAL, 60)
    assert not permissions.status(PERSONAL)["on"]


# --------------------------------------------------------------- approvals

def test_an_approval_works_once(permissions, main_db):
    permissions.approve("mia", "s1", "search", QUERY)
    assert permissions.use("mia", "s1", "search", QUERY)
    assert not permissions.use("mia", "s1", "search", QUERY)
    assert not Permissions(main_db).use("mia", "s1", "search", QUERY)


@pytest.mark.parametrize("attempt", [
    ("gus", "s1", "search", QUERY),
    ("mia", "s2", "search", QUERY),
    ("mia", "s1", "fetch", QUERY),
    ("mia", "s1", "search", QUERY + " "),
    ("mia", "s1", "search", "Weather in pune"),
    ("mia", "s1", "search", "we\u0430ther in pune"),
])
def test_an_approval_fits_one_user_session_kind_and_text(permissions, attempt):
    permissions.approve("mia", "s1", "search", QUERY)
    assert not permissions.use(*attempt)
    assert permissions.use("mia", "s1", "search", QUERY)  # and the wrong attempt did not use it up


@pytest.mark.parametrize("seconds", [APPROVAL_SECONDS, -1])
def test_an_approval_expires_and_does_not_survive_a_clock_set_back(permissions, clock, seconds):
    permissions.approve("mia", "s1", "search", QUERY)
    clock[0] += seconds
    assert not permissions.use("mia", "s1", "search", QUERY)


def test_the_text_is_not_stored(permissions, main_db):
    permissions.approve("mia", "s1", "search", QUERY)
    assert QUERY.encode() not in main_db.with_name("websearch.db").read_bytes()
