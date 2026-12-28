"""
What the agent sends to the model and what it makes of the reply, pinned before the Phase 1 rewrite.

These are characterization tests: they say what the code does, not what it should do. Behaviour that looks
wrong is marked "# known bug:" and is kept until a later phase changes it on purpose.

The fixtures here are shared with test_agent_flow.py.
"""

import base64
import importlib
import pkgutil
import sys

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk

import backend.agent
from backend.agent import SovereignAgent
from backend.db import db
from backend.model_manager import model_manager
from conftest import TEST_USER

SYSTEM_START = """You are the local assistant for Sovereign AI Workbench. You operate completely locally.

RULES:
- Do not claim internet access.
- Do not use external APIs.
"""

CHAT_SYSTEM = SYSTEM_START + """
Answer naturally and clearly.

Do not generate executable source code unless
the user explicitly requests programming help.
"""

CODE_SYSTEM = SYSTEM_START + """
The user is requesting programming help.

If code is requested, return ONLY valid source code.

Do not include:
- markdown fences
- explanations before the code
- explanations after the code

Generate complete executable code when appropriate.
"""


# ------------------------------------------------------------------ test doubles

def replace_in_agent(monkeypatch, source: str, name: str, fake) -> None:
    """
    Replace `source.name` where it is defined and wherever backend.agent (a module, or every module of a
    package) has imported it, so these tests do not depend on how the agent is split into files.
    """
    for module in pkgutil.walk_packages(getattr(backend.agent, "__path__", []), "backend.agent."):
        importlib.import_module(module.name)
    original = getattr(importlib.import_module(source), name)
    monkeypatch.setattr(f"{source}.{name}", fake)
    for module_name, module in list(sys.modules.items()):
        if module_name == "backend.agent" or module_name.startswith("backend.agent."):
            for attribute, value in list(vars(module).items()):
                if value is original:
                    monkeypatch.setattr(module, attribute, fake)


def plain(messages) -> list:
    """Messages as (type, content) pairs. A bare string is what LangChain sends as one human message."""
    if isinstance(messages, str):
        return [("human", messages)]
    return [(message.type, message.content) for message in messages]


class FakeModel:
    """
    Answers from a script and records every call. A reply is a text, a list of pieces to stream, or an
    exception to raise. Running out of replies fails the test.
    """

    def __init__(self):
        self.replies = []
        self.settings = []  # one per get_llm call: (model, temperature, num_ctx, think)
        self.calls = []     # one per request: ("invoke" or "stream", messages)

    def get_llm(self, model_id, temperature=0.0, num_ctx=8192, think=False):
        self.settings.append((model_id, temperature, num_ctx, think))
        return self

    def _next(self, how, messages):
        self.calls.append((how, plain(messages)))
        assert self.replies, "the agent called the model more often than expected"
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def invoke(self, messages):
        return AIMessage(content=self._next("invoke", messages))

    def stream(self, messages):
        reply = self._next("stream", messages)
        for piece in [reply] if isinstance(reply, str) else reply:
            if isinstance(piece, Exception):
                raise piece
            yield piece if isinstance(piece, AIMessageChunk) else AIMessageChunk(content=piece)


class FakeSandbox:
    """Stands in for execute_code; `results` are returned in order."""

    def __init__(self):
        self.results = []
        self.calls = []

    def __call__(self, code, language="python", timeout_seconds=None, working_directory=None):
        self.calls.append((code, language, working_directory))
        assert self.results, "the agent ran code more often than expected"
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class FakeSearch:
    """Stands in for query_rag."""

    def __init__(self):
        self.answer = ""
        self.calls = []

    def __call__(self, query_text, owner, top_k=3):
        self.calls.append((query_text, owner, top_k))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture
def model(monkeypatch):
    fake = FakeModel()
    monkeypatch.setattr(model_manager, "get_llm", fake.get_llm)
    for role in ("general", "coder", "vision"):
        monkeypatch.setenv(f"SOVEREIGN_MODEL_{role.upper()}", f"{role}-model")
    return fake


@pytest.fixture
def sandbox(monkeypatch):
    fake = FakeSandbox()
    replace_in_agent(monkeypatch, "backend.tools.docker_sandbox", "execute_code", fake)
    return fake


@pytest.fixture
def search(monkeypatch):
    fake = FakeSearch()
    replace_in_agent(monkeypatch, "backend.rag_engine", "query_rag", fake)
    return fake


@pytest.fixture
def agent(model, sandbox, search, tmp_path):
    agent = SovereignAgent()
    agent.workspace_base = str(tmp_path / "workspace")
    return agent


@pytest.fixture
def chat():
    """An empty chat that belongs to the test user."""
    return db.create_session(user_id=TEST_USER)


