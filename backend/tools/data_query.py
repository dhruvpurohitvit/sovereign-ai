"""
Lets a model ask questions of a user's own table files, with SQL that can only read.

`load_table` copies a CSV file from a chat session's folder into one SQLite file in the same folder, so that
deleting the session deletes both. `query` runs one SELECT on such a file. The SQL is written by a model that may
be following instructions from a document, so it is treated as hostile: the file is opened read-only, an authorizer
refuses everything that is not on a short list, and time, memory and output are limited.

XLSX is refused: the only reader for it, openpyxl, is not in requirements.txt.
"""

from __future__ import annotations

import csv
import io
import json
import math
import os
import re
import sqlite3
import threading
import time
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from backend.contracts import Capability, PolicyDenied, ToolContext, ToolSpec
from backend.db import PROJECT_ROOT, db

WORKSPACE_DIR = os.path.join(PROJECT_ROOT, "workspace")  # the same folder as in api.py
_DATABASE = ".tables.sqlite3"

# Files over a limit are refused, not cut: a sum over half a file looks right and is wrong.
MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_ROWS = 200_000
MAX_COLUMNS = 200
MAX_CELLS = 2_000_000
MAX_ROW_BYTES = 90_000  # below _MAX_VALUE, or SQLite could not read the row back

MAX_SQL = 5_000
MAX_SECONDS = 3.0
MAX_RESULT_ROWS = 100
MAX_RESULT_CELL = 500
MAX_RESULT_CHARS = 12_000  # all cells and column names together; the answer has to fit a small context
_MAX_VALUE = 100_000  # bytes in one value or row inside SQLite
_MAX_FUNCTIONS = 100
_MAX_EXPANSION = 50_000

# A hostile sort can write over 1 GB of temporary files before the time limit; one query at a time keeps it at that.
_one_query = threading.Lock()
_MAX_WAIT = 10.0

_FUNCTIONS = frozenset(
    "abs avg ceil coalesce count cume_dist current_date current_time current_timestamp date datetime dense_rank "
    "first_value floor glob group_concat ifnull iif instr julianday lag last_value lead length like lower ltrim max "
    "min nth_value ntile nullif percent_rank rank replace round row_number rtrim sign strftime string_agg substr "
    "substring sum time total trim typeof unixepoch upper".split()
)

# Words that SQLite does not accept, or reads as something else, when they are used as a name without quotes.
_RESERVED = frozenset(
    "add all alter and as autoincrement between case check collate commit constraint create cross current_date "
    "current_time current_timestamp default deferrable delete distinct drop else escape except exists false foreign "
    "from full group having in index inner insert intersect into is isnull join left limit natural not notnull null "
    "on or order outer primary references returning right select set table then to transaction true union unique "
    "update using values when where".split()
)

# Without leading zeros and plus signs: 007 and +91... are codes and phone numbers, and a number would lose them.
_INTEGER = re.compile(r"-?(?:0|[1-9][0-9]{0,17})")
_REAL = re.compile(r"-?(?:(?:0|[1-9][0-9]{0,14})(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-][0-9]{1,3})?")

# With thousands marks, also the Indian way: 1,200.50 and 12,34,567.
_GROUPED = re.compile(
    r"-?(?:[1-9][0-9]{0,2}(?:,[0-9]{3})+|[1-9][0-9]?(?:,[0-9]{2})+,[0-9]{3})(?:\.[0-9]*)?"
)
_AMOUNT = re.compile(r"(-?)([$€£¥₹]?) ?([0-9.,eE+-]+) ?([$€£¥₹%]?)")  # sign, unit, number, unit
_SWAP_MARKS = str.maketrans(",.", ".,")
_EMPTY_MARKS = frozenset({"n/a", "na", "#n/a", "nan", "null", "none", "-", "--", "–", "—"})
# Text that a person reads as a number: Rs. 100, (100), 5 kg, 007. Spaces are taken out first.
_LOOKS_NUMERIC = re.compile(
    r"[-+(]*(?:rs\.?|inr|usd|eur|gbp|[$€£¥₹])?[-+(]*\.?[0-9][0-9.,']*(?:e[+-]?[0-9]+)?[)%$€£¥₹-]*[a-z]{0,3}\.?",
    re.IGNORECASE,
)
_SEPARATOR_LINE = re.compile(r'"?sep=([,;\t|])"?[ \t]*(?:\r\n|\r|\n|$)', re.IGNORECASE)
_LOADER_VERSION = 2  # raise it when the same file would load differently, so saved tables are made again
_MAX_WARNINGS = 10
_HEAD_BYTES = 64 * 1024  # where the titles are looked for
MAX_TITLES_CHARS = 1_000  # of one file, in the normal chat

