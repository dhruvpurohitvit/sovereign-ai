"""The order of the agent's steps, and the ways to start it."""

from langgraph.graph import END, START, StateGraph

from backend.agent.state import AgentState, initial_state
from backend.contracts import PolicyDenied
from backend.db import db
from backend.model_config import model_for
from backend.websearch import chat as web_chat


class Graph:

    # What the reader sees while a step runs. The keys are the node names.
    STAGE_LABELS = {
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

    def _correction_steps(self) -> StateGraph:
        """The part both graphs share: run the code, correct it if needed, store the result."""
        graph = StateGraph(AgentState)
        graph.add_node("sandbox", self.sandbox_node)
        graph.add_node("self_correct", self.self_correct_node)
        graph.add_node("success", self.success_node)
        graph.add_node("failure", self.failure_node)
        graph.add_node("persist", self.db_persist_node)
        graph.add_conditional_edges(
            "sandbox", self.check_execution, {"success": "success", "retry": "self_correct", "failed": "failure"})
        graph.add_edge("self_correct", "sandbox")
        graph.add_edge("success", "persist")
        graph.add_edge("failure", "persist")
        graph.add_edge("persist", END)
        return graph

    def _build_graph(self):
        graph = self._correction_steps()
        graph.add_node("rag", self.rag_node)
        graph.add_node("router", self.router_node)
        graph.add_node("artifact", self.artifact_node)
        graph.add_node("llm", self.llm_node)
        graph.add_node("no_execution", self.no_execution_node)
        graph.add_edge(START, "rag")
        graph.add_edge("rag", "router")
        graph.add_conditional_edges(
            "router", self.should_generate_artifact, {"artifact": "artifact", "normal": "llm"})
        graph.add_edge("artifact", "persist")
        graph.add_conditional_edges(
            "llm", self.should_execute_code, {"execute": "sandbox", "skip": "no_execution"})
        graph.add_edge("no_execution", "persist")
        return graph.compile()

    def _build_correction_graph(self):
        """For code that is already written: straight to the sandbox."""
        graph = self._correction_steps()
        graph.add_edge(START, "sandbox")
        return graph.compile()

    def _initial_state(self, prompt, session_id, file_path, config) -> AgentState:
        return initial_state(prompt, session_id, file_path, config)

    def _open_session(self, session_id: str | None) -> str:
        """Make sure the chat and its folder exist. A chat created here has no owner, so it finds no documents."""
        if not session_id:
            session_id = db.create_session()
        self.get_workspace_path(session_id)  # refuses an unusable id before it is stored
        if not db.session_exists(session_id):
            db.create_session_with_id(session_id)
        return session_id

    def run(self, prompt: str, session_id: str = None, file_path: str = None, config: dict = None):
        """Answer a request and return the final state."""
        return self.graph.invoke(self._initial_state(prompt, self._open_session(session_id), file_path, config))

    def stream_run(self, prompt: str, session_id: str, file_path: str = None, config: dict = None):
        """Like run(), but yields (node name, state so far) after each step. The state is one dict, updated in place."""
        state = self._initial_state(prompt, self._open_session(session_id), file_path, config)
        for update in self.graph.stream(dict(state), stream_mode="updates"):
            for name, changes in update.items():
                state.update(changes or {})
                yield name, state

    def run_with_code(self, code: str, language: str = "python", session_id: str = None,
                      prompt: str = "Execute this code"):
        """Run code that is already written, with the same corrections, and return the final state."""
        state = self._initial_state(prompt, self._open_session(session_id), None, None)
        if web_chat.has_web(state["session_id"]):
            raise PolicyDenied(web_chat.NOTE)
        del state["config"]  # there are no settings to pass on here
        state.update(selected_model=model_for("coder"), generated_code=code, detected_language=language)
        return self.correction_graph.invoke(state)
