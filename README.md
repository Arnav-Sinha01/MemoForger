# MemoForge

[![CI](https://github.com/Arnav-Sinha01/MemoForger/actions/workflows/ci.yml/badge.svg)](https://github.com/Arnav-Sinha01/MemoForger/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%20%7C%203.12-3776ab)
![Coverage](https://img.shields.io/badge/core%20coverage-76%25-brightgreen)
![Runs offline](https://img.shields.io/badge/LLM-local%20via%20Ollama-success)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

**Turn lecture slides, PDFs, Word files and spreadsheets into flashcards, summaries and Anki decks, using a
local LLM.** It ships as a desktop app (review and edit before you export) and as a REST API with Docker.
Documents never leave your machine.

```
PDF / DOCX / PPTX / XLSX / TXT ──► parse + chunk ──► local LLM (Ollama) ──► validate + repair ──► review ──► Anki / DOCX / PDF / PPTX / CSV / JSON
```

## Highlights

- **Document AI pipeline**: format-aware parsers (PyMuPDF, python-docx, python-pptx, pandas). Word-window
  chunking with overlap, so context carries across chunk boundaries. Image-only pages route to a vision model and text routes to a faster text model.
- **Structured output you can trust**: the model must return a JSON schema. Replies are parsed, cleaned of
  code/markdown artefacts, and failed or empty replies are retried (up to 3 calls). Empty or "thinking-only" replies are detected and surfaced,
  never silently turned into placeholder cards (a bug the test suite caught and that is now fixed).
- **Measured, not guessed**: an offline eval harness scores grounding, JSON reliability, duplicates and
  latency on 20 passages. It drove the choice of default model (see below).
- **Two front ends, one core**: CustomTkinter desktop app with a verification hub, and a FastAPI service
  with typed responses, upload limits, request IDs and proper status codes.
- **Production hygiene**: 66 pytest tests (fake LLM, no network), Ruff lint and format, GitHub Actions on
  Python 3.10 and 3.12, a non-root Docker image with a health check, and Docker Compose with Ollama.

## Eval: choosing the default model

`python -m evals.run_eval --model <tag>` runs the real pipeline over 20 original passages (2,293 words).
It writes JSON and a Markdown table to `evals/results/`. Same settings for both: 5 cards max,
3-sentence summary, temperature 0.2, local RTX 3050 (4 GB).

| Metric | `qwen3-vl:2b` (previous default) | **`qwen2.5:3b` (new default)** |
|---|---:|---:|
| Chunks that produced a valid pack | 60% | **100%** |
| Valid JSON on the first try | 30% | **100%** |
| Model calls per chunk | 2.15 | **1.00** |
| Cards generated | 50 | **87** |
| Grounded cards (≥60% of answer words in the source) | 92.0% | 86.2% |
| Duplicate questions | 0% | 0% |
| Summary words supported by the source | 62.6% | 63.5% |
| Latency per chunk, p50 / p95 | 27.2 s / 37.8 s | **8.5 s / 10.0 s** |

**Finding:** Ollama's default `qwen3-vl:2b` tag is a *reasoning* model. It often spent the whole token budget
on hidden thinking and returned an empty answer, so 40% of chunks failed and the rest needed retries.
A plain 3B instruct model is 3.2× faster at p50 and never failed. The vision model is still used, but only
where it is needed: page images. Its slightly higher grounding rate comes from producing fewer, more literal cards.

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
```

The image is `python:3.11-slim`, runs as a non-root user, has a `HEALTHCHECK`, and installs only the API dependencies.

## Desktop app

```powershell
py -3.11 -m venv venv
venv\Scripts\python -m pip install -r requirements.txt
ollama pull qwen2.5:3b              # text model (default)
ollama pull qwen3-vl:2b             # optional: for page images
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
| `main.py`, `app_frame.py`, `verification_hub.py` | Desktop UI (CustomTkinter) |
| `evals/` | Dataset, metrics (grounding, duplicates, percentiles) and the eval runner |
| `tests/` | 66 tests: parsers, chunker, JSON parsing, pipeline with a fake LLM, exporters, API, metrics |

## Development

```bash
pip install -r requirements-dev.txt
pytest --cov                        # 66 tests, about 3 s, no Ollama needed
ruff check . && ruff format --check .
python -m evals.run_eval --model qwen2.5:3b --limit 5
```

## Tech stack

Python · Ollama (Qwen2.5, Qwen3-VL) · FastAPI · pydantic · PyMuPDF · python-docx · python-pptx · pandas ·
genanki · CustomTkinter · pytest · Ruff · Docker / Compose · GitHub Actions
