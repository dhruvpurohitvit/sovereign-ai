"""One shared model: order, limits, cancelling and failures. No test measures or waits for real time."""

import queue
import threading
from concurrent.futures import CancelledError, wait

import pytest

from backend import scheduler as scheduler_module
from backend.contracts import AgentRecord, InferenceRequest, QueueFull
from backend.inference.fake import FakeBackend
from backend.scheduler import Scheduler

WAIT = 10  # only ends a broken test; a passing one never waits this long
AGENT = AgentRecord("Test", "You are a test.")


class Clock:
    """Time that moves only when something sleeps."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Gate:
    """A script that holds every request, by its text, until the test lets it go."""

    def __init__(self):
        self.started = queue.Queue()
        self._open = {}
        self._lock = threading.Lock()

    def _event(self, name):
        with self._lock:
            return self._open.setdefault(name, threading.Event())

    def release(self, *names):
        for name in names:
            self._event(name).set()

    def __call__(self, request):
        name = text_of(request)
        self.started.put(name)
        assert self._event(name).wait(WAIT), f"{name} was never released"
        return name


def ask(text):
    return InferenceRequest(messages=({"role": "user", "content": text},))


def text_of(request):
    return request.messages[0]["content"]


def model_threads():
    return [thread for thread in threading.enumerate() if thread.name.startswith("model:")]


@pytest.fixture
def gate():
    return Gate()


@pytest.fixture
def make():
    """Builds schedulers, and proves after every test that they close and leave no thread behind."""
    made = []

    def build(backend, **options):
        made.append(Scheduler(backend, **options))
        return made[-1]

    yield build
    for scheduler in made:
        scheduler.close()
    assert model_threads() == []


def test_never_more_than_the_slots_and_first_in_first_out(make, gate):
    backend = FakeBackend(slots=2, script=gate)
    scheduler = make(backend)
    futures = {name: scheduler.submit(AGENT, ask(name)) for name in "abcde"}
    assert {gate.started.get(timeout=WAIT), gate.started.get(timeout=WAIT)} == {"a", "b"}
    assert (scheduler.stats()["running"], scheduler.stats()["waiting"]) == (2, 3)
    for done, following in (("b", "c"), ("c", "d"), ("a", "e")):
        gate.release(done)
        assert futures[done].result(WAIT).text == done
        assert gate.started.get(timeout=WAIT) == following
    gate.release("d", "e")
    assert [futures[name].result(WAIT).text for name in "de"] == ["d", "e"]
    assert backend.peak_running == 2
    assert scheduler.stats() == {
        "running": 0, "waiting": 0, "finished": 5, "failed": 0, "rejected": 0, "peak_running": 2,
    }


def test_a_full_queue_refuses_and_the_others_still_run(make, gate):
    backend = FakeBackend(slots=1, script=gate)
    scheduler = make(backend, max_queue=1)
    first, second = scheduler.submit(AGENT, ask("a")), scheduler.submit(AGENT, ask("b"))
    with pytest.raises(QueueFull):
        scheduler.submit(AGENT, ask("c"))
    assert (scheduler.stats()["rejected"], scheduler.stats()["waiting"]) == (1, 1)
    gate.release("a", "b")
    assert (first.result(WAIT).text, second.result(WAIT).text) == ("a", "b")
    assert [text_of(request) for request in backend.requests] == ["a", "b"]


def test_no_queue_at_all_still_uses_every_free_slot(make, gate):
    scheduler = make(FakeBackend(slots=2, script=gate), max_queue=0)
    futures = [scheduler.submit(AGENT, ask(name)) for name in "ab"]
    with pytest.raises(QueueFull):
        scheduler.submit(AGENT, ask("c"))
    gate.release("a", "b")
    assert [future.result(WAIT).text for future in futures] == ["a", "b"]


def test_max_seconds_stops_a_running_request(make):
    clock = Clock()
    backend = FakeBackend(tokens_per_second=1, script=["a b c d e f"], clock=clock, sleep=clock.sleep)
    future = make(backend, clock=clock).submit(AgentRecord("Slow", "", max_seconds=3), ask("x"))
    result = future.result(WAIT)
    assert (result.text, result.stop_reason, future.timed_out) == ("a b c ", "cancelled", True)


def test_max_seconds_does_not_count_time_in_the_queue(make):
    clock = Clock()
    second_is_waiting = threading.Event()

    def script(request):
        if text_of(request) == "long":
            assert second_is_waiting.wait(WAIT)
            clock.sleep(1000)
        return "a b c"

    backend = FakeBackend(slots=1, tokens_per_second=1, script=script, clock=clock, sleep=clock.sleep)
    scheduler = make(backend, clock=clock)
    scheduler.submit(AgentRecord("Long", "", max_seconds=5000), ask("long"))
    future = scheduler.submit(AgentRecord("Short", "", max_seconds=5), ask("short"))
    second_is_waiting.set()
    assert future.result(WAIT).stop_reason == "stop"
    assert clock.now > 1000


def test_a_waiting_request_that_is_cancelled_never_runs(make, gate):
    backend = FakeBackend(slots=1, script=gate)
    scheduler = make(backend, max_queue=1)
    first, second = scheduler.submit(AGENT, ask("a")), scheduler.submit(AGENT, ask("b"))
    assert second.cancel() and second.cancel()
    assert wait([second], timeout=WAIT).done == {second}
    assert scheduler.stats()["waiting"] == 0
    third = scheduler.submit(AGENT, ask("c"))  # its place in the queue is free again
    gate.release("a", "c")
    assert (first.result(WAIT).text, third.result(WAIT).text) == ("a", "c")
    assert [text_of(request) for request in backend.requests] == ["a", "c"]
    with pytest.raises(CancelledError):
        second.result(WAIT)


def test_a_running_request_that_is_cancelled_is_stopped(make):
    producing, go_on = threading.Event(), threading.Event()

    def sleep(_seconds):  # called between the first and the second token
        producing.set()
        assert go_on.wait(WAIT)

    scheduler = make(FakeBackend(tokens_per_second=1, script=["a b c"], sleep=sleep))
    future = scheduler.submit(AGENT, ask("x"))
    assert producing.wait(WAIT)
    assert future.cancel() is False
    go_on.set()
    result = future.result(WAIT)
    assert (result.text, result.stop_reason, future.timed_out) == ("a ", "cancelled", False)


def test_cancel_racing_against_start(make):
    """Whoever wins, the request either never reaches the model or is stopped there."""
    for _ in range(200):
        finish_first, cancel_returned = threading.Event(), threading.Event()

        def script(request):
            assert (finish_first if text_of(request) == "first" else cancel_returned).wait(WAIT)
            return "a b"

        backend = FakeBackend(slots=1, script=script)
        scheduler = make(backend)
        first, second = scheduler.submit(AGENT, ask("first")), scheduler.submit(AGENT, ask("second"))
        together = threading.Barrier(2)

        def finish():
            together.wait(WAIT)
            finish_first.set()

        finisher = threading.Thread(target=finish)
        finisher.start()
        together.wait(WAIT)
        never_started = second.cancel()
        cancel_returned.set()
        finisher.join(WAIT)
        assert first.result(WAIT).stop_reason == "stop"
        if never_started:
            with pytest.raises(CancelledError):
                second.result(WAIT)
        else:
            assert second.result(WAIT).stop_reason == "cancelled"
        assert len(backend.requests) == (1 if never_started else 2)
        assert (scheduler.stats()["running"], scheduler.stats()["waiting"]) == (0, 0)


def test_one_failure_does_not_stop_the_others(make):
    scheduler = make(FakeBackend(slots=1, script=["a", ConnectionError("not reachable"), "c"]))
    futures = [scheduler.submit(AGENT, ask(name)) for name in "abc"]
    assert futures[0].result(WAIT).text == "a"
    with pytest.raises(ConnectionError, match="not reachable"):
        futures[1].result(WAIT)
    assert futures[2].result(WAIT).text == "c"
    assert (scheduler.stats()["finished"], scheduler.stats()["failed"]) == (2, 1)


def test_it_follows_capacity_down_and_up(make, gate):
    backend = FakeBackend(slots=2, script=gate)
    scheduler = make(backend)
    futures = {name: scheduler.submit(AGENT, ask(name)) for name in "abcdef"}
    backend.slots = 1
    gate.release("a")
    futures["a"].result(WAIT)
    assert (scheduler.stats()["running"], scheduler.stats()["waiting"]) == (1, 4)  # c has to wait for b
    gate.release("b")
    futures["b"].result(WAIT)
    assert (scheduler.stats()["running"], scheduler.stats()["waiting"]) == (1, 3)
    backend.slots = 3
    gate.release("c")
    futures["c"].result(WAIT)
    assert (scheduler.stats()["running"], scheduler.stats()["waiting"]) == (3, 0)
    gate.release("d", "e", "f")
    assert [futures[name].result(WAIT).text for name in "def"] == ["d", "e", "f"]


@pytest.mark.parametrize("broken", [False, True])
def test_one_request_always_makes_progress(make, gate, broken):
    backend = FakeBackend(slots=0, script=gate)
    if broken:

        def capacity():
            raise ConnectionError("not reachable")

        backend.capacity = capacity
    scheduler = make(backend)
    futures = [scheduler.submit(AGENT, ask(name)) for name in "abc"]
    assert (scheduler.stats()["running"], scheduler.stats()["waiting"]) == (1, 2)
    gate.release("a", "b", "c")
    assert [future.result(WAIT).text for future in futures] == ["a", "b", "c"]
    assert backend.peak_running == 1


def test_a_thread_that_cannot_start_fails_only_its_own_request(make, monkeypatch):
    class NoThread(threading.Thread):
        def start(self):
            raise RuntimeError("can't start new thread")

    scheduler = make(FakeBackend())
    with monkeypatch.context() as patch:
        patch.setattr(scheduler_module.threading, "Thread", NoThread)
        future = scheduler.submit(AGENT, ask("a"))
    with pytest.raises(RuntimeError, match="new thread"):
        future.result(WAIT)
    assert (scheduler.stats()["running"], scheduler.stats()["failed"]) == (0, 1)
    assert scheduler.submit(AGENT, ask("b")).result(WAIT).text == "ok"


def test_close_cancels_what_waits_and_stops_what_runs(make):
    producing, stopping = threading.Event(), threading.Event()

    def sleep(_seconds):
        producing.set()
        assert stopping.wait(WAIT)

    backend = FakeBackend(slots=1, tokens_per_second=1, script=["a b", "never"], sleep=sleep)
    scheduler = make(backend)
    running, waiting = scheduler.submit(AGENT, ask("a")), scheduler.submit(AGENT, ask("b"))
    assert producing.wait(WAIT)
    waiting.add_done_callback(lambda _future: stopping.set())  # let the runtime go on once close() is at work
    scheduler.close()
    assert waiting.cancelled()
    assert running.done() and running.result().stop_reason == "cancelled"
    assert len(backend.requests) == 1
    assert model_threads() == []
    scheduler.close()
    with pytest.raises(RuntimeError, match="closed"):
        scheduler.submit(AGENT, ask("c"))


def test_close_does_not_hang_on_a_runtime_that_ignores_it(make, gate, monkeypatch):
    monkeypatch.setattr(scheduler_module, "CLOSE_WAIT_S", 0.0)
    scheduler = make(FakeBackend(script=gate))
    future = scheduler.submit(AGENT, ask("a"))
    gate.started.get(timeout=WAIT)
    scheduler.close()
    assert not future.done() and model_threads()[0].daemon
    gate.release("a")
    assert future.result(WAIT).stop_reason == "cancelled"
    monkeypatch.undo()


def test_close_from_a_callback_does_not_wait_for_itself(make, gate):
    scheduler = make(FakeBackend(script=gate))
    closed = threading.Event()
    future = scheduler.submit(AGENT, ask("a"))
    future.add_done_callback(lambda _future: (scheduler.close(), closed.set()))
    gate.release("a")
    assert closed.wait(WAIT)


def test_an_idle_scheduler_holds_no_thread_and_no_request(make):
    scheduler = make(FakeBackend())
    assert scheduler.submit(AGENT, ask("a")).result(WAIT).text == "ok"
    for thread in model_threads():
        thread.join(WAIT)
    assert model_threads() == []
    assert not (scheduler._threads or scheduler._running or scheduler._waiting)


def test_twenty_agents_on_four_slots(make):
    """20 agents ask 10 times each, from their own threads; a tenth of the requests fail."""
    full = threading.Barrier(4)
    first_four = threading.Semaphore(4)

    def script(request):
        if first_four.acquire(blocking=False):
            full.wait(WAIT)  # proves that four really run at the same time
        number = int(text_of(request).split("-")[1])
        return ValueError("scripted failure") if number == 7 else text_of(request)

    backend = FakeBackend(slots=4, script=script)
    scheduler = make(backend)
    wrong = []

    def agent(name):
        for number in range(10):
            text = f"{name}-{number}"
            future = scheduler.submit(AgentRecord(name, ""), ask(text))
            error = future.exception(WAIT)
            if (error is not None) if number != 7 else not isinstance(error, ValueError):
                wrong.append((text, error))
            elif error is None and future.result().text != text:
                wrong.append((text, future.result().text))

    agents = [threading.Thread(target=agent, args=(f"agent{index}",)) for index in range(20)]
    for thread in agents:
        thread.start()
    for thread in agents:
        thread.join(6 * WAIT)
    assert not any(thread.is_alive() for thread in agents) and wrong == []
    assert backend.peak_running == 4
    assert scheduler.stats() == {
        "running": 0, "waiting": 0, "finished": 180, "failed": 20, "rejected": 0, "peak_running": 4,
    }
