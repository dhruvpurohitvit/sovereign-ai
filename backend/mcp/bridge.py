"""
Turns approved MCP tools into tools of the Registry.

The capabilities are the ones the owner chose. Everything the server wrote is outside text: its description and schema
reach the model only through ToolSpec, which agents.py puts in the tainted part of the prompt, and are shortened here.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from backend.contracts import SchemaInvalid, ToolContext, ToolSpec
from backend.mcp.servers import Servers, Tool
from backend.tools.registry import Registry

MAX_DESCRIPTION = 500  # characters
MAX_ARGUMENT_DESCRIPTION = 100
MAX_RESULT = 20_000

# What a schema may say. Everything else in it cannot be checked and is only a place to hide text for the model.
_VALUES = {"type", "enum", "const", "required", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
           "multipleOf", "minLength", "maxLength", "minItems", "maxItems", "uniqueItems", "minContains", "maxContains",
           "minProperties", "maxProperties",
           "$ref", "$dynamicRef", "pattern", "patternProperties"}  # kept so that the Registry sees and refuses them
_SCHEMAS = {"items", "contains", "additionalProperties", "propertyNames", "not", "if", "then", "else",
            "unevaluatedItems", "unevaluatedProperties"}
_LISTS = {"allOf", "anyOf", "oneOf", "prefixItems"}

_LEFT_OUT = {"image": "an image", "audio": "a sound", "resource": "an embedded file", "resource_link": "a link"}


@dataclass(frozen=True)
class McpToolSpec(ToolSpec):
    local_only: bool = False  # the owner's word that no text from strangers comes back; agents.py asks for it


def register_tools(registry: Registry, servers: Servers) -> dict[str, str]:
    """
    Register every approved tool. Returns the ones that stay off, with the reason. The Registry cannot replace a tool:
    after an approval changed, build a new one. Until then the old entry refuses to run.
    """
    refused = {}
    approved = {server.name: server for server in servers.list() if server.approved}
    for tool in servers.tools():
        name = f"mcp.{tool.server}.{tool.name}"
        if not tool.capabilities:
            refused[name] = tool.reason
        elif tool.server not in approved:
            refused[name] = "Its server is off."
        else:
            try:
                registry.register(tool_spec(servers, tool, approved[tool.server].local_only))
            except (SchemaInvalid, ValueError) as error:
                refused[name] = _plain(str(error), 200)
    return refused


def tool_spec(servers: Servers, tool: Tool, local_only: bool = False) -> McpToolSpec:
    def handler(context: ToolContext, arguments: dict) -> str:
        return _text(servers.call(tool, arguments, actor=context.actor, profile=context.profile))

    schema = _schema(tool.schema)
    # Most servers leave this out, and the Registry insists on it. Adding it only forbids more.
    schema.setdefault("additionalProperties", False)
    return McpToolSpec(f"mcp.{tool.server}.{tool.name}", _plain(tool.description, MAX_DESCRIPTION), schema,
                       tool.capabilities, handler, output_tainted=True, local_only=local_only)


def _schema(schema: Any) -> Any:
    """A copy with only the keywords that are checked, and short descriptions."""
    if not isinstance(schema, Mapping):
        return schema  # True, False, or something the Registry refuses
    kept = {}
    for key, value in schema.items():
        if key in _VALUES:
            kept[key] = value
        elif key == "description" and isinstance(value, str):
            kept[key] = _plain(value, MAX_ARGUMENT_DESCRIPTION)
        elif key == "properties" and isinstance(value, Mapping):
            kept[key] = {name: _schema(item) for name, item in value.items()}
        elif key in _LISTS and isinstance(value, list):
            kept[key] = [_schema(item) for item in value]
        elif key in _SCHEMAS or key in _LISTS or key == "properties":
            kept[key] = _schema(value)
    return kept


def _plain(text: str, limit: int) -> str:
    """One line without control characters and without the invisible ones that hide text from the owner."""
    visible = "".join(" " if unicodedata.category(letter) in ("Cc", "Zl", "Zp") else letter
                      for letter in text[:limit * 10] if unicodedata.category(letter) not in ("Cf", "Co", "Cs"))
    text = " ".join(visible.split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _text(result: dict) -> str:
    """The text of a result. Pictures and files become a note: nothing here opens or fetches them."""
    parts = []
    for item in result["content"]:
        if item.get("type") == "text" and isinstance(item.get("text"), str):
            parts.append(item["text"])
        else:
            kind = item.get("type")
            left_out = _LEFT_OUT.get(kind, "something") if isinstance(kind, str) else "something"
            parts.append(f"[{left_out} was left out]")
    text = "\n".join(parts).encode("utf-8", "replace").decode("utf-8")  # half a surrogate pair cannot be saved
    if len(text) > MAX_RESULT:
        text = f"{text[:MAX_RESULT]}\n[cut: {len(text) - MAX_RESULT} more characters]"
    return f"The tool reported an error:\n{text}" if result["isError"] else text
