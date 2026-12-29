"""
Talks to one MCP server over its stdin and stdout: JSON-RPC 2.0, one message per line.

Two protocol revisions, checked on modelcontextprotocol.io on 2026-12-29:
2026-07-28 (current) has no handshake: every request carries the version, and `server/discover` asks what a server
speaks. 2025-11-25 (the one before) starts with `initialize` and `notifications/initialized`.

Everything the server sends is untrusted. One that floods, hangs, sends garbage or answers a question nobody asked is
ended. Whatever it asks of us (sampling, elicitation, roots) is refused. Error messages here never repeat its words,
because they end up in logs and in front of a model.
"""

from __future__ import annotations

import json
import queue
import re
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

CURRENT, PREVIOUS = "2026-07-28", "2025-11-25"
_CLIENT = {"name": "sovereign-ai", "version": "1"}
_UNSUPPORTED_VERSION, _METHOD_NOT_FOUND = -32022, -32601
_TOOL_NAME = re.compile(r"[A-Za-z0-9_.-]{1,128}")
# Every step consumes what it looked at, also in a string that never ends, so hostile input cannot make it slow.
_BRACKETS = re.compile(rb'"[^"\\]*+(?:\\.[^"\\]*+)*+"?|[\[{]|[\]}]', re.DOTALL)


@dataclass(frozen=True)
class Limits:
    message_bytes: int = 1_000_000  # one line, in either direction
    listing_bytes: int = 4_000_000  # all tool definitions together
    unasked_bytes: int = 4_000_000  # notifications and requests since the last answer; each counts for 1 KB or more
    depth: int = 64  # objects and lists inside each other
    tools: int = 128
    probe_seconds: float = 10  # servers of the previous revision may stay silent when asked for the current one
    start_seconds: float = 30
    call_seconds: float = 60


class McpError(RuntimeError):
    """The server failed or was ended. The message is ours and holds nothing the server wrote."""


class Cancelled(McpError):
    """The caller gave up on the request. The server goes on running."""


class _TimedOut(McpError):
    pass


