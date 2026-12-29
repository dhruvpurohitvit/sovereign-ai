"""
Document search on this computer: ChromaDB for meaning, SQLite FTS5 for words, both limited to one owner.

Everything is read from local disk. Each function takes the owner and does nothing without one.
"""

from __future__ import annotations

import codecs
import hashlib
import os
import threading
from dataclasses import dataclass

import chromadb
import numpy as np
from chromadb.config import Settings
from pypdf import PdfReader
from sentence_transformers import SentenceTransformer

from backend.retrieval.chunking import PAGE_BREAK, split_document
from backend.retrieval.lexical import LexicalIndex

INDEX_FOLDER = "chroma_db"
COLLECTION = "workbench_documents"  # the name existing indexes already use
CANDIDATES = 50  # taken from each search before both scores are added


@dataclass(frozen=True)
class SearchHit:
    text: str
    source: str  # the file name
    page: int | None  # where the passage starts; None for text files and for passages of an older index
    section: str
    score: float  # similarity of meaning (-1 to 1) plus word score (0 to 1); only good for ordering


def _is_owner(owner) -> bool:
    # Chroma also accepts filters such as {"$ne": "x"}, so anything but plain text is refused.
    return isinstance(owner, str) and bool(owner)


def _one_document(owner: str, path: str) -> dict:
    return {"$and": [{"owner": owner}, {"file_path": path}]}


def decode_text(data: bytes) -> str:
    """UTF-8, or what Windows programs write: UTF-16 with its mark at the start, or single bytes of cp1252."""
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", "ignore")
    return data.decode("utf-8-sig", "sovereign.cp1252")


codecs.register_error("sovereign.cp1252", lambda error: (
    error.object[error.start:error.end].decode("cp1252", "ignore"), error.end))


def _search_text(file_name: str, text: str) -> str:
    """What both searches see. People name the document in their question, so its name belongs to each passage."""
    return f"{os.path.splitext(file_name)[0]}\n{text}"


def _open_store(folder: str):
    # Chroma reports usage to its makers unless told not to.
    client = chromadb.PersistentClient(path=folder, settings=Settings(anonymized_telemetry=False))
    return client, client.get_or_create_collection(COLLECTION)


