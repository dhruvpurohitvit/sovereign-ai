"""What the steps of the agent hand to each other."""

from typing import Optional, TypedDict


class AgentState(TypedDict):
    session_id: str
    prompt: str
    file_path: Optional[str]
    config: dict
    selected_model: str
    rag_context: str
    generated_code: str  # the model's answer, whether it is code or not
    detected_language: str
    tool_result: dict
    error_count: int
    final_output: str
    artifact_type: str
    artifact_name: str
    artifact_path: str


def initial_state(prompt: str, session_id: str, file_path: Optional[str], config: Optional[dict]) -> AgentState:
    if config is None:
        config = {"model_id": "auto", "temperature": 0.0, "num_ctx": 8192, "system_prompt": ""}
    return AgentState(
        session_id=session_id,
        prompt=prompt,
        file_path=file_path,
        config=config,
        selected_model=config.get("model_id") or "auto",
        rag_context="",
        generated_code="",
        detected_language="",
        tool_result={},
        error_count=0,
        final_output="",
        artifact_type="",
        artifact_name="",
        artifact_path="",
    )