def make_state(agent, session_id, prompt="What is a lease?", file_path=None, config=None, **changes) -> dict:
    return {**agent._initial_state(prompt, session_id, file_path, config), "selected_model": "m", **changes}


# ------------------------------------------------------- messages sent to the model

def test_plain_chat_sends_a_system_and_a_user_message(agent, model, chat):
    model.replies = ["  A contract.  "]
    update = agent.llm_node(make_state(agent, chat))
    assert model.calls == [("invoke", [("system", CHAT_SYSTEM), ("human", "What is a lease?")])]
    assert model.settings == [("m", 0.0, 8192, False)]
    assert update == {"generated_code": "A contract.", "detected_language": ""}


def test_model_settings_come_from_the_config(agent, model, chat):
    model.replies = ["ok", "ok"]
    agent.llm_node(make_state(agent, chat, config={"temperature": 0.4, "num_ctx": 4096, "think": True}))
    agent.llm_node(make_state(agent, chat, config={}))
    assert model.settings == [("m", 0.4, 4096, True), ("m", 0.0, 8192, False)]


def test_document_text_goes_into_the_system_message(agent, model, chat):
    # known bug: untrusted document text gets the authority of the system message. Kept in Phase 1.
    model.replies = ["ok"]
    agent.llm_node(make_state(agent, chat, rag_context="[lease.pdf] Rent is 900."))
    assert model.calls[0][1] == [
        ("system", CHAT_SYSTEM + "\n\nLOCAL RAG CONTEXT:\n[lease.pdf] Rent is 900."),
        ("human", "What is a lease?"),
    ]


def test_user_system_prompt_comes_before_the_document_text(agent, model, chat):
    model.replies = ["ok"]
    agent.llm_node(make_state(agent, chat, config={"system_prompt": "Be brief."}, rag_context="DOC"))
    assert model.calls[0][1][0] == (
        "system", CHAT_SYSTEM + "\n\nUSER SYSTEM PROMPT:\nBe brief.\n" + "\n\nLOCAL RAG CONTEXT:\nDOC"
    )


def test_history_sits_between_the_system_message_and_the_question(agent, model, chat):
    db.save_message(chat, "user", "Hello")
    db.save_message(chat, "assistant", "Hi there")
    db.save_message(chat, "tool", "{'success': True}")
    model.replies = ["ok"]
    agent.llm_node(make_state(agent, chat))
    assert model.calls[0][1] == [
        ("system", CHAT_SYSTEM), ("human", "Hello"), ("ai", "Hi there"), ("human", "What is a lease?"),
    ]


@pytest.mark.parametrize("prompt", ["Write python to add two numbers", "Please run this code"])
def test_code_and_run_requests_use_the_code_instruction_and_drop_the_fence(agent, model, chat, prompt):
    model.replies = ["Here you go:\n```python\nprint(3)\n```\nEnjoy"]
    update = agent.llm_node(make_state(agent, chat, prompt))
    assert model.calls[0][1] == [("system", CODE_SYSTEM), ("human", prompt)]
    assert update == {"generated_code": "print(3)", "detected_language": "python"}


def test_ordinary_chat_keeps_code_fences_and_names_no_language(agent, model, chat):
    model.replies = ["Use:\n```python\nprint(3)\n```"]
    update = agent.llm_node(make_state(agent, chat))
    assert update == {"generated_code": "Use:\n```python\nprint(3)\n```", "detected_language": ""}


def test_code_file_is_added_to_the_user_message(agent, model, chat, tmp_path):
    path = tmp_path / "Main.java"
    path.write_text("class Main {} // é", encoding="utf-8")
    model.replies = ["It is empty.", "print(1)"]
    update = agent.llm_node(make_state(agent, chat, "Explain it", str(path)))
    expected = "\n\nUPLOADED CODE:\nclass Main {} // é"
    assert model.calls[0][1] == [("system", CHAT_SYSTEM), ("human", "Explain it" + expected)]
    assert update["detected_language"] == ""

    # The file's type decides the language, whatever the reply looks like.
    update = agent.llm_node(make_state(agent, chat, "Run this code", str(path)))
    assert model.calls[1][1] == [("system", CODE_SYSTEM), ("human", "Run this code" + expected)]
    assert update == {"generated_code": "print(1)", "detected_language": "java"}


def test_unreadable_code_file_is_sent_as_if_the_error_were_the_code(agent, model, chat, tmp_path):
    # known bug: the read error (with the server's path in it) is presented to the model as the uploaded code.
    path = str(tmp_path / "missing.py")
    model.replies = ["ok"]
    agent.llm_node(make_state(agent, chat, "Explain it", path))
    text = model.calls[0][1][1][1]
    assert text.startswith("Explain it\n\nUPLOADED CODE:\nCould not read uploaded file: ")
    assert "missing.py" in text


