"""Ask-your-notes tests: retrieval, fusion, the citation guardrail and the API. No Ollama needed."""

from __future__ import annotations

import json
import zlib

import numpy as np
import pytest
from fastapi.testclient import TestClient

import api
import rag
from ingestion_engine import DocumentChunk

NOTES = [
    "Photosynthesis takes place in the chloroplasts of plant cells, which contain chlorophyll.",
    "The Calvin cycle runs in the stroma and fixes carbon dioxide into sugars.",
    "Mitochondria release energy from glucose through cellular respiration.",
    "The French Revolution began in 1789 with the storming of the Bastille.",
]


class FakeEmbedder:
    """Hashed bag-of-words vectors plus a synonym table, so 'dense' can find what BM25 cannot."""

    model = "fake-embed"
    SYNONYMS = {"powerhouse": "mitochondria", "sugar": "glucose"}

    def __init__(self):
        self.calls = 0

    def embed(self, texts, kind):
        self.calls += 1
        out = np.zeros((len(texts), 256), dtype=np.float32)
        for row, text in enumerate(texts):
            for tok in rag.tokenize(text):
                out[row, zlib.crc32(self.SYNONYMS.get(tok, tok).encode()) % 256] += 1
        return out / np.clip(np.linalg.norm(out, axis=1, keepdims=True), 1e-12, None)


class BrokenEmbedder:
    model = "missing"

    def embed(self, texts, kind):
        raise rag.EmbeddingUnavailable("not installed")


def passages():
    return [rag.Passage(id=i, text=t, location=f"page {i + 1}") for i, t in enumerate(NOTES)]


def test_tokenize_drops_stopwords_and_case():
    assert rag.tokenize("Where does THE Calvin cycle run?") == ["calvin", "cycle", "run"]


def test_bm25_ranks_exact_terms_first():
    index = rag.NotesIndex(passages())
    hits = index.search("When did the French Revolution begin?", k=2, mode="bm25")
    assert hits[0].passage.id == 3 and hits[0].bm25_rank == 1
    assert index.retrieval == "bm25"


def test_hybrid_finds_paraphrase_that_bm25_misses():
    index = rag.NotesIndex(passages(), FakeEmbedder())
    assert index.retrieval == "hybrid"
    assert index.search("cell powerhouse", k=3, mode="bm25") == []  # no shared term
    hits = index.search("cell powerhouse", k=1)
    assert hits[0].passage.id == 2 and hits[0].dense_rank == 1


def test_index_degrades_to_bm25_when_embeddings_are_missing():
    index = rag.NotesIndex(passages(), BrokenEmbedder())
    assert index.retrieval == "bm25" and index.embedder is None
    assert index.search("Calvin cycle", k=1, mode="dense")[0].passage.id == 1


def test_empty_index_is_rejected():
    with pytest.raises(ValueError):
        rag.NotesIndex([])


def test_passages_keep_their_location():
    chunks = [
        DocumentChunk("C:/notes/bio.pdf", 0, 2, "alpha", metadata={"page_start": 3, "page_end": 4}),
        DocumentChunk("C:/notes/bio.pptx", 1, 2, "beta", metadata={"slide": 2}),
        DocumentChunk("C:/notes/empty.txt", 2, 3, "   "),
    ]
    out = rag.passages_from_chunks(chunks)
    assert [(p.source, p.location) for p in out] == [("bio.pdf", "pages 3-4"), ("bio.pptx", "slide 2")]


def reply(found, answer, citations):
    return json.dumps({"found": found, "answer": answer, "citations": citations})


def test_answer_keeps_valid_citations(fake_llm):
    sent = fake_llm([reply(True, "In the stroma.", [1, 9, 1])])
    out = rag.answer_question(rag.NotesIndex(passages()), "Where does the Calvin cycle run?", k=2)
    assert out.found and out.answer == "In the stroma."
    assert [h.passage.id for h in out.citations] == [1]
    assert any("9" in n for n in out.notes)  # the out-of-range citation is reported, not trusted
    assert sent[0]["format"] == rag.ANSWER_SCHEMA and sent[0]["options"]["temperature"] == 0
    assert "[1] The Calvin cycle" in sent[0]["messages"][1]["content"]


