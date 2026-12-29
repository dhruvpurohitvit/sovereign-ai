"""
Shared types, version 1. Explained in docs/CONTRACTS.md.

Frozen: only the orchestrator changes this file, and every change raises
CONTRACT_VERSION. Standard library only, and it imports nothing from backend,
so every other module may import it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Mapping, Protocol

CONTRACT_VERSION = 1


# ------------------------------------------------------------------- errors

class PolicyDenied(PermissionError):
    """Deterministic code refused the action. The message is safe to show to the user."""


class SchemaInvalid(ValueError):
    """Arguments or model output do not match the JSON schema."""


class IsolationError(RuntimeError):
    """A child process is not provably cut off from the network, so it was not started."""


class AuditUnavailable(RuntimeError):
    """The audit log cannot be written. Whatever needed it must be refused."""


class QueueFull(RuntimeError):
    """The scheduler refused new work. The caller should try again later."""


# ------------------------------------------------------------------- policy

class Profile(str, Enum):
    CONFIDENTIAL = "confidential"  # the default whenever the setting is missing or unreadable
    PERSONAL = "personal"


class Capability(str, Enum):
    READ = "read"
    WRITE = "write"
    EXECUTE = "execute"
    DESKTOP = "desktop"
    NETWORK = "network"


class Feature(str, Enum):
    WEB_SEARCH = "web_search"
    PUBLIC_SHARING = "public_sharing"
    THIRD_PARTY_MCP = "third_party_mcp"
    VOICE = "voice"
    DESKTOP_TOOLS = "desktop_tools"


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str  # always filled in, also when allowed


# ------------------------------------------------------------------ context

@dataclass(frozen=True)
class ContextSegment:
    """A piece of text for the model. Tainted text is data from outside and never enters the system message."""

    text: str
    source: str  # for example "document:report.pdf", "tool:read_file", "web:example.org"
    tainted: bool = True


# -------------------------------------------------------------------- tools

@dataclass(frozen=True)
class ToolContext:
    actor: str  # the signed-in username
    session_id: str
    profile: Profile = Profile.CONFIDENTIAL
    web_content_present: bool = False  # disables write, execute and desktop tools


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: Mapping[str, Any]  # JSON schema, type "object", additionalProperties false
    capabilities: frozenset[Capability]
    handler: Callable[[ToolContext, dict], Any]
    output_tainted: bool = True


@dataclass(frozen=True)
class ToolResult:
    ok: bool
    value: Any = None
    error: str = ""
    tainted: bool = True


# ------------------------------------------------------------------- agents

@dataclass(frozen=True)
class AgentRecord:
    """An agent is data: not a process, not a model."""

    name: str
    role_prompt: str
    tools: tuple[str, ...] = ()
    context_tokens: int = 4096
    max_steps: int = 6
    max_seconds: float = 60.0


# ---------------------------------------------------------------- inference

@dataclass(frozen=True)
class InferenceRequest:
    messages: tuple[Mapping[str, str], ...]  # {"role": "system" | "user" | "assistant" | "tool", "content": str}
    model: str = ""  # empty: whatever is loaded
    schema: Mapping[str, Any] | None = None  # constrain decoding to this JSON schema
    max_tokens: int = 1024
    context_tokens: int = 4096
    temperature: float = 0.0


@dataclass(frozen=True)
class InferenceResult:
    text: str
    prompt_tokens: int
    completion_tokens: int
    first_token_s: float
    total_s: float
    stop_reason: str  # "stop" | "length" | "cancelled"


@dataclass(frozen=True)
class Capacity:
    slots: int  # requests the backend can really run at once
    context_tokens_per_slot: int
    free_vram_bytes: int | None  # None without a GPU


class InferenceBackend(Protocol):
    """Blocking and safe to call from several threads. Raises ConnectionError when the runtime is not reachable."""

    def generate(
        self,
        request: InferenceRequest,
        on_token: Callable[[str], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> InferenceResult: ...

    def capacity(self) -> Capacity: ...


# --------------------------------------------------------- child processes

@dataclass(frozen=True)
class ChildSpec:
    """A program Sovereign starts. It never gets network access; talk to it over stdin and stdout."""

    name: str  # for the log, for example "mcp:filesystem"
    program: str  # absolute path
    args: tuple[str, ...] = ()
    env: Mapping[str, str] = field(default_factory=dict)  # added to a minimal environment, not to os.environ
    cwd: str | None = None
    writable: tuple[str, ...] = ()  # folders it may write to
    readable: tuple[str, ...] = ()  # folders it may read besides the program's own
