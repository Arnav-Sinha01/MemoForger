"""REST API contract tests. Ollama is faked, so these run anywhere (including CI)."""

import json

import pytest
from fastapi.testclient import TestClient

import api
from tests.conftest import GOOD_CARDS, SAMPLE_TEXT


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(api, "_ollama_models", lambda: ["qwen3-vl:2b", "qwen2.5:3b"])
    return TestClient(api.app)


def _upload(client, name="notes.txt", content=SAMPLE_TEXT.encode(), **form):
    return client.post("/v1/study-packs", files={"file": (name, content, "text/plain")}, data=form)


def test_health_reports_ollama(client):
    body = client.get("/health").json()
    assert body["status"] == "ok" and body["ollama_reachable"] is True


def test_health_degraded_when_ollama_down(monkeypatch):
    monkeypatch.setattr(api, "_ollama_models", lambda: None)
    body = TestClient(api.app).get("/health").json()
    assert body["status"] == "degraded"


def test_models(client):
    assert client.get("/v1/models").json() == ["qwen3-vl:2b", "qwen2.5:3b"]


def test_study_pack_happy_path(client, fake_llm, combined_reply):
    fake_llm([combined_reply])
    resp = _upload(client, mode="combined", max_flashcards="5")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["stats"]["flashcards"] == 2
    assert body["stats"]["json_first_try_rate"] == 1.0
    assert body["summaries"] and body["failures"] == []
    assert resp.headers["x-request-id"]


def test_request_id_is_echoed(client, fake_llm, combined_reply):
    fake_llm([combined_reply])
    resp = client.post(
        "/v1/study-packs",
        files={"file": ("n.txt", SAMPLE_TEXT.encode(), "text/plain")},
        headers={"x-request-id": "abc123"},
    )
    assert resp.json()["request_id"] == "abc123"
    assert resp.headers["x-request-id"] == "abc123"


def test_unsupported_type_is_415(client):
    assert _upload(client, name="photo.png", content=b"\x89PNG").status_code == 415


def test_empty_file_is_422(client):
    assert _upload(client, content=b"").status_code == 422


def test_too_large_is_413(client, monkeypatch):
    monkeypatch.setattr(api, "MAX_UPLOAD_BYTES", 10)
    assert _upload(client).status_code == 413


def test_unknown_model_is_404(client):
    assert _upload(client, model="llama-9000").status_code == 404


def test_ollama_down_is_503(monkeypatch):
    monkeypatch.setattr(api, "_ollama_models", lambda: None)
    assert _upload(TestClient(api.app)).status_code == 503


def test_validation_rejects_bad_params(client):
    assert _upload(client, max_flashcards="0").status_code == 422
    assert _upload(client, mode="poem").status_code == 422


@pytest.mark.parametrize(
    "fmt,mime",
    [
        ("json", "application/json"),
        ("csv", "text/csv"),
        ("pdf", "application/pdf"),
        ("docx", "wordprocessingml"),
        ("pptx", "presentationml"),
        ("apkg", "octet-stream"),
    ],
)
def test_exports(client, fmt, mime):
    pack = {
        "source_name": "bio notes.pdf",
        "flashcards": [dict(GOOD_CARDS[0], chunk_index=0)],
        "summaries": ["Plants make glucose."],
    }
    resp = client.post(f"/v1/exports/{fmt}", json=pack)
    assert resp.status_code == 200, resp.text
    assert mime in resp.headers["content-type"]
    assert resp.headers["content-disposition"] == f'attachment; filename="bionotes.{fmt}"'
    assert len(resp.content) > 0
    if fmt == "json":
        assert json.loads(resp.content)["total_cards"] == 1


def test_export_requires_content(client):
    assert client.post("/v1/exports/json", json={"flashcards": [], "summaries": []}).status_code == 422
