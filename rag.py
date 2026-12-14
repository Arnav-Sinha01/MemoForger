"""
rag.py: "Ask your notes". Retrieval-augmented answers over an uploaded document.

    passages = passages_from_chunks(DocumentIngestor(chunk_size=150, overlap=30).ingest(path))
    index = NotesIndex(passages, Embedder())          # BM25 + embeddings; Embedder() is optional
    reply = answer_question(index, "What does the Calvin cycle fix?")

Retrieval is hybrid: BM25 catches exact terms (names, codes, numbers) and the embedding model catches paraphrases.
The two rankings are fused with reciprocal rank fusion (RRF), which needs no score calibration between them. If the
embedding model is missing, the index degrades to BM25 instead of failing.

The answer step is constrained by a JSON schema. The model must either cite the numbered passages it used or report
that the notes do not cover the question. An answer that cites nothing valid is treated as "not found": the service
never returns an uncited claim.
"""

from __future__ import annotations

import json
import math
import os
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Literal

import numpy as np
import requests

import vlm_pipeline

EMBED_MODEL = os.environ.get("MEMOFORGE_EMBED_MODEL", "nomic-embed-text")
RRF_K = 60  # the constant from Cormack et al. (2009); damps the influence of any single ranking
CANDIDATES = 30  # how deep each retriever's ranking goes into the fusion
REQUEST_TIMEOUT_S = float(os.environ.get("MEMOFORGE_RAG_TIMEOUT_S", "120"))

SearchMode = Literal["hybrid", "bm25", "dense"]

_TOKEN = re.compile(r"[^\W_]+", re.UNICODE)
STOPWORDS = frozenset(
    "a an and are as at be been by can could did do does for from had has have how i if in into is it its may of on "
    "or should so than that the their them then there these they this to was were what when where which who whom "
    "why will with would".split()
)


def tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if t not in STOPWORDS]


@dataclass
class Passage:
    id: int
    text: str
    source: str = ""
    location: str = ""  # "page 3", "slide 2", "sheet Revenue": where to look in the original file


def _location(meta: dict) -> str:
    if meta.get("page_start") and meta.get("page_end") and meta["page_start"] != meta["page_end"]:
        return f"pages {meta['page_start']}-{meta['page_end']}"
    for key, label in (("page", "page"), ("page_start", "page"), ("slide", "slide"), ("sheet_name", "sheet")):
        if meta.get(key) not in (None, ""):
            return f"{label} {meta[key]}"
    return ""


def passages_from_chunks(chunks) -> list[Passage]:
    """Turn ingestion chunks (any format) into retrievable passages, keeping where each came from."""
    return [
        Passage(id=i, text=c.text, source=os.path.basename(c.source_file), location=_location(c.metadata or {}))
        for i, c in enumerate(chunks)
        if c.text.strip()
    ]


