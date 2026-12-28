"""The assistant's agent: the class `SovereignAgent`, put together from one small class per job."""

from pathlib import Path

from backend.agent.artifacts import Artifacts
from backend.agent.execution import Execution
from backend.agent.generation import Generation
from backend.agent.graph import Graph
from backend.agent.intent import IntentRules
from backend.agent.persistence import Persistence
from backend.agent.state import AgentState
from backend.router import TaskRouter

__all__ = ["AgentState", "SovereignAgent"]

# backend/api.py and backend/auth.py use this same folder.
WORKSPACE = Path(__file__).resolve().parents[2] / "workspace"


class SovereignAgent(Graph, Generation, Execution, Persistence, Artifacts, IntentRules):
    """Answers one request at a time: searches documents, picks a model, answers, runs code or makes a file."""

    def __init__(self):
        self.workspace_base = str(WORKSPACE)
        self.router = TaskRouter()
        self.graph = self._build_graph()
        self.correction_graph = self._build_correction_graph()
