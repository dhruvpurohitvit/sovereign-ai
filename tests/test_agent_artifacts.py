"""
What SovereignAgent.artifact_node does today: ask a (fake) model, write the file, register it, return the state.

As in test_agent_rules.py, `# known bug:` marks pinned behaviour that looks wrong.
"""
import csv
import json
import os
import uuid
from types import SimpleNamespace

import pytest
from docx import Document
from pptx import Presentation

from backend.agent import SovereignAgent
from backend.db import db
from backend.model_manager import model_manager

WORD, SLIDES, CSV = "create a word document about tea", "make slides about tea", "create csv about tea"


class FakeModel:
    """Stands in for the model manager and the model: records what it is asked, returns one fixed answer."""

    def __init__(self):
        self.answer = "{}"
        self.requests = []
        self.prompts = []

    def get_llm(self, model_id, temperature=0.0, num_ctx=8192, think=False):
        self.requests.append((model_id, temperature, num_ctx, think))
        return self

    def invoke(self, prompt):
        self.prompts.append(str(prompt))
        if isinstance(self.answer, Exception):
            raise self.answer
        return SimpleNamespace(content=self.answer)


@pytest.fixture
def model(monkeypatch):
    fake = FakeModel()
    monkeypatch.setattr(model_manager, "get_llm", fake.get_llm)
    monkeypatch.setenv("SOVEREIGN_MODEL_GENERAL", "general-model")
    return fake


@pytest.fixture
def agent(tmp_path):
    agent = SovereignAgent.__new__(SovereignAgent)
    agent.workspace_base = str(tmp_path / "workspace")
    return agent


@pytest.fixture
def run(agent, model):
    """Runs the node with one model answer; `run.session` is the session it used."""
    def run(prompt, answer, **state):
        model.answer = answer if isinstance(answer, (str, Exception)) else json.dumps(answer)
        return agent.artifact_node({"session_id": run.session, "prompt": prompt, "rag_context": "", **state})

    run.session = f"art-{uuid.uuid4().hex}"
    return run


def folder(agent, run):
    return os.path.join(agent.workspace_base, f"session_{run.session}")


def word_text(path):
    return [paragraph.text for paragraph in Document(path).paragraphs]


def slide_text(path):
    return [[shape.text_frame.text for shape in slide.shapes] for slide in Presentation(path).slides]


def csv_rows(path):
    with open(path, newline="", encoding="utf-8") as file:
        return list(csv.reader(file))


# ------------------------------------------------------------- the normal case

@pytest.mark.parametrize("prompt, answer, kind, name, message", [
    (WORD, {"title": "Tea Report", "content": "x"}, "word", "tea_report.docx",
     "✅ Word document created: tea_report.docx"),
    (SLIDES, {"title": "All About Tea", "bullet_points": ["x"]}, "powerpoint", "all_about_tea.pptx",
     "✅ PowerPoint created: all_about_tea.pptx"),
    (CSV, {"headers": ["a"], "rows": [["1"]]}, "csv", "generated_data.csv",
     "✅ CSV created: generated_data.csv"),
])
def test_file_state_and_registration(agent, run, prompt, answer, kind, name, message):
    result = run(prompt, answer)
    path = os.path.join(folder(agent, run), name)
    assert result == {
        "artifact_type": kind,
        "artifact_name": name,
        "artifact_path": path,
        "final_output": message,
        "tool_result": {
            "success": True,
            "artifact_generated": True,
            "artifact_type": kind,
            "file_name": name,
            "file_path": path,
        },
    }
    assert os.listdir(folder(agent, run)) == [name]
    [stored] = db.get_session_artifacts(run.session)
    assert (stored["file_name"], stored["file_path"], stored["file_type"]) == (name, path, kind)


