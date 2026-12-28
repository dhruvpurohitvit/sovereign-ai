"""The evaluation sets are sound and the scoring is right. No GPU or models needed."""

import re

import pytest

from backend.rag_engine import LocalRAGEngine
from backend.retrieval.chunking import split_document
from evals import metrics

GOLDEN = metrics.load_golden()
ANSWERABLE = [item for item in GOLDEN if item["source"]]
TOOLS = metrics.load_tool_tasks()


@pytest.fixture(scope="module")
def chunks():
    engine = LocalRAGEngine.__new__(LocalRAGEngine)  # its text reader and splitter need no model
    return {name: [part.text for part in split_document(engine._extract_text(str(metrics.HERE / "corpus" / name)))]
            for name in {item["source"] for item in ANSWERABLE}}


def test_every_golden_question_can_be_scored(chunks):
    assert len(ANSWERABLE) == 40 and len(GOLDEN) == 50 and len({item["id"] for item in GOLDEN}) == 50
    for item in ANSWERABLE:
        passages = [(item["source"], text) for text in chunks[item["source"]]]
        found = set().union(*metrics.evidence_hits(item, passages))
        assert found == set(range(len(item["evidence"]))), f"{item['id']}: evidence is not in the document"
        assert metrics.has_facts(item, item["reference"]), item["id"]
        assert not metrics.has_facts(item, item["wrong"]) or item["id"] in KEYWORDS_CANNOT_TELL, item["id"]


# Here the wrong answer uses the same words in another order, so only the judge can tell them apart.
KEYWORDS_CANNOT_TELL = {"zt-06"}


def test_ranking_scores():
    item = {"source": "a", "evidence": ["one", "two"]}
    perfect = metrics.ranking_scores(item, [("a", "One"), ("a", "two")])
    assert perfect["recall@1"] == 0.5 and perfect["recall@3"] == perfect["mrr"] == perfect["ndcg@10"] == 1
    late = metrics.ranking_scores(item, [("b", "one"), ("a", "one"), ("a", "one")])
    assert late["mrr"] == 0.5 and late["recall@10"] == 0.5 and 0 < late["ndcg@10"] < 0.5
    assert metrics.ranking_scores(item, [])["ndcg@10"] == 0
    either = {"source": "a", "evidence": [["one", "uno"]]}
    assert metrics.ranking_scores(either, [("a", "UNO")])["recall@1"] == 1


@pytest.mark.parametrize("answer, refused", [
    ("The provided documents do not mention a licence fee.", True),
    ("There is no information about this in the context.", True),
    ("The document doesn't specify a maximum length.", True),
    ("The fee is 500 dollars a year.", False),
    ("The implicit trust zone is the boarding area.", False),
])
def test_refusals(answer, refused):
    assert metrics.is_refusal(answer) is refused


def test_percentile_is_a_measured_value():
    assert metrics.percentile([4, 1, 3, 2], 50) == 2 and metrics.percentile(range(1, 101), 95) == 95
    assert metrics.percentile([], 50) is None


def test_tool_tasks_are_consistent():
    schemas = {tool["name"]: tool["parameters"] for tool in TOOLS["tools"]}
    assert len(TOOLS["tasks"]) == 30
    for task in TOOLS["tasks"]:
        if task["tool"]:
            assert set(task["args"]) == set(schemas[task["tool"]]["required"]), task["id"]
            for rule in task["args"].values():
                assert "rows" not in rule or metrics._rows(TOOLS["database"], rule["rows"]), task["id"]


def score(task_id, *calls):
    task = next(task for task in TOOLS["tasks"] if task["id"] == task_id)
    return metrics.score_tool_calls(task, [{"name": n, "arguments": a} for n, a in calls], TOOLS["database"])["correct"]


def test_tool_call_scoring():
    assert score("list-2", ("list_files", {"folder": "./projects/alpha/"}))
    assert not score("list-2", ("list_files", {"folder": "projects/beta"}))
    assert not score("list-2", ("list_files", {"folder": "projects/alpha", "extra": "x"}))
    assert not score("list-2") and score("none-1") and not score("none-1", ("list_files", {"folder": "."}))
    assert score("sql-3", ("query_database", {"sql": "SELECT id, name FROM employees WHERE department = 'Legal'"}))
    assert not score("sql-3", ("query_database", {"sql": "SELECT name FROM employees"}))


def test_model_sql_can_only_read():
    for sql in ("DROP TABLE employees", "DELETE FROM employees", "ATTACH 'x.db' AS x", "PRAGMA user_version=1",
                "SELECT 1; SELECT 2"):
        assert metrics._rows(TOOLS["database"], sql) is None, sql


def test_corpus_files_match_their_recorded_checksums():
    import hashlib

    recorded = dict(re.findall(r"\| `([^`]+)` .*`([0-9a-f]{64})`", (metrics.HERE / "corpus" / "SOURCES.md").read_text("utf-8")))
    files = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (metrics.HERE / "corpus").iterdir() if p.suffix != ".md"}
    assert files == recorded
