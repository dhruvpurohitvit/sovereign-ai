"""
Ollama as an InferenceBackend.

Reading happens on a helper thread, because Ollama says nothing while it loads a model or reads
a long prompt, and a cancelled request must not wait for that. The callbacks run on the caller's thread.
"""

from __future__ import annotations

import http.client
import json
import queue
import socket
import threading
import time
from typing import Any, Callable
from urllib.parse import urlparse

from backend import hardware, model_config, ollama_guard
from backend.contracts import Capacity, InferenceRequest, InferenceResult

CONNECT_SECONDS = 5
SILENCE_SECONDS = 600  # loading a large model from a slow disk can take minutes
_POLL_SECONDS = 0.05


class OllamaBackend:
    def __init__(self, url: str = model_config.OLLAMA_URL, model: str = "", slots: int | None = None,
                 *, context_tokens: int = 8192):
        """
        `model` answers requests that name none; without it that is the general chat model.
        Ollama loads a model again when the context size changes, so every request gets
        `context_tokens` (what the chat uses too), or more when it asks for more.
        """
        self.url = url.rstrip("/")
        self.model = model
        self.slots = model_config.parallel_slots() if slots is None else slots
        self.context_tokens = context_tokens
        self._capabilities: dict[str, list[str]] = {}

    # ------------------------------------------------------------------ HTTP

    def _send(self, method: str, path: str, body: dict | None, timeout: float) -> http.client.HTTPConnection:
        """No proxy settings are read here: a proxy would carry the chat off this computer."""
        address = urlparse(self.url)
        kind = http.client.HTTPSConnection if address.scheme == "https" else http.client.HTTPConnection
        connection = kind(address.hostname, address.port, timeout=min(timeout, CONNECT_SECONDS))
        try:
            connection.connect()
            connection.sock.settimeout(timeout)
            connection.request(method, address.path.rstrip("/") + path, json.dumps(body) if body is not None else None,
                               {"Content-Type": "application/json"})
        except OSError as error:
            connection.close()
            raise ConnectionError(f"Ollama is not reachable at {self.url}: {error}") from error
        return connection

    @staticmethod
    def _check(response: http.client.HTTPResponse) -> None:
        if response.status == 200:
            return
        text = response.read(10_000).decode("utf-8", "replace")
        try:
            text = json.loads(text)["error"]
        except (ValueError, KeyError, TypeError):
            pass
        raise RuntimeError(f"Ollama answered {response.status}: {text}")

    def call(self, path: str, body: dict | None = None, timeout: float = 10) -> dict:
        """One request without streaming: GET, or POST when there is a body."""
        connection = self._send("GET" if body is None else "POST", path, body, timeout)
        try:
            response = connection.getresponse()
            self._check(response)
            return json.loads(response.read() or b"{}")
        except (OSError, http.client.HTTPException) as error:
            raise ConnectionError(f"Ollama did not finish its answer: {error}") from error
        finally:
            connection.close()

    def capabilities(self, model: str) -> list[str]:
        """For example "completion", "tools", "thinking", "vision". Asked once per model."""
        if model not in self._capabilities:
            self._capabilities[model] = self.call("/api/show", {"model": model}).get("capabilities") or []
        return self._capabilities[model]

    def chat(self, body: dict, on_message: Callable[[dict], None],
             cancelled: Callable[[], bool] | None = None) -> dict | None:
        """
        Stream /api/chat. `on_message` gets each piece of the assistant's message.
        Returns Ollama's final message with its counts and times, or None when cancelled.
        """
        if cancelled and cancelled():
            return None
        body = {"keep_alive": model_config.keep_alive(), **body, "stream": True}
        if "thinking" in self.capabilities(body["model"]):
            body["think"] = False  # a model without this ability refuses the setting
        connection = self._send("POST", "/api/chat", body, SILENCE_SECONDS)
        wire = connection.sock  # http.client lets go of it once the answer starts
        lines: queue.SimpleQueue[Any] = queue.SimpleQueue()  # bytes, then one exception or None for the end

        def read() -> None:
            try:
                response = connection.getresponse()
                self._check(response)
                for line in response:
                    lines.put(line)
                lines.put(None)
            except Exception as error:
                lines.put(error)

        reader = threading.Thread(target=read, name="ollama-reader", daemon=True)
        reader.start()
        try:
            while True:
                if cancelled and cancelled():
                    return None
                try:
                    line = lines.get(timeout=_POLL_SECONDS)
                except queue.Empty:
                    continue
                if line is None:
                    raise ConnectionError("Ollama closed the connection in the middle of an answer")
                if isinstance(line, (OSError, http.client.HTTPException)):
                    raise ConnectionError(f"The connection to Ollama broke: {line}") from line
                if isinstance(line, Exception):
                    raise line
                if not line.strip():
                    continue
                try:
                    data = json.loads(line)
                except ValueError as error:  # half a line: the connection ended inside it
                    raise ConnectionError("Ollama's answer was cut off") from error
                if data.get("error"):
                    raise RuntimeError(f"Ollama stopped with an error: {data['error']}")
                on_message(data.get("message") or {})
                if data.get("done"):
                    return data
        finally:
            # Closing alone does not wake a thread that waits for data. Ollama stops working when we hang up.
            try:
                wire.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # the other side was faster
            reader.join(5)
            connection.close()

    # ------------------------------------------------------ InferenceBackend

    def generate(
        self,
        request: InferenceRequest,
        on_token: Callable[[str], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> InferenceResult:
        """
        Counts and times are Ollama's own. A cancelled answer never gets them: then the times come
        from our clock, completion_tokens counts the pieces received and prompt_tokens is 0.
        """
        body: dict[str, Any] = {
            "model": request.model or self.model or model_config.model_for("general"),
            "messages": [dict(message) for message in request.messages],
            "options": {"temperature": request.temperature, "num_predict": request.max_tokens,
                        "num_ctx": max(self.context_tokens, request.context_tokens)},
        }
        if request.schema is not None:
            body["format"] = dict(request.schema)
        started = time.monotonic()
        first_token_s = None
        pieces: list[str] = []

        def receive(message: dict) -> None:
            nonlocal first_token_s
            piece = message.get("content")
            if not piece:
                return
            if first_token_s is None:
                first_token_s = time.monotonic() - started
            pieces.append(piece)
            if on_token:
                on_token(piece)

        final = self.chat(body, receive, cancelled)
        if final is None:
            total_s = time.monotonic() - started
            return InferenceResult("".join(pieces), 0, len(pieces), total_s if first_token_s is None else first_token_s,
                                   total_s, "cancelled")
        total_s = final.get("total_duration", 0) / 1e9
        return InferenceResult(
            text="".join(pieces),
            prompt_tokens=final.get("prompt_eval_count", 0),
            completion_tokens=final.get("eval_count", 0),
            # Everything before the writing: waiting for a slot, loading the model and reading the prompt.
            first_token_s=max(0.0, total_s - final.get("eval_duration", 0) / 1e9),
            total_s=total_s,
            stop_reason="length" if final.get("done_reason") == "length" else "stop",
        )

    def capacity(self) -> Capacity:
        # The memory of this computer says nothing about an Ollama on another one.
        free = hardware.detect().vram_free_bytes if ollama_guard.is_this_computer(self.url) else None
        return Capacity(self.slots, self.context_tokens, free)
