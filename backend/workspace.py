"""The folder that belongs to one chat."""
import os
import re

from backend.db import PROJECT_ROOT

WORKSPACE_DIR = os.path.join(PROJECT_ROOT, "workspace")


def valid_session_id(session_id: str) -> bool:
    """Ids come from the browser and become folder names, so only letters, digits, "_" and "-" are accepted."""
    return re.fullmatch(r"[A-Za-z0-9_-]{1,64}", session_id) is not None


def session_folder(session_id: str) -> str:
    """The chat's folder. ValueError for an id that could point anywhere else, such as "x/../../backend"."""
    if not valid_session_id(session_id):
        raise ValueError("Invalid session ID")
    return os.path.join(WORKSPACE_DIR, f"session_{session_id}")
