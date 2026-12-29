"""
The one door through which a model reaches a tool.

`Registry.call` checks the arguments, reads the user's grants from the database,
asks `policy.tool_allowed`, writes the audit entry, and only then runs the tool.
If any of those steps fails, the tool does not run.

A grant belongs to one user, one tool and one capability, and may expire. Grants
are read again on every call and never cached, so a revoke works at once, also
when it was made by another process.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Iterable, Mapping
from contextlib import closing
from datetime import datetime
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from referencing import Registry as SchemaReferences

from backend import audit, policy, store
from backend.contracts import Capability, PolicyDenied, SchemaInvalid, ToolContext, ToolResult, ToolSpec
from backend.store import DEFAULT_DB_PATH

_MAX_ERROR = 200  # characters; errors go back to a model with a small context

# A schema can come from a third-party tool. These are generous for real tools and keep the checking cheap.
MAX_SCHEMA_CHARS = 16_384  # as JSON
MAX_SCHEMA_DEPTH = 20  # objects and lists inside each other; one nested property takes two


def validate(value: Any, schema: Mapping[str, Any]) -> None:
    """
    Raise SchemaInvalid unless `value` is plain JSON that matches `schema`. True and False are not numbers.

    The message names the place and the rule but does not repeat the value, which may be confidential.
    """
    try:
        json.dumps(value, allow_nan=False)  # NaN would pass every minimum and maximum
    except (TypeError, ValueError, RecursionError):
        raise SchemaInvalid("The value is not plain JSON.") from None
    try:
        # An empty reference registry: a "$ref" to a web address fails here instead of being downloaded.
        error = next(Draft202012Validator(schema, registry=SchemaReferences()).iter_errors(value), None)
    except Exception:  # a broken schema or reference: nothing can be said to match it
        raise SchemaInvalid("The schema cannot be used.") from None
    if error is None:
        return
    place = ".".join(str(part) for part in error.absolute_path) or "the value"
    if error.validator in ("required", "additionalProperties"):
        problem = error.message  # these two only contain property names
    else:
        problem = f"does not match {error.validator} {error.validator_value!r}"
    raise SchemaInvalid(f"{place}: {problem}"[:_MAX_ERROR])


def _refuse_unsafe_schema(schema: Any) -> None:
    """
    Raise SchemaInvalid for a schema that is too big or deep, uses regular expressions, or uses references.

    Looks at every key wherever it stands, also in places that are not schemas.
    """
    try:
        size = len(json.dumps(schema))
    except (TypeError, ValueError, RecursionError):
        raise SchemaInvalid("The schema is not plain JSON.") from None
    if size > MAX_SCHEMA_CHARS:
        raise SchemaInvalid(f"The schema is longer than {MAX_SCHEMA_CHARS} characters.")
    todo = [(schema, 1)]
    while todo:
        node, depth = todo.pop()
        if not isinstance(node, (dict, list, tuple)):
            continue
        if depth > MAX_SCHEMA_DEPTH:
            raise SchemaInvalid(f"The schema is nested deeper than {MAX_SCHEMA_DEPTH} levels.")
        if isinstance(node, dict):
            # A hostile regular expression can run for hours. Only a string is one: under "properties", the key
            # "pattern" is the name of an argument and holds a schema.
            if "patternProperties" in node or isinstance(node.get("pattern"), str):
                raise SchemaInvalid("The schema uses a regular expression, which is not allowed.")
            for key in ("$ref", "$dynamicRef"):
                # A chain of local references makes a tiny schema take exponential time, and no tool needs one.
                if key in node:
                    raise SchemaInvalid(f"The schema uses {key}, which is not allowed.")
            node = node.values()
        todo.extend((child, depth + 1) for child in node)


def create_tables(connection: sqlite3.Connection) -> None:
    connection.execute(
        """CREATE TABLE IF NOT EXISTS tool_grants (
            actor TEXT NOT NULL,
            tool TEXT NOT NULL,
            capability TEXT NOT NULL,
            granted_by TEXT NOT NULL,
            granted_at REAL NOT NULL,
            expires_at REAL,
            PRIMARY KEY (actor, tool, capability)
        )"""
    )


class Registry:
    """Safe to use from several threads."""

    def __init__(self, db_path: str | None = None):
        self._db_path = str(db_path or DEFAULT_DB_PATH)
        self._tools: dict[str, ToolSpec] = {}
        self._lock = threading.Lock()
        with closing(self._connect()) as connection, connection:
            create_tables(connection)

    # ------------------------------------------------------------ tools

    def register(self, spec: ToolSpec) -> None:
        """
        Raises ValueError for a name that is taken or a tool without capabilities, and SchemaInvalid for a schema
        that is unsafe or does not close its object.
        """
        if not spec.capabilities:
            raise ValueError(f"The tool {spec.name} must declare at least one capability.")
        schema = spec.parameters
        _refuse_unsafe_schema(schema)
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError as error:
            raise SchemaInvalid(f"The schema of {spec.name} is not valid: {error.message}"[:_MAX_ERROR]) from None
        if not isinstance(schema, Mapping) or schema.get("type") != "object" \
                or schema.get("additionalProperties") is not False:
            raise SchemaInvalid(f'The schema of {spec.name} needs "type": "object" and "additionalProperties": false.')
        with self._lock:
            if spec.name in self._tools:
                raise ValueError(f"A tool named {spec.name} is already registered.")
            self._tools[spec.name] = spec

    def specs(self, names: Iterable[str] | None = None) -> list[ToolSpec]:
        """All tools, or those in `names`, in the order they were registered. Names that do not exist are left out."""
        with self._lock:
            tools = list(self._tools.values())
        if names is None:
            return tools
        wanted = set(names)
        return [spec for spec in tools if spec.name in wanted]

    # ----------------------------------------------------------- grants

    def grant(self, actor: str, tool: str, capability: Capability, *, granted_by: str,
              expires_at: datetime | None = None) -> None:
        """
        Allow one capability. A second grant replaces the first one's expiry. `expires_at` needs a time zone.

        Only a capability the tool declares can be granted. Otherwise a grant that means nothing today would
        start to count when a later version of the tool asks for more.
        """
        capability = Capability(capability)
        if not any(capability in spec.capabilities for spec in self.specs([tool])):
            raise ValueError(f"There is no tool named {tool} that needs {capability.value} access.")
        if expires_at is not None and expires_at.utcoffset() is None:
            raise ValueError("expires_at needs a time zone.")
        audit.record("tool.grant", actor=granted_by, outcome="allowed", target=tool, details={
            "user": actor, "capability": capability.value,
            "expires_at": expires_at.isoformat() if expires_at else None,
        })
        with closing(self._connect()) as connection, connection:
            connection.execute(
                "INSERT INTO tool_grants (actor, tool, capability, granted_by, granted_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (actor, tool, capability) DO UPDATE SET "
                "granted_by = excluded.granted_by, granted_at = excluded.granted_at, expires_at = excluded.expires_at",
                (actor, tool, capability.value, granted_by, _now(), expires_at.timestamp() if expires_at else None),
            )

    def revoke(self, actor: str, tool: str, capability: Capability | None = None, *, revoked_by: str = "") -> None:
        """Take back one capability, or all of them. Works for a tool that is no longer registered."""
        value = Capability(capability).value if capability is not None else None
        with closing(self._connect()) as connection, connection:
            connection.execute(
                "DELETE FROM tool_grants WHERE actor = ? AND tool = ? AND (CAST(? AS TEXT) IS NULL OR capability = ?)",
                (actor, tool, value, value),
            )
        # After the delete, unlike everywhere else: a broken audit log must not keep a grant alive.
        audit.record("tool.revoke", actor=revoked_by or "system", outcome="info", target=tool,
                     details={"user": actor, "capability": value or "all"})

    def granted(self, actor: str, tool: str) -> frozenset[Capability]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT capability FROM tool_grants "
                "WHERE actor = ? AND tool = ? AND (expires_at IS NULL OR expires_at > ?)",
                (actor, tool, _now()),
            ).fetchall()
        known = {capability.value for capability in Capability}
        return frozenset(Capability(value) for (value,) in rows if value in known)

    def grants(self) -> list[dict]:
        """Every grant that counts now, for the owner to look at. `expires_at` is a Unix time or None."""
        with closing(self._connect()) as connection:
            rows = connection.execute("SELECT tool, actor, capability, expires_at FROM tool_grants "
                                      "WHERE expires_at IS NULL OR expires_at > ? ORDER BY tool, actor, capability",
                                      (_now(),)).fetchall()
        return [dict(zip(("tool", "user", "capability", "expires_at"), row)) for row in rows]

    # ------------------------------------------------------------ calls

    def call(self, name: str, arguments: dict, context: ToolContext) -> ToolResult:
        """Run a tool for the model. Every failure comes back as a ToolResult; nothing is raised."""
        with self._lock:
            spec = self._tools.get(name) if isinstance(name, str) else None
        if spec is None:
            # The name is whatever the model wrote, so it does not go into the audit log.
            return _refuse(context, "", "unknown tool", "There is no tool with that name.")
        try:
            validate(arguments, spec.parameters)
        except SchemaInvalid as error:
            return _refuse(context, spec.name, "invalid arguments", f"Invalid arguments. {error}")
        try:
            decision = policy.tool_allowed(spec, context, self.granted(context.actor, spec.name))
        except sqlite3.Error:
            return _refuse(context, spec.name, "grants unreadable", "The permissions could not be read.")
        if not decision.allowed:
            return _refuse(context, spec.name, decision.reason, decision.reason)

        try:
            audit.record("tool.call", actor=context.actor, outcome="allowed", target=spec.name, reason=decision.reason,
                         details=_details(context, spec))
        except Exception:  # AuditUnavailable, or a fault in the log itself: no entry, no call
            return ToolResult(ok=False, error="The audit log cannot be written, so the tool was not run.")

        try:
            value = spec.handler(context, arguments)
        except PolicyDenied as error:  # its message is written for the user
            return ToolResult(ok=False, error=str(error)[:_MAX_ERROR])
        except Exception as error:
            # Only the kind of error: the message may hold a path or a piece of a document.
            return ToolResult(ok=False, error=f"The tool failed ({type(error).__name__}).")
        return ToolResult(ok=True, value=value, tainted=spec.output_tainted)

    def _connect(self) -> sqlite3.Connection:
        return store.connect(self._db_path, timeout=10)


def _now() -> float:
    return time.time()


def _details(context: ToolContext, spec: ToolSpec) -> dict:
    return {"session": context.session_id, "capabilities": sorted(item.value for item in spec.capabilities)}


def audit_refusal(context: ToolContext, target: str, reason: str) -> None:
    try:
        audit.record("tool.call", actor=context.actor, outcome="refused", target=target, reason=reason,
                     details={"session": context.session_id})
    except Exception:
        pass  # nothing runs either way


def _refuse(context: ToolContext, target: str, reason: str, message: str) -> ToolResult:
    audit_refusal(context, target, reason)
    return ToolResult(ok=False, error=message)
