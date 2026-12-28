"""
Cut a document into passages that follow its structure.

A passage never crosses a section border, never cuts a word, and carries the title of its section
and the page it starts on. The words of the document are not changed, only page furniture is dropped.
Passages do not overlap: they end where a sentence ends, and repeating text did not find more answers.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass

SIZE = 1000  # characters; ordinary text of this length fits the 256 tokens the embedding model reads
PAGE_BREAK = "\f"  # what the PDF reader puts between two pages

_MARKDOWN = re.compile(r"#{1,6}\s+(\S.*?)[\s#]*$")
_UNDERLINE = re.compile(r"([=\-~^\"*+#])\1{2,}\s*$")
# "2.1 Tenets of Zero Trust", "1. Framing Risk", "Appendix A: Glossary", "Table A-1: Hard Copy Storage"
_NUMBERED = re.compile(r"(?:\d{1,2}(?:\.\d{1,2}){1,4}\.?|\d{1,2}\."
                       r"|(?:Appendix|Chapter|Section|Table)\s+[A-Z0-9][\w.-]*)[:.\s]\s*[^\W\d_a-z]")
_FENCE = re.compile(r"\s*```")  # not ~~~, which also underlines titles
_SENTENCE_END = re.compile(r"[.!?:;][\"')\]”’]*\s")


@dataclass(frozen=True)
class Chunk:
    text: str
    section: str = ""
    page: int | None = None  # 1 is the first page; None when the format has no pages


def split_document(text: str, size: int = SIZE) -> list[Chunk]:
    """Passages of at most `size` characters plus the title. Pages are counted only if the text holds page breaks."""
    pages = _without_page_furniture(text.replace("\r\n", "\n").replace("\r", "\n").split(PAGE_BREAK))
    pages = [re.sub(r"\n(?:[ \t]*\n)+", "\n\n", page) for page in pages]
    body = "\n".join(pages)
    page_starts, position = [], 0
    for page in pages:
        page_starts.append(position)
        position += len(page) + 1

    chunks = []
    for title, start, end in _sections(body):
        for left, right in _windows(body, start, end, size):
            page = bisect_right(page_starts, left) if len(pages) > 1 else None
            passage = body[left:right]
            # Later passages of a long section repeat its title, so that each one says what it is about.
            chunks.append(Chunk(passage if title in passage[:200] else f"{title}\n{passage}", title, page))
    return chunks


def _without_page_furniture(pages: list[str]) -> list[str]:
    """
    Drop running headers and footers: the same line at the edge of most pages. The first one stays, and lines
    that differ only in a number stay too, because on forms and invoices that number is the content.
    """
    if len(pages) < 4:
        return pages
    split = [page.split("\n") for page in pages]

    def edges(lines: list[str]) -> list[int]:
        filled = [i for i, line in enumerate(lines) if line.strip()]
        return sorted({*filled[:3], *filled[-2:]})

    seen = Counter(line for lines in split for line in {lines[i].strip() for i in edges(lines)})
    kept = set()
    for lines in split:
        for i in reversed(edges(lines)):
            line = lines[i].strip()
            if seen[line] * 2 > len(pages) and line in kept:
                del lines[i]
            kept.add(line)
    return ["\n".join(lines) for lines in split]


def _sections(body: str) -> list[tuple[str, int, int]]:
    """(title, start, end) of every section. The heading line stays in its own section."""
    lines = body.split("\n")
    found, position, text_starts, fenced = [("", 0)], 0, 0, False
    for i, line in enumerate(lines):
        fenced ^= bool(_FENCE.match(line))
        title = "" if fenced else _heading(line, lines[i + 1] if i + 1 < len(lines) else "",
                                           lines[i - 1] if i else "")
        if title and not body[text_starts:position].strip():
            found[-1] = (title, found[-1][1])  # "2 Basics" directly above "2.1 Tenets": one passage, not a bare title
        elif title:
            found.append((title, position))
        if title:
            text_starts = position + len(line) + 1
        position += len(line) + 1
    ends = [start for _, start in found[1:]] + [len(body)]
    return [(title, start, end) for (title, start), end in zip(found, ends)]


def _heading(line: str, below: str, above: str) -> str:
    stripped = line.strip()
    if not stripped or len(stripped) > 100 or stripped.startswith("|"):
        return ""
    if match := _MARKDOWN.match(line):
        return match[1]
    if line[0] != " " and _UNDERLINE.match(below) and len(below.strip()) >= len(stripped) and not above.strip():
        return stripped
    if len(stripped) > 80 or not _NUMBERED.match(stripped) or stripped[-1] in ".,;:":
        return ""
    if "..." in stripped or re.search(r"\s\d{1,3}$", stripped):
        return ""  # a line of the table of contents
    if re.match(r"\d+\.\s", stripped) and any(word[0].islower() for word in stripped.split() if len(word) > 4):
        return ""  # "1. Framing Risk" is a title, "1. Remove the old disk" is a list item
    return stripped


def _windows(body: str, start: int, end: int, size: int):
    """Cut body[start:end] into pieces of at most `size` characters, each at the best border in its second half."""
    while True:
        while start < end and body[start].isspace():
            start += 1
        if start >= end:
            return
        cut = end if end - start <= size else _best_cut(body, start + size // 2, start + size)
        yield start, start + len(body[start:cut].rstrip())
        start = cut


def _best_cut(body: str, low: int, high: int) -> int:
    paragraph = body.rfind("\n\n", low, high)
    if paragraph >= 0:
        return paragraph + 2
    in_table = body[body.rfind("\n", 0, high) + 1:].lstrip().startswith("|")
    if not in_table:
        ends = [match.end() for match in _SENTENCE_END.finditer(body, low, high)]
        if ends:
            return ends[-1]
    line = body.rfind("\n", low, high)
    if line >= 0:
        return line + 1
    space = max(body.rfind(" ", low, high), body.rfind("\t", low, high))
    return space + 1 if space >= 0 else high  # one "word" longer than half a window
