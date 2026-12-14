# MemoForge

[![CI](https://github.com/Arnav-Sinha01/MemoForger/actions/workflows/ci.yml/badge.svg)](https://github.com/Arnav-Sinha01/MemoForger/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

MemoForge turns lecture slides, PDFs, Word files and spreadsheets into flashcards, summaries and Anki decks, and lets
you ask questions about them. Answers come with the passages they were taken from. Everything runs on a local model
through Ollama, so the documents stay on your machine.

There's a desktop app, where you review and edit the cards before exporting, and a REST API that runs in Docker.

```
PDF / DOCX / PPTX / XLSX / TXT ──► parse + chunk ──► local LLM (Ollama) ──► validate + repair ──► review ──► Anki / DOCX / PDF / PPTX / CSV / JSON
```

## How it works

Each format has its own parser (PyMuPDF, python-docx, python-pptx, pandas). The text is split into overlapping word
windows so a sentence cut at a chunk boundary still appears whole in one of them. Pages that are only an image go to a
vision model, and everything else goes to a faster text model.

The model has to reply with JSON in a fixed schema. Replies are cleaned of stray markdown and code fences before
parsing, and a failed or empty reply is retried, up to 3 calls per chunk. An early version quietly turned empty replies
into placeholder cards; a test caught that, and empty replies are now reported as failures.

## Choosing the default model

`python -m evals.run_eval --model <tag>` runs the real pipeline on a fixed set of 20 passages (2,293 words) and saves JSON and
a Markdown table in `evals/results/`. Both models ran with the same settings: at most 5 cards, a 3-sentence summary,
temperature 0.2, on a laptop RTX 3050 (4 GB).

| Metric | `qwen3-vl:2b` (old default) | `qwen2.5:3b` (new default) |
|---|---:|---:|
| Chunks that produced a valid pack | 45% | 100% |
| Valid JSON on the first try | 35% | 100% |
| Model calls per chunk | 2.25 | 1.00 |
| Cards generated | 41 | 87 |
| Grounded cards (≥60% of answer words in the source) | 100% | 90.8% |
| Duplicate questions | 0% | 0% |
| Summary words supported by the source | 73.3% | 66.5% |
| Latency per chunk, p50 / p95 | 31.5 s / 33.4 s | 6.0 s / 7.0 s |

The `qwen3-vl:2b` tag in Ollama is a reasoning model. It often used up the whole token budget thinking and then
returned an empty answer, so more than half the chunks failed and most of the rest needed retries. The plain 3B
instruct model never failed and is 5.3× faster at p50. The vision model is still used for page images. Its grounding
score is higher because it made fewer, more literal cards.

Running this eval also turned up a latency bug. The Ollama URL defaulted to `http://localhost:11434`. On Windows,
`localhost` tries IPv6 (`::1`) first, Ollama only listens on IPv4, and the refused connection cost about 2 s on every
call (2,056 ms vs 15 ms when I timed it). The default is now `127.0.0.1`, which took the 3B model's p50 from 8.5 s to
6.0 s per chunk. The table above was measured after the fix.

## Asking questions about your notes

```bash
curl -s -F "file=@lecture.pdf" http://127.0.0.1:8000/v1/notes          # -> {"notes_id": "...", "passages": 42, "retrieval": "hybrid"}
curl -s -X POST http://127.0.0.1:8000/v1/notes/<notes_id>/ask -H "content-type: application/json" \
     -d '{"question": "Where does the Calvin cycle take place?"}'
# -> {"found": true, "answer": "the stroma", "citations": [{"n": 1, "location": "page 3", "text": "..."}], ...}
```

The code is in `rag.py`:

1. The document is split into 150-word passages with 30 words of overlap. Each passage remembers its page, slide or
   sheet.
2. BM25 and embeddings (`nomic-embed-text` through Ollama) each rank the passages, and reciprocal rank fusion merges
   the two lists. RRF only looks at ranks, so the two kinds of score don't need calibrating against each other. If the
   embedding model isn't installed, search falls back to BM25.
3. The top 4 passages go to the model, numbered. The reply must be JSON with `found`, a short `answer` and the
   `citations` it used. The prompt tells it to check the question for false premises (a name, date or relation the
   notes don't state) and not to use outside knowledge.
4. Citations have to point at passages the model was actually given. If an answer has no valid citation, it's kept
   only if the answer text appears word for word in one of the passages. Otherwise it's withheld.

### How well it works

I tested this on SQuAD 2.0 (`evals/rag_eval.py`). The "notes" are 6 whole Wikipedia articles from the SQuAD 2.0 dev
set, 139 passages after chunking. Three other articles were used while I worked on the prompt and chose `k`, and a
seeded shuffle keeps them separate from the test articles. The test set was run once, with three kinds of question:

- 100 answerable: the answer is somewhere in the notes
- 50 SQuAD "unanswerable": questions written to look answerable from a paragraph when they aren't
- 50 off-notes: real questions about other articles. The model often knows these answers anyway, but the right reply
  is that the notes don't cover them

| Answers (`qwen2.5:3b`, k = 4) | Result |
|---|---:|
| F1 / exact match on answerable questions (official SQuAD scoring) | 0.667 / 0.48 |
| Answer contains a gold answer | 72% |
| Answered rather than declined | 92% |
| A cited passage contains the gold answer | 94.6% |
| Declined off-notes questions | 98% (49 of 50) |
| Declined SQuAD "unanswerable" questions | 56% |
| Generation latency p50 / p95 (RTX 3050, 4 GB) | 1.4 s / 2.3 s |

| Retrieval (638 answerable questions) | Recall@1 | Recall@5 | MRR@10 |
|---|---:|---:|---:|
| BM25 | 0.853 | 0.976 | 0.908 |
| Embeddings only (`nomic-embed-text`) | 0.534 | 0.757 | 0.634 |
| Hybrid with RRF (what the answer test used) | 0.708 | 0.926 | 0.804 |

Plain BM25 beat the embeddings here. SQuAD questions were written by people looking at the paragraph, so they reuse
its words, which suits keyword search. I had fixed hybrid as the default before the test run, so that's what the answer
numbers above use. `/search` takes `mode=bm25|dense|hybrid`, and I'd want a benchmark with reworded questions before
changing the default.

The "unanswerable" number undersells the model a bit. SQuAD marks a question unanswerable for one paragraph, but with
a whole article as the notes, some of them are answered in a different paragraph. In the development set I found both:
answers that really were elsewhere in the notes, and false-premise questions the model fell for.

The one off-notes miss was "What are other alternative names for the French and Indian War?", which got "Jaxsons", a
Jacksonville nickname that's in the notes.

What changed during development: my first, strict prompt declined 38% of answerable questions (F1 0.31). A clearer
prompt raised F1 to 0.50 but cited worse, and only declined 30% of the false-premise questions. Adding the
false-premise check kept F1 at 0.50 and raised citation support from 71% to 91% and declines from 30% to 45%. With
`k = 5` it answered more often but cited worse (62%), so `k` stays at 4.

SQuAD 2.0 (Rajpurkar et al., 2018) is CC BY-SA 4.0 and is downloaded when the eval runs.
`evals/results/rag_test_k4.json` contains its questions and answers and is shared under the same licence.

## REST API

```bash
pip install -r requirements-api.txt
uvicorn api:app --host 127.0.0.1 --port 8000      # OpenAPI docs at /docs
```

| Method | Path | What it does |
|---|---|---|
| `GET` | `/health` | Service and Ollama status (`ok` / `degraded`) |
| `GET` | `/v1/models` | Models installed in Ollama |
| `POST` | `/v1/study-packs` | Upload a document, get cards, a summary and run stats (model calls, first-try JSON rate, fallbacks) |
| `POST` | `/v1/exports/{fmt}` | Turn a study pack into `json`, `csv`, `anki`, `docx`, `pptx` or `pdf` |
| `POST` | `/v1/notes` | Index a document for questions (keyed by a hash of the file, so uploading it again is free) |
| `GET` | `/v1/notes/{id}/search?q=&mode=` | Ranked passages with their BM25 and embedding ranks |
| `POST` | `/v1/notes/{id}/ask` | Answer with citations, or `found: false` if the notes don't cover it |

```bash
curl -s -F "file=@lecture.pdf" -F "mode=combined" -F "max_flashcards=5" \
     http://127.0.0.1:8000/v1/study-packs | jq '.stats'
```

Status codes: `413` file or chunk limit, `415` unsupported type, `422` empty document, `404` unknown model, `503`
Ollama down, `501` export library missing. Limits and models are set with environment variables
(`MEMOFORGE_MAX_UPLOAD_MB`, `MEMOFORGE_MODEL`, `MEMOFORGE_VISION_MODEL`, `OLLAMA_BASE_URL`).

### Docker

```bash
docker compose up --build           # Ollama + API on 127.0.0.1:8000
docker compose exec ollama ollama pull qwen2.5:3b
docker compose exec ollama ollama pull nomic-embed-text   # for /v1/notes; without it search is BM25 only
```

The image is `python:3.11-slim`, runs as a non-root user, has a health check and only installs the API dependencies.

## Desktop app

```powershell
py -3.11 -m venv venv
venv\Scripts\python -m pip install -r requirements.txt
ollama pull qwen2.5:3b              # text model (default)
ollama pull qwen3-vl:2b             # optional, for page images
ollama pull nomic-embed-text        # optional, embeddings for questions (BM25 without it)
venv\Scripts\python main.py
```

`Start MemoForge.ps1` does the same in one go: it creates the venv, installs everything, starts Ollama and opens the
app. `Build-MemoForgeExe.ps1` builds a single `MemoForge.exe` with PyInstaller.

In the app you drop in files, pick flashcards, summary or both, choose the model and limits, and press Generate. The
cards then open in the Verification & Export Hub, where you can edit or filter them before saving to any of the
export formats.

## Code layout

| Module | What's in it |
|---|---|
| `ingestion_engine.py` | Parsers for PDF, DOCX, PPTX, XLSX and TXT, image-only page detection, chunking |
| `vlm_pipeline.py` | Ollama client, text vs vision routing, prompt, JSON parsing and repair, retries, run stats |
| `exporters.py` | Anki (`genanki`), DOCX, PPTX, PDF, CSV and JSON export, no UI code |
| `api.py` | FastAPI service: uploads, limits, thread pool, temp-file cleanup, request logging |
| `rag.py` | Passages, BM25, embeddings, rank fusion, cited answers and the citation check |
| `main.py`, `app_frame.py`, `verification_hub.py` | Desktop UI (CustomTkinter) |
| `evals/` | The study-pack eval and the SQuAD 2.0 retrieval and answer eval. Both save progress and can resume |
| `tests/` | 81 tests using a fake LLM and fake embeddings, so they need no network or Ollama |

## Development

```bash
pip install -r requirements-dev.txt
pytest --cov                        # 81 tests, 79% coverage, a few seconds
ruff check . && ruff format --check .
python -m evals.run_eval --model qwen2.5:3b --limit 5
python -m evals.rag_eval --split dev --retrieval-only   # downloads SQuAD 2.0 dev (about 4 MB) the first time
```

CI runs lint and tests on Python 3.10 and 3.12, then builds the Docker image and checks `/health` in the container.

## Stack

Python, Ollama (Qwen2.5, Qwen3-VL, nomic-embed-text), BM25 + embedding retrieval, FastAPI, pydantic, PyMuPDF,
python-docx, python-pptx, pandas, genanki, CustomTkinter, pytest, Ruff, Docker Compose, GitHub Actions