def test_returned_path_is_absolute(agent, run, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    agent.workspace_base = "relative"
    path = run(CSV, {})["artifact_path"]
    assert os.path.isabs(path) and os.path.isfile(path)


def test_model_choice_and_settings(run, model):
    run(CSV, {})
    run(CSV, {}, selected_model="")
    run(CSV, {}, selected_model="picked", config={"temperature": 0.7, "num_ctx": 2048})
    assert model.requests == [
        ("general-model", 0.0, 8192, False),
        ("general-model", 0.0, 8192, False),
        ("picked", 0.7, 2048, False),
    ]


@pytest.mark.parametrize("prompt, keys", [
    (WORD, ("title", "content")), (SLIDES, ("title", "bullet_points")), (CSV, ("headers", "rows")),
])
def test_what_the_model_is_asked(run, model, prompt, keys):
    run(prompt, {}, rag_context="LOCAL-CONTEXT-MARK")
    [asked] = model.prompts  # one call, no retry
    assert prompt in asked
    assert "Return ONLY valid JSON" in asked
    assert all(f'"{key}"' in asked for key in keys)
    # known bug: only Word documents get the user's own files as context
    assert ("LOCAL-CONTEXT-MARK" in asked) is (prompt == WORD)


# ------------------------------------------------------------- Word

@pytest.mark.parametrize("answer, name, paragraphs", [
    ({"title": "Tea", "content": "One\n\n  Two  \n"}, "tea.docx", ["Tea", "One", "Two"]),
    ('```json\n{"title": "Tea", "content": "One"}\n```', "tea.docx", ["Tea", "One"]),
    ({"title": "Tea"}, "tea.docx", ["Tea", WORD]),  # no content: the request itself
    ({"content": "One"}, "generated_report.docx", ["Generated Report", "One"]),
    ("Just prose.\nMore.", "generated_report.docx", ["Generated Report", "Just prose.", "More."]),
    ({"title": "", "content": ""}, "generated_artifact.docx", [""]),
    ({"title": 2026, "content": 5}, "2026.docx", ["2026", "5"]),
    # known bug: null and lists are written the way Python prints them
    ({"title": None, "content": None}, "none.docx", ["None", "None"]),
    ({"title": "Tea", "content": ["One", "Two"]}, "tea.docx", ["Tea", "['One', 'Two']"]),
    # known bug: hidden reasoning is not removed, so it lands in the document
    ("<think>secret</think>Prose.", "generated_report.docx", ["Generated Report", "<think>secret</think>Prose."]),
])
def test_word_content(run, answer, name, paragraphs):
    result = run(WORD, answer)
    assert result["artifact_name"] == name
    assert word_text(result["artifact_path"]) == paragraphs


# ------------------------------------------------------------- PowerPoint

@pytest.mark.parametrize("answer, name, title, points", [
    ({"title": "Tea", "bullet_points": ["One", 2]}, "tea.pptx", "Tea", "One\n2"),
    ({"bullet_points": ["One"]}, "generated_presentation.pptx", "Generated Presentation", "One"),
    ("Just prose.", "generated_presentation.pptx", "Generated Presentation", "Just prose."),
    ({"title": "Tea"}, "tea.pptx", "Tea", "No bullet points provided."),
    ({"title": "Tea", "bullet_points": []}, "tea.pptx", "Tea", "No bullet points provided."),
    ({"title": "Tea", "bullet_points": "One"}, "tea.pptx", "Tea", "One"),
    ({"title": "Tea", "bullet_points": {"a": 1}}, "tea.pptx", "Tea", "{'a': 1}"),
    # known bug: null is written as the word None
    ({"title": None, "bullet_points": None}, "none.pptx", "None", "None"),
])
def test_powerpoint_content(run, answer, name, title, points):
    result = run(SLIDES, answer)
    assert result["artifact_name"] == name
    assert slide_text(result["artifact_path"]) == [
        [title, "Generated locally by Sovereign AI Workbench"],
        ["Key Points", points],
    ]


# ------------------------------------------------------------- CSV

@pytest.mark.parametrize("answer, rows", [
    ({"headers": ["a", "b"], "rows": [[1, "x,y"], [None, "é"]]}, [["a", "b"], ["1", "x,y"], ["", "é"]]),
    ({"headers": ["a", "b"], "rows": [["1"], ["1", "2", "3"]]}, [["a", "b"], ["1"], ["1", "2", "3"]]),
    ({"rows": [["1"]]}, [["Data"], ["1"]]),
    ({"headers": "a", "rows": [["1"]]}, [["Data"], ["1"]]),
    ({"headers": ["a"]}, [["a"]]),
    ({"headers": ["a"], "rows": "1"}, [["a"]]),
    ({}, [["Data"]]),
    # known bug: an unreadable answer gives a file with only the request in it, still reported as a success
    ("Just prose.", [["Request"], [CSV]]),
    # known bug: a row that is a string becomes one column per letter; a row that is an object keeps only its keys
    ({"headers": ["a"], "rows": ["tea"]}, [["a"], ["t", "e", "a"]]),
    ({"headers": ["a"], "rows": [{"a": 1}]}, [["a"], ["a"]]),
    # known bug: a spreadsheet will run cells that start like a formula
    ({"headers": ["a"], "rows": [["=1+1"]]}, [["a"], ["=1+1"]]),
])
def test_csv_content(run, answer, rows):
    assert csv_rows(run(CSV, answer)["artifact_path"]) == rows


@pytest.mark.parametrize("prompt, first, second", [
    (WORD, {"title": "Tea", "content": "1"}, {"title": "tea!", "content": "2"}),
    (CSV, {"headers": ["1"]}, {"headers": ["2"]}),
])
def test_a_second_file_with_the_same_name_replaces_the_first(agent, run, prompt, first, second):
    # known bug: the first file is lost without a warning, and both registrations point at the second.
    # Every CSV of a session has the same name.
    path = run(prompt, first)["artifact_path"]
    assert run(prompt, second)["artifact_path"] == path
    assert len(os.listdir(folder(agent, run))) == 1
    assert [item["file_path"] for item in db.get_session_artifacts(run.session)] == [path, path]
    assert (csv_rows(path) == [["2"]]) if prompt == CSV else (word_text(path) == ["tea!", "2"])


# ------------------------------------------------------------- failures

def assert_nothing_made(agent, run):
    assert os.listdir(folder(agent, run)) == []  # the session folder is made first, and stays
    assert db.get_session_artifacts(run.session) == []


def test_a_prompt_without_artifact_is_refused(agent, run, model):
    with pytest.raises(ValueError) as error:
        run("hello", {})
    assert str(error.value) == "Unsupported artifact type"
    assert model.prompts == []
    assert_nothing_made(agent, run)


def test_an_invalid_session_is_refused_before_the_model_is_asked(agent, run, model):
    run.session = "../"
    with pytest.raises(ValueError, match="^Invalid session ID$"):
        run(CSV, {})
    assert model.requests == []


@pytest.mark.parametrize("prompt", [WORD, SLIDES, CSV])
def test_a_model_error_reaches_the_caller(agent, run, prompt):
    with pytest.raises(ConnectionError, match="model is down"):
        run(prompt, ConnectionError("model is down"))
    assert_nothing_made(agent, run)


@pytest.mark.parametrize("prompt", [WORD, SLIDES, CSV])
@pytest.mark.parametrize("answer", ["[1, 2]", "null", "5"])
def test_json_that_is_not_an_object_crashes(agent, run, prompt, answer):
    # known bug: should use the fallback content instead
    with pytest.raises(AttributeError):
        run(prompt, answer)
    assert_nothing_made(agent, run)


def test_text_that_word_cannot_store_crashes(agent, run):
    with pytest.raises(ValueError):  # known bug: a control character from the model is not cleaned
        run(WORD, {"title": "Tea", "content": "a\x00b"})
    assert_nothing_made(agent, run)


def test_a_csv_row_that_is_no_list_leaves_half_a_file(agent, run):
    # known bug: the broken file stays in the workspace, not registered
    with pytest.raises(csv.Error):
        run(CSV, {"headers": ["a"], "rows": [["1"], 2]})
    assert csv_rows(os.path.join(folder(agent, run), "generated_data.csv")) == [["a"], ["1"]]
    assert db.get_session_artifacts(run.session) == []


def test_a_file_that_cannot_be_written_is_not_registered(agent, run):
    os.makedirs(os.path.join(folder(agent, run), "generated_data.csv"))  # a folder stands in the way
    with pytest.raises(OSError):
        run(CSV, {})
    assert db.get_session_artifacts(run.session) == []


def test_state_that_is_incomplete(agent, run, model):
    state = {"session_id": run.session}
    model.answer = "{}"
    assert agent.artifact_node({**state, "prompt": CSV})["artifact_type"] == "csv"
    assert agent.artifact_node({**state, "prompt": SLIDES})["artifact_type"] == "powerpoint"
    with pytest.raises(KeyError, match="rag_context"):  # only Word needs it
        agent.artifact_node({**state, "prompt": WORD})
    with pytest.raises(AttributeError):  # known bug: config may be missing but not None
        agent.artifact_node({**state, "prompt": CSV, "config": None})