def test_uncited_answer_is_withheld(fake_llm):
    fake_llm([reply(True, "Leaf cells.", [])])
    out = rag.answer_question(rag.NotesIndex(passages()), "Which plant cells contain chlorophyll?", k=2)
    assert not out.found and out.answer == "" and out.citations == []
    assert "withheld" in out.notes[-1]


def test_uncited_answer_is_kept_when_traceable_to_a_passage(fake_llm):
    fake_llm([reply(True, "the stroma", [])])
    out = rag.answer_question(rag.NotesIndex(passages()), "Where does the Calvin cycle run?", k=2)
    assert out.found and out.answer == "the stroma"
    assert [h.passage.id for h in out.citations] == [1] and "verbatim" in out.notes[-1]


def test_passage_marker_inside_answer_becomes_a_citation(fake_llm):
    fake_llm([reply(True, "In the stroma [1].", [])])
    out = rag.answer_question(rag.NotesIndex(passages()), "Where does the Calvin cycle run?", k=2)
    assert out.found and out.answer == "In the stroma"
    assert [h.passage.id for h in out.citations] == [out.retrieved[0].passage.id]


def test_not_found_returns_empty_answer(fake_llm):
    fake_llm([reply(False, "", [])])
    out = rag.answer_question(rag.NotesIndex(passages()), "Who painted the Mona Lisa in the chloroplasts?")
    assert not out.found and out.answer == ""


def test_unparseable_reply_raises(fake_llm):
    fake_llm(["not json"])
    with pytest.raises(rag.AnswerError):
        rag.answer_question(rag.NotesIndex(passages()), "Calvin cycle?")


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(api, "_ollama_models", lambda: ["qwen2.5:3b"])
    monkeypatch.setattr(api.rag, "Embedder", FakeEmbedder)
    monkeypatch.setattr(api, "NOTES", api._NotesStore(2))
    return TestClient(api.app)


def upload(client, text="\n\n".join(NOTES), name="bio.txt"):
    return client.post("/v1/notes", files={"file": (name, text.encode(), "text/plain")})


def test_api_index_search_and_ask(client, fake_llm):
    created = upload(client)
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["retrieval"] == "hybrid" and body["embed_model"] == "fake-embed" and body["passages"] >= 1
    assert upload(client).json()["notes_id"] == body["notes_id"]  # same bytes, same index

    hits = client.get(f"/v1/notes/{body['notes_id']}/search", params={"q": "Bastille", "mode": "bm25"}).json()
    assert "Bastille" in hits[0]["text"]

    fake_llm([reply(True, "1789.", [1])])
    ask = client.post(f"/v1/notes/{body['notes_id']}/ask", json={"question": "When did the revolution begin?", "k": 2})
    assert ask.status_code == 200, ask.text
    out = ask.json()
    assert out["found"] and out["answer"] == "1789." and out["citations"][0]["n"] == 1
    assert out["model"] == "qwen2.5:3b" and out["retrieval"] == "hybrid"


def test_api_errors(client, fake_llm):
    assert client.post("/v1/notes/nope/ask", json={"question": "anything?"}).status_code == 404
    assert client.get("/v1/notes/nope/search", params={"q": "x"}).status_code == 404
    notes_id = upload(client).json()["notes_id"]
    assert client.post(f"/v1/notes/{notes_id}/ask", json={"question": "?"}).status_code == 422
    assert client.post(f"/v1/notes/{notes_id}/ask", json={"question": "Why?", "model": "absent"}).status_code == 404
    fake_llm(["garbage"])
    assert client.post(f"/v1/notes/{notes_id}/ask", json={"question": "Why so?"}).status_code == 502
    assert upload(client, name="notes.exe").status_code == 415


def test_notes_store_evicts_least_recently_used(client):
    ids = [upload(client, text=f"Topic {i}: " + NOTES[i]).json()["notes_id"] for i in range(3)]
    assert api.NOTES.get(ids[0]) is None and api.NOTES.get(ids[2]) is not None
