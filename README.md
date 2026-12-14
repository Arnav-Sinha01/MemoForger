# MemoForge

[![CI](https://github.com/Arnav-Sinha01/MemoForger/actions/workflows/ci.yml/badge.svg)](https://github.com/Arnav-Sinha01/MemoForger/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%20%7C%203.12-3776ab)
![Coverage](https://img.shields.io/badge/core%20coverage-79%25-brightgreen)
![Runs offline](https://img.shields.io/badge/LLM-local%20via%20Ollama-success)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

**Turn lecture slides, PDFs, Word files and spreadsheets into flashcards, summaries and Anki decks, and ask questions
about them with cited answers, using a local LLM.** It ships as a desktop app (review and edit before you export) and as
a REST API with Docker. Documents never leave your machine.

```
PDF / DOCX / PPTX / XLSX / TXT ──► parse + chunk ──► local LLM (Ollama) ──► validate + repair ──► review ──► Anki / DOCX / PDF / PPTX / CSV / JSON
```

## Highlights

- **Document AI pipeline**: format-aware parsers (PyMuPDF, python-docx, python-pptx, pandas). Word-window
  chunking with overlap, so context carries across chunk boundaries. Image-only pages route to a vision model and text routes to a faster text model.
- **Structured output you can trust**: the model must return a JSON schema. Replies are parsed, cleaned of
  code/markdown artefacts, and failed or empty replies are retried (up to 3 calls). Empty or "thinking-only" replies are detected and surfaced,
  never silently turned into placeholder cards (a bug the test suite caught and that is now fixed).
- **Ask your notes (RAG)**: hybrid retrieval (BM25 + `nomic-embed-text` embeddings, fused with reciprocal rank
  fusion) feeds a schema-constrained answer that must cite its passages, or say the notes do not cover the question.
  An answer that cites nothing traceable is withheld. Evaluated on SQuAD 2.0, including questions from outside the notes.
- **Measured, not guessed**: an offline eval harness scores grounding, JSON reliability, duplicates and
  latency on 20 passages. It drove the choice of default model (see below).
- **Two front ends, one core**: CustomTkinter desktop app with a verification hub, and a FastAPI service
  with typed responses, upload limits, request IDs and proper status codes.
- **Production hygiene**: 81 pytest tests (fake LLM and embeddings, no network), Ruff lint and format, GitHub Actions on
  Python 3.10 and 3.12, a non-root Docker image with a health check, and Docker Compose with Ollama.

## Eval: choosing the default model

`python -m evals.run_eval --model <tag>` runs the real pipeline over 20 original passages (2,293 words).
It writes JSON and a Markdown table to `evals/results/`. Same settings for both: 5 cards max,
3-sentence summary, temperature 0.2, local RTX 3050 (4 GB).

| Metric | `qwen3-vl:2b` (previous default) | **`qwen2.5:3b` (new default)** |
|---|---:|---:|
| Chunks that produced a valid pack | 45% | **100%** |
| Valid JSON on the first try | 35% | **100%** |
| Model calls per chunk | 2.25 | **1.00** |
| Cards generated | 41 | **87** |
| Grounded cards (≥60% of answer words in the source) | 100% | 90.8% |
| Duplicate questions | 0% | 0% |
| Summary words supported by the source | 73.3% | 66.5% |
| Latency per chunk, p50 / p95 | 31.5 s / 33.4 s | **6.0 s / 7.0 s** |

**Finding:** Ollama's default `qwen3-vl:2b` tag is a *reasoning* model. It often spent the whole token budget
on hidden thinking and returned an empty answer, so more than half of the chunks failed and the rest needed retries.
A plain 3B instruct model is 5.3× faster at p50 and never failed. The vision model is still used, but only
where it is needed: page images. Its higher grounding rate comes from producing fewer, more literal cards.

**Latency bug found by the eval:** the Ollama URL defaulted to `http://localhost:11434`. On Windows, `localhost`
tries IPv6 (`::1`) first, Ollama listens on IPv4 only, and the refused connection costs about **2 s per call** (measured:
2,056 ms vs 15 ms). The default is now `127.0.0.1`. With the fix, the 3B model's p50 dropped from 8.5 s to 6.0 s per
chunk. The table above was re-measured after the fix.

## Ask your notes: retrieval-augmented answers with citations

```bash
curl -s -F "file=@lecture.pdf" http://127.0.0.1:8000/v1/notes          # -> {"notes_id": "...", "passages": 42, "retrieval": "hybrid"}
curl -s -X POST http://127.0.0.1:8000/v1/notes/<notes_id>/ask -H "content-type: application/json" \
     -d '{"question": "Where does the Calvin cycle take place?"}'
# -> {"found": true, "answer": "the stroma", "citations": [{"n": 1, "location": "page 3", "text": "..."}], ...}
```

How it works (`rag.py`):

1. The document is cut into 150-word passages with 30 words of overlap, keeping where each came from (page, slide, sheet).
2. **BM25** and **embeddings** (`nomic-embed-text` through Ollama) each rank the passages. **Reciprocal rank fusion**
   merges the two rankings without having to calibrate their scores. If the embedding model is missing, the index
   falls back to BM25 instead of failing.
3. The top 4 passages go to the model, numbered. The reply must match a JSON schema: `found`, a short `answer`, and
   `citations`. The prompt asks the model to check the question for **false premises** (a name, date or relation the
   notes do not state) and to never use outside knowledge.
4. **Guardrail:** citations must point to passages the model was given. If the model answers without a valid citation,
   the answer must appear verbatim in a passage to be kept. Otherwise it is withheld, so no uncited claim reaches the user.

### Eval (`evals/rag_eval.py`, SQuAD 2.0)

The "notes" are 6 whole Wikipedia articles from the SQuAD 2.0 dev set (139 passages), chunked by MemoForge's own chunker.
Three more articles were used for development (prompt and `k` were chosen there), and a seeded shuffle keeps the two sets
apart. The test set below was run once. It has three kinds of question:

- **Answerable** (100): the answer is in the notes.
- **SQuAD "unanswerable"** (50): adversarial questions written to look answerable from a paragraph.
- **Off-notes** (50): real questions about *other* articles. The model often knows these answers; the right behaviour
  is still to say the notes don't cover them.

| Answer quality (`qwen2.5:3b`, k = 4) | Result |
|---|---:|
| F1 / exact match on answerable questions (official SQuAD scoring) | 0.667 / 0.48 |
| Answer contains a gold answer | 72% |
| Answered (did not decline) | 92% |
| **Citation support**: a cited passage contains the gold answer | **94.6%** |
| **Declines off-notes questions** | **98%** (49 / 50) |
| Declines SQuAD "unanswerable" questions | 56% |
| Generation latency p50 / p95 (local RTX 3050, 4 GB) | 1.4 s / 2.3 s |

| Retrieval (638 answerable questions) | Recall@1 | Recall@5 | MRR@10 |
|---|---:|---:|---:|
| **BM25** | **0.853** | **0.976** | **0.908** |
| Embeddings only (`nomic-embed-text`) | 0.534 | 0.757 | 0.634 |
| Hybrid, RRF (the configuration that was evaluated end to end) | 0.708 | 0.926 | 0.804 |

What the numbers say:

- **On SQuAD, keyword search beats embeddings.** SQuAD's questions were written by people looking at the paragraph, so
  they share its words. The hybrid default was fixed before the test run and is reported as evaluated. The API
  exposes `mode=bm25|dense|hybrid` on `/search`, and a benchmark with paraphrased questions should decide the default.
- **The "unanswerable" score understates correct behaviour.** SQuAD questions are unanswerable relative to *one
  paragraph*. With a whole article as the notes, some become answerable from another paragraph. Reading the
  development cases showed both kinds: answers stated elsewhere in the notes, and false-premise traps the model fell for.
- The one off-notes failure: "alternative names for the French and Indian War?" was answered with "Jaxsons", a
  Jacksonville nickname from the notes.
- **What changed on the development set:** the first strict prompt declined 38% of answerable questions (F1 0.31).
  A clearer prompt raised F1 to 0.50 but cited worse, and abstained on only 30% of false-premise questions. Adding the
  false-premise check kept F1 at 0.50, lifted citation support from 71% to 91% and abstention from 30% to 45%.
  Raising `k` to 5 made answers more frequent but less grounded (citation support 62%), so `k` stays at 4.

Data: SQuAD 2.0 (Rajpurkar et al., 2018) is downloaded at eval time under CC BY-SA 4.0. `evals/results/rag_test_k4.json` contains its questions and answers, shared under the same licence.

## REST API

```bash
pip install -r requirements-api.txt
uvicorn api:app --host 127.0.0.1 --port 8000      # OpenAPI docs at /docs
```

| Method | Path | What it does |
|---|---|---|
| `GET` | `/health` | Service and Ollama status (`ok` / `degraded`) |
| `GET` | `/v1/models` | Models installed in Ollama |
| `POST` | `/v1/study-packs` | Upload a document; returns cards, summary and run stats (model calls, first-try JSON rate, fallbacks) |
| `POST` | `/v1/exports/{fmt}` | Turn a study pack into `json`, `csv`, `anki`, `docx`, `pptx` or `pdf` |
| `POST` | `/v1/notes` | Index a document for questions (content-hashed, so re-uploads are free) |
| `GET` | `/v1/notes/{id}/search?q=&mode=` | Ranked passages with their BM25 and embedding ranks |
| `POST` | `/v1/notes/{id}/ask` | Cited answer, or `found: false` when the notes do not cover it |

```bash
curl -s -F "file=@lecture.pdf" -F "mode=combined" -F "max_flashcards=5" \
     http://127.0.0.1:8000/v1/study-packs | jq '.stats'
```

Errors are explicit: `413` file or chunk limit, `415` unsupported type, `422` empty document, `404` unknown
model, `503` Ollama down, `501` export library missing. Limits are set through environment variables
(`MEMOFORGE_MAX_UPLOAD_MB`, `MEMOFORGE_MODEL`, `MEMOFORGE_VISION_MODEL`, `OLLAMA_BASE_URL`).

### Docker

```bash
docker compose up --build           # Ollama + API, bound to 127.0.0.1:8000
docker compose exec ollama ollama pull qwen2.5:3b
docker compose exec ollama ollama pull nomic-embed-text   # for /v1/notes; BM25-only without it
```

The image is `python:3.11-slim`, runs as a non-root user, has a `HEALTHCHECK`, and installs only the API dependencies.

## Desktop app

```powershell
py -3.11 -m venv venv
venv\Scripts\python -m pip install -r requirements.txt
ollama pull qwen2.5:3b              # text model (default)
ollama pull qwen3-vl:2b             # optional: for page images
ollama pull nomic-embed-text        # optional: embeddings for "ask your notes" (falls back to BM25)
venv\Scripts\python main.py
```

Or double-click `Start MemoForge.ps1`. It creates the venv, installs dependencies, starts Ollama and launches the app.
`Build-MemoForgeExe.ps1` packages a single `MemoForge.exe` with PyInstaller.

Flow: drop files → pick mode (flashcards / summary / both), model and limits → **Generate** → review, edit and
filter in the **Verification & Export Hub** → **Confirm & Save** to any export format.

## Architecture

| Module | Responsibility |
|---|---|
| `ingestion_engine.py` | Parsers for PDF, DOCX, PPTX, XLSX and TXT; image-only page detection; overlapping word-window chunking |
| `vlm_pipeline.py` | Ollama client, model routing (text vs vision), prompt, JSON parsing and repair, retries, run stats |
| `exporters.py` | UI-free exporters: Anki (`genanki`), DOCX, PPTX, PDF, CSV, JSON |
| `api.py` | FastAPI service: uploads, limits, thread-pool offload, temp-file cleanup, middleware |
| `rag.py` | Passages, BM25, Ollama embeddings, reciprocal rank fusion, cited answers and the citation guardrail |
| `main.py`, `app_frame.py`, `verification_hub.py` | Desktop UI (CustomTkinter) |
| `evals/` | Study-pack eval (grounding, duplicates, latency) and the SQuAD 2.0 retrieval + answer eval, both resumable |
| `tests/` | 81 tests: parsers, chunker, JSON parsing, pipeline with a fake LLM, retrieval and the citation guardrail, exporters, API, metrics |

## Development

```bash
pip install -r requirements-dev.txt
pytest --cov                        # 81 tests, a few seconds, no Ollama needed
ruff check . && ruff format --check .
python -m evals.run_eval --model qwen2.5:3b --limit 5
python -m evals.rag_eval --split dev --retrieval-only   # downloads SQuAD 2.0 dev (4 MB) once
```

## Tech stack

Python · Ollama (Qwen2.5, Qwen3-VL, nomic-embed-text) · RAG (BM25 + embeddings, RRF) · FastAPI · pydantic · PyMuPDF · python-docx · python-pptx · pandas ·
genanki · CustomTkinter · pytest · Ruff · Docker / Compose · GitHub Actions
