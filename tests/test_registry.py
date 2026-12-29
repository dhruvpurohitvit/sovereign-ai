"""The tool registry: grants, argument checks, the audit entry before each call, and errors that stay inside."""

import importlib.util
import json
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import backend

if importlib.util.find_spec("backend.audit") is None:  # written on another branch; every test replaces record() anyway
    fake = types.ModuleType("backend.audit")
    fake.record = lambda event, **fields: {}
    sys.modules["backend.audit"] = backend.audit = fake

from backend import store  # noqa: E402
from backend.contracts import (  # noqa: E402
    AuditUnavailable, Capability, PolicyDenied, Profile, SchemaInvalid, ToolContext, ToolSpec,
)
from backend.tools import registry as registry_module  # noqa: E402
from backend.tools.registry import Registry, validate  # noqa: E402

READ, WRITE = Capability.READ, Capability.WRITE
ASHA = ToolContext("asha", "s1", Profile.PERSONAL)
BEN = ToolContext("ben", "s2", Profile.PERSONAL)
SCHEMA = {
    "type": "object",
    "properties": {"text": {"type": "string", "maxLength": 10}, "times": {"type": "integer", "minimum": 1}},
    "required": ["text"],
    "additionalProperties": False,
}


@pytest.fixture
def log(monkeypatch):
    entries = []
    monkeypatch.setattr(registry_module.audit, "record", lambda event, **fields: entries.append((event, fields)))
    return entries


@pytest.fixture
def tools(log, tmp_path):
    return Registry(tmp_path / "grants.db")


def add(tools, handler=lambda context, arguments: "done", name="echo", capabilities=(READ,), **fields):
    tools.register(ToolSpec(name, "", fields.pop("parameters", SCHEMA), frozenset(capabilities), handler, **fields))


def allow(tools, actor="asha", tool="echo", capability=READ, **fields):
    tools.grant(actor, tool, capability, granted_by="owner", **fields)


# --------------------------------------------------------------- registration

def test_a_name_can_only_be_registered_once(tools):
    add(tools)
    with pytest.raises(ValueError, match="already registered"):
        add(tools, handler=lambda context, arguments: "impostor")
    allow(tools)
    assert tools.call("echo", {"text": "a"}, ASHA).value == "done"


@pytest.mark.parametrize("schema", [
    {},
    {"type": "object"},
    {"type": "array", "additionalProperties": False},
    {"type": "object", "additionalProperties": True},
    {"type": "object", "additionalProperties": False, "properties": {"a": {"type": "text"}}},
])
def test_a_schema_must_be_valid_and_closed(tools, schema):
    with pytest.raises(SchemaInvalid):
        add(tools, parameters=schema)
    assert tools.specs() == []


def test_a_tool_must_declare_a_capability(tools):
    with pytest.raises(ValueError, match="capability"):
        add(tools, capabilities=())
    assert tools.specs() == []


def closed(**properties):
    return {"type": "object", "properties": properties, "additionalProperties": False}


def nested(levels):
    """A schema with exactly this many levels: the object, its properties, then one per list."""
    schema = {"type": "string"}
    for _ in range(levels - 3):
        schema = {"items": schema}
    return closed(a=schema)


@pytest.mark.parametrize("schema, message", [
    (closed(a={"type": "string", "pattern": "(a+)+$"}), "regular expression"),
    (closed(a={"type": "array", "items": {"anyOf": [{"pattern": "a"}]}}), "regular expression"),
    ({**closed(), "patternProperties": {"(a+)+$": {}}}, "regular expression"),
    ({**closed(a={"$ref": "#/default"}), "default": {"pattern": "(a+)+$"}}, "regular expression"),
    (closed(a={"$ref": "https://example.org/schema.json"}), "ref"),
    (closed(a={"$ref": "file:///C:/secret.json"}), "ref"),
    (closed(a={"$ref": "other.json#/a"}), "ref"),
    (closed(a={"$ref": "#/properties/b"}), "ref"),  # chained local references take exponential time
    (closed(a={"$dynamicRef": "#node"}), "dynamicRef"),
    (closed(a={"description": "x" * registry_module.MAX_SCHEMA_CHARS}), "longer"),
    (nested(registry_module.MAX_SCHEMA_DEPTH + 1), "deeper"),
    (nested(5000), "JSON|longer|deeper"),
])
def test_unsafe_schemas_are_refused(tools, schema, message):
    with pytest.raises(SchemaInvalid, match=message):
        add(tools, parameters=schema)
    assert tools.specs() == []


def test_safe_schemas_are_accepted(tools):
    add(tools, name="deep", parameters=nested(registry_module.MAX_SCHEMA_DEPTH))
    # An argument may be called "pattern".
    add(tools, name="find", parameters=closed(pattern={"type": "string", "maxLength": 5}))
    allow(tools, tool="find")
    assert tools.call("find", {"pattern": "*.pdf"}, ASHA).ok
    assert not tools.call("find", {"pattern": "*.pdf.exe"}, ASHA).ok


