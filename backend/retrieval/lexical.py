"""
Word search (BM25) over the passages of one user.

The index lives in memory and is filled from the vector store, which stays the only copy on disk: there is
nothing to migrate, nothing that can disagree with it, and no deleted text left behind in a second file.
"""

from __future__ import annotations

import math
import re
import sqlite3
import unicodedata
from typing import Iterable

MAX_TERMS = 64  # a pasted page is not a better query than its first words
_K1 = 1.2  # fixed inside SQLite's bm25()


class LexicalIndex:
    """Holds the passages of a single owner, so neither a result nor a word count can come from another user."""

    def __init__(self, passages: Iterable[tuple[str, str]]):
        self._db = sqlite3.connect(":memory:", check_same_thread=False)  # the caller holds a lock
        # M*: vowel signs belong to the word. Without them, Hindi words fall apart into single letters.
        self._db.execute("CREATE VIRTUAL TABLE passages USING fts5(id UNINDEXED, body, "
                         "tokenize=\"porter unicode61 categories 'L* N* Co M*'\")")
        self._db.executemany("INSERT INTO passages (id, body) VALUES (?, ?)",
                             ((name, unicodedata.normalize("NFC", body)) for name, body in passages))
        self._size = self._db.execute("SELECT count(*) FROM passages").fetchone()[0]

    def search(self, query: str, limit: int) -> dict[str, float]:
        """
        The best passages with the share, 0 to 1, of the highest BM25 score this query could reach.

        Words that occur nowhere count in that highest score. A question that shares only a few common
        words with the documents therefore gets small shares, and the search by meaning decides.
        """
        # Only letters, their marks, digits and _ get through, each word in quotes: no FTS5 operator can be written.
        plain = "".join(char if re.match(r"\w", char) or unicodedata.category(char)[0] == "M" else " "
                        for char in unicodedata.normalize("NFC", query.lower()))
        terms = [f'"{word}"' for word in dict.fromkeys(plain.split())][:MAX_TERMS]
        if not terms or not self._size:
            return {}
        highest = 0.0
        for term in terms:
            found = self._db.execute("SELECT count(*) FROM passages WHERE passages MATCH ?", (term,)).fetchone()[0]
            # The word weight of SQLite's bm25(), with its lower limit.
            highest += (_K1 + 1) * max(math.log((self._size - found + 0.5) / (found + 0.5)), 1e-6)
        rows = self._db.execute(
            "SELECT id, bm25(passages) AS score FROM passages WHERE passages MATCH ? ORDER BY score, rowid LIMIT ?",
            (" OR ".join(terms), limit),
        )
        return {passage_id: -score / highest for passage_id, score in rows}
