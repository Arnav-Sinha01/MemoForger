"""
Ask-your-notes eval on SQuAD 2.0 (Rajpurkar et al., 2018; CC BY-SA 4.0).

    python -m evals.rag_eval --split dev  --retrieval-only     # BM25 / dense / hybrid retrieval, no LLM
    python -m evals.rag_eval --split dev  --k 4                 # + grounded answers (needs Ollama)
    python -m evals.rag_eval --split test --k 4                 # once, for the README

Each split is a "notebook" made of whole Wikipedia articles from the SQuAD 2.0 dev set, run through MemoForge's own
chunker (150-word windows). Articles are assigned to dev or test by a seeded shuffle, so no article is in both.
Retrieval is scored DPR-style: a passage counts as relevant when it contains a gold answer string.
SQuAD 2.0 also has questions written to look answerable from the article when they are not. Those measure whether
the system admits that the notes do not cover a question instead of inventing an answer.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import statistics
import string
import sys
import time
import urllib.request
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import rag  # noqa: E402
from ingestion_engine import TextChunker  # noqa: E402

SQUAD_URL = "https://rajpurkar.github.io/SQuAD-explorer/dataset/dev-v2.0.json"
CACHE = ROOT / ".cache" / "squad"
RESULTS = ROOT / "evals" / "results"
SEED = 2027
SPLITS = {"dev": slice(0, 3), "test": slice(3, 9)}  # 3 articles to tune on, 6 to report on
# Articles that are NOT in the notes: their (answerable) questions must be declined, even when the model knows the answer.
OFF_NOTES = {"dev": slice(9, 12), "test": slice(12, 18)}
QUESTIONS = {"dev": (40, 20, 20), "test": (100, 50, 50)}  # answerable, SQuAD-unanswerable, off-notes per LLM run


def load_squad() -> list[dict]:
    path = CACHE / "dev-v2.0.json"
    if not path.exists():
        CACHE.mkdir(parents=True, exist_ok=True)
        print("downloading SQuAD 2.0 dev set (4 MB)...")
        urllib.request.urlretrieve(SQUAD_URL, path)
    return json.loads(path.read_text(encoding="utf-8"))["data"]


def build_split(split: str):
    articles = load_squad()
    order = list(range(len(articles)))
    random.Random(SEED).shuffle(order)
    chosen = [articles[i] for i in order[SPLITS[split]]]
    off_notes = [
        {"id": qa["id"], "question": qa["question"], "article": a["title"]}
        for a in (articles[i] for i in order[OFF_NOTES[split]])
        for p in a["paragraphs"]
        for qa in p["qas"]
        if not qa["is_impossible"]
    ]
    chunker = TextChunker(chunk_size=150, overlap=30)
    passages: list[rag.Passage] = []
    answerable, unanswerable = [], []
    for art in chosen:
        title = art["title"].replace("_", " ")
        text = "\n\n".join(p["context"] for p in art["paragraphs"])
        for n, chunk in enumerate(chunker.chunk(text)):
            passages.append(rag.Passage(id=len(passages), text=chunk, source=title, location=f"chunk {n + 1}"))
        for p in art["paragraphs"]:
            for qa in p["qas"]:
                if qa["is_impossible"]:
                    unanswerable.append({"id": qa["id"], "question": qa["question"], "article": title})
                else:
                    golds = sorted({a["text"] for a in qa["answers"]})
                    answerable.append({"id": qa["id"], "question": qa["question"], "answers": golds, "article": title})
    return [a["title"].replace("_", " ") for a in chosen], passages, answerable, unanswerable, off_notes


# SQuAD's official answer normalisation.
def normalize(s: str) -> str:
    s = s.lower()
    s = "".join(ch for ch in s if ch not in set(string.punctuation))
    s = re.sub(r"\b(a|an|the)\b", " ", s)
    return " ".join(s.split())


def f1(pred: str, gold: str) -> float:
    p, g = normalize(pred).split(), normalize(gold).split()
    common = sum((Counter(p) & Counter(g)).values())
    if not p or not g or common == 0:
        return float(p == g)
    precision, recall = common / len(p), common / len(g)
    return 2 * precision * recall / (precision + recall)


def contains_answer(text: str, answers: list[str]) -> bool:
    t = normalize(text)
    return any(normalize(a) and normalize(a) in t for a in answers)


def retrieval_eval(index: rag.NotesIndex, answerable: list[dict]) -> dict:
    out = {}
    for mode in ("bm25", "dense", "hybrid"):
        ranks, timings = [], []
        for q in answerable:
            started = time.perf_counter()
            hits = index.search(q["question"], k=10, mode=mode)
            timings.append((time.perf_counter() - started) * 1000)
            ranks.append(
                next((r for r, h in enumerate(hits, 1) if contains_answer(h.passage.text, q["answers"])), None)
            )
        n = len(ranks)
        out[mode] = {
            **{f"recall@{k}": sum(1 for r in ranks if r and r <= k) / n for k in (1, 3, 5, 10)},
            "mrr@10": sum(1 / r for r in ranks if r) / n,
            "ms_p50": statistics.median(timings),
        }
    return out


def generation_eval(
    index: rag.NotesIndex,
    answerable,
    unanswerable,
    k: int,
    model: str | None,
    checkpoint: Path | None = None,
    off_notes=(),
) -> dict:
    done = {}
    if checkpoint and checkpoint.exists():
        lines = checkpoint.read_text(encoding="utf-8").splitlines()
        done = {r["id"]: r for r in (json.loads(line) for line in lines if line.strip())}
        print(f"  resuming: {len(done)} questions already answered")
    rows = []
    kinds = [(q, "answerable") for q in answerable] + [(q, "unanswerable") for q in unanswerable]
    for q, kind in kinds + [(q, "off_notes") for q in off_notes]:
        if q["id"] in done:
            rows.append(done[q["id"]])
            continue
        row = _answer_row(index, q, kind, k, model)
        rows.append(row)
        if checkpoint:
            with checkpoint.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    return _summarise(rows)


def _answer_row(index: rag.NotesIndex, q: dict, kind: str, k: int, model: str | None) -> dict:
    try:
        a = rag.answer_question(index, q["question"], k=k, model=model)
    except rag.AnswerError as exc:
        return {"id": q["id"], "kind": kind, "error": str(exc), "found": False, "f1": 0.0, "em": 0.0}
    row = {
        "id": q["id"],
        "kind": kind,
        "question": q["question"],
        "found": a.found,
        "answer": a.answer,
        "cited": [h.passage.id for h in a.citations],
        "retrieved": [h.passage.id for h in a.retrieved],
        "generation_ms": a.generation_ms,
        "notes": a.notes,
    }
    if kind == "answerable":
        row["gold"] = q["answers"]
        row["f1"] = max(f1(a.answer, g) for g in q["answers"]) if a.found else 0.0
        row["em"] = float(any(normalize(a.answer) == normalize(g) for g in q["answers"])) if a.found else 0.0
        row["contains_gold"] = a.found and contains_answer(a.answer, q["answers"])
        row["gold_in_context"] = any(contains_answer(h.passage.text, q["answers"]) for h in a.retrieved)
        row["citation_supported"] = any(contains_answer(h.passage.text, q["answers"]) for h in a.citations)
    return row


def _summarise(rows: list[dict]) -> dict:
    ans = [r for r in rows if r["kind"] == "answerable"]
    una = [r for r in rows if r["kind"] == "unanswerable"]
    off = [r for r in rows if r["kind"] == "off_notes"]
    answered = [r for r in ans if r["found"]]
    in_ctx = [r for r in ans if r.get("gold_in_context")]
    lat = sorted(r["generation_ms"] for r in rows if "generation_ms" in r)
    return {
        "answerable": len(ans),
        "unanswerable": len(una),
        "f1": statistics.mean(r["f1"] for r in ans),
        "exact_match": statistics.mean(r["em"] for r in ans),
        "contains_gold": statistics.mean(float(r.get("contains_gold", False)) for r in ans),
        "f1_when_answer_retrieved": statistics.mean(r["f1"] for r in in_ctx) if in_ctx else None,
        "answer_rate": len(answered) / len(ans),
        "citation_support": sum(1 for r in answered if r["citation_supported"]) / len(answered) if answered else None,
        "abstain_unanswerable": sum(1 for r in una if not r["found"]) / len(una) if una else None,
        "off_notes": len(off),
        "abstain_off_notes": sum(1 for r in off if not r["found"]) / len(off) if off else None,
        "errors": sum(1 for r in rows if "error" in r),
        "generation_ms_p50": statistics.median(lat) if lat else None,
        "generation_ms_p95": lat[max(0, round(0.95 * len(lat)) - 1)] if lat else None,
        "rows": rows,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", choices=list(SPLITS), default="dev")
    ap.add_argument("--k", type=int, default=4)
    ap.add_argument("--model", default=None)
    ap.add_argument("--retrieval-only", action="store_true")
    ap.add_argument("--fresh", action="store_true", help="ignore checkpoints from an interrupted run")
    args = ap.parse_args()

    titles, passages, answerable, unanswerable, off_notes = build_split(args.split)
    print(f"{args.split}: {len(titles)} articles, {len(passages)} passages, {len(answerable)} answerable questions")
    started = time.perf_counter()
    index = rag.NotesIndex(passages, rag.Embedder())
    index_s = time.perf_counter() - started
    if index.retrieval != "hybrid":
        print("embedding model unavailable: pull it with `ollama pull nomic-embed-text`")
        return 1
    result = {
        "split": args.split,
        "articles": titles,
        "passages": len(passages),
        "embed_model": index.embedder.model,
        "index_seconds": round(index_s, 2),
        "retrieval": retrieval_eval(index, answerable),
    }
    for mode, m in result["retrieval"].items():
        print(f"  {mode:7s} R@1 {m['recall@1']:.3f}  R@5 {m['recall@5']:.3f}  MRR@10 {m['mrr@10']:.3f}")

    if not args.retrieval_only:
        n_ans, n_una, n_off = QUESTIONS[args.split]
        rng = random.Random(SEED)
        sample_ans = rng.sample(answerable, min(n_ans, len(answerable)))
        sample_una = rng.sample(unanswerable, min(n_una, len(unanswerable)))
        sample_off = rng.sample(off_notes, min(n_off, len(off_notes)))
        model_name = (args.model or rag.vlm_pipeline.DEFAULT_MODEL_ID).replace(":", "-")
        checkpoint = ROOT / ".cache" / "checkpoints" / f"rag_{args.split}_k{args.k}_{model_name}.jsonl"
        checkpoint.parent.mkdir(parents=True, exist_ok=True)
        if args.fresh:
            checkpoint.unlink(missing_ok=True)
        gen = generation_eval(index, sample_ans, sample_una, args.k, args.model, checkpoint, sample_off)
        gen["k"], gen["model"] = args.k, args.model or rag.vlm_pipeline.DEFAULT_MODEL_ID
        result["generation"] = gen
        print(
            f"  answers: F1 {gen['f1']:.3f}  EM {gen['exact_match']:.3f}  answer rate {gen['answer_rate']:.2f}  "
            f"contains gold {gen['contains_gold']:.2f}  citation support {gen['citation_support']}  "
            f"abstain: SQuAD-unanswerable {gen['abstain_unanswerable']:.2f}, off-notes {gen['abstain_off_notes']:.2f}"
        )

    RESULTS.mkdir(parents=True, exist_ok=True)
    name = f"rag_{args.split}" + ("" if args.retrieval_only else f"_k{args.k}")
    if args.split == "dev":
        target = ROOT / ".cache" / "dev_runs"
        target.mkdir(parents=True, exist_ok=True)
    else:
        target = RESULTS
    (target / f"{name}.json").write_text(json.dumps(result, indent=1, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