def test_specs_can_be_limited_to_names(tools):
    for name in ("one", "two", "three"):
        add(tools, name=name)
    assert [spec.name for spec in tools.specs()] == ["one", "two", "three"]
    assert [spec.name for spec in tools.specs(["three", "one", "missing"])] == ["one", "three"]
    assert tools.specs([]) == []


# --------------------------------------------------------------------- grants

def test_a_call_needs_a_grant(tools, log):
    ran = []
    add(tools, handler=lambda context, arguments: ran.append(arguments))
    refused = tools.call("echo", {"text": "a"}, ASHA)
    assert not refused.ok and "read" in refused.error and ran == []
    assert log[-1][0] == "tool.call" and log[-1][1]["outcome"] == "refused"
    allow(tools)
    assert tools.call("echo", {"text": "a"}, ASHA).ok and ran == [{"text": "a"}]


def test_a_grant_helps_nobody_else_and_no_other_tool(tools):
    add(tools)
    add(tools, name="other")
    allow(tools)
    assert not tools.call("echo", {"text": "a"}, BEN).ok
    assert not tools.call("other", {"text": "a"}, ASHA).ok
    assert tools.granted("ben", "echo") == tools.granted("asha", "other") == frozenset()


def test_every_capability_must_be_granted(tools):
    add(tools, capabilities=(READ, WRITE))
    allow(tools)
    assert not tools.call("echo", {"text": "a"}, ASHA).ok
    allow(tools, capability=WRITE)
    assert tools.call("echo", {"text": "a"}, ASHA).ok
    tools.revoke("asha", "echo", WRITE)
    assert tools.granted("asha", "echo") == {READ}


def test_a_grant_expires(tools, monkeypatch):
    add(tools)
    end = datetime(2030, 1, 1, tzinfo=timezone.utc)
    allow(tools, expires_at=end)
    monkeypatch.setattr(registry_module, "_now", lambda: end.timestamp() - 1)
    assert tools.call("echo", {"text": "a"}, ASHA).ok
    monkeypatch.setattr(registry_module, "_now", lambda: end.timestamp())
    assert not tools.call("echo", {"text": "a"}, ASHA).ok
    assert tools.granted("asha", "echo") == frozenset()


def test_an_expiry_respects_its_time_zone_and_needs_one(tools, monkeypatch):
    add(tools)
    allow(tools, expires_at=datetime(2030, 1, 1, 5, 30, tzinfo=timezone(timedelta(hours=5, minutes=30))))
    monkeypatch.setattr(registry_module, "_now", lambda: datetime(2030, 1, 1, tzinfo=timezone.utc).timestamp())
    assert tools.granted("asha", "echo") == frozenset()
    with pytest.raises(ValueError, match="time zone"):
        allow(tools, expires_at=datetime(2040, 1, 1))


def test_a_revoke_during_use_stops_the_next_call(tools, tmp_path):
    elsewhere = Registry(tmp_path / "grants.db")  # as another process would do it

    def handler(context, arguments):
        elsewhere.revoke("asha", "echo")
        return "finished"

    add(tools, handler=handler)
    allow(tools)
    assert tools.call("echo", {"text": "a"}, ASHA).value == "finished"
    assert not tools.call("echo", {"text": "a"}, ASHA).ok


def test_only_declared_capabilities_of_known_tools_can_be_granted(tools):
    add(tools)
    with pytest.raises(ValueError):
        allow(tools, capability=WRITE)
    with pytest.raises(ValueError):
        allow(tools, tool="missing")


def test_grants_do_not_override_the_policy(tools):
    add(tools, capabilities=(Capability.NETWORK,))
    add(tools, name="save", capabilities=(WRITE,))
    allow(tools, capability=Capability.NETWORK)
    allow(tools, tool="save", capability=WRITE)
    assert tools.call("echo", {"text": "a"}, ASHA).ok
    assert not tools.call("echo", {"text": "a"}, ToolContext("asha", "s1")).ok  # Confidential is the default
    web = ToolContext("asha", "s1", Profile.PERSONAL, web_content_present=True)
    assert not tools.call("save", {"text": "a"}, web).ok


def test_unreadable_grants_refuse_the_call(tools, tmp_path):
    add(tools)
    allow(tools)
    connection = store.connect(str(tmp_path / "grants.db"))
    connection.execute("DROP TABLE tool_grants")
    connection.commit()
    connection.close()
    assert not tools.call("echo", {"text": "a"}, ASHA).ok


# ---------------------------------------------------------------------- audit

def test_the_audit_entry_comes_before_the_handler_and_holds_no_arguments(tools, log):
    seen = []
    add(tools, handler=lambda context, arguments: seen.extend(log))
    allow(tools)
    tools.call("echo", {"text": "secret"}, ASHA)
    event, fields = seen[-1]
    assert (event, fields["actor"], fields["target"], fields["outcome"]) == ("tool.call", "asha", "echo", "allowed")
    assert "secret" not in repr(log)