def test_other_files_are_not_mentioned_to_the_model(agent, model, chat, tmp_path):
    path = tmp_path / "notes.txt"
    path.write_text("secret", encoding="utf-8")
    model.replies = ["ok"]
    agent.llm_node(make_state(agent, chat, file_path=str(path)))
    assert model.calls[0][1] == [("system", CHAT_SYSTEM), ("human", "What is a lease?")]


def test_image_is_sent_as_a_data_url_after_the_history(agent, model, chat, tmp_path):
    db.save_message(chat, "user", "Hello")
    path = tmp_path / "scan.png"
    path.write_bytes(b"not really a png")
    model.replies = ["<think>hm</think>A cat"]
    update = agent.llm_node(make_state(agent, chat, "What is this?", str(path)))
    url = "data:image/png;base64," + base64.b64encode(b"not really a png").decode()
    assert model.calls == [("invoke", [
        ("system", CHAT_SYSTEM),
        ("human", "Hello"),
        ("human", [{"type": "text", "text": "What is this?"}, {"type": "image_url", "image_url": url}]),
    ])]
    assert update == {"generated_code": "A cat", "detected_language": ""}


def test_image_errors_become_the_answer(agent, model, chat, tmp_path):
    # known bug: with an image, a missing file and a model error both turn into answer text instead of an error.
    missing = str(tmp_path / "missing.png")
    update = agent.llm_node(make_state(agent, chat, "What is this?", missing))
    assert update == {
        "generated_code": f"Unable to process uploaded image: Image file not found: {missing}",
        "detected_language": "",
    }
    assert model.calls == []

    path = tmp_path / "scan.png"
    path.write_bytes(b"x")
    model.replies = [RuntimeError("model is gone")]
    update = agent.llm_node(make_state(agent, chat, "What is this?", str(path)))
    assert update == {"generated_code": "Unable to process uploaded image: model is gone", "detected_language": ""}


def test_model_error_without_an_image_is_raised(agent, model, chat):
    model.replies = [RuntimeError("model is gone")]
    with pytest.raises(RuntimeError, match="model is gone"):
        agent.llm_node(make_state(agent, chat))


# ------------------------------------------------------------------------ streaming

def recorder():
    events = []
    return events, lambda kind, text: events.append((kind, text))


def test_streaming_sends_the_same_messages_and_reports_each_piece(agent, model, chat):
    events, on_token = recorder()
    model.replies = [["A ", "lease", " is a contract. "]]
    update = agent.llm_node(make_state(agent, chat, config={"on_token": on_token}))
    assert model.calls == [("stream", [("system", CHAT_SYSTEM), ("human", "What is a lease?")])]
    assert events == [("text", "A"), ("text", " lease"), ("text", " is a contract.")]
    assert update["generated_code"] == "A lease is a contract."


def test_reasoning_is_announced_once_and_never_shown(agent, model, chat):
    events, on_token = recorder()
    reasoning = AIMessageChunk(content="", additional_kwargs={"reasoning_content": "hmm"})
    model.replies = [[reasoning, reasoning, "<think>", "secret", "</think>", "Four"]]
    update = agent.llm_node(make_state(agent, chat, config={"think": True, "on_token": on_token}))
    assert model.settings == [("m", 0.0, 8192, True)]
    assert events == [("thinking", ""), ("text", "Four")]
    assert update["generated_code"] == "Four"


def test_streamed_code_shows_the_fence_that_the_result_drops(agent, model, chat):
    # known bug: the live text and the stored answer differ for code requests.
    events, on_token = recorder()
    model.replies = [["```python\n", "print(3)", "\n```"]]
    update = agent.llm_node(make_state(agent, chat, "Write python", config={"on_token": on_token}))
    assert "".join(text for _, text in events) == "```python\nprint(3)\n```"
    assert update["generated_code"] == "print(3)"


def test_image_answers_stream_too(agent, model, chat, tmp_path):
    path = tmp_path / "scan.png"
    path.write_bytes(b"x")
    events, on_token = recorder()
    model.replies = [["A", " cat"]]
    agent.llm_node(make_state(agent, chat, "What is this?", str(path), {"on_token": on_token}))
    assert model.calls[0][0] == "stream"
    assert events == [("text", "A"), ("text", " cat")]


def test_generate_without_a_listener_does_not_stream(agent, model):
    model.replies = ["<think>secret</think>\n Four \n", ""]
    assert agent._generate(model, []) == "Four"
    assert agent._generate(model, []) == ""
    assert [how for how, _ in model.calls] == ["invoke", "invoke"]


def test_generate_ignores_empty_and_non_text_pieces(agent, model):
    events, on_token = recorder()
    model.replies = [["", AIMessageChunk(content=[{"type": "text", "text": "lost"}]), "Four"]]
    assert agent._generate(model, [], on_token) == "Four"
    assert events == [("text", "Four")]