_TOKEN = re.compile(
    r"""--[^\n]*|/\*(?:[^*]|\*(?!/))*(?:\*/)?|"(?:[^"]|"")*"|'(?:[^']|'')*'|`(?:[^`]|``)*`|\[[^\]]*\]"""
    r"""|[\w$\x80-\U0010ffff]+|\S"""
)


class TableError(PolicyDenied):
    """The message is short, holds no path, and may be shown to the model."""


@dataclass(frozen=True)
class Table:
    database: str
    name: str
    columns: tuple[dict, ...]  # {"name", "original", "type"}, and "note" when the values need a warning
    rows: int


# ------------------------------------------------------------------ loading

def load_table(path: str | os.PathLike, *, owner: str) -> Table:
    """Copy a CSV file from one of the owner's session folders into that session's database. Cheap when unchanged."""
    path = _own_file(path, owner)
    database = os.path.join(os.path.dirname(path), _DATABASE)
    source = os.path.basename(path)
    try:
        with open(path, "rb") as file:
            status = os.fstat(file.fileno())
            stamp = f"{_LOADER_VERSION}:{status.st_size}:{status.st_mtime_ns}"
            known = _known(database, source, stamp)
            if known:
                return known
            data = file.read(MAX_FILE_BYTES + 1)
    except OSError:
        raise TableError("The file could not be read.") from None
    separator, header, rows = _parse(data, source)
    columns = []
    for index, (name, original) in enumerate(zip(_unique_names(header, "column"), header)):
        kind, note = _convert(rows, index, separator)
        columns.append({"name": name, "original": original[:80], "type": kind, **({"note": note} if note else {})})
    try:
        return _store(database, source, stamp, tuple(columns), rows)
    except sqlite3.Error:
        raise TableError("The table could not be saved.") from None


def _own_file(path: str | os.PathLike, owner: str) -> str:
    """The real path, if the file lies directly in the folder of a session that belongs to `owner`."""
    missing = TableError("There is no table file with that name in this conversation.")
    try:
        # Links are followed first, and Windows gives back the spelling on disk, so the checks see the real file.
        path = os.path.realpath(path)
        folder, name = os.path.split(path)
        root, session_folder = os.path.split(folder)
        inside = root == os.path.realpath(WORKSPACE_DIR) and os.path.isfile(path)
    except (OSError, ValueError, TypeError):
        raise missing from None
    session = re.fullmatch(r"session_([A-Za-z0-9_-]+)", session_folder)
    # A colon names a hidden second stream of a file on Windows.
    if not inside or not session or ":" in name or not owner or db.get_session_owner(session[1]) != owner:
        raise missing
    return path


