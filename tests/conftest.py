"""Shared fixtures. Tests never need Ollama, a GPU or a display: the LLM is replaced by canned replies."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import vlm_pipeline  # noqa: E402

SAMPLE_TEXT = (
    "Photosynthesis converts light energy into chemical energy stored in glucose. "
    "It takes place in the chloroplasts of plant cells, which contain the pigment chlorophyll. "
    "The light-dependent reactions happen in the thylakoid membranes and produce ATP and NADPH. "
    "The Calvin cycle runs in the stroma and fixes carbon dioxide into sugars. "
    "Oxygen is released as a by-product when water molecules are split."
)

GOOD_CARDS = [
    {
        "question": "Where does photosynthesis take place?",
        "answer": "In the chloroplasts of plant cells.",
        "difficulty": "easy",
        "tags": ["biology", "#Cells"],
    },
    {
        "question": "What does the Calvin cycle fix?",
        "answer": "Carbon dioxide into sugars.",
        "difficulty": "medium",
        "tags": ["calvin cycle"],
    },
]


class FakeResponse:
    def __init__(self, content: str, status: int = 200):
        self._content = content
        self.status_code = status

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            import requests

            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self):
        return {"message": {"role": "assistant", "content": self._content}}


@pytest.fixture
def fake_llm(monkeypatch) -> Callable[[list[str]], list[dict]]:
    """Queue canned model replies; returns the list of payloads the pipeline sent."""
    sent: list[dict] = []

    def install(replies: list[str]) -> list[dict]:
        queue = list(replies)

        def fake_post(url, json=None, timeout=None):
            sent.append(json)
            reply = queue.pop(0) if len(queue) > 1 else queue[0]
            if isinstance(reply, Exception):
                raise reply
            return FakeResponse(reply)

        monkeypatch.setattr(vlm_pipeline.requests, "post", fake_post)
        return sent

    return install


@pytest.fixture
def combined_reply() -> str:
    return (
        "```json\n"
        + json.dumps(GOOD_CARDS)
        + "\n```\nSummary: Photosynthesis turns light into glucose. It happens in chloroplasts."
    )
