"""
The order of the agent's steps, what it reports, what it stores and what it returns, pinned before the
Phase 1 rewrite. Like test_agent_generation.py, these tests describe today's behaviour, bugs included.
"""

import os
from pathlib import Path

import pytest

import backend.agent
from backend.agent import SovereignAgent
from backend.db import db
from conftest import TEST_USER
from test_agent_generation import agent, chat, make_state, model, sandbox, search  # noqa: F401 (fixtures)

STATE_KEYS = {
    "session_id", "prompt", "file_path", "config", "selected_model", "rag_context", "generated_code",
    "detected_language", "tool_result", "error_count", "final_output", "artifact_type", "artifact_name",
    "artifact_path",
}
NOT_RUN = {"success": True, "stdout": "", "stderr": "", "execution_required": False}
GOOD = {"success": True, "stdout": "3\n", "stderr": "", "language": "python"}
BAD = {"success": False, "stdout": "", "stderr": "Boom", "language": "python"}


def stored(session_id) -> list:
    return [(row["role"], row["content"], row["model_used"]) for row in db.get_session_history(session_id)]


def steps(agent, *args, **kwargs) -> tuple[list, dict]:  # noqa: F811
    names, state = [], None
    for name, state in agent.stream_run(*args, **kwargs):
        names.append(name)
    return names, state


# ------------------------------------------------------------------------ state

def test_state_keys_and_first_values(agent):  # noqa: F811
    assert set(backend.agent.AgentState.__annotations__) == STATE_KEYS
    default = {"model_id": "auto", "temperature": 0.0, "num_ctx": 8192, "system_prompt": ""}
    assert agent._initial_state("Hi", "s1", "a.txt", None) == {
        "session_id": "s1", "prompt": "Hi", "file_path": "a.txt", "config": default, "selected_model": "auto",
        "rag_context": "", "generated_code": "", "detected_language": "", "tool_result": {}, "error_count": 0,
        "final_output": "", "artifact_type": "", "artifact_name": "", "artifact_path": "",
    }
    config = {"model_id": "mine"}
    state = agent._initial_state("Hi", "s1", None, config)
    assert state["config"] is config  # passed on as it is, without filling in the defaults
    assert state["selected_model"] == "mine"
    assert agent._initial_state("Hi", "s1", None, {})["selected_model"] == "auto"


def test_default_workspace_is_in_the_project_folder(model):  # noqa: F811
    # backend/api.py and backend/auth.py use this same folder; a package is one level deeper than the old file.
    expected = Path(__file__).resolve().parent.parent / "workspace"
    assert Path(SovereignAgent().workspace_base).resolve() == expected


# ------------------------------------------------------------------------ nodes

def test_rag_node_searches_the_documents_of_the_chats_owner(agent, search, chat):  # noqa: F811
    search.answer = "DOC"
    assert agent.rag_node(make_state(agent, chat, "Rent?")) == {"rag_context": "DOC"}
    assert search.calls == [("Rent?", TEST_USER, 3)]


def test_rag_node_passes_no_owner_for_an_ownerless_chat(agent, search):  # noqa: F811
    agent.rag_node(make_state(agent, db.create_session(), "Rent?"))
    assert search.calls == [("Rent?", None, 3)]  # query_rag itself returns nothing without an owner


def test_rag_node_hides_a_failed_search(agent, search, chat):  # noqa: F811
    # known bug: the failure is not logged or reported, and this sentence reaches the model as document text.
    search.answer = RuntimeError("index is broken")
    assert agent.rag_node(make_state(agent, chat)) == {"rag_context": "No relevant local RAG context available."}


@pytest.mark.parametrize("prompt, file_path, config, expected", [
    ("Hello", None, None, "general-model"),
    ("Hello", None, {}, "general-model"),
    ("Hello", None, {"model_id": ""}, "general-model"),
    ("Fix this code", None, None, "coder-model"),
    ("Hello", "a.py", None, "coder-model"),
    ("Hello", "a.png", None, "vision-model"),
    ("Hello", "a.png", {"model_id": "mine"}, "mine"),
])
def test_router_node(agent, chat, prompt, file_path, config, expected):  # noqa: F811
    state = agent._initial_state(prompt, chat, file_path, config)
    assert agent.router_node(state) == {"selected_model": expected}


