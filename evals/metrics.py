"""
Deterministic quality metrics for generated study packs.

These are cheap, reproducible proxies (no second model needed):
- grounding: how much of a card's answer is supported by words that appear in the source passage
- duplicates: near-identical questions inside one pack
- summary support: share of the summary's content words that come from the source
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Sequence
from statistics import median

_STOP = set(
    """a an the and or but if then else of to in on at by for with from as is are was were be been being it its this that
    these those which who whom what when where why how not no do does did done can could should would may might will shall
    there their they them he she his her we our you your i me my so such than too very also into onto over under about
    after before between during each other some any all both either neither more most less least only own same just""".split()
)
_WORD = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")


def content_words(text: str) -> list[str]:
    """Lower-cased tokens without stop words or 1-letter tokens; plural 's' is folded so 'chunks' matches 'chunk'."""
    out = []
    for w in _WORD.findall((text or "").lower()):
        if w in _STOP or len(w) < 2:
            continue
        if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.append(w)
    return out


def support(text: str, source: str) -> float:
    """Share of content words in `text` that also occur in `source` (1.0 = fully supported). Empty text -> 0."""
    words = content_words(text)
    if not words:
        return 0.0
    vocab = set(content_words(source))
    return sum(1 for w in words if w in vocab) / len(words)


def is_grounded(answer: str, source: str, threshold: float = 0.6) -> bool:
    return support(answer, source) >= threshold


def _norm_question(q: str) -> str:
    return " ".join(content_words(q))


def duplicate_count(questions: Iterable[str]) -> int:
    """Number of questions that repeat an earlier one after normalisation."""
    seen, dups = set(), 0
    for q in questions:
        key = _norm_question(q)
        if key in seen:
            dups += 1
        seen.add(key)
    return dups


def percentile(values: Sequence[float], pct: float) -> float:
    """Nearest-rank percentile (pct in 0..100). Empty input -> 0."""
    if not values:
        return 0.0
    ordered = sorted(values)
    k = max(0, min(len(ordered) - 1, math.ceil(pct / 100 * len(ordered)) - 1))
    return float(ordered[k])


def p50(values: Sequence[float]) -> float:
    return float(median(values)) if values else 0.0
