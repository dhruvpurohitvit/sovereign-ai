"""Speed (live answers, chat memory, model choice) and privacy (outbound firewall)."""

import socket
import threading
import time

import pytest

from backend import egress, model_config
from backend.jobs import JobQueue


# ------------------------------------------------------------------ firewall

@pytest.fixture
def firewall():
    assert egress.install()
    yield
    egress.uninstall()


def test_firewall_blocks_internet_but_not_this_computer(firewall):
    with pytest.raises(OSError):
        socket.create_connection(("93.184.216.34", 443), timeout=2)  # a public address
    with pytest.raises(OSError):
        socket.getaddrinfo("api.openai.com", 443)  # not even the DNS lookup leaves

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    client = socket.create_connection(("127.0.0.1", port), timeout=2)  # local is fine
    client.close()
    server.close()
    socket.getaddrinfo("localhost", 11434)

    status = egress.status()
    assert status["firewall_on"] is True
    assert any("93.184.216.34" in entry["target"] for entry in status["recent_blocked"])


def test_firewall_lets_only_an_explicit_owner_window_out(firewall):
    seen = {}

    def other_thread():
        try:
            socket.getaddrinfo("huggingface.co", 443)
            seen["other"] = "allowed"
        except OSError:
            seen["other"] = "blocked"

    with egress.allowed("test"):
        assert egress._window_open() == "test"
        worker = threading.Thread(target=other_thread)
        worker.start()
        worker.join()
    # The window belongs to one thread only: a guest's request on another thread stays blocked.
    assert seen["other"] == "blocked"
    assert egress._window_open() is None


def test_private_network_counts_as_local():
    for address in ("127.0.0.1", "::1", "192.168.1.20", "10.0.0.5", "172.16.3.4", "fe80::1"):
        assert egress.is_local_ip(address), address
    for address in ("8.8.8.8", "1.1.1.1", "2606:4700::1111"):
        assert not egress.is_local_ip(address), address


def test_privacy_endpoint_reports_the_firewall():
    from fastapi.testclient import TestClient

    from backend.api import app
    from conftest import TEST_PASSWORD, TEST_USER

    with TestClient(app) as client:
        client.post("/auth/login", json={"username": TEST_USER, "password": TEST_PASSWORD})
        info = client.get("/privacy").json()
    assert info["firewall_on"] is True
    assert info["cloud_ai_services_used"] == []
    assert "no cloud ai service" in info["statement"].lower()
    assert not egress.is_installed()  # removed again when the server stops


def test_chroma_telemetry_is_off():
    source = open("backend/rag_engine.py").read()
    assert "anonymized_telemetry=False" in source


# ------------------------------------------------------------- live answers

def test_answer_streams_live_and_a_late_reader_catches_up(tmp_path):
    release = threading.Event()

    def handler(job, emit):
        for word in ["Hello", " there", ",", " friend"]:
            emit("delta", word)
            time.sleep(0.02)
        release.wait(5)
        return {"final_output": "Hello there, friend"}

    queue = JobQueue(str(tmp_path / "jobs.db"), handler=handler, workers=1, poll_seconds=0.05)
    queue.start()
    try:
        job = queue.submit("alice", "s1", "hi", {}, None)
        text = ""
        events = queue.follow(job["job_id"], "alice", timeout=10)
        for event in events:
            if event["type"] == "partial":
                assert event["offset"] == len(text)
                text += event["text"]
            if text == "Hello there, friend":
                break
        assert text == "Hello there, friend"

        # A phone that reconnects mid-answer gets everything so far in one go.
        late = next(e for e in queue.follow(job["job_id"], "alice", timeout=5) if e["type"] == "partial")
        assert late == {"type": "partial", "offset": 0, "text": "Hello there, friend"}

        release.set()
        assert queue.wait(job["job_id"], "alice", timeout=5)["status"] == "done"
        stored = queue.get(job["job_id"], "alice")["events"]
        assert not any(e["type"] in ("partial", "delta") for e in stored)  # words are not written to disk
    finally:
        release.set()
        queue.stop()


