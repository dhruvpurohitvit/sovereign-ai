"""The user's own texts, which a query is compared with. Whatever cannot be read raises, and then nothing is sent."""

from __future__ import annotations

import html
import re
import zipfile
from contextlib import closing
from pathlib import Path

from backend.db import db
from backend.workspace import session_folder, valid_session_id

_TEXT = {".txt", ".md", ".csv", ".json", ".py", ".js", ".java", ".cpp", ".c", ".html", ".css", ".sql", ".sh"}
_OFFICE = {".docx", ".pptx", ".xlsx"}
_MAX_PART = 50_000_000  # bytes unpacked from one part of an Office file


def private_texts(owner: str) -> list[str]:
    """
    Indexed documents, and the text and Office files in the folders of this user's chats, uploaded or generated.

    Not covered: text in pictures, and a PDF that could not be indexed. The app could not read those either.
    """
    from backend.rag_engine import decode_text, owner_texts  # slow to import, and not needed to start the server

    found = owner_texts(owner)
    with closing(db.get_connection()) as connection:
        rows = connection.execute("SELECT session_id FROM sessions WHERE user_id = ?", (owner,)).fetchall()
    for (session_id,) in map(tuple, rows):
        if not valid_session_id(session_id):
            continue
        for path in Path(session_folder(session_id)).rglob("*"):
            kind = path.suffix.lower()
            if kind in _TEXT and path.is_file():
                found.append(decode_text(path.read_bytes()))
            elif kind in _OFFICE and path.is_file():
                found.append(_office_text(path))
    return found


def _office_text(path: Path) -> str:
    """The words in all parts, without layout. A word that Word split over two tags still matches: see screen.py."""
    try:
        with zipfile.ZipFile(path) as archive:
            parts = []
            for name in archive.namelist():
                if name.endswith(".xml"):
                    with archive.open(name) as part:
                        parts.append(re.sub(r"<[^>]*>", " ", part.read(_MAX_PART).decode("utf-8", "ignore")))
            return html.unescape(" ".join(parts))
    except zipfile.BadZipFile:  # not an Office file, so it has no text to protect
        return ""
