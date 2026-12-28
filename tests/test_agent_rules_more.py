"""
More of what the agent's model-free rules do today, mostly at the edges of words.

Like tests/test_agent_rules.py, these pin behaviour, good or bad; `# known bug:` marks a result that looks wrong.
"""
import pytest

from backend.agent import SovereignAgent
from backend.router import TaskRouter


@pytest.fixture
def agent():
    return SovereignAgent.__new__(SovereignAgent)


@pytest.mark.parametrize("prompt, role", [
    ("write pseudocode", "coder"),
    ("generated_code", "coder"), ("explain the generated code", "coder"),  # the verb may start a longer word
    ("write codes", "general"), ("write a codec", "general"),  # "code" must end its word
    ("rewrite the postcode", "general"),  # the verb must start its word
])
def test_router_word_edges(prompt, role):
    assert TaskRouter().route_role(prompt) == role


@pytest.mark.parametrize("prompt, code, expected", [
    ("write c code", "", "c"), ("write c code.", "", "c"),
    ("write c codec", "", "python"), ("a c coder", "", "python"), ("basic code", "", "python"),
    ("", "class\nA { static void main() {} }", "java"),
    ("", "myrequire('x')", "javascript"),  # known bug: "require(" is found inside other names
])
def test_language_word_edges(agent, prompt, code, expected):
    assert agent.detect_language(prompt, code) == expected


@pytest.mark.parametrize("text, expected", [
    ('```\n{"a": 1}\n```\nor\n```\n{"b": 2}\n```', {"a": 1}),  # the first block counts
    # known bug: JSON outside the first block is not looked at
    ('{"a": 1}\n```\nnotes\n```', None),
    ('```\nnotes\n```\n```\n{"a": 1}\n```', None),
])
def test_extract_json_with_code_blocks(agent, text, expected):
    assert agent._extract_json(text, None) == expected
