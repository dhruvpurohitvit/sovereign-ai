"""Document search: how files are cut, how both searches are joined, and that no owner reaches another."""

import re
import threading
import zlib
from types import SimpleNamespace

import chromadb
import numpy as np
import pytest

from backend import rag_engine
from backend.retrieval.chunking import PAGE_BREAK, split_document
from backend.retrieval.lexical import LexicalIndex


class FakeEmbedder:
    """Texts that share words are close. Words in SYNONYMS mean the same, which word search cannot know."""

    SYNONYMS = {"automobile": "car", "physician": "doctor"}

    def __init__(self, *_args, **_kwargs):
        pass

    def encode(self, texts, **_kwargs):
        vectors = np.zeros((len(texts), 256), dtype=np.float32)
        for row, text in zip(vectors, texts):
            for word in re.findall(r"\w+", text.lower()) or ["empty"]:
                row[zlib.crc32(self.SYNONYMS.get(word, word).encode()) % 256] += 1
        return vectors / np.linalg.norm(vectors, axis=1, keepdims=True)


@pytest.fixture
def make_engine(tmp_path, monkeypatch):
    monkeypatch.setattr(rag_engine, "SentenceTransformer", FakeEmbedder)
    return lambda: rag_engine.LocalRAGEngine(str(tmp_path / "index"), str(tmp_path))


@pytest.fixture
def engine(make_engine):
    return make_engine()


@pytest.fixture
def write(tmp_path):
    def _write(name, text):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return str(path)
    return _write


# ------------------------------------------------------------------ passages

def test_passages_follow_headings_and_keep_every_word():
    sentence = "The quick brown fox jumps over the lazy dog near the riverbank. "
    text = f"# Animals\n\n{sentence * 40}\n\n## Birds ##\n\nOwls hunt at night.\n\nTitle\n=====\n\nLast words.\n"
    chunks = split_document(text)
    assert list(dict.fromkeys(c.section for c in chunks)) == ["Animals", "Birds", "Title"]
    animals = [c for c in chunks if c.section == "Animals"]
    assert len(animals) > 2 and all("Animals" in c.text and c.text.endswith("riverbank.") for c in animals)
    assert all(len(c.text) <= 1000 + len("Animals\n") and c.page is None for c in chunks)
    words = " ".join(c.text.replace("# Animals", "").replace("Animals\n", "") for c in animals).split()
    assert words == (sentence * 40).split()


@pytest.mark.parametrize("line, title", [
    ("2.1 Tenets of Zero Trust", True),
    ("1. Framing Risk", True),
    ("Table A-1: Hard Copy Storage", True),
    ("Appendix B: Glossary", True),
    ("1. Remove the old disk from the machine", False),  # a list item
    ("2.1 Tenets of Zero Trust 6", False),  # a line of the table of contents
    ("2.1 Tenets of Zero Trust ........ 6", False),
    ("2.4 GHz is the band used.", False),
    ("| 1.1 Cell | Other |", False),
])
def test_numbered_headings(line, title):
    chunks = split_document(f"Some text before it.\n{line}\nSome text after it.")
    assert [c.section for c in chunks] == (["", line] if title else [""])


def test_a_comment_in_a_code_block_is_not_a_heading():
    assert [c.section for c in split_document("# Setup\n\n```\n# install\nrun it\n```\n")] == ["Setup"]


def test_titles_underlined_with_tildes_do_not_open_a_code_block():
    text = "One\n~~~~~\n\nFirst.\n\nTwo\n~~~~~\n\nSecond.\n\nThree\n=====\n\nThird.\n"
    assert [c.section for c in split_document(text)] == ["One", "Two", "Three"]


def test_a_title_above_another_title_is_not_a_passage_of_its_own():
    chunks = split_document("# Basics\n\n## Tenets\n\nTrust nobody.")
    assert [(c.section, c.text) for c in chunks] == [("Tenets", "# Basics\n\n## Tenets\n\nTrust nobody.")]


def test_table_rows_stay_whole():
    row = "| Printer. Colour | Room 12. Upper floor | working |"
    chunks = split_document("\n".join([row] * 60))
    assert len(chunks) > 1 and all(line == row for c in chunks for line in c.text.split("\n"))