@pytest.mark.parametrize("prompt, code, config, expected", [
    ("Run this code", "print(3)", None, "execute"),
    ("Run this code", "print(3)", {"allow_code": True}, "execute"),
    ("Run this code", "print(3)", {"allow_code": False}, "skip"),
    ("Run this code", "  \n", None, "skip"),
    ("Write python", "print(3)", None, "skip"),
])
def test_should_execute_code(agent, chat, prompt, code, config, expected):  # noqa: F811
    assert agent.should_execute_code(make_state(agent, chat, prompt, None, config, generated_code=code)) == expected


def test_should_execute_code_accepts_a_missing_config(agent):  # noqa: F811
    assert agent.should_execute_code({"config": None, "prompt": "Run this code", "generated_code": "x"}) == "execute"


def test_sandbox_node_runs_in_the_chats_own_folder(agent, sandbox, chat):  # noqa: F811
    sandbox.results = [GOOD, BAD]
    folder = os.path.join(agent.workspace_base, f"session_{chat}")
    state = make_state(agent, chat, "Run this code", generated_code="x", detected_language="java")
    assert agent.sandbox_node(state) == {"tool_result": GOOD, "detected_language": "java"}
    assert os.path.isdir(folder)

    # Without a language it is detected from the code.
    state = make_state(agent, chat, "Run this code", generated_code="console.log(3)")
    assert agent.sandbox_node(state) == {"tool_result": BAD, "detected_language": "javascript"}
    assert sandbox.calls == [("x", "java", folder), ("console.log(3)", "javascript", folder)]


@pytest.mark.parametrize("result, errors, expected", [
    ({"success": True}, 0, "success"),
    ({"success": True}, 3, "success"),
    ({"success": False}, 0, "retry"),
    ({"success": False}, 2, "retry"),
    ({"success": False}, 3, "failed"),
    ({}, 0, "retry"),
])
def test_check_execution_allows_three_corrections(agent, result, errors, expected):  # noqa: F811
    assert agent.check_execution({"tool_result": result, "error_count": errors}) == expected


def test_final_nodes(agent):  # noqa: F811
    assert agent.no_execution_node({"generated_code": "Hello"}) == {"final_output": "Hello", "tool_result": NOT_RUN}
    assert agent.success_node({"tool_result": GOOD, "detected_language": "python"}) == {
        "final_output": "Execution successful (python).\n\nOutput:\n3\n"}
    assert agent.success_node({"tool_result": {"stdout": " \n"}}) == {
        "final_output": "Execution successful (unknown)."}
    assert agent.failure_node({"tool_result": BAD}) == {
        "final_output": "Execution failed after 3 correction attempts.\n\nBoom"}
    assert agent.failure_node({"tool_result": {}}) == {
        "final_output": "Execution failed after 3 correction attempts.\n\nUnknown execution error"}


@pytest.mark.parametrize("changes, tool", [
    ({}, "local-agent"),
    ({"file_path": "a.png"}, "vision-model"),
    ({"prompt": "Run this code", "file_path": "a.png", "detected_language": "c"}, "docker-sandbox-c"),
    ({"prompt": "Run this code", "artifact_path": "x.csv"}, "document-generator"),
])
def test_persist_node_stores_three_messages_and_names_the_tool(agent, chat, changes, tool):  # noqa: F811
    state = {**make_state(agent, chat, final_output="Done", generated_code="Done", tool_result=NOT_RUN), **changes}
    assert agent.db_persist_node(state) == {
        "final_output": "Done", "selected_model": "m", "generated_code": "Done", "tool_result": NOT_RUN}
    assert stored(chat) == [
        ("user", state["prompt"], None), ("assistant", "Done", "m"), ("tool", str(NOT_RUN), tool)]


