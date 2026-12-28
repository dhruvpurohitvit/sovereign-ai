"""
Picks the model role for a request: vision, coder or general.

An attached file decides alone. Without one the prompt does, and vision words win over coding requests.
"""
from __future__ import annotations

import os
import re

from backend.model_config import model_for

_LANGUAGE = r"(?:python|java|javascript|js|c\+\+|cpp|c)"


class TaskRouter:
    VISION_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".pdf"})
    # Which files the coding model should answer about. intent.py lists the languages the sandbox can run.
    CODE_EXTENSIONS = frozenset({".py", ".js", ".java", ".cpp", ".c", ".html", ".css", ".sql", ".sh", ".json"})
    VISION_KEYWORDS = ("image", "photo", "picture", "screenshot", "diagram", "graph", "chart", "visual")
    CODE_PATTERNS = tuple(re.compile(pattern) for pattern in (
        r"\b(?:write|create|generate|give me|provide).*code\b",
        rf"\b(?:{_LANGUAGE}|html|css|sql) (?:program|code|script)\b",
        rf"\b(?:write|generate).*{_LANGUAGE} (?:program|script)\b",
        rf"\b(?:write|create) (?:a )?program in {_LANGUAGE}(?!\w)",
        rf"\b(?:solve|implement) .* in {_LANGUAGE}(?!\w)",
        r"\b(?:debug|fix|refactor|run) (?:this )?code\b",
        r"\brun (?:this )?(?:program|script)\b",
        r"\bexplain this code\b",
    ))

    def route(self, prompt: str, file_path: str | None = None) -> str:
        """The name of the model that should answer."""
        return model_for(self.route_role(prompt, file_path))

    def route_role(self, prompt: str, file_path: str | None = None) -> str:
        if file_path:
            extension = os.path.splitext(file_path)[1].lower()
            if extension in self.VISION_EXTENSIONS:
                return "vision"
            return "coder" if extension in self.CODE_EXTENSIONS else "general"

        text = (prompt or "").lower()
        if any(word in text for word in self.VISION_KEYWORDS):
            return "vision"
        return "coder" if any(pattern.search(text) for pattern in self.CODE_PATTERNS) else "general"