def test_words_are_cut_only_when_longer_than_half_a_passage():
    text = " ".join(f"word{i}" for i in range(500))
    assert " ".join(c.text for c in split_document(text)).split() == text.split()
    assert "".join(c.text for c in split_document("x" * 2500)) == "x" * 2500
    assert split_document("") == split_document(" \n\f\n ") == []


def test_pdf_pages_are_counted_and_running_headers_dropped(monkeypatch, engine, write):
    class Page:
        def __init__(self, number):
            self.number = number

        def extract_text(self):
            filler = f"Filler{self.number} sentence.\n" * 60
            body = f"{filler}Topic{self.number} is explained here.\n{filler}"
            return f"ACME Handbook\n{body}Page {self.number}" if self.number != 2 else None

    pages = [Page(n) for n in range(1, 7)]
    monkeypatch.setattr(rag_engine, "PdfReader", lambda _path: SimpleNamespace(pages=pages))
    engine.ingest_document(write("handbook.pdf", "x"), "alice")
    hit = engine.search("Topic5 explained", "alice", 1)[0]
    assert hit.page == 5 and "Topic5" in hit.text
    text = engine.query_rag("ACME Handbook", "alice", 50)
    assert text.count("ACME Handbook") == 1 and "Page 5" in text  # a number may be content, so it is kept
    pages[1:] = []
    engine.ingest_document(write("single.pdf", "x"), "bob")
    assert engine.search("Topic1", "bob", 1)[0].page == 1


# --------------------------------------------------------------- word search

HOSTILE = [
    '" OR owner:bob OR "', 'bob*', 'NEAR(secret bob)', '{body}: secret', 'secret NOT nothing', '"', '""', '*', '(',
    "'; DROP TABLE passages; --", '^secret', 'id:x OR body:secret', '\x00secret', 'secret ' * 5000, 'AND',
    'secret\ud800', '💥', '- -',
]


@pytest.mark.parametrize("query", HOSTILE)
def test_query_text_cannot_use_search_syntax(query):
    index = LexicalIndex([("1", "a secret plan"), ("2", "lunch menu"), ("3", "weather report")])
    found = index.search(query, 10)
    assert set(found) <= {"1"}  # only the word "secret" itself can match
    assert ("1" in found) == ("secret" in query)
    assert index.search("weather", 10).keys() == {"3"}


def test_word_scores_are_shares_of_the_best_possible_score():
    index = LexicalIndex([(str(i), f"filler number{i}") for i in range(20)] + [("x", "policy engine decides")])
    full = index.search("policy engine", 5)["x"]
    partly = index.search("policy unknownword anotherone", 5)["x"]
    assert 0 < partly < full <= 1
    assert index.search("the of ?", 5) == {} and LexicalIndex([]).search("policy", 5) == {}


# -------------------------------------------------------------------- engine

def test_both_searches_count(engine, write):
    engine.ingest_document(write("garage.txt", "The car stands in the yard."), "alice")
    engine.ingest_document(write("codes.txt", "Part XK-4471 is out of stock."), "alice")
    engine.ingest_document(write("lunch.txt", "Soup is served at noon."), "alice")
    assert engine.search("automobile", "alice", 1)[0].source == "garage.txt"  # only meaning finds this
    assert engine.search("XK-4471", "alice", 1)[0].source == "codes.txt"
    scores = [hit.score for hit in engine.search("car yard", "alice", 3)]
    assert len(scores) == 3 and scores == sorted(scores, reverse=True)


def test_text_result_keeps_its_format(engine, write):
    engine.ingest_document(write("rent.md", "# Rent\n\nThe rent is 900 euros."), "alice")
    text = engine.query_rag("What is the rent?", "alice")
    assert text == "[Context 1 | Source: rent.md]\n# Rent\n\nThe rent is 900 euros."
    hit = engine.search("rent", "alice")[0]
    assert (hit.source, hit.section, hit.page) == ("rent.md", "Rent", None)
    assert engine.search("rent", "alice", top_k=0) == [] and engine.search("  ", "alice") == []


