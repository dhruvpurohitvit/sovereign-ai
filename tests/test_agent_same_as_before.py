"""Small behaviours of the first agent that a comparison of old and new on generated inputs brought to light."""
import types

import pytest

from backend.agent import SovereignAgent
from backend.model_manager import model_manager
from backend.router import TaskRouter


@pytest.fixture
def agent():
    return SovereignAgent.__new__(SovereignAgent)


@pytest.mark.parametrize("prompt, code, language", [
    ("in javascript", "class.json static void main", "javascript"),  # "class" needs a name after it
    ("", "class A { STATIC VOID MAIN", "java"),
    ("in c++", "Class A { static void main", "cpp"),
    ("in java", "def g (", "java"),  # Python only without a space before the bracket
    ("in java", "  def g(", "python"),
])
def test_language_of_unusual_code(agent, prompt, code, language):
    assert agent.detect_language(prompt, code) == language


def test_an_empty_error_stays_empty(agent, monkeypatch):
    seen = []
    model = types.SimpleNamespace(invoke=lambda text: seen.append(text) or types.SimpleNamespace(content="x"))
    monkeypatch.setattr(model_manager, "get_llm", lambda *args, **kwargs: model)
    state = {"tool_result": {"success": False, "stderr": ""}, "error_count": 3, "generated_code": "x",
             "detected_language": "python", "selected_model": "m", "config": {}, "prompt": "p"}
    assert agent.failure_node(state)["final_output"].endswith("attempts.\n\n")
    agent.self_correct_node(state)
    assert "Unknown" not in seen[0]


def test_an_empty_code_file_adds_nothing(agent, tmp_path):
    path = tmp_path / "empty.py"
    path.write_text("")
    assert agent._user_text("explain", str(path)) == "explain"


def test_a_code_file_that_is_not_text_is_reported(agent, tmp_path):
    path = tmp_path / "bad.py"
    path.write_bytes(b"\xff\xfe\x80print")
    assert "Could not read uploaded file" in agent._user_text("explain", str(path))


def test_thinking_is_announced_after_a_split_tag(agent):
    pieces = [types.SimpleNamespace(content=text, additional_kwargs={}) for text in ("<th", "ink>", "note")]
    told = []
    agent._generate(types.SimpleNamespace(stream=lambda messages: iter(pieces)), [], lambda *event: told.append(event))
    assert told == [("text", "<th"), ("thinking", "")]


@pytest.mark.parametrize("answer, expected", [
    ('```json\n[{"n": 1}, {"n": 2}]\n```', {}),  # a list in a fence is not used: the callers need an object
    ('```json\n[{"n": 1}]\n```', {"n": 1}),
    ('```json\n"a"', {}),
])
def test_only_an_object_comes_out_of_a_fence(agent, answer, expected):
    assert agent._extract_json(answer, {}) == expected


@pytest.mark.parametrize("prompt, role", [
    ("who writes a basic program?", "coder"),
    ("solve in python", "general"),
    ("solve this in python", "coder"),
])
def test_router_wording(prompt, role):
    assert TaskRouter().route_role(prompt) == role