class BM25:
    """Okapi BM25 over pre-tokenised passages. Small corpora (one document) fit comfortably in memory."""

    def __init__(self, docs: list[list[str]], k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.tfs = [Counter(d) for d in docs]
        self.lengths = np.array([len(d) for d in docs], dtype=float)
        self.avg_len = float(self.lengths.mean()) if len(docs) else 0.0
        df = Counter(term for d in docs for term in set(d))
        n = len(docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def scores(self, query: list[str]) -> np.ndarray:
        out = np.zeros(len(self.tfs))
        if not self.avg_len:
            return out
        norm = self.k1 * (1 - self.b + self.b * self.lengths / self.avg_len)
        for term in set(query):
            idf = self.idf.get(term)
            if idf is None:
                continue
            tf = np.array([d.get(term, 0) for d in self.tfs], dtype=float)
            out += idf * tf * (self.k1 + 1) / (tf + norm)
        return out


class EmbeddingUnavailable(RuntimeError):
    pass


class Embedder:
    """Embeddings from Ollama's /api/embed. nomic-embed-text expects task prefixes on queries and documents."""

    PREFIXES = {"nomic-embed-text": ("search_query: ", "search_document: ")}

    def __init__(self, model: str = EMBED_MODEL, base_url: str | None = None, batch: int = 32):
        self.model, self.batch = model, batch
        self.base_url = (base_url or vlm_pipeline.OLLAMA_BASE_URL).rstrip("/")
        self.query_prefix, self.doc_prefix = self.PREFIXES.get(model.split(":")[0], ("", ""))

    def embed(self, texts: list[str], kind: Literal["query", "document"]) -> np.ndarray:
        prefix = self.query_prefix if kind == "query" else self.doc_prefix
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.batch):
            chunk = [prefix + t for t in texts[start : start + self.batch]]
            try:
                resp = requests.post(
                    f"{self.base_url}/api/embed", json={"model": self.model, "input": chunk}, timeout=REQUEST_TIMEOUT_S
                )
            except requests.RequestException as exc:
                raise EmbeddingUnavailable(f"Ollama is not reachable at {self.base_url}") from exc
            if resp.status_code == 404:
                raise EmbeddingUnavailable(f"Embedding model '{self.model}' is not installed: ollama pull {self.model}")
            resp.raise_for_status()
            vectors.extend(resp.json()["embeddings"])
        matrix = np.asarray(vectors, dtype=np.float32)
        return matrix / np.clip(np.linalg.norm(matrix, axis=1, keepdims=True), 1e-12, None)


@dataclass
class Hit:
    passage: Passage
    score: float
    bm25_rank: int | None = None
    dense_rank: int | None = None


class NotesIndex:
    def __init__(self, passages: list[Passage], embedder: Embedder | None = None):
        if not passages:
            raise ValueError("No passages to index.")
        self.passages = passages
        self.bm25 = BM25([tokenize(p.text) for p in passages])
        self.embedder, self.vectors = embedder, None
        if embedder is not None:
            try:
                self.vectors = embedder.embed([p.text for p in passages], "document")
            except EmbeddingUnavailable:
                self.embedder = None  # degrade to keyword search rather than refuse the upload

    @property
    def retrieval(self) -> str:
        return "hybrid" if self.vectors is not None else "bm25"

    def _bm25_ranking(self, query: str) -> list[int]:
        scores = self.bm25.scores(tokenize(query))
        order = np.argsort(-scores, kind="stable")
        return [int(i) for i in order[:CANDIDATES] if scores[i] > 0]

    def _dense_ranking(self, query: str) -> list[int]:
        q = self.embedder.embed([query], "query")[0]
        sims = self.vectors @ q
        return [int(i) for i in np.argsort(-sims, kind="stable")[:CANDIDATES]]

    def search(self, query: str, k: int = 4, mode: SearchMode = "hybrid") -> list[Hit]:
        if mode != "bm25" and self.vectors is None:
            mode = "bm25"
        rankings: dict[str, list[int]] = {}
        if mode in ("hybrid", "bm25"):
            rankings["bm25"] = self._bm25_ranking(query)
        if mode in ("hybrid", "dense"):
            rankings["dense"] = self._dense_ranking(query)
        fused: dict[int, float] = {}
        for ranking in rankings.values():
            for rank, idx in enumerate(ranking):
                fused[idx] = fused.get(idx, 0.0) + 1.0 / (RRF_K + rank + 1)
        best = sorted(fused, key=lambda i: (-fused[i], i))[:k]
        position = {name: {idx: r + 1 for r, idx in enumerate(rk)} for name, rk in rankings.items()}
        return [
            Hit(self.passages[i], fused[i], position.get("bm25", {}).get(i), position.get("dense", {}).get(i))
            for i in best
        ]


SYSTEM_PROMPT = """You answer questions about the user's own notes, using ONLY the numbered passages you are given.
- First check the question against the passages. A question can contain a false premise: a name, date, number or
  relation that the passages do not state, or that they contradict. If it does, or if no passage contains the
  information asked for, set found to false, with an empty answer and no citations.
- Otherwise set found to true. Answer as briefly as possible (a name, number or short phrase when that is enough; never
  more than one sentence), copy names, numbers and dates exactly as the passages write them, and list the numbers of
  the passages you used in citations. Do not write passage numbers inside the answer.
- The passages may use different words from the question; that is fine as long as they state what is asked.
- Never use outside knowledge, even if you know the answer: the user wants to know what their notes say."""

ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "found": {"type": "boolean"},
        "answer": {"type": "string"},
        "citations": {"type": "array", "items": {"type": "integer"}},
    },
    "required": ["found", "answer", "citations"],
    "additionalProperties": False,
}


