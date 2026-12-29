"""
What the user asks for, decided from the text alone: no model, no network.

Every rule is a row in a table, and the first matching row wins, so the order of the rows is part of the rules.
Phrases are matched as plain text anywhere in the lower-cased prompt.
"""
from __future__ import annotations

import os
import re

# "a word document from this csv" gives a CSV: the order decides when a prompt names several kinds.
_ARTIFACT_PHRASES = (
    ("powerpoint", ("powerpoint", "power point", "presentation", "pptx",
                    "create slides", "generate slides", "make slides")),
    ("csv", ("csv", "export table")),
    ("word", ("word document", "word report", "create a word", "generate a word", "microsoft word", "docx")),
)

_CODE_REQUESTS = (
    "write code", "generate code", "create code", "give me code", "provide code", "write c code",
    "write a program", "create a program", "generate a program", "write a script", "create a script",
    "write python", "write java", "write c++", "write cpp",
    "debug this code", "fix this code", "refactor this code", "implement", "solve this problem",
)

# "Write Python that reads sales.csv" asks for code. The CSV is there already, or the code makes it.
_CODE_ABOUT_DATA = ("pandas", "numpy", "python code", "python script")

_EXECUTION_REQUESTS = (
    "execute this code", "execute the code", "execute this program",
    "run this code", "run the code", "run this program",
    "compile and run", "compile this code", "test this code",
)

# Some spellings count in any case, `(?i:...)`, and some only as written.
_CODE_HINTS = tuple((language, re.compile(pattern, re.MULTILINE)) for language, pattern in (
    ("javascript", r"(?i:console\.log|require\(|process\.stdout)"),
    ("cpp", r"#include <iostream>|std::|(?i:using namespace std)"),
    ("c", r"#include <stdio\.h>|(?i:#include<stdio\.h>)"),
    ("python", r"^\s*def\s+\w+\(|print\(|(?i:import |from )"),
))

_PROMPT_HINTS = tuple((language, re.compile(pattern)) for language, pattern in (
    ("javascript", r"javascript|node\.?js"),
    ("java", r"java"),
    ("cpp", r"c\+\+|cpp"),
    ("c", r"\bc (?:language|code)\b"),
))


def _extension(path: str | None) -> str:
    return os.path.splitext(path or "")[1].lower()


def _mentions(prompt: str, phrases: tuple[str, ...]) -> bool:
    text = prompt.lower()
    return any(phrase in text for phrase in phrases)


def _first_hint(hints, text: str) -> str:
    return next((language for language, pattern in hints if pattern.search(text)), "")


def _looks_like_java(code: str) -> bool:
    text = code.lower()
    return ("public static void main" in text or "system.out.println" in text
            or ("static void main" in text and re.search(r"\bclass\s+\w+", code) is not None))


class IntentRules:
    IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"})
    # Extension -> the language name the sandbox uses
    CODE_EXTENSIONS = {
        ".py": "python", ".java": "java", ".js": "javascript", ".mjs": "javascript",
        ".c": "c", ".cpp": "cpp", ".cc": "cpp", ".cxx": "cpp",
    }

    def is_image_file(self, file_path: str | None) -> bool:
        return _extension(file_path) in self.IMAGE_EXTENSIONS

    def is_code_file(self, file_path: str | None) -> bool:
        return _extension(file_path) in self.CODE_EXTENSIONS

    def get_file_language(self, file_path: str | None) -> str:
        """The language of a code file, or "" for any other file."""
        return self.CODE_EXTENSIONS.get(_extension(file_path), "")

    def detect_artifact_intent(self, prompt: str) -> str:
        """ "powerpoint", "csv" or "word" when the prompt asks for such a file, else ""."""
        kind = next((kind for kind, phrases in _ARTIFACT_PHRASES if _mentions(prompt, phrases)), "")
        return "" if kind == "csv" and _mentions(prompt, _CODE_REQUESTS + _CODE_ABOUT_DATA) else kind

    def is_code_request(self, prompt: str) -> bool:
        return _mentions(prompt, _CODE_REQUESTS)

    def is_execution_request(self, prompt: str) -> bool:
        return _mentions(prompt, _EXECUTION_REQUESTS)

    def detect_language(self, prompt: str, code: str = "", file_path: str | None = None) -> str:
        """An uploaded code file decides first, then the code, then the prompt; Python when nothing does."""
        return (self.get_file_language(file_path)
                or ("java" if _looks_like_java(code or "") else "")
                or _first_hint(_CODE_HINTS, code or "")
                or _first_hint(_PROMPT_HINTS, prompt.lower())
                or "python")