class LocalRAGEngine:
    def __init__(self, persist_directory: str = INDEX_FOLDER, embedding_model: str = "models/all-MiniLM-L6-v2"):
        model_path = os.path.abspath(embedding_model)
        if not os.path.isdir(model_path):
            raise FileNotFoundError(f"The embedding model is missing. Copy it to {model_path}")
        self.persist_directory = os.path.abspath(persist_directory)
        os.makedirs(self.persist_directory, exist_ok=True)
        self.client, self.collection = _open_store(self.persist_directory)
        self.embedding_model = SentenceTransformer(model_path, local_files_only=True)
        self._lexical: dict[str, LexicalIndex] = {}
        # Held while the store changes and while a word index is read or filled, so none is filled from old data.
        self._lock = threading.RLock()

    # ------------------------------------------------------------ reading files

    def _extract_text(self, file_path: str) -> str:
        """The text of a file. Pages of a PDF are separated by PAGE_BREAK."""
        extension = os.path.splitext(file_path)[1].lower()
        if extension in (".txt", ".md"):
            with open(file_path, "rb") as file:
                return "\n".join(decode_text(file.read()).splitlines()).replace(PAGE_BREAK, "\n")
        if extension == ".pdf":
            pages = [(page.extract_text() or "").replace(PAGE_BREAK, "\n") for page in PdfReader(file_path).pages]
            # Broken fonts can give half characters, which no database can store.
            return PAGE_BREAK.join(pages).encode("utf-8", "ignore").decode("utf-8")
        raise ValueError(f"Unsupported document type: {extension}")

    def _embed(self, texts: list[str]) -> np.ndarray:
        return np.asarray(self.embedding_model.encode(texts, convert_to_numpy=True, show_progress_bar=False))

    # ---------------------------------------------------------------- changing

    def ingest_document(self, file_path: str, owner: str, session_id: str | None = None) -> int:
        """Index a document for its owner, in place of an earlier version of it. Returns the number of passages."""
        if not _is_owner(owner):
            raise ValueError("owner is required: documents must belong to a user")
        path = os.path.abspath(file_path)
        if not os.path.isfile(path):
            raise FileNotFoundError(f"File not found: {path}")
        chunks = split_document(self._extract_text(path))
        if not chunks:
            raise ValueError("Document contains no readable text")

        name = os.path.basename(path)
        embeddings = self._embed([_search_text(name, chunk.text) for chunk in chunks])
        # The owner is part of the id, so two users with the same path cannot replace each other's passages.
        ids = [hashlib.sha256("\0".join((owner, path, str(i), chunk.text)).encode()).hexdigest()
               for i, chunk in enumerate(chunks)]
        first_page = int(path.lower().endswith(".pdf"))  # a PDF of one page has no page breaks; 0 means no pages
        metadatas = [{"file_name": name, "file_path": path, "chunk_index": i, "owner": owner,
                      "session_id": session_id or "", "section": chunk.section, "page": chunk.page or first_page}
                     for i, chunk in enumerate(chunks)]
        with self._lock:
            # New passages first: if this fails, the earlier version is still there.
            step = self.client.get_max_batch_size()
            for i in range(0, len(ids), step):
                part = slice(i, i + step)
                self.collection.upsert(ids=ids[part], documents=[chunk.text for chunk in chunks[part]],
                                       embeddings=embeddings[part], metadatas=metadatas[part])
            self._delete(owner, _one_document(owner, path), keep=set(ids))
        return len(chunks)

    def delete_document(self, file_path: str, owner: str) -> int:
        """Remove one document of this owner. Returns the number of passages removed."""
        if not _is_owner(owner) or not file_path:
            return 0
        return self._delete(owner, _one_document(owner, os.path.abspath(file_path)))

    def delete_owner_documents(self, owner: str) -> int:
        return self._delete(owner, {"owner": owner}) if _is_owner(owner) else 0

    def _delete(self, owner: str, where: dict, keep: set[str] = frozenset()) -> int:
        with self._lock:
            try:
                old = [i for i in self.collection.get(where=where, include=[])["ids"] if i not in keep]
                step = self.client.get_max_batch_size()
                for i in range(0, len(old), step):
                    self.collection.delete(ids=old[i:i + step])
            finally:
                self._lexical.pop(owner, None)  # filled again from the store by the next question
        return len(old)

    # --------------------------------------------------------------- searching

    def _search_words(self, query_text: str, owner: str) -> dict[str, float]:
        with self._lock:
            index = self._lexical.get(owner)
            if index is None:
                rows = self.collection.get(where={"owner": owner}, include=["documents", "metadatas"])
                index = self._lexical[owner] = LexicalIndex(
                    (i, _search_text(meta.get("file_name", ""), text))
                    for i, text, meta in zip(rows["ids"], rows["documents"], rows["metadatas"]))
            return index.search(query_text, CANDIDATES)

    def search(self, query_text: str, owner: str, top_k: int = 3) -> list[SearchHit]:
        """The best passages of this owner's documents, best first."""
        if not _is_owner(owner) or not query_text.strip() or top_k < 1:
            return []
        mine = {"owner": owner}
        # Most chats have no documents behind them: skip the embedding work.
        if not self.collection.get(where=mine, limit=1, include=[])["ids"]:
            return []

        question = self._embed([query_text])[0]
        near = self.collection.query(query_embeddings=[question], n_results=max(CANDIDATES, top_k), where=mine,
                                     include=[])
        words = self._search_words(query_text, owner)
        rows = self.collection.get(ids=list({*near["ids"][0], *words}), where=mine,
                                   include=["documents", "metadatas", "embeddings"])
        if not rows["ids"]:
            return []
        vectors = np.asarray(rows["embeddings"])
        lengths = np.linalg.norm(vectors, axis=1) * np.linalg.norm(question)
        meaning = vectors @ question / np.maximum(lengths, 1e-12)
        hits = [SearchHit(text=text, source=meta.get("file_name", "Unknown"), page=meta.get("page") or None,
                          section=meta.get("section", ""), score=float(similar) + words.get(i, 0.0))
                for i, text, meta, similar in zip(rows["ids"], rows["documents"], rows["metadatas"], meaning)]
        return sorted(hits, key=lambda hit: (-hit.score, hit.source, hit.text))[:top_k]

    def query_rag(self, query_text: str, owner: str, top_k: int = 3) -> str:
        """The same passages as text for the model."""
        return "\n\n".join(f"[Context {number} | Source: {hit.source}]\n{hit.text}"
                           for number, hit in enumerate(self.search(query_text, owner, top_k), 1))


