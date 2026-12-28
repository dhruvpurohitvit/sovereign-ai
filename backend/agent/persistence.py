"""Storing a finished exchange in the chat."""

from backend.agent.state import AgentState
from backend.db import db


class Persistence:

    def _tool_name(self, state: AgentState) -> str:
        if state.get("artifact_path"):
            return "document-generator"
        # known bug: this goes by the wording of the prompt, not by what happened. A guest whose code was not run
        # gets the sandbox's name here, and a sandbox run with another prompt does not.
        if self.is_execution_request(state["prompt"]):
            return f"docker-sandbox-{state.get('detected_language') or 'unknown'}"
        return "vision-model" if self.is_image_file(state.get("file_path")) else "local-agent"

    def db_persist_node(self, state: AgentState):
        # known bug: this is the only place that stores anything, so an earlier error loses the user's question.
        session_id = state["session_id"]
        db.save_message(session_id, "user", state["prompt"])
        db.save_message(session_id, "assistant", state["final_output"], state["selected_model"])
        if state.get("tool_result"):
            db.save_message(session_id, "tool", str(state["tool_result"]), self._tool_name(state))
        return {key: state[key] for key in ("final_output", "selected_model", "generated_code", "tool_result")}
