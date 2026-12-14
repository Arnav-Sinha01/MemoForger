"""Model replies from small local LLMs are messy; these pin down how MemoForge recovers structure from them."""

import json

import pytest

from tests.conftest import GOOD_CARDS
from vlm_pipeline import GenerationConfig, TaskType, VLMPipeline

P = VLMPipeline


@pytest.mark.parametrize(
    "reply",
    [
        json.dumps(GOOD_CARDS),
        "Here you go:\n```json\n" + json.dumps(GOOD_CARDS) + "\n```",
        "```\n" + json.dumps(GOOD_CARDS) + "\n```",
        json.dumps({"flashcards": GOOD_CARDS}),
        "Sure! " + json.dumps(GOOD_CARDS) + " Hope this helps.",
    ],
)
def test_flashcard_array_is_found_in_common_reply_shapes(reply):
    cards = P._extract_flashcard_array(reply)
    assert [c["question"] for c in cards] == [c["question"] for c in GOOD_CARDS]


def test_single_object_is_wrapped_into_a_list():
    assert P._extract_flashcard_array(json.dumps(GOOD_CARDS[0])) == [GOOD_CARDS[0]]


def test_reply_without_json_raises():
    with pytest.raises(ValueError):
        P._extract_flashcard_array("I could not find anything to turn into cards.")


def test_qa_text_fallback_builds_cards():
    text = "Q: What is ATP?\nA: The energy currency of the cell.\nQ: Where is the stroma?\nA: Inside the chloroplast."
    cards = P._fallback_flashcards_from_text(text, source_text="", max_cards=5)
    assert cards[0]["question"].startswith("What is ATP")
    assert "energy currency" in cards[0]["answer"]
    assert len(cards) == 2


def test_summary_is_taken_after_marker_and_json_is_removed():
    reply = json.dumps(GOOD_CARDS) + "\nSummary: Plants make glucose from light. Oxygen is released."
    summary = P._extract_summary_text(reply, remove_card_json=True)
    assert summary.startswith("Plants make glucose")
    assert "question" not in summary.lower()


def test_summary_sentence_limit():
    assert P._limit_summary_sentences("One. Two! Three? Four.", 2) == "One. Two!"


@pytest.mark.parametrize(
    "task,expected",
    [(TaskType.FLASHCARDS, (True, False)), (TaskType.SUMMARY, (False, True)), (TaskType.COMBINED, (True, True))],
)
def test_task_flags(task, expected):
    assert P(model_id="m")._resolve_task_flags(GenerationConfig(task_type=task)) == expected


def test_system_prompt_mentions_limits():
    prompt = P._build_system_prompt(True, True, GenerationConfig(max_flashcards=3, summary_max_sentences=4))
    assert "at most 3 flashcards" in prompt
    assert "4 sentences" in prompt
    assert "Use only the provided content" in prompt