# ------------------------------------------------------------- shared engine

rag_engine: LocalRAGEngine | None = None
rag_engine_error: Exception | None = None
_engine_lock = threading.Lock()


def get_rag_engine() -> LocalRAGEngine:
    """Loaded on first use. A failure is remembered: loading is slow and would fail again for every question."""
    global rag_engine, rag_engine_error
    with _engine_lock:
        if rag_engine is None:
            if rag_engine_error is not None:
                raise rag_engine_error
            try:
                rag_engine = LocalRAGEngine()
            except Exception as error:
                rag_engine_error = error
                raise
        return rag_engine


def ingest_document(file_path: str, owner: str, session_id: str | None = None) -> int:
    return get_rag_engine().ingest_document(file_path, owner, session_id)


def search_documents(query_text: str, owner: str, top_k: int = 3) -> list[SearchHit]:
    try:
        engine = get_rag_engine()
    except FileNotFoundError:  # no embedding model: chats go on without documents
        return []
    return engine.search(query_text, owner, top_k)


def query_rag(query_text: str, owner: str, top_k: int = 3) -> str:
    try:
        engine = get_rag_engine()
    except FileNotFoundError:
        return ""
    return engine.query_rag(query_text, owner, top_k)


def owner_texts(owner: str) -> list[str]:
    """The whole text of each document of this owner, passages joined again. Raises when it cannot be read."""
    if not _is_owner(owner):
        raise ValueError("owner is required")
    try:
        collection = get_rag_engine().collection
    except FileNotFoundError:  # no embedding model: nothing can be searched, but the text may be there
        if not os.path.isdir(INDEX_FOLDER):
            return []
        collection = _open_store(os.path.abspath(INDEX_FOLDER))[1]
    rows = collection.get(where={"owner": owner}, include=["documents", "metadatas"])
    documents: dict[str, list[tuple[int, str]]] = {}
    for text, meta in zip(rows["documents"], rows["metadatas"]):
        documents.setdefault(meta.get("file_path", ""), []).append((meta.get("chunk_index", 0), text))
    return ["\n".join(text for _, text in sorted(passages)) for passages in documents.values()]


def delete_document(file_path: str, owner: str) -> int:
    """Remove one document of this owner from the index. The file itself is not touched."""
    return get_rag_engine().delete_document(file_path, owner)


def delete_owner_documents(owner: str) -> None:
    """Remove everything indexed for one user (account deletion)."""
    if not _is_owner(owner):
        return
    try:
        get_rag_engine().delete_owner_documents(owner)
    except FileNotFoundError:
        # Without the embedding model nothing can be searched, but the text is still on disk and must go.
        if os.path.isdir(INDEX_FOLDER):
            _open_store(os.path.abspath(INDEX_FOLDER))[1].delete(where={"owner": owner})