@dataclass
class Answer:
    question: str
    answer: str
    found: bool
    citations: list[Hit]
    retrieved: list[Hit]
    retrieval: str
    retrieval_ms: float
    generation_ms: float
    notes: list[str] = field(default_factory=list)


class AnswerError(RuntimeError):
    pass


_MARKER = re.compile(r"\[(\d{1,2})\]")


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", text.lower()).split())


def _traceable(answer: str, hits: list[Hit]) -> list[int]:
    """Passage numbers whose text contains the answer verbatim (after normalising case and punctuation)."""
    needle = _norm(answer)
    if len(needle) < 2:
        return []
    return [n for n, h in enumerate(hits, start=1) if needle in _norm(h.passage.text)]


def build_messages(question: str, hits: list[Hit]) -> list[dict]:
    context = "\n\n".join(f"[{n}] {h.passage.text}" for n, h in enumerate(hits, start=1))
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"Passages:\n{context}\n\nQuestion: {question}"},
    ]


def answer_question(
    index: NotesIndex, question: str, k: int = 4, model: str | None = None, mode: SearchMode = "hybrid"
) -> Answer:
    started = time.perf_counter()
    hits = index.search(question, k=k, mode=mode)
    retrieval_ms = (time.perf_counter() - started) * 1000
    if not hits:
        effective = "bm25" if index.vectors is None else mode
        return Answer(question, "", False, [], [], effective, retrieval_ms, 0.0, ["no passage matched"])

    payload = {
        "model": model or vlm_pipeline.DEFAULT_MODEL_ID,
        "messages": build_messages(question, hits),
        "format": ANSWER_SCHEMA,
        "stream": False,
        "options": {"temperature": 0, "num_ctx": 4096},
    }
    started = time.perf_counter()
    try:
        resp = requests.post(f"{vlm_pipeline.OLLAMA_BASE_URL}/api/chat", json=payload, timeout=REQUEST_TIMEOUT_S)
        resp.raise_for_status()
        reply = json.loads(resp.json()["message"]["content"])
    except (requests.RequestException, KeyError, ValueError) as exc:
        raise AnswerError(f"The model did not return a usable answer: {exc}") from exc
    generation_ms = (time.perf_counter() - started) * 1000

    notes: list[str] = []
    text = str(reply.get("answer", ""))
    inline = [int(m) for m in _MARKER.findall(text)]  # "[2]" written into the answer instead of citations
    text = " ".join(_MARKER.sub(" ", text).split()).strip(" .;,") if inline else text.strip()
    cited_numbers: list[int] = []
    for n in list(reply.get("citations") or []) + inline:
        if isinstance(n, int) and 1 <= n <= len(hits):
            if n not in cited_numbers:
                cited_numbers.append(n)
        else:
            notes.append(f"dropped invalid citation {n!r}")
    found = bool(reply.get("found")) and bool(text)
    if found and not cited_numbers:
        cited_numbers = _traceable(text, hits)
        if cited_numbers:
            notes.append(f"model gave no citation; the answer text appears verbatim in passage(s) {cited_numbers}")
        else:
            found = False
            notes.append("answer had no valid citation and is not traceable to a passage, so it was withheld")
    return Answer(
        question=question,
        answer=text if found else "",
        found=found,
        citations=[hits[n - 1] for n in cited_numbers] if found else [],
        retrieved=hits,
        retrieval="bm25" if index.vectors is None else mode,
        retrieval_ms=retrieval_ms,
        generation_ms=generation_ms,
        notes=notes,
    )