def test_generate_goes_silent_when_the_think_tag_is_split(agent, model):
    # known bug: a <think> tag cut across two pieces leaks its first half and then stops all live text.
    # The returned answer is still right.
    events, on_token = recorder()
    model.replies = [["<th", "ink>secret</think>", "Four", " it is"]]
    assert agent._generate(model, [], on_token) == "Four it is"
    assert events == [("text", "<th")]


def test_generate_passes_on_errors_after_some_text(agent, model):
    events, on_token = recorder()
    model.replies = [["Four", RuntimeError("model is gone")]]
    with pytest.raises(RuntimeError, match="model is gone"):
        agent._generate(model, [], on_token)
    assert events == [("text", "Four")]


# ------------------------------------------------------------------------- history

def test_history_messages_cut_long_messages_and_stop_at_the_budget(agent, chat):
    for role, content in [("user", "old"), ("assistant", "b" * 5000), ("user", "c" * 10), ("assistant", "")]:
        db.save_message(chat, role, content)
    assert plain(agent._history_messages(chat)) == [("human", "old"), ("ai", "b" * 3000), ("human", "c" * 10)]
    # Older messages are dropped at the first one that does not fit, even if a still older one would.
    assert plain(agent._history_messages(chat, budget_chars=3009)) == [("human", "c" * 10)]
    assert plain(agent._history_messages(chat, budget_chars=3010)) == [("ai", "b" * 3000), ("human", "c" * 10)]


def test_history_turns_counts_rows_including_tool_rows(agent, chat):
    # known bug: "turns" is a number of database rows. Every exchange stores 3 (user, assistant, tool),
    # so the default of 12 remembers 4 exchanges.
    for number in range(6):
        db.save_message(chat, "user", f"q{number}")
        db.save_message(chat, "assistant", f"a{number}")
        db.save_message(chat, "tool", "{}")
    texts = [text for _, text in plain(agent._history_messages(chat))]
    assert texts == ["q2", "a2", "q3", "a3", "q4", "a4", "q5", "a5"]


def test_history_is_empty_when_the_database_fails(agent, chat, monkeypatch):
    def broken(*_args, **_kwargs):
        raise RuntimeError("disk error")

    monkeypatch.setattr(db, "get_recent_messages", broken)
    monkeypatch.setattr(db, "get_session_history", broken)
    assert agent._history_messages(chat) == []
    assert agent._get_history_text(chat) == "No previous conversation."


def test_history_text_lists_the_first_ten_rows(agent, chat):
    assert agent._get_history_text(chat) == "No previous conversation."
    # known bug: this is the start of the chat, not the latest part. Nothing calls this method today.
    for number in range(12):
        db.save_message(chat, "tool" if number == 1 else "user", f"m{number}")
    assert agent._get_history_text(chat).split("\n") == [
        "USER: m0", "TOOL: m1", *(f"USER: m{number}" for number in range(2, 10)),
    ]


# ---------------------------------------------------------------------- correction

def test_self_correct_asks_for_fixed_code(agent, model, chat):
    model.replies = ["```python\nprint(1)\n```"]
    state = make_state(agent, chat, "Run this code", config={"temperature": 0.3, "num_ctx": 4096, "think": True},
                       generated_code="print(1", detected_language="python", error_count=1,
                       tool_result={"success": False, "stderr": "SyntaxError"})
    assert agent.self_correct_node(state) == {"generated_code": "print(1)", "error_count": 2}
    assert model.calls == [("invoke", [("human", """
You are a python debugging assistant.

FAILED PYTHON CODE:

print(1

EXECUTION ERROR:

SyntaxError

Fix the code.

Return ONLY complete executable python source code.

No markdown.
No explanations.
""")])]
    assert model.settings == [("m", 0.3, 4096, False)]  # corrections never reason


def test_self_correct_defaults(agent, model, chat):
    model.replies = ["x"]
    agent.self_correct_node(make_state(agent, chat, selected_model="", generated_code="y", detected_language="c",
                                       tool_result={"success": False}))
    assert model.settings == [("coder-model", 0.0, 8192, False)]
    assert "EXECUTION ERROR:\n\nUnknown execution error\n" in model.calls[0][1][0][1]


def test_self_correct_keeps_the_models_reasoning_in_the_code(agent, model, chat):
    # known bug: unlike llm_node, the correction does not strip <think>, so the reasoning is run as code.
    model.replies = ["<think>a bracket</think>\nprint(1)"]
    update = agent.self_correct_node(make_state(agent, chat, generated_code="print(1", detected_language="python",
                                                tool_result={"stderr": "SyntaxError"}))
    assert update["generated_code"] == "<think>a bracket</think>\nprint(1)"
