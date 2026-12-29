"""Scoring for the evaluation sets. Pure functions: no model, no GPU, no network."""

from __future__ import annotations

import json
import math
import posixpath
import re
import sqlite3
from pathlib import Path

HERE = Path(__file__).resolve().parent

# A reply counts as a refusal when it says the documents do not hold the answer.
REFUSAL = re.compile(
    r"\b(?:does|do|did|is|are|was|were|has|have|could|can)(?: not|n[’']t) (?:\w+ ){0,3}?"
    r"(?:mention|specif|provid|contain|includ|state|say|give|list|find|found|address|cover|rank|name|set|require|"
    r"report|indicat|discuss|available|define|prescribe|impose|offer|detail|establish|present|disclos|determin|answer)"
    r"|\bcannot (?:find|answer|determine|provide)"
    r"|\bno (?:\w+ ){0,3}?(?:information|mention|data|details|answer|figure|fee|fine|cost|limit|date|certification)\b"
    r"|\bnot (?:\w+ )?(?:mentioned|specified|provided|stated|available|included|found|covered|addressed|reported)\b"
    r"|\bthere (?:is|are) no\b",
    re.I,
)


def load_golden() -> list[dict]:
    return [json.loads(line) for line in (HERE / "golden.jsonl").read_text(encoding="utf-8").splitlines() if line]


def load_tool_tasks() -> dict:
    return json.loads((HERE / "tool_tasks.json").read_text(encoding="utf-8"))


def normalise(text: str) -> str:
    return re.sub(r"\s+", " ", text).lower()


def evidence_hits(item: dict, passages: list[tuple[str, str]]) -> list[set[int]]:
    """
    For each ranked (source, text) passage, which of the item's evidence it contains.
    Evidence is a quote, or a list of quotes when several passages answer the question equally well.
    """
    wanted = [[normalise(q) for q in ([e] if isinstance(e, str) else e)] for e in item["evidence"]]
    return [
        {i for i, quotes in enumerate(wanted)
         if source == item["source"] and any(quote in normalise(text) for quote in quotes)}
        for source, text in passages
    ]


def ranking_scores(item: dict, passages: list[tuple[str, str]], ks=(1, 3, 5, 10)) -> dict:
    """recall@k over evidence quotes, reciprocal rank and nDCG@10. A repeat of a quote earns nothing."""
    total = len(item["evidence"])
    hits = evidence_hits(item, passages)
    scores = {f"recall@{k}": len(set().union(*hits[:k])) / total for k in ks}
    scores["mrr"] = next((1 / rank for rank, hit in enumerate(hits, 1) if hit), 0.0)
    seen: set[int] = set()
    dcg = 0.0
    for rank, hit in enumerate(hits[:10], 1):
        dcg += bool(hit - seen) / math.log2(rank + 1)
        seen |= hit
    # The best order would put one new quote in each of the first places.
    scores["ndcg@10"] = dcg / sum(1 / math.log2(rank + 1) for rank in range(1, total + 1))
    return scores


def is_refusal(answer: str) -> bool:
    return bool(REFUSAL.search(answer or ""))


def has_facts(item: dict, answer: str) -> bool:
    return all(re.search(fact, answer or "", re.I) for fact in item["facts"])


def mean(values) -> float | None:
    values = [float(value) for value in values]
    return round(sum(values) / len(values), 4) if values else None


def percentile(values, q: float) -> float | None:
    """Nearest-rank percentile: always a value that was really measured."""
    ordered = sorted(value for value in values if value is not None)
    return round(ordered[max(0, math.ceil(q / 100 * len(ordered)) - 1)], 3) if ordered else None


# ----------------------------------------------------------------- tool calls

def _select_only(action, *_):
    allowed = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION}
    return sqlite3.SQLITE_OK if action in allowed else sqlite3.SQLITE_DENY


def _rows(database: list[str], sql: str) -> list[tuple] | None:
    connection = sqlite3.connect(":memory:")
    try:
        for statement in database:
            connection.execute(statement)
        connection.set_authorizer(_select_only)  # the model's SQL may read this throwaway table, nothing else
        return connection.execute(sql).fetchmany(1000)
    except (sqlite3.Error, sqlite3.Warning):
        return None
    finally:
        connection.close()


def _same_rows(want: list[tuple] | None, got: list[tuple] | None) -> bool:
    """Same rows in any order; extra columns are allowed because the answer is still there."""
    if want is None or got is None or len(want) != len(got):
        return False
    left = list(got)
    for row in want:
        match = next((other for other in left if set(row) <= set(other)), None)
        if match is None:
            return False
        left.remove(match)
    return True


def _path(value: str) -> str:
    return posixpath.normpath(str(value).replace("\\", "/")).strip("/").lower()


def _argument_ok(rule: dict, value, database: list[str]) -> bool:
    if not isinstance(value, str):
        return False
    if "equals" in rule:
        return value.strip().lower() == rule["equals"].lower()
    if "contains" in rule:
        return all(part.lower() in value.lower() for part in rule["contains"])
    if "path" in rule:
        return _path(value) == _path(rule["path"])
    if "rows" in rule:
        return _same_rows(_rows(database, rule["rows"]), _rows(database, value))
    raise ValueError(f"Unknown rule {rule}")


def score_tool_calls(task: dict, calls: list[dict], database: list[str]) -> dict:
    """calls: [{"name": ..., "arguments": {...}}]. Exactly one correct call is wanted, or none at all."""
    if task["tool"] is None:
        return {"tool_ok": not calls, "correct": not calls}
    tool_ok = len(calls) == 1 and calls[0]["name"] == task["tool"]
    arguments = calls[0].get("arguments") if calls else None
    arguments_ok = tool_ok and isinstance(arguments, dict) and set(arguments) == set(task["args"]) and all(
        _argument_ok(rule, arguments[name], database) for name, rule in task["args"].items()
    )
    return {"tool_ok": tool_ok, "correct": bool(arguments_ok)}