@pytest.mark.parametrize("failure", [AuditUnavailable("disk full"), OSError("C:\\private")])
def test_no_audit_entry_no_call(tools, monkeypatch, failure):
    ran = []
    add(tools, handler=lambda context, arguments: ran.append(1))
    allow(tools)

    def broken(event, **fields):
        raise failure

    monkeypatch.setattr(registry_module.audit, "record", broken)
    result = tools.call("echo", {"text": "a"}, ASHA)
    assert not result.ok and "audit" in result.error and "private" not in result.error and ran == []
    assert not tools.call("missing", {}, ASHA).ok  # a refusal stays a refusal and does not raise


def test_the_log_names_who_took_a_grant_back_and_from_whom(tools, monkeypatch):
    entries = []
    monkeypatch.setattr(registry_module.audit, "record", lambda event, **fields: entries.append((event, fields)))
    tools.revoke("asha", "echo", revoked_by="owner")
    assert [(event, fields["actor"], fields["details"]["user"]) for event, fields in entries] == [
        ("tool.revoke", "owner", "asha")]


def test_without_audit_nothing_is_granted_but_a_revoke_still_works(tools, monkeypatch):
    add(tools, capabilities=(READ, WRITE))
    allow(tools)

    def broken(event, **fields):
        raise AuditUnavailable("disk full")

    monkeypatch.setattr(registry_module.audit, "record", broken)
    with pytest.raises(AuditUnavailable):
        allow(tools, capability=WRITE)
    assert tools.granted("asha", "echo") == {READ}
    with pytest.raises(AuditUnavailable):
        tools.revoke("asha", "echo")
    assert tools.granted("asha", "echo") == frozenset()


# ------------------------------------------------------------ calls and errors

@pytest.mark.parametrize("name", ["missing", "", None, ["echo"]])
def test_unknown_tool(tools, log, name):
    result = tools.call(name, {}, ASHA)
    assert not result.ok and result.error
    assert log[-1][1]["outcome"] == "refused" and log[-1][1]["target"] == ""


@pytest.mark.parametrize("arguments", [
    {}, {"text": 5}, {"text": "a", "extra": 1}, {"text": "a" * 11}, {"text": "a", "times": True},
    {"text": "a", "times": 0}, {"text": "a", "times": float("nan")}, None, "text", ["text"],
])
def test_invalid_arguments_never_reach_the_handler(tools, arguments):
    ran = []
    add(tools, handler=lambda context, arguments: ran.append(1))
    allow(tools)
    result = tools.call("echo", arguments, ASHA)
    assert not result.ok and result.error.startswith("Invalid arguments") and ran == []


def test_a_handler_error_gives_away_nothing(tools):
    def handler(context, arguments):
        raise FileNotFoundError("C:\\Users\\asha\\salaries.xlsx")

    add(tools, handler=handler)
    allow(tools)
    result = tools.call("echo", {"text": "a"}, ASHA)
    assert (result.ok, result.value, result.error) == (False, None, "The tool failed (FileNotFoundError).")


def test_a_refusal_by_the_handler_keeps_its_message(tools):
    def handler(context, arguments):
        raise PolicyDenied("That folder is not shared.")

    add(tools, handler=handler)
    allow(tools)
    assert tools.call("echo", {"text": "a"}, ASHA).error == "That folder is not shared."


def test_output_is_tainted_unless_the_spec_says_otherwise(tools):
    add(tools)
    add(tools, name="clock", output_tainted=False)
    allow(tools)
    allow(tools, tool="clock")
    assert tools.call("echo", {"text": "a"}, ASHA).tainted is True
    assert tools.call("clock", {"text": "a"}, ASHA).tainted is False


# ------------------------------------------------------------------- validate

@pytest.mark.parametrize("value, schema", [
    (True, {"type": "integer"}),
    (False, {"type": "number"}),
    (True, {"enum": [1]}),
    (float("inf"), {"type": "number"}),
    ({1, 2}, {}),
    ([1, "2"], {"type": "array", "items": {"type": "integer"}}),
    (11, {"type": "integer", "maximum": 10}),
    ("pdf", {"enum": ["docx", "csv"]}),
    ("a", {"$ref": "https://example.org/schema.json"}),
    ("a", {"type": "text"}),
])
def test_validate_rejects(value, schema):
    with pytest.raises(SchemaInvalid):
        validate(value, schema)


def test_validate_does_not_repeat_the_value():
    with pytest.raises(SchemaInvalid) as error:
        validate({"text": "a confidential sentence"}, SCHEMA)
    assert str(error.value) == "text: does not match maxLength 10"


def test_the_schemas_of_the_evaluation_tools_work(tools):
    path = Path(__file__).parent.parent / "evals" / "tool_tasks.json"
    for tool in json.loads(path.read_text(encoding="utf-8"))["tools"]:
        add(tools, name=tool["name"], parameters={**tool["parameters"], "additionalProperties": False})
    good = {"kind": "csv", "title": "Colours", "content": "name,hex"}
    schema = tools.specs(["create_file"])[0].parameters
    validate(good, schema)
    with pytest.raises(SchemaInvalid):
        validate({**good, "kind": "exe"}, schema)
