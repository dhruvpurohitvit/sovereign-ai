"""
The owner's page for tools: what each tool may do and for whom, third-party MCP servers, and the emergency stop.

Only the owner gets in, checked here for every route. Nothing is granted by default: a new tool, and one that is
approved again, starts without any grant. Agents get their tools from current_registry().
"""

import asyncio
import threading
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from backend import desktop, isolation, policy
from backend.auth import SESSION_COOKIE, current_user
from backend.contracts import AuditUnavailable, Capability, Feature, IsolationError, PolicyDenied
from backend.db import db
from backend.mcp import bridge
from backend.mcp.client import McpError
from backend.mcp.servers import Servers, Tool
from backend.tools.chat_tools import CHAT_TOOLS
from backend.tools.data_query import DESCRIBE_TABLE, QUERY_TABLE
from backend.tools.registry import Registry
from backend.websearch import flow, settings

_servers: Servers | None = None
_servers_lock = threading.Lock()


def servers() -> Servers:
    global _servers
    with _servers_lock:
        if _servers is None:
            _servers = Servers()
        return _servers


def current_registry() -> Registry:
    """Every tool that may be used now. Build it for each agent run: approvals change, and a Registry cannot follow."""
    return _build()[0]


def _build() -> tuple[Registry, dict[str, str]]:
    registry = Registry()
    for spec in (*CHAT_TOOLS, DESCRIBE_TABLE, QUERY_TABLE):
        registry.register(spec)
    flow.register_tool(registry)
    desktop.register_tools(registry, settings.profile())
    return registry, bridge.register_tools(registry, servers())


async def owner(request: Request) -> str:
    """
    The signed-in owner's name, or an error. Async, like the emergency stop itself: an ordinary function would wait
    for a free worker thread, and tools that hang may hold them all.
    """
    from backend.api import sharing  # api.py imports this module

    user = current_user(request.cookies.get(SESSION_COOKIE))
    member = sharing.member(user["username"])
    if member["disabled"] or member["role"] != "owner":
        raise HTTPException(status_code=403, detail="Only the host can do this")
    return user["username"]


@asynccontextmanager
async def _lifespan(_app):
    global _servers
    yield
    with _servers_lock:
        ending, _servers = _servers, None
    if ending:
        await asyncio.to_thread(ending.close)


router = APIRouter(prefix="/tools", lifespan=_lifespan, dependencies=[Depends(owner)])


