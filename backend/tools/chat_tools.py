"""
The tools an agent has inside one chat: document search, the chat's own files, new files, and Python in the sandbox.

What a tool needs is declared here, and backend/tools/registry.py decides about every call. The handlers add what a
grant cannot say: whose documents are searched, and which folder a file name belongs to. The slow imports are inside
the functions, because the server reads this list when it starts.
"""

from __future__ import annotations

import csv
import fnmatch
import os
import tempfile
from pathlib import Path

from backend.contracts import Capability, ContextSegment, PolicyDenied, ToolContext, ToolSpec
from backend.db import db
from backend.workspace import session_folder

MAX_NAMES = 200
MAX_PASSAGES = 4
MAX_TABLES = 5  # described to the model in the normal chat
_NO_FILE = "There is no file with that name in this chat."


def _folder(context: ToolContext) -> str:
    """This chat's own folder, or PolicyDenied when the chat is not this person's or the folder is a link."""
    if not db.session_belongs_to_user(context.session_id, context.actor):
        raise PolicyDenied("This chat belongs to someone else.")
    folder = os.path.abspath(session_folder(context.session_id))
    root, name = os.path.split(folder)
    if os.path.normcase(os.path.realpath(folder)) != os.path.normcase(os.path.join(os.path.realpath(root), name)):
        raise PolicyDenied("The folder of this chat is not a normal folder.")
    return folder


def _files(context: ToolContext) -> dict[str, str]:
    """
    Name to path of the chat's files. The other tools only accept a name from this list, so "..", a full path or
    the name of a link finds nothing. Links are left out, and so are hidden files such as the tables' database.
    """
    folder = _folder(context)
    if not os.path.isdir(folder):
        return {}
    with os.scandir(folder) as entries:
        return {entry.name: entry.path for entry in sorted(entries, key=lambda entry: entry.name)
                if not entry.name.startswith(".") and entry.is_file(follow_symlinks=False)}


def table_segments(context: ToolContext, prompt: str, uploaded: str | None = None) -> list[ContextSegment]:
    """
    Names and column titles of the chat's CSV files for the model: the one sent along, those named in the
    question, then the newest. Whoever made the file chose these words, so they are tainted.
    """
    from backend.tools.data_query import describe_titles

    def order(item: tuple[str, str]) -> tuple:
        name, path = item
        return name != os.path.basename(uploaded or ""), name.lower() not in prompt.lower(), -os.path.getmtime(path)

    try:
        tables = sorted((item for item in _files(context).items() if item[0].lower().endswith(".csv")), key=order)
    except (OSError, PolicyDenied, ValueError):  # no chat of this person, or a file that has just gone
        return []
    described = [(name, describe_titles(path)) for name, path in tables[:MAX_TABLES]]
    return [ContextSegment(f"A CSV file in this chat. {titles} The rows are not shown here.", name, tainted=True)
            for name, titles in described if titles]


def _search_documents(context: ToolContext, arguments: dict) -> list[dict]:
    from backend import rag_engine

    hits = rag_engine.search_documents(arguments["query"], owner=context.actor, top_k=MAX_PASSAGES)
    return [{"document": hit.source, "page": hit.page, "section": hit.section, "text": hit.text} for hit in hits]


def _list_files(context: ToolContext, arguments: dict) -> dict:
    return _named(list(_files(context)))


def _find_files(context: ToolContext, arguments: dict) -> dict:
    pattern = arguments["pattern"].lower()
    return _named([name for name in _files(context) if fnmatch.fnmatchcase(name.lower(), pattern)])


def _named(names: list[str]) -> dict:
    return {"files": names[:MAX_NAMES], "not_shown": max(0, len(names) - MAX_NAMES)}


def _read_file(context: ToolContext, arguments: dict) -> str:
    path = _files(context).get(arguments["name"])
    if path is None:
        raise PolicyDenied(_NO_FILE)
    from backend.rag_engine import decode_text
    from backend.websearch.private import _OFFICE, _TEXT, _office_text

    kind = os.path.splitext(path)[1].lower()
    if kind in _TEXT:
        return decode_text(Path(path).read_bytes())
    if kind in _OFFICE:
        return _office_text(Path(path))
    if kind == ".pdf":
        from pypdf import PdfReader

        return "\n".join(page.extract_text() or "" for page in PdfReader(path).pages)
    raise PolicyDenied("Only text, Office and PDF files can be read.")


def _create_file(context: ToolContext, arguments: dict) -> str:
    from backend.agent.artifacts import _KINDS, Artifacts
    from backend.tools import doc_generator

    kind, title, content = arguments["kind"], arguments["title"], arguments["content"]
    folder = _folder(context)
    os.makedirs(folder, exist_ok=True)
    stem, extension = os.path.splitext(Artifacts()._create_safe_filename(title, _KINDS[kind][0]))
    with tempfile.TemporaryDirectory(prefix="sovereign_file_") as private:
        made = os.path.join(private, f"new{extension}")
        if kind == "word":
            doc_generator.generate_word_doc(title, content, made)
        elif kind == "powerpoint":
            doc_generator.generate_powerpoint(title, [line for line in content.splitlines() if line.strip()], made)
        else:
            headers, *rows = [*csv.reader(content.splitlines())] or [[]]
            doc_generator.generate_csv(headers, rows, made)
        data = Path(made).read_bytes()
    for number in range(1, 1000):
        path = os.path.join(folder, f"{stem}_{number}{extension}" if number > 1 else f"{stem}{extension}")
        try:
            with open(path, "xb") as file:  # x: never over a file that is there, nor through a link
                file.write(data)
            break
        except FileExistsError:
            continue
    else:
        raise PolicyDenied("There are too many files with this title.")
    name = os.path.basename(path)
    db.register_artifact(context.session_id, name, path, kind)
    return f"Created {name}"


def _run_python(context: ToolContext, arguments: dict) -> dict:
    from backend.tools import docker_sandbox

    result = docker_sandbox.execute_code(arguments["code"], "python")
    if "sandbox" not in result:  # it never started, for example because Docker is off
        raise PolicyDenied(result["stderr"])
    return {key: result[key] for key in ("success", "stdout", "stderr")}


def _tool(name: str, description: str, capability: Capability, handler, /, **properties: dict) -> ToolSpec:
    return ToolSpec(name, description, {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }, frozenset({capability}), handler)


def _text(limit: int, description: str) -> dict:
    return {"type": "string", "minLength": 1, "maxLength": limit, "description": description}


CHAT_TOOLS = (
    _tool("search_documents", "Search the user's own documents. Returns the passages that fit best.",
          Capability.READ, _search_documents, query=_text(500, "What to look for")),
    _tool("list_files", "List the files of this chat.", Capability.READ, _list_files),
    _tool("find_files", "Find files of this chat by a name pattern.", Capability.READ, _find_files,
          pattern=_text(100, "For example *.txt")),
    _tool("read_file", "Read the text of one file of this chat.", Capability.READ, _read_file,
          name=_text(255, "A name from list_files, for example notes.txt")),
    _tool("create_file", "Make a new Word, PowerPoint or CSV file in this chat. It never replaces a file.",
          Capability.WRITE, _create_file, kind={"enum": ["word", "powerpoint", "csv"]},
          title=_text(200, "The title, which also gives the file its name"),
          content=_text(20_000, "word: paragraphs; powerpoint: one point per line; csv: the table, titles first")),
    _tool("run_python", "Run a Python program in a sandbox without network and without the user's files. "
          "Only what it prints comes back.", Capability.EXECUTE, _run_python, code=_text(20_000, "The whole program")),
)
