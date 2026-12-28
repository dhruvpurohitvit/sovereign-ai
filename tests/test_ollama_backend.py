"""OllamaBackend against a small local server that imitates Ollama. The real one is never contacted."""

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from backend import hardware, model_config
from backend.contracts import InferenceRequest
from backend.inference.ollama import OllamaBackend

S = 1_000_000_000  # Ollama counts in nanoseconds


class FakeOllama:
    """Set the attributes to act out a situation. `chats` and `unloaded` hold what was asked."""

    def __init__(self):
        self.version = "0.40.0"
        self.models = {"qwen3:8b": "a" * 64}
        self.capabilities = ["completion", "tools", "thinking"]
        self.loaded: dict[str, float] = {}  # tag: share on the GPU
        self.share = 1.0  # for the next model that is loaded
        self.answer = lambda body: ["Hello", " there"]  # pieces, or dicts for whole messages
        self.final = lambda body: {"done_reason": "stop", "total_duration": 3 * S, "load_duration": S // 2,
                                   "prompt_eval_count": 1000, "prompt_eval_duration": S, "eval_count": 160,
                                   "eval_duration": 2 * S}
        self.status = 200
        self.hold = threading.Event()  # set: answers are not held back
        self.hold.set()
        self.cut_off = False
        self.hung_up = threading.Event()
        self.chats, self.unloaded = [], []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, data, status=200):
                self.send_response(status)
                self.end_headers()
                self.wfile.write(json.dumps(data).encode())

            def do_GET(self):
                if self.path == "/api/version":
                    self.reply({"version": fake.version})
                elif self.path == "/api/tags":
                    self.reply({"models": [{"name": n, "digest": d} for n, d in fake.models.items()]})
                elif self.path == "/api/ps":
                    self.reply({"models": [{"name": n, "size": 1000, "size_vram": int(1000 * share)}
                                           for n, share in fake.loaded.items()]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/api/show":
                    return self.reply({"capabilities": fake.capabilities})
                if self.path == "/api/generate":
                    fake.unloaded.append(body["model"])
                    fake.loaded.pop(body["model"], None)
                    return self.reply({"done": True})
                fake.chats.append(body)
                if fake.status != 200:
                    return self.reply({"error": "model not found"}, fake.status)
                fake.loaded.setdefault(body["model"], fake.share)
                if not fake.hold.is_set():
                    self.wait_for_hang_up()
                    return
                self.send_response(200)
                self.end_headers()
                for piece in fake.answer(body):
                    message = piece if isinstance(piece, dict) else {"role": "assistant", "content": piece}
                    self.wfile.write(json.dumps({"message": message, "done": False}).encode() + b"\n")
                    self.wfile.flush()
                if fake.cut_off:
                    self.wfile.write(b'{"message": {"content": "hal')
                    return
                last = {"message": {"content": ""}, "done": True, **fake.final(body)}
                self.wfile.write(json.dumps(last).encode() + b"\n")

            def wait_for_hang_up(self):
                self.connection.settimeout(10)
                try:
                    if self.connection.recv(1) == b"":
                        fake.hung_up.set()
                except ConnectionError:
                    fake.hung_up.set()
                except TimeoutError:
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.server.handle_error = lambda *_: None  # clients that hang up are part of the tests
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def ollama():
    fake = FakeOllama()
    yield fake
    fake.close()


def ask(**details):
    return InferenceRequest(messages=({"role": "user", "content": "Hi"},), **details)


def test_streams_and_reports_ollamas_own_counts_and_times(ollama):
    received = []
    result = OllamaBackend(ollama.url, "qwen3:8b").generate(ask(max_tokens=50, temperature=0.3), received.append)
    assert received == ["Hello", " there"] and result.text == "Hello there"
    assert (result.prompt_tokens, result.completion_tokens, result.stop_reason) == (1000, 160, "stop")
    assert result.total_s == 3 and result.first_token_s == 1  # all but the two seconds of writing
    body = ollama.chats[0]
    assert body["model"] == "qwen3:8b" and body["stream"] is True and "format" not in body
    assert body["options"] == {"temperature": 0.3, "num_predict": 50, "num_ctx": 8192}
    assert body["think"] is False


def test_schema_becomes_the_format_and_the_length_limit_is_reported(ollama):
    schema = {"type": "object", "properties": {"a": {"type": "string"}}}
    ollama.final = lambda body: {"done_reason": "length"}
    result = OllamaBackend(ollama.url).generate(ask(model="other:1b", schema=schema, context_tokens=16384))
    assert ollama.chats[0]["format"] == schema
    assert ollama.chats[0]["model"] == "other:1b" and ollama.chats[0]["options"]["num_ctx"] == 16384
    assert result.stop_reason == "length"


def test_a_model_without_thinking_is_never_sent_the_setting(ollama):
    ollama.capabilities = ["completion"]
    OllamaBackend(ollama.url, "qwen2.5vl:7b").generate(ask())
    assert "think" not in ollama.chats[0]


def test_hidden_reasoning_is_not_part_of_the_answer(ollama):
    ollama.answer = lambda body: [{"content": "", "thinking": "secret"}, "Four"]
    assert OllamaBackend(ollama.url, "m").generate(ask()).text == "Four"


def test_cancelling_before_the_first_word_hangs_up_at_once(ollama):
    ollama.hold.clear()  # as while loading a model: no byte comes back
    started = time.monotonic()
    result = OllamaBackend(ollama.url, "m").generate(ask(), cancelled=lambda: bool(ollama.chats))
    assert result.stop_reason == "cancelled" and result.text == ""
    assert time.monotonic() - started < 5
    assert ollama.hung_up.wait(5)


def test_cancelling_in_the_middle_keeps_what_was_written(ollama):
    received = []
    ollama.answer = lambda body: (str(n) for n in range(10_000))
    result = OllamaBackend(ollama.url, "m").generate(ask(), received.append, lambda: len(received) >= 3)
    assert result.text == "012" and result.completion_tokens == 3 and result.stop_reason == "cancelled"


def test_an_error_in_the_callback_reaches_the_caller(ollama):
    def fail(_):
        raise KeyError("mine")

    with pytest.raises(KeyError):
        OllamaBackend(ollama.url, "m").generate(ask(), fail)


def test_unreachable_and_cut_off_are_connection_errors(ollama):
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))  # bound but not listening: nothing answers here
        with pytest.raises(ConnectionError):
            OllamaBackend(f"http://127.0.0.1:{unused.getsockname()[1]}", "m").generate(ask())
    ollama.cut_off = True
    with pytest.raises(ConnectionError):
        OllamaBackend(ollama.url, "m").generate(ask())


def test_ollamas_own_error_is_passed_on(ollama):
    ollama.status = 404
    with pytest.raises(RuntimeError, match="model not found"):
        OllamaBackend(ollama.url, "m").generate(ask())


def test_capacity(ollama, monkeypatch):
    monkeypatch.setattr(hardware, "detect", lambda: hardware.Hardware(vram_total_bytes=8, vram_free_bytes=5))
    monkeypatch.delenv("OLLAMA_NUM_PARALLEL", raising=False)
    capacity = OllamaBackend(ollama.url).capacity()
    assert (capacity.slots, capacity.context_tokens_per_slot, capacity.free_vram_bytes) == (1, 8192, 5)
    monkeypatch.setenv("OLLAMA_NUM_PARALLEL", "4")
    assert OllamaBackend(ollama.url).capacity().slots == 4
    assert OllamaBackend(ollama.url, slots=2).capacity().slots == 2
    monkeypatch.setenv("OLLAMA_NUM_PARALLEL", "many")
    assert model_config.parallel_slots() == 1
    # Another computer's Ollama has another graphics card.
    assert OllamaBackend("http://192.168.1.20:11434").capacity().free_vram_bytes is None