def test_persist_node_stores_no_tool_message_without_a_result(agent, chat):  # noqa: F811
    agent.db_persist_node(make_state(agent, chat, final_output="Done"))
    assert stored(chat) == [("user", "What is a lease?", None), ("assistant", "Done", "m")]


# ----------------------------------------------------------------------- graphs

def edges(graph) -> set:
    return {(edge.source, edge.target, edge.conditional) for edge in graph.get_graph().edges}


CORRECTION_EDGES = {
    ("sandbox", "success", True), ("sandbox", "self_correct", True), ("sandbox", "failure", True),
    ("self_correct", "sandbox", False), ("success", "persist", False), ("failure", "persist", False),
    ("persist", "__end__", False),
}


def test_graph_edges(agent):  # noqa: F811
    assert edges(agent.correction_graph) == CORRECTION_EDGES | {("__start__", "sandbox", False)}
    assert edges(agent.graph) == CORRECTION_EDGES | {
        ("__start__", "rag", False), ("rag", "router", False), ("router", "artifact", True), ("router", "llm", True),
        ("artifact", "persist", False), ("llm", "sandbox", True), ("llm", "no_execution", True),
        ("no_execution", "persist", False),
    }


def test_stage_labels():
    assert SovereignAgent.STAGE_LABELS == {
        "rag": "Searching your documents",
        "router": "Choosing a model",
        "artifact": "Creating the document",
        "llm": "Thinking",
        "sandbox": "Running the code in the sandbox",
        "self_correct": "Fixing an error and retrying",
        "no_execution": "Preparing the answer",
        "success": "Finishing up",
        "failure": "Finishing up",
        "persist": "Saving the conversation",
    }


# ------------------------------------------------------------------- whole runs

def test_chat_run(agent, model, sandbox, search, chat):  # noqa: F811
    search.answer = "DOC"
    model.replies = ["A contract."]
    result = agent.run("What is a lease?", chat)
    assert result == {
        **agent._initial_state("What is a lease?", chat, None, None),
        "selected_model": "general-model",
        "rag_context": "DOC",
        "generated_code": "A contract.",  # the answer to every chat is kept here too, code or not
        "tool_result": NOT_RUN,
        "final_output": "A contract.",
    }
    assert "DOC" in model.calls[0][1][1][1] and "DOC" not in model.calls[0][1][0][1]
    assert sandbox.calls == []
    assert stored(chat) == [
        ("user", "What is a lease?", None),
        ("assistant", "A contract.", "general-model"),
        ("tool", str(NOT_RUN), "local-agent"),
    ]
    assert db.get_session_artifacts(chat) == []
    assert os.path.isdir(os.path.join(agent.workspace_base, f"session_{chat}"))


def test_second_question_carries_the_first_exchange(agent, model, chat):  # noqa: F811
    model.replies = ["One", "Two"]
    agent.run("First?", chat)
    agent.run("Second?", chat)
    assert model.calls[1][1][1:] == [("human", "First?"), ("ai", "One"), ("human", "Second?")]


def test_stream_run_reports_each_step_with_the_state_so_far(agent, model, chat):  # noqa: F811
    model.replies = [["A ", "contract."]]
    tokens, seen = [], []
    config = {"model_id": "auto", "on_token": lambda kind, text: tokens.append((kind, text))}
    states = []
    for name, state in agent.stream_run("What is a lease?", chat, config=config):
        states.append(state)
        seen.append((name, state["selected_model"], state["final_output"], len(tokens), len(stored(chat))))
    assert seen == [
        ("rag", "auto", "", 0, 0),
        ("router", "general-model", "", 0, 0),
        ("llm", "general-model", "", 2, 0),
        ("no_execution", "general-model", "A contract.", 2, 0),
        ("persist", "general-model", "A contract.", 2, 3),
    ]
    assert set(states[-1]) == STATE_KEYS
    assert states[-1]["config"] is config
    assert all(state is states[0] for state in states)  # one dictionary, updated in place