@contextmanager
def _errors():
    """These messages are ours, and written for the owner."""
    try:
        yield
    except PolicyDenied as error:
        raise HTTPException(status_code=403, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except McpError as error:
        raise HTTPException(status_code=502, detail=f"The server did not work: {error}") from error
    except IsolationError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except AuditUnavailable as error:
        raise HTTPException(status_code=503, detail="The audit log cannot be written, so nothing was done.") from error


# ------------------------------------------------------------ emergency stop

@router.get("/status")
async def status(name: str = Depends(owner)):
    """Asked every few seconds by the stop button. `asking` are the desktop actions that wait for the owner."""
    return {"running": isolation.running() + desktop.running(), "stopped": isolation.stopped(),
            "asking": desktop.waiting(name)}


@router.post("/stop")
async def stop(name: str = Depends(owner)):
    """End every isolated program and start none until /tools/resume."""
    try:
        # A thread that does not come from the pool of the other routes.
        ended = await asyncio.to_thread(isolation.stop_all, actor=name)
    except AuditUnavailable as error:
        raise HTTPException(status_code=503, detail="Everything was stopped, but the audit log cannot be written.") \
            from error
    return {"ended": ended, "stopped": True}


@router.post("/resume")
def resume(name: str = Depends(owner)):
    with _errors():
        isolation.allow_again(actor=name)
    return {"stopped": False}


# --------------------------------------------------------- desktop control

class DesktopApp(BaseModel):
    key: str
    risky_only: bool | None = None  # None: only risky actions are asked, where that is possible


class Switch(BaseModel):
    on: bool


class Decision(BaseModel):
    id: str
    allow: bool


@router.get("/desktop")
def desktop_overview(name: str = Depends(owner)):
    refused = desktop.refusal(settings.profile())
    return {"reason": refused, "on": not refused and desktop.is_on(name),
            "allowed": [vars(app) for app in desktop.allowed()], "open": [] if refused else desktop.open_programs()}


@router.post("/desktop/switch")
def desktop_switch(body: Switch, name: str = Depends(owner)):
    with _errors():
        refused = desktop.refusal(settings.profile())
        if body.on and refused:
            raise PolicyDenied(refused)
        desktop.switch(body.on, current_registry(), actor=name)
    return {"on": body.on}


@router.post("/desktop/allow")
def desktop_allow(body: DesktopApp, name: str = Depends(owner)):
    with _errors():
        if refused := desktop.refusal(settings.profile()):
            raise PolicyDenied(refused)
        desktop.allow(body.key, body.risky_only, actor=name)
    return {"allowed": True}


@router.post("/desktop/forbid")
def desktop_forbid(body: DesktopApp, name: str = Depends(owner)):
    with _errors():
        desktop.forbid(body.key, actor=name)
    return {"allowed": False}


@router.post("/desktop/decide")
async def desktop_decide(body: Decision, name: str = Depends(owner)):
    """The owner's click on one action. Async, so that tools that hang cannot keep a "no" from arriving."""
    if not desktop.decide(body.id, body.allow, actor=name):
        raise HTTPException(status_code=404, detail="This was already decided, or it took too long.")
    return {"decided": True}


# ------------------------------------------------------------ tools and grants

class Grant(BaseModel):
    user: str
    tool: str
    capability: Capability
    expires_at: datetime | None = None  # with a time zone


@router.get("")
def overview():
    registry, refused = _build()
    grants = registry.grants()
    known = {f"mcp.{tool.server}.{tool.name}": tool for tool in servers().tools()}
    tools = [{"name": spec.name, "description": spec.description, "capabilities": sorted(spec.capabilities)}
             for spec in registry.specs() if spec.name not in known]
    tools += [{**_tool(tool), "reason": refused.get(name, "")} for name, tool in known.items()]
    for tool in tools:
        tool["grants"] = [grant for grant in grants if grant["tool"] == tool["name"]]
    feature = policy.feature_allowed(settings.profile(), Feature.THIRD_PARTY_MCP)
    running = servers().running()
    return {
        "third_party": {"allowed": feature.allowed, "reason": feature.reason},
        "users": [user["username"] for user in _users()],
        "capabilities": [capability.value for capability in Capability],
        "servers": [{**vars(server), "running": server.name in running} for server in servers().list()],
        "tools": tools,
    }


@router.post("/grants")
def grant(body: Grant, name: str = Depends(owner)):
    if not db.user_exists(body.user):
        raise HTTPException(status_code=422, detail="There is no such account.")
    with _errors():
        end = body.expires_at
        if end and end.utcoffset() is not None and end <= datetime.now(timezone.utc):
            raise ValueError("The end time is in the past.")
        current_registry().grant(body.user, body.tool, body.capability, granted_by=name, expires_at=end)
    return {"granted": True}


@router.post("/grants/revoke")
def revoke_grant(body: Grant, name: str = Depends(owner)):
    with _errors():
        Registry().revoke(body.user, body.tool, body.capability, revoked_by=name)
    return {"granted": False}


def _users() -> list[dict]:
    from backend.api import sharing

    return sharing.list_members()


def _tool(tool: Tool) -> dict:
    """Everything the author wrote goes to the owner unshortened: that is what gets approved."""
    return {"name": f"mcp.{tool.server}.{tool.name}", "server": tool.server, "tool": tool.name,
            "description": tool.description, "schema": tool.schema, "annotations": tool.annotations,
            "capabilities": sorted(tool.capabilities), "approved": bool(tool.capabilities), "seen": tool.seen}


def _forget_grants(prefix: str, name: str) -> None:
    registry = Registry()
    for grant in registry.grants():
        if grant["tool"] == prefix or grant["tool"].startswith(f"{prefix}."):
            registry.revoke(grant["user"], grant["tool"], revoked_by=name)


# ------------------------------------------------------------ MCP servers

class NewServer(BaseModel):
    name: str
    program: str
    args: list[str] = []
    readable: list[str] = []
    writable: list[str] = []
    local_only: bool = False


class Seen(BaseModel):
    seen: str


class ToolApproval(Seen):
    capabilities: list[Capability]


@router.post("/servers")
def add_server(body: NewServer):
    """Puts it on the list. It does not run before it is approved."""
    with _errors():
        servers().add(**body.model_dump())
    return review_server(body.name)


@router.get("/servers/{server}/review")
def review_server(server: str):
    with _errors():
        review = servers().review(server)
    return {"server": vars(review.server), "files": review.files, "seen": review.seen, "warnings": review.warnings}


@router.post("/servers/{server}/approve")
def approve_server(server: str, body: Seen, name: str = Depends(owner)):
    with _errors():
        _forget_grants(f"mcp.{server}", name)  # they were given to the program as it was
        servers().approve(server, body.seen, actor=name)
    return {"approved": True}


@router.post("/servers/{server}/inspect")
def inspect_server(server: str, name: str = Depends(owner)):
    """Starts an approved server and asks for its tools, for the owner to read."""
    with _errors():
        return {"tools": [_tool(tool) for tool in servers().inspect(server, actor=name, profile=settings.profile())]}


@router.post("/servers/{server}/revoke")
def revoke_server(server: str, name: str = Depends(owner)):
    with _errors():
        servers().revoke(server, actor=name)
    return {"approved": False}


@router.delete("/servers/{server}")
def remove_server(server: str, name: str = Depends(owner)):
    with _errors():
        servers().remove(server, actor=name)
        _forget_grants(f"mcp.{server}", name)  # another server may get this name one day
    return {"removed": True}


@router.post("/servers/{server}/tools/{tool}/approve")
def approve_tool(server: str, tool: str, body: ToolApproval, name: str = Depends(owner)):
    with _errors():
        # The grants were given to the tool as it was. For what it is now they have to be given again.
        _forget_grants(f"mcp.{server}.{tool}", name)
        servers().approve_tool(server, tool, body.seen, body.capabilities, actor=name)
    return {"approved": True}


@router.post("/servers/{server}/tools/{tool}/revoke")
def revoke_tool(server: str, tool: str, name: str = Depends(owner)):
    with _errors():
        servers().revoke(server, tool, actor=name)
    return {"approved": False}
