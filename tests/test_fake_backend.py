"""The fake model runtime that the scheduler, agent and API tests rely on."""

import json
import threading

import pytest

from backend.contracts import InferenceRequest
from backend.inference.fake import FakeBackend

WAIT = 10  # only ends a broken test; a passing one never waits this long


class Clock:
    """Time that moves only when something sleeps."""

    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def ask(text="hello there", **fields):
    return InferenceRequest(messages=({"role": "user", "content": text},), **fields)


def test_a_list_is_answered_in_order_and_then_runs_out():
    backend = FakeBackend(script=["one", "two"])
    assert [backend.generate(ask()).text for _ in range(2)] == ["one", "two"]
    with pytest.raises(AssertionError, match="no scripted answer left"):
        backend.generate(ask())
    assert len(backend.requests) == 3


def test_a_function_answers_from_the_request():
    backend = FakeBackend(script=lambda request: request.messages[0]["content"].upper())
    assert backend.generate(ask("hi")).text == "HI"


def test_tokens_come_at_the_set_speed_without_real_time():
    clock = Clock()
    backend = FakeBackend(tokens_per_second=4, first_token_s=2, script=["a b  c\n"], clock=clock, sleep=clock.sleep)
    seen = []
    result = backend.generate(ask(), on_token=lambda piece: seen.append((piece, clock.now - 100)))
    assert seen == [("a ", 2.0), ("b  ", 2.25), ("c\n", 2.5)]
    assert result.text == "a b  c\n"
    assert (result.first_token_s, result.total_s) == (2.0, 2.5)
    assert (result.prompt_tokens, result.completion_tokens, result.stop_reason) == (2, 3, "stop")


def test_a_schema_gets_the_scripted_json():
    backend = FakeBackend(script=[{"answer": "4"}, "{broken"])
    schema = {"type": "object"}
    assert json.loads(backend.generate(ask(schema=schema)).text) == {"answer": "4"}
    assert backend.generate(ask(schema=schema)).text == "{broken"
    assert backend.requests[0].schema == schema
    with pytest.raises(ValueError, match="needs a script"):
        FakeBackend().generate(ask(schema=schema))


def test_max_tokens_cuts_the_answer():
    result = FakeBackend(script=["a b c"]).generate(ask(max_tokens=2))
    assert (result.text, result.stop_reason) == ("a b ", "length")


def test_cancelled_stops_between_tokens():
    seen = []
    result = FakeBackend(script=["a b c"]).generate(ask(), seen.append, lambda: len(seen) == 2)
    assert (result.text, result.stop_reason) == ("a b ", "cancelled")


def test_cancelled_before_the_first_token_does_not_wait():
    clock = Clock()
    backend = FakeBackend(first_token_s=9, clock=clock, sleep=clock.sleep)
    result = backend.generate(ask(), cancelled=lambda: True)
    assert (result.text, result.stop_reason, result.total_s) == ("", "cancelled", 0)


def test_it_can_be_told_to_fail_and_recovers():
    backend = FakeBackend(script=[ConnectionError("not reachable"), "fine"])
    with pytest.raises(ConnectionError, match="not reachable"):
        backend.generate(ask())
    assert backend.running == 0
    assert backend.generate(ask()).text == "fine"


def test_it_counts_requests_that_run_at_the_same_time():
    together = threading.Barrier(3)

    def script(request):
        together.wait(WAIT)
        return "done"

    backend = FakeBackend(script=script)
    threads = [threading.Thread(target=backend.generate, args=(ask(),)) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(WAIT)
    assert (backend.peak_running, backend.running) == (3, 0)


def test_capacity_can_change_and_a_speed_of_zero_is_refused():
    backend = FakeBackend(slots=2, free_vram_bytes=5)
    backend.slots = 1
    assert (backend.capacity().slots, backend.capacity().free_vram_bytes) == (1, 5)
    with pytest.raises(ValueError):
        FakeBackend(tokens_per_second=0)