def test_run_request_that_works_first_time(agent, model, sandbox, chat):  # noqa: F811
    model.replies = ["```python\nprint(3)\n```"]
    sandbox.results = [GOOD]
    names, state = steps(agent, "Write python and run the code", chat)
    assert names == ["rag", "router", "llm", "sandbox", "success", "persist"]
    assert state == {
        **agent._initial_state("Write python and run the code", chat, None, None),
        "selected_model": "coder-model",
        "generated_code": "print(3)", "detected_language": "python", "tool_result": GOOD,
        "final_output": "Execution successful (python).\n\nOutput:\n3\n",
    }
    assert [(role, used) for role, _, used in stored(chat)] == [
        ("user", None), ("assistant", "coder-model"), ("tool", "docker-sandbox-python")]
    assert stored(chat)[2][1] == str(GOOD)


def test_failed_code_is_corrected_and_run_again(agent, model, sandbox, chat):  # noqa: F811
    model.replies = ["bad", "print(3)"]
    sandbox.results = [BAD, GOOD]
    names, state = steps(agent, "Run this code", chat)
    assert names == ["rag", "router", "llm", "sandbox", "self_correct", "sandbox", "success", "persist"]
    assert (state["error_count"], state["generated_code"]) == (1, "print(3)")
    assert [call[0] for call in sandbox.calls] == ["bad", "print(3)"]


def test_corrections_stop_after_three(agent, model, sandbox, chat):  # noqa: F811
    model.replies = ["v0", "v1", "v2", "v3"]
    sandbox.results = [BAD] * 4
    names, state = steps(agent, "Run this code", chat)
    assert names == ["rag", "router", "llm", *["sandbox", "self_correct"] * 3, "sandbox", "failure", "persist"]
    assert [call[0] for call in sandbox.calls] == ["v0", "v1", "v2", "v3"]
    assert state["error_count"] == 3
    assert state["generated_code"] == "v3"
    assert state["tool_result"] == BAD
    assert state["final_output"] == "Execution failed after 3 correction attempts.\n\nBoom"
    # A failed run is stored like a successful one.
    assert stored(chat) == [
        ("user", "Run this code", None), ("assistant", state["final_output"], "coder-model"),
        ("tool", str(BAD), "docker-sandbox-python")]


def test_guest_without_code_rights_gets_the_code_but_no_run(agent, model, sandbox, chat):  # noqa: F811
    model.replies = ["print(3)"]
    names, state = steps(agent, "Run this code", chat, config={"allow_code": False})
    assert names == ["rag", "router", "llm", "no_execution", "persist"]
    assert sandbox.calls == []
    assert (state["final_output"], state["tool_result"]) == ("print(3)", NOT_RUN)
    # known bug: the stored message names the sandbox although nothing was run.
    assert stored(chat)[2] == ("tool", str(NOT_RUN), "docker-sandbox-python")


def test_image_error_text_can_be_run_as_code(agent, model, sandbox, chat, tmp_path):  # noqa: F811
    # known bug: after a failed image, a "run this code" request sends the error sentence to the sandbox.
    sandbox.results = [GOOD]
    names, _ = steps(agent, "Run this code", chat, str(tmp_path / "missing.png"))
    assert names == ["rag", "router", "llm", "sandbox", "success", "persist"]
    assert sandbox.calls[0][0].startswith("Unable to process uploaded image: ")


def test_model_error_ends_the_run_and_stores_nothing(agent, model, chat):  # noqa: F811
    # known bug: the user's question is lost from the chat, because messages are stored only at the very end.
    model.replies = [RuntimeError("model is gone"), RuntimeError("model is gone")]
    with pytest.raises(RuntimeError, match="model is gone"):
        agent.run("What is a lease?", chat)
    names = []
    with pytest.raises(RuntimeError, match="model is gone"):
        for name, _ in agent.stream_run("What is a lease?", chat):
            names.append(name)
    assert names == ["rag", "router"]
    assert stored(chat) == []


@pytest.mark.parametrize("model_replies, sandbox_results", [
    (["v0"], [RuntimeError("it broke")]),
    (["v0", RuntimeError("it broke")], [BAD]),
])
def test_errors_while_running_code_store_nothing(agent, model, sandbox, chat,  # noqa: F811
                                                 model_replies, sandbox_results):
    model.replies, sandbox.results = model_replies, sandbox_results
    with pytest.raises(RuntimeError, match="it broke"):
        agent.run("Run this code", chat)
    assert stored(chat) == []