def _decode(data: bytes) -> tuple[str, str]:
    """The text and the encoding it was read with."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace"), "utf-16"
    try:
        return data.decode("utf-8-sig"), "utf-8"
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace"), "cp1252"  # what Excel writes on Western Windows


def _separator(line: str) -> str:
    return max(",;\t|", key=lambda mark: len(next(csv.reader([line], delimiter=mark, skipinitialspace=True), [])))


def describe_titles(path: str | os.PathLike) -> str:
    """
    The titles in the first line of a CSV file, spelled as in the file, and what code needs to know to open it.
    Reads only the start of the file, so it is cheap enough for every message. "" when there is nothing usable.
    """
    try:
        with open(path, "rb") as file:
            data = file.read(_HEAD_BYTES + 1)
    except OSError:
        return ""
    if len(data) > _HEAD_BYTES:  # not in the middle of a line, or of a character
        data = data[:data.rfind(b"\n") + 1]
    text, encoding = _decode(data)
    named = _SEPARATOR_LINE.match(text)
    if named:
        text = text[named.end():]
    text = text.lstrip("\r\n")
    if not text.strip() or "\0" in text:
        return ""
    try:
        separator = named[1] if named else _separator(text.splitlines()[0])
        titles = next(csv.reader(io.StringIO(text, newline=""), delimiter=separator))
    except csv.Error:
        return ""
    shown, left = [], MAX_TITLES_CHARS
    for title in titles:
        left -= len(title) + 4
        if left < 0:
            break
        shown.append(title)
    if not shown:  # an open quotation mark, or a file that is no table
        return ""
    notes = [f"Column titles: {json.dumps(shown, ensure_ascii=False)}"]
    if len(shown) < len(titles):
        notes.append(f"{len(titles) - len(shown)} more titles are not shown")
    if separator != ",":
        notes.append(f"Separator: {json.dumps(separator)}")
    if encoding != "utf-8":
        notes.append(f"Encoding: {encoding}")
    if named:
        notes.append("The line above the titles only names the separator and must be skipped")
    return ". ".join(notes) + "."


def _parse(data: bytes, source: str) -> tuple[str, list[str], list[list]]:
    """Separator, column titles and rows."""
    if source.lower().endswith((".xlsx", ".xls")) or data.startswith(b"PK\x03\x04"):
        raise TableError("Excel files are not supported. Save the sheet as CSV and add that file.")
    if not source.lower().endswith(".csv"):
        raise TableError("Only CSV files can be read as a table.")
    if len(data) > MAX_FILE_BYTES:
        raise TableError(f"The file is larger than {MAX_FILE_BYTES // 1024 ** 2} MB.")

    text, _ = _decode(data)
    if "\0" in text:
        raise TableError("The file is not a text file.")

    # Excel can name the separator in a line above the titles. Otherwise it is the one that splits the first line
    # into the most fields, and a comma wins a tie. That line keeps its leading tab: it stands for an empty title.
    named = _SEPARATOR_LINE.match(text)
    if named:
        text = text[named.end():]
    first = next((line for line in text.splitlines() if line.strip()), "")
    rows: list[list] = []
    cells = width = 0
    line = 1 + bool(named)  # where the next row starts
    try:
        separator = named[1] if named else _separator(first)
        # strict: otherwise a quotation mark that is never closed takes all following rows into one cell.
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=separator, skipinitialspace=True, strict=True)
        for row in reader:
            line = reader.line_num + 1 + bool(named)
            if not any(cell and not cell.isspace() for cell in row):
                continue
            rows.append(row)
            width = max(width, len(row))
            cells += len(row)
            if width > MAX_COLUMNS:
                raise TableError(f"The table has more than {MAX_COLUMNS} columns.")
            if len(rows) > MAX_ROWS + 1:
                raise TableError(f"The table has more than {MAX_ROWS} rows.")
            if max(cells, width * len(rows)) > MAX_CELLS:
                raise TableError(f"The table has more than {MAX_CELLS} cells.")
            if sum(map(len, row)) * 4 > MAX_ROW_BYTES and sum(len(cell.encode()) for cell in row) > MAX_ROW_BYTES:
                raise TableError("A row holds too much text.")
    except csv.Error:
        raise TableError(f"The CSV file is not valid near line {line}. A quotation mark may be missing or "
                         "not closed there.") from None
    if not rows:
        raise TableError("The file is empty.")
    for row in rows:
        row.extend([""] * (width - len(row)))
    return separator, [" ".join(cell.split()) for cell in rows[0]], rows[1:]


def _convert(rows: list[list], index: int, separator: str) -> tuple[str, str]:
    """Give the whole column one type and convert its cells in place. Returns the type and a note, often empty."""
    cells = [row[index].strip() for row in rows]
    given = [cell for cell in cells if cell and cell.lower() not in _EMPTY_MARKS]
    numbers, note = _read_numbers(given, separator)
    if numbers:
        marks = sum(map(bool, cells)) - len(given)
        if marks:
            note.append(f"cells counted as empty (N/A and similar): {marks}")
        values = iter(numbers)
        for row, cell in zip(rows, cells):
            row[index] = next(values) if cell and cell.lower() not in _EMPTY_MARKS else None
        return "INTEGER" if isinstance(numbers[0], int) else "REAL", "; ".join(note)

    for row, cell in zip(rows, cells):
        row[index] = cell or None
    if any(len(cell) < 40 and _LOOKS_NUMERIC.fullmatch("".join(cell.split())) for cell in given):
        return "TEXT", ("WARNING: holds text that looks like numbers but has no single clear number format. "
                        "Sums, averages, sorting and comparing with a number give WRONG results")
    return "TEXT", ""


def _read_numbers(cells: list[str], separator: str) -> tuple[list, list[str]]:
    """The cells as numbers, if all of them share one format that can be read in one way only. Otherwise nothing."""
    parts = [_AMOUNT.fullmatch(cell) for cell in cells]
    if not parts or not all(parts):
        return [], []
    units = {part[2] + part[4] for part in parts}
    if len(units) > 1 or len(unit := units.pop()) > 1:
        return [], []
    texts = [part[1] + part[3] for part in parts]
    point, comma = _fit(texts), _fit([text.translate(_SWAP_MARKS) for text in texts])
    has_comma, has_point = (any(mark in text for text in texts) for mark in ",.")
    if point and comma and point != comma:
        # 1,234 is 1234 or 1.234. Only 1.234 in a file without decimal commas is clear: programs write it that way.
        if has_comma or separator == ";":
            return [], []
    elif comma and not point:
        # In a comma file "1,2" may as well be a list of two things.
        if separator == "," and not (has_comma and has_point):
            return [], []
        return comma, ["read with a decimal comma", *([f"unit {unit}"] if unit else [])]
    return point, [f"unit {unit}"] if unit else []


def _fit(texts: list[str]) -> list:
    """All texts as int or all as float, with a decimal point and optional thousands commas, or an empty list."""
    texts = [text.replace(",", "") if _GROUPED.fullmatch(text) else text for text in texts]
    if all(map(_INTEGER.fullmatch, texts)):
        return list(map(int, texts))
    if all(_REAL.fullmatch(text) and math.isfinite(float(text)) for text in texts):
        return list(map(float, texts))
    return []


def _unique_names(titles: Iterable[str], fallback: str, taken: Iterable[str] = ()) -> list[str]:
    """Names of lower-case letters, digits and underscores that work in SQL without quotes."""
    used, names = set(taken), []
    for number, title in enumerate(titles, 1):
        title = unicodedata.normalize("NFKC", title).lower()
        # Marks (category M) are the vowel signs of Hindi and many other scripts.
        letters = (char if char.isalnum() or unicodedata.category(char)[0] == "M" else "_" for char in title)
        base = re.sub("_+", "_", "".join(letters)).strip("_")[:40] or f"{fallback}_{number}"
        if not base[0].isalpha() or base in _RESERVED or base.startswith("sqlite_"):
            base = f"{fallback}_{base}"
        name, copy = base, 2
        while name in used:
            name, copy = f"{base}_{copy}", copy + 1
        used.add(name)
        names.append(name)
    return names


def _known(database: str, source: str, stamp: str) -> Table | None:
    if not os.path.isfile(database):
        return None
    try:
        with closing(sqlite3.connect(database, timeout=10)) as connection:
            row = connection.execute(
                "SELECT name, columns, rows FROM _tables WHERE source = ? AND stamp = ?", (source, stamp)
            ).fetchone()
    except sqlite3.Error:
        return None
    return Table(database, row[0], tuple(json.loads(row[1])), row[2]) if row else None


def _store(database: str, source: str, stamp: str, columns: tuple[dict, ...], rows: list[list]) -> Table:
    with closing(sqlite3.connect(database, timeout=10, isolation_level=None)) as connection:
        connection.execute("BEGIN IMMEDIATE")  # closing without COMMIT undoes everything
        connection.execute("CREATE TABLE IF NOT EXISTS _tables "
                           "(source TEXT PRIMARY KEY, name TEXT, stamp TEXT, columns TEXT, rows INTEGER)")
        names = dict(connection.execute("SELECT source, name FROM _tables"))
        name = names.get(source) or _unique_names([os.path.splitext(source)[0]], "table", names.values())[0]
        connection.execute(f'DROP TABLE IF EXISTS "{name}"')
        fields = ", ".join(f'"{column["name"]}" {column["type"]}' for column in columns)
        connection.execute(f'CREATE TABLE "{name}" ({fields})')
        connection.executemany(f'INSERT INTO "{name}" VALUES ({", ".join("?" * len(columns))})', rows)
        connection.execute("INSERT OR REPLACE INTO _tables VALUES (?, ?, ?, ?, ?)",
                           (source, name, stamp, json.dumps(columns, ensure_ascii=False), len(rows)))
        connection.execute("COMMIT")
    return Table(database, name, columns, len(rows))


def _refresh(database: str, owner: str) -> None:
    """Load changed files again and drop tables whose file is gone, so no answer comes from old data."""
    with closing(sqlite3.connect(database, timeout=10)) as connection:
        for source, name in connection.execute("SELECT source, name FROM _tables").fetchall():
            try:
                load_table(os.path.join(os.path.dirname(database), source), owner=owner)
            except TableError:
                with connection:
                    connection.execute(f'DROP TABLE IF EXISTS "{name}"')
                    connection.execute("DELETE FROM _tables WHERE source = ?", (source,))


# ----------------------------------------------------------------- querying

def query(database: str | os.PathLike, sql: str, parameters: Sequence | Mapping = ()) -> dict:
    """
    Run one SELECT on a file made by `load_table`. Returns columns, rows and whether anything was cut off.

    "warnings" comes first, and only when the query uses a column whose numbers were unclear or needed converting.
    """
    _check_text(sql)
    if not _one_query.acquire(timeout=_MAX_WAIT):
        raise TableError("Other queries are still running. Try again in a moment.")
    deadline = time.monotonic() + MAX_SECONDS
    try:
        # as_uri escapes "?" and "#", so a folder name cannot add options to the address.
        with closing(sqlite3.connect(Path(os.path.abspath(database)).as_uri() + "?mode=ro", uri=True)) as connection:
            connection.execute("PRAGMA query_only = ON")
            connection.execute("PRAGMA trusted_schema = OFF")
            tables = {name: {column["name"]: column.get("note") for column in json.loads(columns)}
                      for name, columns in connection.execute("SELECT name, columns FROM _tables")}
            warnings: dict[str, None] = {}  # a set that keeps its order
            _restrict(connection, tables, sql, deadline, warnings)
            cursor = connection.execute(sql, parameters)
            shown = list(warnings)[:_MAX_WARNINGS]
            if len(warnings) > len(shown):
                shown.append(f"{len(warnings) - len(shown)} more columns have warnings, see describe_table.")
            return {**({"warnings": shown} if shown else {}), **_collect(cursor)}
    except (sqlite3.Error, sqlite3.Warning, ValueError, OverflowError, MemoryError) as error:
        raise TableError(_explain(error, deadline)) from None
    finally:
        _one_query.release()


def _check_text(sql: str) -> None:
    """
    Refuse what is not a SELECT, and queries that would explode while SQLite is still planning them.

    SQLite copies a subquery for every place that uses it. Twenty small steps that each use the one before twice make
    a million copies, and neither the progress handler nor interrupt() works in that phase. The number of copies is at
    most (uses of the most used name) to the power of (number of SELECTs), so that is what is limited.
    """
    if not isinstance(sql, str) or len(sql) > MAX_SQL:
        raise TableError(f"The query must be text of at most {MAX_SQL} characters.")
    tokens = [token for token in _TOKEN.findall(sql) if not token.startswith(("--", "/*"))]
    if not tokens or tokens[0].lower() not in ("select", "with"):
        raise TableError("Only a single SELECT is allowed.")
    uses: Counter[str] = Counter()
    for token, following in zip(tokens, tokens[1:] + [""]):
        word = token.lower()
        if token[0] in "\"'`[" and len(token) > 1:
            closing_mark = "]" if token[0] == "[" else token[0]
            word = word[1:-1].replace(closing_mark * 2, closing_mark)
        elif word in _RESERVED or following == "(" or not (word[0].isalpha() or word[0] in "_$" or word[0] > "\x7f"):
            continue
        if following != ".":  # "t" in t.amount only says where amount comes from
            uses[word] += 1
    selects = sum(token.lower() == "select" for token in tokens)
    # Logarithms, because the power itself can have thousands of digits.
    if selects * math.log(max([2, *uses.values()])) > math.log(_MAX_EXPANSION):
        raise TableError("The query is too complex. Use fewer nested SELECTs.")


def _restrict(connection: sqlite3.Connection, tables: Mapping[str, Mapping[str, str | None]], sql: str,
              deadline: float, warnings: dict[str, None]) -> None:
    """Limit the connection. `tables` maps table to column to note. Notes of the columns in use go to `warnings`."""
    if hasattr(connection, "setlimit"):  # Python 3.11
        for limit, value in (
            (sqlite3.SQLITE_LIMIT_LENGTH, _MAX_VALUE),
            (sqlite3.SQLITE_LIMIT_COLUMN, MAX_COLUMNS + 10),
            (sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 200),
            (sqlite3.SQLITE_LIMIT_COMPOUND_SELECT, 20),
            (sqlite3.SQLITE_LIMIT_FUNCTION_ARG, 20),
            (sqlite3.SQLITE_LIMIT_LIKE_PATTERN_LENGTH, 100),
            (sqlite3.SQLITE_LIMIT_ATTACHED, 0),
        ):
            connection.setlimit(limit, value)

    # SQLite's own version compares every character with every character of the set, and cannot be stopped meanwhile.
    for name, strip in (("trim", str.strip), ("ltrim", str.lstrip), ("rtrim", str.rstrip)):
        connection.create_function(name, 2, lambda value, characters, strip=strip: (
            None if value is None or characters is None else strip(str(value), str(characters)[:100])
        ), deterministic=True)

    calls = 0

    def authorize(action: int, first: str | None, second: str | None, *_: Any) -> int:
        nonlocal calls
        allowed = False
        if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE):
            allowed = True
        elif action == sqlite3.SQLITE_READ:
            # An empty column means "only counts rows". SQLite reports that for a WITH name too.
            allowed = first.lower() in tables or (second == "" and _is_with_name(first, sql))
            # SQLite reports every column that is used, also through *, an alias or a WITH.
            if note := tables.get(first.lower(), {}).get(second):
                warnings[note.replace("holds", f"{second} holds", 1) if note.startswith("WARNING")
                         else f"{second}: {note}"] = None
        elif action == sqlite3.SQLITE_FUNCTION:
            # One row can run every call in the text before the clock is looked at again, so their number is limited.
            calls += 1
            allowed = second.lower() in _FUNCTIONS and calls <= _MAX_FUNCTIONS
        return sqlite3.SQLITE_OK if allowed and time.monotonic() < deadline else sqlite3.SQLITE_DENY

    connection.set_authorizer(authorize)
    connection.set_progress_handler(lambda: time.monotonic() > deadline, 100)
    connection.text_factory = lambda raw: raw.decode("utf-8", errors="replace")


def _is_with_name(name: str, sql: str) -> bool:
    if name.lower().startswith(("sqlite_", "pragma_", "_")):
        return False
    definition = r"""["`\[]?%s["`\]]?\s*(\([^()]*\)\s*)?as\s*(not\s+)?(materialized\s*)?\("""
    return re.search(definition % re.escape(name), sql, re.IGNORECASE) is not None


def _collect(cursor: sqlite3.Cursor) -> dict:
    columns = [column[0][:100] for column in cursor.description]
    left = MAX_RESULT_CHARS - sum(map(len, columns))
    rows: list[list] = []
    truncated = False
    for row in cursor:
        cells = []
        for value in row:
            if isinstance(value, bytes):
                value = f"({len(value)} bytes)"
            elif isinstance(value, float) and not math.isfinite(value):
                value = str(value)  # JSON has no infinity
            elif isinstance(value, str) and len(value) > MAX_RESULT_CELL:
                value = value[:MAX_RESULT_CELL] + "…"
                truncated = True
            cells.append(value)
        left -= sum(len(str(value)) for value in cells)
        if len(rows) == MAX_RESULT_ROWS or left < 0:
            truncated = True
            break
        rows.append(cells)
    return {"columns": columns, "rows": rows, "truncated": truncated}


def _explain(error: BaseException, deadline: float) -> str:
    text = str(error)
    if time.monotonic() >= deadline or text == "interrupted":
        return f"The query took longer than {MAX_SECONDS:g} seconds and was stopped."
    if text.startswith("no such table: "):
        return f"Table not found: {text[15:75]}. Call describe_table with the file name first."
    if "one statement" in text:
        return "Only a single SELECT is allowed."
    if "too big" in text or isinstance(error, MemoryError):
        return "The query makes a value that is too large."
    if "not authorized" in text or "prohibited" in text:
        return "Only SELECT on loaded tables with common functions is allowed."
    # These quote the query and nothing else. Any other message may hold a path.
    if text.startswith(("no such column", "no such function", "near ", "ambiguous column", "misuse of ",
                        "incomplete input", "wrong number of arguments", "Incorrect number of bindings")):
        return text[:150]
    return "The query could not be run."


# -------------------------------------------------------------------- tools

def _session_folder(context: ToolContext) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", context.session_id) \
            or not db.session_belongs_to_user(context.session_id, context.actor):
        raise TableError("Table not found.")
    return os.path.join(WORKSPACE_DIR, f"session_{context.session_id}")


def _describe_table(context: ToolContext, arguments: dict) -> dict:
    folder, name = _session_folder(context), arguments["path"]
    if re.search(r"[\\/:\0]", name):  # a bare name cannot leave the folder
        raise TableError("There is no table file with that name in this conversation.")
    path = os.path.join(folder, name)
    table = load_table(path, owner=context.actor)
    if os.path.dirname(table.database) != os.path.realpath(folder):  # a link to another session of the same user
        raise TableError("There is no table file with that name in this conversation.")
    columns, left = [], MAX_RESULT_CHARS
    for column in table.columns:
        left -= sum(map(len, column.values()))
        if left < 0:
            break
        columns.append(column)
    sample = query(table.database, f'SELECT * FROM "{table.name}" LIMIT 3')
    return {"table": table.name, "row_count": table.rows, "columns": columns, "sample": sample["rows"],
            "truncated": sample["truncated"] or len(columns) < len(table.columns)}


def _query_table(context: ToolContext, arguments: dict) -> dict:
    database = os.path.join(_session_folder(context), _DATABASE)
    if not os.path.isfile(database):
        raise TableError("Table not found. Call describe_table with the file name first.")
    try:
        _refresh(database, context.actor)
    except sqlite3.Error:
        raise TableError("The table could not be read.") from None
    return query(database, arguments["sql"], arguments.get("parameters", ()))


DESCRIBE_TABLE = ToolSpec(
    name="describe_table",
    description="Load a CSV file from this conversation and show its table name, columns, types and first rows. "
                "Call this before query_table.",
    parameters={
        "type": "object",
        "properties": {
            "path": {"type": "string", "minLength": 1, "maxLength": 255,
                     "description": "File name, for example sales.csv"},
        },
        "required": ["path"],
        "additionalProperties": False,
    },
    capabilities=frozenset({Capability.READ}),
    handler=_describe_table,
)

QUERY_TABLE = ToolSpec(
    name="query_table",
    description="Run one read-only SQLite SELECT on the tables that describe_table has loaded. "
                f"Returns at most {MAX_RESULT_ROWS} rows, so let SQL do the counting and adding up.",
    parameters={
        "type": "object",
        "properties": {
            "sql": {"type": "string", "minLength": 1, "maxLength": MAX_SQL},
            "parameters": {"type": "array", "maxItems": 50, "description": "Values for the ? marks in sql",
                           "items": {"type": ["string", "number", "boolean", "null"], "maxLength": 1000}},
        },
        "required": ["sql"],
        "additionalProperties": False,
    },
    capabilities=frozenset({Capability.READ}),
    handler=_query_table,
)
