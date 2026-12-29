"""
Many agents, one model.

Every request goes through one Scheduler, which sends at most as many to the model runtime at once as the
runtime says it can run. The others wait in line, first in, first out. A waiting agent is only an entry in that
line, and an agent that asks for nothing holds nothing: a thread exists only while a request runs.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from concurrent.futures import Future
from typing import Callable

from backend.contracts import AgentRecord, InferenceBackend, InferenceRequest, InferenceResult, QueueFull
from backend.logger import log

CLOSE_WAIT_S = 10.0  # a runtime stuck for longer must not keep the whole program from ending


class InferenceFuture(Future):
    """
    A Future whose cancel() also stops a request that already runs.

    As usual cancel() returns False once the request runs, but the runtime is told to stop, and the result
    then arrives with the text so far and stop_reason "cancelled". `timed_out` tells whether max_seconds did that.
    """

    def __init__(self, withdraw: Callable[[InferenceFuture], bool]):
        super().__init__()
        self.timed_out = False
        self._stop = threading.Event()
        self._withdraw = withdraw

    def cancel(self) -> bool:
        # The flag comes first. If the request starts between these two lines, it sees the flag and stops.
        self._stop.set()
        cancelled = super().cancel()
        if cancelled and self._withdraw(self):
            self.set_running_or_notify_cancel()  # wakes concurrent.futures.wait() and as_completed()
        return cancelled


class Scheduler:
    def __init__(
        self, backend: InferenceBackend, *, max_queue: int = 64, clock: Callable[[], float] = time.monotonic
    ):
        self._backend = backend
        self._max_queue = max_queue
        self._clock = clock
        self._lock = threading.Lock()  # guards everything below; no Future is settled while holding it
        self._waiting: deque[tuple[InferenceFuture, AgentRecord, InferenceRequest]] = deque()
        self._running: set[InferenceFuture] = set()
        self._threads: set[threading.Thread] = set()
        self._closed = False
        self._finished = self._failed = self._rejected = self._peak_running = 0

    def submit(self, record: AgentRecord, request: InferenceRequest) -> InferenceFuture:
        """Raises QueueFull when the request can neither start nor wait. The Future carries errors of the runtime."""
        future = InferenceFuture(self._withdraw)
        entry = (future, record, request)
        with self._lock:
            if self._closed:
                raise RuntimeError("the scheduler is closed")
            self._waiting.append(entry)
            unstartable = self._admit()
            full = len(self._waiting) > self._max_queue
            if full:
                self._waiting.pop()  # the line is first in, first out, so the last entry is this one
                self._rejected += 1
        self._fail(unstartable)
        if full:
            raise QueueFull(f"{self._max_queue} requests are already waiting for the model")
        return future

    def stats(self) -> dict[str, int]:
        """`finished` includes requests stopped while running. One withdrawn before it started is not counted."""
        with self._lock:
            return {
                "running": len(self._running),
                "waiting": len(self._waiting),
                "finished": self._finished,
                "failed": self._failed,
                "rejected": self._rejected,
                "peak_running": self._peak_running,
            }

    def close(self) -> None:
        """Cancels what waits, stops what runs, and waits for its threads to end. May be called twice."""
        with self._lock:
            self._closed = True
            futures = [*self._running, *(entry[0] for entry in self._waiting)]
            threads = self._threads - {threading.current_thread()}  # a Future's callback may call close()
        for future in futures:
            future.cancel()
        deadline = time.monotonic() + CLOSE_WAIT_S
        for thread in threads:
            thread.join(max(0.0, deadline - time.monotonic()))
        stuck = sum(thread.is_alive() for thread in threads)
        if stuck:
            log.warning("The model runtime did not stop %d request(s) within %.0f s", stuck, CLOSE_WAIT_S)

    # ------------------------------------------------------------ internals

    def _withdraw(self, future: InferenceFuture) -> bool:
        """True if the cancelled request was still in line. False if _admit() already took it out."""
        with self._lock:
            for entry in self._waiting:
                if entry[0] is future:
                    self._waiting.remove(entry)
                    return True
        return False

    def _slots(self) -> int:
        """Asked every time, because free memory changes. With nothing running one request always goes ahead."""
        minimum = 0 if self._running else 1
        try:
            return max(minimum, self._backend.capacity().slots)
        except Exception as error:
            # Not reachable: let one request find out, so that its caller gets the real error.
            log.warning("The model runtime did not report its capacity: %s", error)
            return minimum

    def _admit(self) -> list[tuple[InferenceFuture, BaseException]]:
        """Starts what fits. Called with the lock held; returns the requests the caller must _fail() without it."""
        unstartable = []
        while self._waiting and not self._closed and len(self._running) < self._slots():
            future, record, request = self._waiting.popleft()
            if not future.set_running_or_notify_cancel():
                continue  # cancelled a moment ago
            thread = threading.Thread(
                target=self._run, args=(future, record, request), name=f"model:{record.name}", daemon=True
            )
            self._running.add(future)
            self._threads.add(thread)
            try:
                thread.start()
            except RuntimeError as error:  # the system has no thread left
                self._running.discard(future)
                self._threads.discard(thread)
                self._failed += 1
                unstartable.append((future, error))
            self._peak_running = max(self._peak_running, len(self._running))
        return unstartable

    @staticmethod
    def _fail(unstartable: list[tuple[InferenceFuture, BaseException]]) -> None:
        for future, error in unstartable:
            future.set_exception(error)

    def _run(self, future: InferenceFuture, record: AgentRecord, request: InferenceRequest) -> None:
        started = self._clock()

        def cancelled() -> bool:
            if future._stop.is_set():
                return True
            if self._clock() - started >= record.max_seconds:
                future.timed_out = True
            return future.timed_out

        result = error = None
        try:
            result = self._backend.generate(request, cancelled=cancelled)
        except BaseException as raised:  # whatever it is, it belongs to this request only
            error = raised
        with self._lock:
            self._running.discard(future)
            if error is None:
                self._finished += 1
            else:
                self._failed += 1
            unstartable = self._admit()
        self._fail(unstartable)
        # Settled last, so that whoever waits for this result sees the counts and the next request already moved on.
        if error is None:
            future.set_result(result)
        else:
            future.set_exception(error)
        with self._lock:
            self._threads.discard(threading.current_thread())
