"""
MemoForge eval: run the real pipeline on a fixed set of passages and score the output.

    python -m evals.run_eval --model qwen3-vl:2b
    python -m evals.run_eval --model qwen3-vl:2b --limit 5   # quick check

Needs a running Ollama with the model pulled. Writes results/<stamp>_<model>.json (every card, every
metric) and results/<model>.md (the summary table that the README quotes).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import requests  # noqa: E402

import vlm_pipeline  # noqa: E402
from evals.metrics import duplicate_count, is_grounded, p50, percentile, support  # noqa: E402
from ingestion_engine import DocumentChunk  # noqa: E402
from vlm_pipeline import GenerationConfig, TaskType, VLMPipeline  # noqa: E402

DATASET = ROOT / "evals" / "dataset" / "passages.jsonl"
RESULTS = ROOT / "evals" / "results"


def load_passages(limit: int | None) -> list[dict]:
    rows = [json.loads(line) for line in DATASET.read_text(encoding="utf-8").splitlines() if line.strip()]
    return rows[:limit] if limit else rows


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default=vlm_pipeline.DEFAULT_MODEL_ID)
    ap.add_argument("--max-cards", type=int, default=5)
    ap.add_argument("--summary-sentences", type=int, default=3)
    ap.add_argument("--temperature", type=float, default=0.2)
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args()

    try:
        tags = requests.get(f"{vlm_pipeline.OLLAMA_BASE_URL}/api/tags", timeout=5).json().get("models", [])
    except requests.RequestException as exc:
        print(f"Ollama is not reachable at {vlm_pipeline.OLLAMA_BASE_URL}: {exc}")
        return 2
    if not any(m.get("name", "").startswith(args.model) for m in tags):
        print(f"Model {args.model} is not installed. Run: ollama pull {args.model}")
        return 2

    pipe = VLMPipeline(model_id=args.model)
    pipe.is_loaded = True
    config = GenerationConfig(
        model_id=args.model,
        task_type=TaskType.COMBINED,
        max_flashcards=args.max_cards,
        summary_max_sentences=args.summary_sentences,
        temperature=args.temperature,
    )
    passages = load_passages(args.limit)
    rows = []
    for i, p in enumerate(passages, 1):
        chunk = DocumentChunk(source_file=f"{p['id']}.txt", chunk_index=0, total_chunks=1, text=p["text"])
        r = pipe._process_chunk(chunk, config)
        cards = [asdict(c) for c in r.flashcards]
        grounded = [is_grounded(c["answer"], p["text"]) for c in cards]
        row = {
            "id": p["id"],
            "subject": p["subject"],
            "succeeded": r.succeeded,
            "error": r.error,
            "attempts": r.attempts,
            "used_fallback": r.used_fallback,
            "json_first_try": r.succeeded and r.attempts == 1 and not r.used_fallback,
            "cards": cards,
            "n_cards": len(cards),
            "n_grounded": sum(grounded),
            "duplicates": duplicate_count(c["question"] for c in cards),
            "summary": r.summary,
            "summary_support": round(support(r.summary, p["text"]), 4),
            "latency_s": round(r.latency_seconds, 3),
        }
        rows.append(row)
        print(
            f"[{i:2d}/{len(passages)}] {p['id']:<16} ok={r.succeeded!s:<5} tries={r.attempts} cards={len(cards)} "
            f"grounded={sum(grounded)}/{len(cards)} summary_support={row['summary_support']:.2f} {r.latency_seconds:5.1f}s"
        )
        time.sleep(0.2)

    n = len(rows)
    total_cards = sum(r["n_cards"] for r in rows)
    lat = [r["latency_s"] for r in rows]
    summ = [r["summary_support"] for r in rows if r["summary"]]
    agg = {
        "passages": n,
        "success_rate": sum(r["succeeded"] for r in rows) / n,
        "json_first_try_rate": sum(r["json_first_try"] for r in rows) / n,
        "fallback_rate": sum(r["used_fallback"] for r in rows) / n,
        "mean_attempts": sum(r["attempts"] for r in rows) / n,
        "cards_total": total_cards,
        "cards_per_passage": total_cards / n,
        "grounded_card_rate": (sum(r["n_grounded"] for r in rows) / total_cards) if total_cards else 0.0,
        "duplicate_card_rate": (sum(r["duplicates"] for r in rows) / total_cards) if total_cards else 0.0,
        "summary_support_mean": (sum(summ) / len(summ)) if summ else 0.0,
        "latency_p50_s": p50(lat),
        "latency_p95_s": percentile(lat, 95),
    }
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    safe = args.model.replace(":", "-").replace("/", "-")
    RESULTS.mkdir(parents=True, exist_ok=True)
    meta = {"model": args.model, "run_at_utc": stamp, "config": vars(args), "aggregate": agg}
    (RESULTS / f"{stamp}_{safe}.json").write_text(
        json.dumps({**meta, "rows": rows}, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    md = [
        f"# MemoForge eval: `{args.model}`",
        "",
        f"Run {stamp} UTC on {n} passages ({args.max_cards} cards max, {args.summary_sentences}-sentence summary, "
        f"temperature {args.temperature}).",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| Chunks that produced a valid pack | {agg['success_rate']:.0%} |",
        f"| Valid JSON on the first try | {agg['json_first_try_rate']:.0%} |",
        f"| Recovered by the non-JSON fallback | {agg['fallback_rate']:.0%} |",
        f"| Mean model calls per chunk | {agg['mean_attempts']:.2f} |",
        f"| Cards generated | {agg['cards_total']} ({agg['cards_per_passage']:.1f} per passage) |",
        f"| Grounded cards (≥60% of answer words in source) | {agg['grounded_card_rate']:.1%} |",
        f"| Duplicate questions | {agg['duplicate_card_rate']:.1%} |",
        f"| Summary words supported by source | {agg['summary_support_mean']:.1%} |",
        f"| Latency per chunk p50 / p95 | {agg['latency_p50_s']:.1f} s / {agg['latency_p95_s']:.1f} s |",
        "",
    ]
    (RESULTS / f"{safe}.md").write_text("\n".join(md), encoding="utf-8")
    print("\n".join(md))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
