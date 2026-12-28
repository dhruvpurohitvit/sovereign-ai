"""
A model runtime that needs no model and no GPU, for tests.

It gives scripted answers, at a set speed, on a clock the test may replace.
"""

from __future__ import annotations

import json
import re
import threading
import time
from typing import Any, Callable, Iterable

from backend.contracts import Capacity, InferenceRequest, InferenceResult

# Text is sent as is. A dict or list is sent as JSON. An exception is raised instead of answering.
Answer = Any


class FakeBackend:
    """
    `script` is a list of answers, handed out in the order requests arrive, or a function of the request.
    Several requests may call a script function at the same time.

    `slots` and `free_vram_bytes` may be changed at any time, to act out memory filling up. More requests than
    `slots` are not refused, only counted: `peak_running` shows whether the caller kept to the limit.
    """

    def __init__(
        self,
        slots: int = 4,
        tokens_per_second: float = float("inf"),
        first_token_s: float = 0.0,
        script: Iterable[Answer] | Callable[[InferenceRequest], Answer] | None = None,
        *,
        context_tokens_per_slot: int = 4096,
        free_vram_bytes: int | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ):
        if tokens_per_second <= 0:
            raise ValueError("tokens_per_second must be above zero")
        self.slots = slots
        self.context_tokens_per_slot = context_tokens_per_slot
        self.free_vram_bytes = free_vram_bytes
        self.requests: list[InferenceRequest] = []  # everything asked so far, in order of arrival
        self.running = 0
        self.peak_running = 0
        self._token_s = 1 / tokens_per_second
        self._first_token_s = first_token_s
        self._script = script if callable(script) or script is None else iter(script)
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()

    def capacity(self) -> Capacity:
        return Capacity(self.slots, self.context_tokens_per_slot, self.free_vram_bytes)

    def generate(
        self,
        request: InferenceRequest,
        on_token: Callable[[str], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> InferenceResult:
        started = self._clock()
        with self._lock:
            self.requests.append(request)
            self.running += 1
            self.peak_running = max(self.peak_running, self.running)
            # A list is read under the lock, so that answers follow the order of arrival.
            answer = None if callable(self._script) else self._next_answer(request)
        try:
            if callable(self._script):
                answer = self._script(request)
            if isinstance(answer, BaseException):
                raise answer
            text = answer if isinstance(answer, str) else json.dumps(answer)
            return self._produce(text, request, started, on_token, cancelled)
        finally:
            with self._lock:
                self.running -= 1

    def _next_answer(self, request: InferenceRequest) -> Answer:
        """An exception is returned, not raised, so that generate() has one place that fails."""
        if self._script is None:
            if request.schema:
                return ValueError("FakeBackend needs a script to answer a request with a schema")
            return "ok"
        try:
            return next(self._script)
        except StopIteration:
            return AssertionError("FakeBackend has no scripted answer left")

    def _produce(self, text, request, started, on_token, cancelled) -> InferenceResult:
        pieces = re.findall(r"\S+\s*|\s+", text)  # one word is one token; together they are the exact text
        sent: list[str] = []
        first_token_s = None
        stop_reason = "stop"
        for piece in pieces:
            if len(sent) >= request.max_tokens:
                stop_reason = "length"
                break
            wait = self._token_s if sent else self._first_token_s
            if wait and not (cancelled and cancelled()):
                self._sleep(wait)
            if cancelled and cancelled():
                stop_reason = "cancelled"
                break
            if first_token_s is None:
                first_token_s = self._clock() - started
            sent.append(piece)
            if on_token:
                on_token(piece)
        total_s = self._clock() - started
        return InferenceResult(
            text="".join(sent),
            prompt_tokens=sum(len(message["content"].split()) for message in request.messages),
            completion_tokens=len(sent),
            first_token_s=total_s if first_token_s is None else first_token_s,
            total_s=total_s,
            stop_reason=stop_reason,
        )