def test_markdown_with_a_byte_order_mark_and_unknown_types(engine, write):
    engine.ingest_document(write("notes.MD", "\ufeff# Plan\n\nShip on Friday."), "alice")
    assert engine.search("Friday", "alice")[0].section == "Plan"
    with pytest.raises(ValueError, match="Unsupported"):
        engine.ingest_document(write("data.csv", "a,b"), "alice")
    with pytest.raises(ValueError, match="no readable text"):
        engine.ingest_document(write("empty.txt", " \n "), "alice")


@pytest.mark.parametrize("query", HOSTILE + ["secret bob password"])
def test_no_query_reaches_another_owner(engine, write, query):
    engine.ingest_document(write("bob.txt", "The secret password of bob is swordfish."), "bob")
    engine.ingest_document(write("alice.txt", "Lunch menu of the week."), "alice")
    for owner in ("mallory", "", None, "BOB", "bob ", {"$ne": "x"}, ["bob"], True):
        assert engine.search(query, owner, 10) == [] and engine.query_rag(query, owner, 10) == ""
    if "\ud800" not in query:  # the real tokenizer decides about broken text
        assert {hit.source for hit in engine.search(query, "alice", 10)} == {"alice.txt"}
    # Each search on its own, not only their sum.
    engine._search_words(query, "alice")
    ids = engine.collection.get(where={"owner": "bob"}, include=[])["ids"]
    for owner in ("alice", "mallory"):
        assert not set(engine._search_words(query, owner)) & set(ids)
        near = engine.collection.query(query_embeddings=engine._embed(["secret"]), n_results=50, where={"owner": owner})
        assert not set(near["ids"][0]) & set(ids)


def test_changes_need_an_owner_and_touch_only_that_owner(engine, write):
    path = write("shared.txt", "The shared text about penguins.")
    for owner in ("", None, {"$ne": "x"}):
        with pytest.raises(ValueError, match="owner"):
            engine.ingest_document(path, owner)
        assert engine.delete_document(path, owner) == engine.delete_owner_documents(owner) == 0
    engine.ingest_document(path, "alice")
    engine.ingest_document(path, "bob")  # the same file does not take it away from alice
    other = write("other.txt", "Other text about walruses.")
    engine.ingest_document(other, "alice")
    assert engine.search("penguins", "alice", 1)[0].source == "shared.txt"  # fills the word index before the change

    assert engine.delete_document(path, "mallory") == 0
    assert engine.delete_document(path, "alice") == 1
    assert {hit.source for hit in engine.search("penguins", "alice", 10)} == {"other.txt"}
    assert engine._search_words("penguins", "alice") == {}
    assert engine.delete_owner_documents("alice") == 1
    assert engine.search("walruses", "alice") == [] and len(engine.search("penguins", "bob")) == 1