def test_document_request_skips_the_chat_model_step(agent, model, chat):  # noqa: F811
    model.replies = ['{"headers": ["a"], "rows": [["1"]]}']
    names, state = steps(agent, "Create a csv of numbers", chat)
    assert names == ["rag", "router", "artifact", "persist"]
    path = os.path.abspath(os.path.join(agent.workspace_base, f"session_{chat}", "generated_data.csv"))
    assert os.path.isfile(path)
    result = {"success": True, "artifact_generated": True, "artifact_type": "csv",
              "file_name": "generated_data.csv", "file_path": path}
    assert state == {
        **agent._initial_state("Create a csv of numbers", chat, None, None), "selected_model": "general-model",
        "tool_result": result, "final_output": "✅ CSV created: generated_data.csv",
        "artifact_type": "csv", "artifact_name": "generated_data.csv", "artifact_path": path,
    }
    assert [(row["file_name"], row["file_path"], row["file_type"]) for row in db.get_session_artifacts(chat)] == [
        ("generated_data.csv", path, "csv")]
    assert stored(chat) == [
        ("user", "Create a csv of numbers", None), ("assistant", state["final_output"], "general-model"),
        ("tool", str(result), "document-generator")]


# --------------------------------------------------------------------- sessions

def test_runs_create_missing_chats_without_an_owner(agent, model, sandbox, tmp_path):  # noqa: F811
    model.replies = ["One", "Two", "Three"]
    sandbox.results = [GOOD, GOOD]
    prefix = db.create_session()
    results = [
        agent.run("Hi"),
        agent.run("Hi", f"{prefix}-a"),
        steps(agent, "Hi", f"{prefix}-b")[1],
        agent.run_with_code("print(3)"),
        agent.run_with_code("print(3)", session_id=f"{prefix}-c"),
    ]
    assert [result["session_id"] for result in results[1:3]] == [f"{prefix}-a", f"{prefix}-b"]
    assert results[4]["session_id"] == f"{prefix}-c"
    for result in results:
        assert db.session_exists(result["session_id"])
        assert db.get_session_owner(result["session_id"]) is None
        assert len(stored(result["session_id"])) == 3


# ---------------------------------------------------------------- run_with_code

def test_run_with_code_goes_straight_to_the_sandbox(agent, model, sandbox, search, chat):  # noqa: F811
    sandbox.results = [GOOD]
    result = agent.run_with_code("print(3)", session_id=chat)
    expected = agent._initial_state("Execute this code", chat, None, None)
    del expected["config"]  # this entry point takes no config, so the result has none
    assert result == {
        **expected, "selected_model": "coder-model", "generated_code": "print(3)", "detected_language": "python",
        "tool_result": GOOD, "final_output": "Execution successful (python).\n\nOutput:\n3\n",
    }
    assert (model.calls, search.calls) == ([], [])
    assert stored(chat) == [
        ("user", "Execute this code", None), ("assistant", result["final_output"], "coder-model"),
        ("tool", str(GOOD), "docker-sandbox-python")]


def test_run_with_code_corrects_up_to_three_times(agent, model, sandbox, chat):  # noqa: F811
    model.replies = ["v1", "v2", "v3"]
    sandbox.results = [BAD] * 4
    result = agent.run_with_code("v0", "java", chat, "Make it work")
    assert [call[:2] for call in sandbox.calls] == [("v0", "java"), ("v1", "java"), ("v2", "java"), ("v3", "java")]
    assert model.settings == [("coder-model", 0.0, 8192, False)] * 3
    assert result["error_count"] == 3
    assert result["final_output"] == "Execution failed after 3 correction attempts.\n\nBoom"
    # known bug: the stored tool name depends on the wording of the prompt, so this sandbox run is not named as one.
    assert stored(chat)[2] == ("tool", str(BAD), "local-agent")