def test_hidden_reasoning_never_reaches_the_reader():
    from backend.agent import SovereignAgent

    strip = SovereignAgent.strip_thinking
    assert strip("<think>long private notes</think>\n\nThe answer is 4.") == "The answer is 4."
    assert strip("<think>still thinking about") == ""
    assert strip("Plain answer") == "Plain answer"


class _Chunk:
    def __init__(self, content, reasoning=None):
        self.content = content
        self.additional_kwargs = {"reasoning_content": reasoning} if reasoning else {}


class _FakeLLM:
    def __init__(self, chunks):
        self.chunks = chunks

    def stream(self, messages):
        yield from self.chunks


def test_generation_streams_words_and_hides_inline_thinking():
    from backend.agent import SovereignAgent

    agent = SovereignAgent.__new__(SovereignAgent)
    received = []
    llm = _FakeLLM([_Chunk("<think>"), _Chunk("secret"), _Chunk("</think>"), _Chunk("Four"), _Chunk(" is right.")])
    output = agent._generate(llm, [], lambda kind, text: received.append((kind, text)))
    assert output == "Four is right."
    assert ("thinking", "") in received
    assert "".join(text for kind, text in received if kind == "text") == "Four is right."
    assert not any("secret" in text for _, text in received)


def test_generation_reports_native_reasoning():
    from backend.agent import SovereignAgent

    agent = SovereignAgent.__new__(SovereignAgent)
    received = []
    llm = _FakeLLM([_Chunk("", reasoning="hmm"), _Chunk("Done.")])
    assert agent._generate(llm, [], lambda kind, text: received.append((kind, text))) == "Done."
    assert received == [("thinking", ""), ("text", "Done.")]


def test_model_remembers_the_latest_turns_not_the_first(session_id):
    from backend.agent import SovereignAgent
    from backend.db import db

    for number in range(20):
        db.save_message(session_id, "user", f"question {number}")
        db.save_message(session_id, "assistant", f"answer {number}")
    db.save_message(session_id, "tool", "{'internal': 1}")

    agent = SovereignAgent.__new__(SovereignAgent)
    history = agent._history_messages(session_id, turns=6)
    texts = [message.content for message in history]
    assert texts[-1] == "answer 19"
    assert "question 0" not in texts
    assert all("internal" not in text for text in texts)
    assert [type(message).__name__ for message in history[:2]] in (["HumanMessage", "AIMessage"],
                                                                  ["AIMessage", "HumanMessage"])


# ------------------------------------------------------------- model choice

def test_8gb_laptop_uses_one_model_for_chat_and_code():
    tier = model_config.select_tier(vram_gb=8.0)
    assert tier.name == "medium"
    assert tier.models["general"] == tier.models["coder"] == ("qwen3:8b",)


def test_max_tier_is_only_used_when_asked():
    assert model_config.select_tier(vram_gb=48).name == "large"
    assert model_config.select_tier(vram_gb=8, override="max").name == "max"


def test_vision_falls_back_to_what_is_installed(monkeypatch):
    monkeypatch.delenv("SOVEREIGN_MODEL_VISION", raising=False)
    monkeypatch.setattr(model_config, "_active", model_config.TIERS_BY_NAME["medium"])
    assert model_config.model_for("vision", installed={"qwen2.5vl:7b"}) == "qwen2.5vl:7b"
    assert model_config.model_for("vision", installed={"qwen3-vl:8b", "qwen2.5vl:7b"}) == "qwen3-vl:8b"
    assert model_config.model_for("vision", installed=set()) == "qwen3-vl:8b"


def test_qwen3_gets_fast_settings(monkeypatch):
    from backend.model_manager import ModelManager

    manager = ModelManager()
    monkeypatch.setattr(manager, "capabilities", lambda model: ["completion", "thinking"])
    fast = manager.get_llm("qwen3:8b", temperature=0.0)
    assert fast.reasoning is False          # no hidden essay before the answer
    assert fast.keep_alive == -1            # stays on the GPU between messages
    assert fast.temperature == 0.7 and fast.top_k == 20
    deep = manager.get_llm("qwen3:8b", temperature=0.0, think=True)
    assert deep.reasoning is True

    monkeypatch.setattr(manager, "capabilities", lambda model: ["completion", "vision"])
    assert manager.get_llm("qwen2.5vl:7b").reasoning is None  # never send think to a model without it