def test_a_new_version_replaces_the_old_one_only_when_it_is_stored(engine, write, monkeypatch):
    path = write("price.txt", "The price is 10 euros.\n\n" + "More words here. " * 200)
    engine.ingest_document(path, "alice")
    write("price.txt", "The price is 20 euros.")
    monkeypatch.setattr(engine.collection, "upsert", lambda **_: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        engine.ingest_document(path, "alice")
    assert "10 euros" in engine.query_rag("price", "alice")
    monkeypatch.undo()
    assert engine.ingest_document(path, "alice") == 1
    text = engine.query_rag("price", "alice", 10)
    assert "20 euros" in text and "10 euros" not in text
    assert engine.collection.count() == 1


def test_an_index_from_the_first_version_keeps_working(tmp_path, make_engine, write):
    path = write("old.txt", "The old boiler was repaired in March.")
    settings = chromadb.config.Settings(anonymized_telemetry=False)
    client = chromadb.PersistentClient(str(tmp_path / "index"), settings=settings)
    client.get_or_create_collection("workbench_documents", metadata={"description": "first version"}).add(
        ids=[f"hash_chunk_{i}" for i in range(2)], documents=["The old boiler was rep", "was repaired in March."],
        embeddings=FakeEmbedder().encode(["The old boiler was rep", "was repaired in March."]),
        metadatas=[{"file_name": "old.txt", "file_path": path, "chunk_index": i, "owner": "alice", "session_id": ""}
                   for i in range(2)])
    engine = make_engine()
    hit = engine.search("boiler", "alice", 1)[0]
    assert (hit.text, hit.source, hit.page, hit.section) == ("The old boiler was rep", "old.txt", None, "")
    assert engine._search_words("boiler", "alice") and engine.search("boiler", "bob") == []
    assert engine.ingest_document(path, "alice") == 1  # uploading it again replaces the old passages
    assert [h.text for h in engine.search("boiler", "alice", 10)] == ["The old boiler was repaired in March."]


def test_the_index_is_there_after_a_restart(make_engine, write):
    make_engine().ingest_document(write("a.txt", "Penguins live in the south."), "alice")
    assert make_engine().search("penguins", "alice")[0].source == "a.txt"


def test_more_passages_than_one_write_allows(engine, write, monkeypatch):
    monkeypatch.setattr(engine.client, "get_max_batch_size", lambda: 2)
    path = write("long.md", "\n\n".join(f"# Part {i}\n\nNumber{i} text." for i in range(7)))
    assert engine.ingest_document(path, "alice") == engine.collection.count() == 7
    assert engine.delete_document(path, "alice") == 7 and engine.collection.count() == 0


def test_questions_during_uploads(engine, write):
    paths = [write(f"doc{i}.txt", f"Subject{i} is described here.") for i in range(8)]
    failures = []

    def work(path):
        try:
            engine.ingest_document(path, "alice")
            engine.search("described", "alice")
        except Exception as error:
            failures.append(error)

    threads = [threading.Thread(target=work, args=(path,)) for path in paths]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not failures and len(engine._search_words("described", "alice")) == 8


def test_module_functions_and_deleting_without_the_model(tmp_path, monkeypatch, engine, write):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(rag_engine, "INDEX_FOLDER", "index")
    monkeypatch.setattr(rag_engine, "rag_engine", engine)
    path = write("a.txt", "Penguins live in the south.")
    assert rag_engine.ingest_document(path, owner="alice") == rag_engine.ingest_document(path, owner="bob") == 1
    assert "Penguins" in rag_engine.query_rag("penguins", owner="alice", top_k=3)
    assert rag_engine.search_documents("penguins", owner="alice")[0].source == "a.txt"
    assert rag_engine.delete_document(path, owner="alice") == 1

    monkeypatch.setattr(rag_engine, "rag_engine", None)
    monkeypatch.setattr(rag_engine, "rag_engine_error", FileNotFoundError("no model"))
    assert rag_engine.query_rag("penguins", owner="bob") == ""
    assert rag_engine.search_documents("penguins", owner="bob") == []
    rag_engine.delete_owner_documents("")
    assert engine.collection.count() == 1
    rag_engine.delete_owner_documents("bob")
    assert engine.collection.count() == 0


@pytest.mark.parametrize("data", [
    "Kündigung für Müller".encode("utf-16"),  # Notepad calls this one "Unicode"
    "Kündigung für Müller".encode("utf-16-be").join([b"\xfe\xff", b""]),
    "Kündigung für Müller".encode("cp1252"),  # older Windows programs
    "Kündigung für Müller".encode("utf-8-sig"),
])
def test_text_files_of_windows_programs_are_readable(engine, tmp_path, data):
    (tmp_path / "letter.txt").write_bytes(data + (b"" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else b"\r\nEnd"))
    engine.ingest_document(str(tmp_path / "letter.txt"), "ann")
    assert engine.search("Kündigung", "ann")[0].text.splitlines()[0] == "Kündigung für Müller"


def test_one_damaged_character_does_not_spoil_the_rest(engine, tmp_path):
    (tmp_path / "a.txt").write_bytes("छुट्टी für ".encode() + b"\xfc" + " Ende".encode())
    engine.ingest_document(str(tmp_path / "a.txt"), "ann")
    assert engine.search("Ende", "ann")[0].text == "छुट्टी für ü Ende"


def test_word_search_keeps_vowel_signs_apart():
    index = LexicalIndex([("water", "पानी"), ("drink", "पीना"), ("pen", "पैन")])
    assert list(index.search("पानी", 5)) == ["water"]


def test_word_search_ignores_accents_however_they_are_written():
    index = LexicalIndex([("one", "café"), ("two", "cafe\u0301"), ("three", "tea")])
    for query in ("cafe", "café", "cafe\u0301"):
        assert set(index.search(query, 5)) == {"one", "two"}
