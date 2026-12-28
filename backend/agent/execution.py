"""Running generated code in the sandbox, correcting it, and wording the result."""

from backend.agent.state import AgentState
from backend.logger import get_logger
from backend.model_config import model_for
from backend.model_manager import model_manager
from backend.tools.docker_sandbox import execute_code

log = get_logger("agent.execution")

MAX_CORRECTIONS = 3
UNKNOWN_ERROR = "Unknown execution error"

CORRECTION_PROMPT = """
You are a {language} debugging assistant.

FAILED {language_upper} CODE:

{code}

EXECUTION ERROR:

{error}

Fix the code.

Return ONLY complete executable {language} source code.

No markdown.
No explanations.
"""


class Execution:

    def should_execute_code(self, state: AgentState):
        """Run code only if the user asked for it, there is some, and this user may run code."""
        allowed = (state.get("config") or {}).get("allow_code", True)
        has_code = bool((state.get("generated_code") or "").strip())
        return "execute" if allowed and has_code and self.is_execution_request(state["prompt"]) else "skip"

    def sandbox_node(self, state: AgentState):
        code = state["generated_code"]
        language = state.get("detected_language") or self.detect_language(
            state["prompt"], code, state.get("file_path"))
        result = execute_code(
            code=code, language=language, working_directory=self.get_workspace_path(state["session_id"]))
        log.info(f"Sandbox run ({language}): {'ok' if result.get('success') else 'failed'}")
        return {"tool_result": result, "detected_language": language}

    def self_correct_node(self, state: AgentState):
        config = state.get("config") or {}
        language = state.get("detected_language") or "python"
        llm = model_manager.get_llm(
            state.get("selected_model") or model_for("coder"),
            temperature=config.get("temperature", 0.0),
            num_ctx=config.get("num_ctx", 8192),
            think=False,
        )
        reply = llm.invoke(CORRECTION_PROMPT.format(
            language=language,
            language_upper=language.upper(),
            code=state["generated_code"],
            error=state["tool_result"].get("stderr") or UNKNOWN_ERROR,
        ))
        # known bug: <think> notes are not removed here, so a model that writes them has them run as code.
        return {"generated_code": self._clean_code(reply.content), "error_count": state.get("error_count", 0) + 1}

    def check_execution(self, state: AgentState):
        if state["tool_result"].get("success"):
            return "success"
        return "failed" if state.get("error_count", 0) >= MAX_CORRECTIONS else "retry"

    def no_execution_node(self, state: AgentState):
        return {
            "final_output": state["generated_code"],
            "tool_result": {"success": True, "stdout": "", "stderr": "", "execution_required": False},
        }

    def success_node(self, state: AgentState):
        output = f"Execution successful ({state.get('detected_language') or 'unknown'})."
        stdout = state["tool_result"].get("stdout") or ""
        if stdout.strip():
            output += f"\n\nOutput:\n{stdout}"
        return {"final_output": output}

    def failure_node(self, state: AgentState):
        error = state["tool_result"].get("stderr") or UNKNOWN_ERROR
        return {"final_output": f"Execution failed after {MAX_CORRECTIONS} correction attempts.\n\n{error}"}