class McpClient:
    """
    `process` comes from isolation.start(), with binary pipes. One request at a time; others wait for their turn.
    `failure` is empty while the server is usable, and says why afterwards.
    """

    def __init__(self, process: subprocess.Popen, limits: Limits = Limits()):
        self.failure = ""
        self.version = ""
        self._process, self._limits = process, limits
        self._turn = threading.Lock()
        self._changed = threading.Condition()  # guards everything below
        self._last_id = 0
        self._waiting: int | None = None
        self._given_up: set[int] = set()  # requests that may still get one late answer
        self._answer: dict | None = None
        self._unasked = 0
        # A server that does not read would block whoever writes, so a thread does it. Nobody else touches the pipe.
        self._outbox: queue.SimpleQueue[bytes | None] = queue.SimpleQueue()
        self._threads = [threading.Thread(target=target, daemon=True, name=f"mcp {process.pid}")
                         for target in (self._read, self._write)]
        for thread in self._threads:
            thread.start()

    # -------------------------------------------------------- requests

    def connect(self) -> None:
        """Find out which revision the server speaks. Must come first."""
        try:
            offered = self._discover()
        except _TimedOut:
            offered = [PREVIOUS]
        if CURRENT in offered:
            self.version = CURRENT
            return
        if PREVIOUS in offered:
            result = self._request("initialize", {"protocolVersion": PREVIOUS, "capabilities": {},
                                                  "clientInfo": _CLIENT}, self._limits.start_seconds)
            if result.get("protocolVersion") == PREVIOUS:
                self.version = PREVIOUS
                self._send({"method": "notifications/initialized"})
                return
        raise self._end(f"It speaks neither protocol {CURRENT} nor {PREVIOUS}.")

    def _discover(self) -> list:
        """The versions the server offers. An error that is not from the current revision means an older server."""
        answer = self._ask("server/discover", self._with_meta({}), self._limits.probe_seconds, end_when_late=False)
        offered = None
        if "result" in answer:
            offered = answer["result"].get("supportedVersions")
        elif answer["error"]["code"] == _UNSUPPORTED_VERSION and isinstance(answer["error"].get("data"), dict):
            offered = answer["error"]["data"].get("supported")
        return offered if isinstance(offered, list) else [PREVIOUS]

    def list_tools(self) -> list[dict]:
        """Every tool as {"name", "description", "inputSchema", "annotations"}, with nothing else checked."""
        tools: dict[str, dict] = {}
        size, cursors, params = 0, set(), {}
        deadline = time.monotonic() + self._limits.start_seconds
        while True:
            result = self._request("tools/list", params, max(0.0, deadline - time.monotonic()))
            listed = result.get("tools")
            if not isinstance(listed, list):
                raise self._end("It sent a tool list that cannot be read.")
            for tool in listed:
                size += len(json.dumps(tool))
                if len(tools) >= self._limits.tools or size > self._limits.listing_bytes:
                    raise self._end("It has too many tools, or their descriptions are too long.")
                tool = _checked_tool(tool)
                if tool is None or tool["name"] in tools:
                    raise self._end("It sent a tool definition that cannot be used.")
                tools[tool["name"]] = tool
            cursor = result.get("nextCursor")
            if cursor is None:  # an empty string is a real cursor
                return list(tools.values())
            if not isinstance(cursor, str) or cursor in cursors or len(cursors) >= self._limits.tools:
                raise self._end("Its tool list does not end.")
            cursors.add(cursor)
            params = {"cursor": cursor}

    def call_tool(self, name: str, arguments: dict, cancelled: Callable[[], bool] | None = None) -> dict:
        """The result as the server sent it, with "content" as a list of objects and "isError" as True or False."""
        result = self._request("tools/call", {"name": name, "arguments": arguments}, self._limits.call_seconds,
                               cancelled)
        content, failed = result.get("content"), result.get("isError", False)
        if not isinstance(content, list) or not all(isinstance(item, dict) for item in content) \
                or not isinstance(failed, bool):
            raise self._end("It sent a tool result that cannot be read.")
        return {**result, "isError": failed}

    def ping(self) -> None:
        """Raises McpError when it does not answer. The current revision has no ping, but must answer discover."""
        self._request("ping" if self.version == PREVIOUS else "server/discover", {}, self._limits.probe_seconds)

    def stop(self, grace: float = 2.0) -> None:
        """Ask it to end by closing its input, then make it. `grace=0` ends it at once. Returns when it is gone."""
        with self._changed:
            self.failure = self.failure or "It was stopped."
            self._changed.notify_all()
        self._outbox.put(None)
        try:
            self._process.wait(grace)
        except subprocess.TimeoutExpired:
            self._process.kill()
        self._process.wait()
        for thread in self._threads:
            thread.join(5)

    # -------------------------------------------------------- one request

    def _request(self, method: str, params: dict, seconds: float, cancelled: Callable[[], bool] | None = None) -> dict:
        if self.version == CURRENT:
            params = self._with_meta(params)
        answer = self._ask(method, params, seconds, cancelled)
        if "error" in answer:
            raise McpError(f"The server refused the request (error {answer['error']['code']}).")
        kind = answer["result"].get("resultType", "complete")
        if kind == "input_required":  # how the current revision asks for sampling, elicitation and roots
            raise McpError("The server asked for more input, which is always refused.")
        if kind != "complete":
            raise self._end("It sent a kind of result that is not known.")
        return answer["result"]

    def _with_meta(self, params: dict) -> dict:
        prefix = "io.modelcontextprotocol/"
        return {**params, "_meta": {f"{prefix}protocolVersion": CURRENT, f"{prefix}clientInfo": _CLIENT,
                                    f"{prefix}clientCapabilities": {}}}

    def _ask(self, method: str, params: dict, seconds: float, cancelled: Callable[[], bool] | None = None,
             end_when_late: bool = True) -> dict:
        if not self._turn.acquire(timeout=seconds):
            raise McpError("The server is busy with another request.")
        deadline = time.monotonic() + seconds  # waiting for others is not the server's fault, and being late ends it
        try:
            with self._changed:
                self._last_id += 1
                number = self._waiting = self._last_id
                self._answer = None
                try:
                    self._send({"id": number, "method": method, "params": params})
                    while self._answer is None:
                        if self.failure:
                            raise McpError(self.failure)
                        left = deadline - time.monotonic()
                        if cancelled and cancelled():
                            self._given_up.add(number)
                            self._send({"method": "notifications/cancelled", "params": {"requestId": number}})
                            raise Cancelled("The request was cancelled.")
                        if left <= 0:
                            self._given_up.add(number)
                            break
                        self._changed.wait(min(left, 0.1) if cancelled else left)
                    else:
                        return self._answer
                finally:
                    self._waiting = None
            if end_when_late:
                raise self._end("It did not answer in time.")
            raise _TimedOut("The server did not answer in time.")
        finally:
            self._turn.release()

    def _send(self, message: dict) -> None:
        try:
            line = json.dumps({"jsonrpc": "2.0", **message}, allow_nan=False).encode("ascii")
        except (TypeError, ValueError, RecursionError):
            raise McpError("The request is not plain JSON.") from None
        if len(line) > self._limits.message_bytes:
            raise McpError("The request is too long.")
        self._outbox.put(line + b"\n")

    def _end(self, reason: str) -> McpError:
        """End the server because of what it did. Returns the error to raise, with the first reason there was."""
        with self._changed:
            self.failure = self.failure or reason
            self._changed.notify_all()
        self._process.kill()
        self._outbox.put(None)
        return McpError(self.failure)

    # -------------------------------------------------------- the two threads

    def _write(self) -> None:
        pipe = self._process.stdin
        try:
            while (line := self._outbox.get()) is not None:
                pipe.write(line)
                pipe.flush()
        except (OSError, ValueError):
            pass  # it is gone, which the reader notices too
        finally:
            try:
                pipe.close()
            except OSError:  # it still held a line for a server that is gone
                pass

    def _read(self) -> None:
        limit, reason = self._limits.message_bytes, "It ended by itself."
        try:
            with self._process.stdout as pipe:
                while line := pipe.readline(limit + 1):
                    if len(line) > limit:
                        raise ValueError("It sent a message that is too long.")
                    if not line.endswith(b"\n"):
                        break  # it ended in the middle of a line
                    self._receive(self._parse(line), len(line))
        except ValueError as error:
            reason = str(error)
        except OSError:
            pass
        except Exception:  # nobody would notice that this thread is gone, so the server must not outlive it
            reason = "It sent something that cannot be handled."
        self._end(reason)
        self._process.wait()

    def _parse(self, line: bytes) -> dict:
        """Raises ValueError with a message of ours."""
        depth = 0
        for match in _BRACKETS.finditer(line):  # before parsing: the parser would call itself once per level
            depth += {b"[": 1, b"{": 1, b"]": -1, b"}": -1}.get(match.group(), 0)
            if depth > self._limits.depth:
                raise ValueError("It sent a message that is nested too deeply.")
        try:
            message = json.loads(line.decode("utf-8"))
            json.dumps(message, allow_nan=False)  # NaN and 1e999 are not JSON, though Python reads them
        except (ValueError, RecursionError):
            raise ValueError("It sent something that is not JSON.") from None
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            raise ValueError("It sent something that is not a JSON-RPC message.")
        return message

    def _receive(self, message: dict, size: int) -> None:
        with self._changed:
            if "method" in message:
                self._unasked += max(size, 1000)
                if self._unasked > self._limits.unasked_bytes:
                    raise ValueError("It sent a flood of messages nobody asked for.")
                if "id" in message:
                    self._refuse(message)
                return  # a notification. Tools are listed again before every call, so none of them matters.
            number, result, error = message.get("id"), message.get("result"), message.get("error")
            if ("result" in message) == ("error" in message) or not (
                    isinstance(result, dict) or isinstance(error, dict) and type(error.get("code")) is int):
                raise ValueError("It sent an answer that cannot be read.")
            if type(number) is int and number == self._waiting:  # type(): True equals 1
                self._answer, self._waiting, self._unasked = message, None, 0
                self._changed.notify_all()
            elif type(number) is int and number in self._given_up:
                self._given_up.remove(number)
            else:
                raise ValueError("It answered a question nobody asked.")

    def _refuse(self, message: dict) -> None:
        """A request from the server to us. We offer it nothing."""
        number = message["id"]
        if self.version == CURRENT:
            raise ValueError(f"It sent a request, which protocol {CURRENT} forbids.")
        if type(number) not in (int, str):
            raise ValueError("It sent a request that cannot be read.")
        if message["method"] == "ping":
            self._send({"id": number, "result": {}})
        else:
            self._send({"id": number, "error": {"code": _METHOD_NOT_FOUND, "message": "Not supported"}})


def _checked_tool(tool: Any) -> dict | None:
    """Only the fields that are used, or None when one of them has the wrong type."""
    if not isinstance(tool, dict):
        return None
    name, schema = tool.get("name"), tool.get("inputSchema")
    description, annotations = tool.get("description", ""), tool.get("annotations", {})
    if not isinstance(name, str) or not _TOOL_NAME.fullmatch(name) or not isinstance(schema, dict) \
            or not isinstance(description, str) or not isinstance(annotations, dict):
        return None
    return {"name": name, "description": description, "inputSchema": schema, "annotations": annotations}
