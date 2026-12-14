"""End-to-end chunk processing against a fake Ollama: retries, fallbacks and error reporting."""

import json

import requests

from ingestion_engine import DocumentChunk
from tests.conftest import GOOD_CARDS, SAMPLE_TEXT
from vlm_pipeline import GenerationConfig, TaskType, VLMPipeline


def _chunk():
    return DocumentChunk(source_file="notes.txt", chunk_index=0, total_chunks=1, text=SAMPLE_TEXT)


def _run(config):
    pipe = VLMPipeline(model_id="test-model")
    pipe.is_loaded = True
    return pipe.run([_chunk()], config)[0]


def test_valid_json_on_first_try(fake_llm, combined_reply):
    sent = fake_llm([combined_reply])
    result = _run(GenerationConfig(task_type=TaskType.COMBINED))
    assert result.succeeded and result.attempts == 1 and not result.used_fallback
    assert len(result.flashcards) == 2
    assert result.flashcards[0].tags == ["biology", "cells"]  # cleaned: lower-case, no '#'
    assert result.summary.startswith("Photosynthesis turns light")
    assert sent[0]["model"] == "test-model"
    assert sent[0]["messages"][1]["content"] == SAMPLE_TEXT


def test_flashcard_only_mode_requests_json_format(fake_llm):
    sent = fake_llm([json.dumps(GOOD_CARDS)])
    result = _run(GenerationConfig(task_type=TaskType.FLASHCARDS, max_flashcards=1))
    assert sent[0]["format"] == "json"
    assert len(result.flashcards) == 1  # max_flashcards is enforced


def test_retry_after_unusable_reply(fake_llm):
    fake_llm(["", json.dumps(GOOD_CARDS)])
    result = _run(GenerationConfig(task_type=TaskType.FLASHCARDS))
    assert result.succeeded
    assert result.attempts == 2
    assert not result.used_fallback  # empty replies are retried, never padded with template cards


def test_prose_reply_is_recovered_by_fallback(fake_llm):
    fake_llm(["Q: Where is chlorophyll found?\nA: In the chloroplasts."])
    result = _run(GenerationConfig(task_type=TaskType.FLASHCARDS))
    assert result.succeeded and result.used_fallback
    assert "chloroplasts" in result.flashcards[0].answer


def test_connection_errors_are_reported_not_raised(fake_llm):
    fake_llm([requests.ConnectionError("refused")])
    result = _run(GenerationConfig(task_type=TaskType.SUMMARY))
    assert not result.succeeded
    assert result.attempts == 3
    assert "refused" in result.error


def test_invalid_difficulty_defaults_to_medium(fake_llm):
    cards = [{"question": "Q?", "answer": "A.", "difficulty": "impossible"}]
    fake_llm([json.dumps(cards)])
    assert _run(GenerationConfig(task_type=TaskType.FLASHCARDS)).flashcards[0].difficulty == "medium"


def test_thinking_model_with_no_answer_reports_a_clear_error(monkeypatch):
    import vlm_pipeline

    class Thinking:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"message": {"content": "", "thinking": "Let me reason about TCP..."}, "done_reason": "length"}

    monkeypatch.setattr(vlm_pipeline.requests, "post", lambda *a, **k: Thinking())
    result = _run(GenerationConfig(task_type=TaskType.SUMMARY))
    assert not result.succeeded
    assert "hidden reasoning" in result.error


def test_payload_disables_thinking(fake_llm, combined_reply):
    sent = fake_llm([combined_reply])
    _run(GenerationConfig(task_type=TaskType.COMBINED))
    assert sent[0]["think"] is False


def test_scanned_pages_are_routed_to_a_vision_model():
    pipe = VLMPipeline(model_id="qwen2.5:3b")
    text = DocumentChunk(source_file="a.pdf", chunk_index=0, total_chunks=2, text="hello")
    scan = DocumentChunk(source_file="a.pdf", chunk_index=1, total_chunks=2, text="", requires_vision=True)
    assert pipe.model_for(text) == "qwen2.5:3b"
    assert VLMPipeline.is_vision_model(pipe.model_for(scan))
    assert VLMPipeline(model_id="qwen3-vl:2b").model_for(scan) == "qwen3-vl:2b"
