"""
api.py: MemoForge REST API.

Exposes the same ingestion -> local LLM -> export pipeline as the desktop app, over HTTP, so it can run
headless in a container, behind a web UI, or inside an automation workflow (n8n, cron, CI).

Run locally:   uvicorn api:app --host 127.0.0.1 --port 8000
Interactive docs at http://127.0.0.1:8000/docs
"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from typing import Literal

import requests
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel, Field

import vlm_pipeline
from exporters import EXPORTERS, CardRecord, SummaryRecord
from ingestion_engine import (
    CorruptedFileError,
    DocumentIngestor,
    EmptyDocumentError,
    ImageOnlyPDFError,
    IngestionError,
    PasswordProtectedError,
    UnsupportedFormatError,
)
from vlm_pipeline import Flashcard, GenerationConfig, GenerationResult, TaskType, VLMPipeline

__version__ = "1.1.0"

logger = logging.getLogger("memoforge.api")
logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")

MAX_UPLOAD_BYTES = int(float(os.environ.get("MEMOFORGE_MAX_UPLOAD_MB", "25")) * 1024 * 1024)
MAX_CHUNKS = int(os.environ.get("MEMOFORGE_MAX_CHUNKS", "40"))
_COPY_BUFFER = 1024 * 1024

app = FastAPI(
    title="MemoForge API",
    version=__version__,
    description="Turn PDF, DOCX, PPTX, XLSX and TXT notes into flashcards and summaries with a local LLM (Ollama).",
)


# ── Schemas ──────────────────────────────────────────────────────────────────

Mode = Literal["flashcards", "summary", "combined"]
_TASKS = {"flashcards": TaskType.FLASHCARDS, "summary": TaskType.SUMMARY, "combined": TaskType.COMBINED}


class FlashcardOut(BaseModel):
    question: str
    answer: str
    difficulty: Literal["easy", "medium", "hard"] = "medium"
    tags: list[str] = Field(default_factory=list)
    chunk_index: int = -1


class ChunkFailure(BaseModel):
    chunk_index: int
    error: str


class PackStats(BaseModel):
    chunks: int
    chunks_succeeded: int
    flashcards: int
    json_first_try_rate: float = Field(
        description="Share of chunks whose first model reply parsed as valid JSON cards."
    )
    fallback_chunks: int = Field(description="Chunks whose cards were recovered from non-JSON output.")
    total_model_calls: int
    latency_seconds: float


class StudyPack(BaseModel):
    request_id: str
    source_name: str
    model: str
    mode: Mode
    flashcards: list[FlashcardOut]
    summaries: list[str]
    failures: list[ChunkFailure]
    stats: PackStats


class ExportRequest(BaseModel):
    source_name: str = "study-pack"
    flashcards: list[FlashcardOut] = Field(default_factory=list)
    summaries: list[str] = Field(default_factory=list)


class Health(BaseModel):
    status: Literal["ok", "degraded"]
    version: str
    ollama_url: str
    ollama_reachable: bool
    default_model: str


# ── Helpers ──────────────────────────────────────────────────────────────────


def _ollama_models() -> list[str] | None:
    """Model names installed in Ollama, or None when Ollama is unreachable."""
    try:
        resp = requests.get(f"{vlm_pipeline.OLLAMA_BASE_URL}/api/tags", timeout=3)
        resp.raise_for_status()
        return [m.get("name", "") for m in resp.json().get("models", [])]
    except requests.RequestException:
        return None


def _model_available(model: str) -> bool:
    models = _ollama_models()
    if models is None:
        raise HTTPException(503, f"Ollama is not reachable at {vlm_pipeline.OLLAMA_BASE_URL}.")
    return any(model == m or m.startswith(model + ":") or model in m for m in models)


async def _save_upload(upload: UploadFile, folder: Path) -> Path:
    """Stream the upload to disk with a hard size cap. Only the extension of the client filename is kept."""
    suffix = Path(upload.filename or "").suffix.lower()
    if suffix not in DocumentIngestor.SUPPORTED_EXTENSIONS:
        allowed = ", ".join(sorted(DocumentIngestor.SUPPORTED_EXTENSIONS))
        raise HTTPException(415, f"Unsupported file type '{suffix or '?'}'. Allowed: {allowed}.")
    target = folder / f"upload{suffix}"
    size = 0
    with target.open("wb") as fh:
        while chunk := await upload.read(_COPY_BUFFER):
            size += len(chunk)
            if size > MAX_UPLOAD_BYTES:
                raise HTTPException(413, f"File is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.")
            fh.write(chunk)
    if size == 0:
        raise HTTPException(422, "The uploaded file is empty.")
    return target


def _ingestion_http_error(exc: IngestionError) -> HTTPException:
    status = {
        UnsupportedFormatError: 415,
        PasswordProtectedError: 422,
        CorruptedFileError: 422,
        EmptyDocumentError: 422,
        ImageOnlyPDFError: 422,
    }.get(type(exc), 422)
    return HTTPException(status, f"{type(exc).__name__}: {exc}")


def _pack_from_results(
    results: list[GenerationResult], *, request_id: str, source_name: str, model: str, mode: Mode, elapsed: float
) -> StudyPack:
    cards = [
        FlashcardOut(
            question=c.question, answer=c.answer, difficulty=c.difficulty, tags=c.tags, chunk_index=r.chunk_index
        )
        for r in results
        for c in r.flashcards
    ]
    failures = [ChunkFailure(chunk_index=r.chunk_index, error=r.error or "") for r in results if not r.succeeded]
    wants_cards = mode in ("flashcards", "combined")
    first_try = sum(1 for r in results if r.succeeded and r.attempts == 1 and not r.used_fallback)
    stats = PackStats(
        chunks=len(results),
        chunks_succeeded=sum(1 for r in results if r.succeeded),
        flashcards=len(cards),
        json_first_try_rate=round(first_try / len(results), 4) if (results and wants_cards) else 0.0,
        fallback_chunks=sum(1 for r in results if r.used_fallback),
        total_model_calls=sum(r.attempts for r in results),
        latency_seconds=round(elapsed, 3),
    )
    return StudyPack(
        request_id=request_id,
        source_name=source_name,
        model=model,
        mode=mode,
        flashcards=cards,
        summaries=[r.summary for r in results if r.summary.strip()],
        failures=failures,
        stats=stats,
    )


# ── Middleware ───────────────────────────────────────────────────────────────


@app.middleware("http")
async def request_context(request: Request, call_next):
    request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
    request.state.request_id = request_id
    started = time.perf_counter()
    response = await call_next(request)
    elapsed_ms = (time.perf_counter() - started) * 1000
    response.headers["x-request-id"] = request_id
    response.headers["x-process-time-ms"] = f"{elapsed_ms:.1f}"
    logger.info(
        "%s %s -> %d in %.1f ms [%s]", request.method, request.url.path, response.status_code, elapsed_ms, request_id
    )
    return response


# ── Routes ───────────────────────────────────────────────────────────────────


@app.get("/health", response_model=Health, tags=["ops"])
def health() -> Health:
    reachable = _ollama_models() is not None
    return Health(
        status="ok" if reachable else "degraded",
        version=__version__,
        ollama_url=vlm_pipeline.OLLAMA_BASE_URL,
        ollama_reachable=reachable,
        default_model=vlm_pipeline.DEFAULT_MODEL_ID,
    )


@app.get("/v1/models", response_model=list[str], tags=["models"])
def list_models() -> list[str]:
    models = _ollama_models()
    if models is None:
        raise HTTPException(503, f"Ollama is not reachable at {vlm_pipeline.OLLAMA_BASE_URL}.")
    return models


@app.post("/v1/study-packs", response_model=StudyPack, tags=["study packs"])
async def create_study_pack(
    request: Request,
    file: UploadFile = File(..., description="PDF, DOCX, PPTX, XLSX or TXT"),
    mode: Mode = Form("combined"),
    max_flashcards: int = Form(8, ge=1, le=30, description="Max cards per chunk"),
    summary_sentences: int = Form(5, ge=1, le=15),
    chunk_size: int = Form(512, ge=64, le=2048, description="Chunk size in words"),
    model: str | None = Form(None, description="Ollama model; defaults to MEMOFORGE_MODEL"),
) -> StudyPack:
    model_id = (model or vlm_pipeline.DEFAULT_MODEL_ID).strip()
    if not _model_available(model_id):
        raise HTTPException(404, f"Model '{model_id}' is not installed in Ollama. Run: ollama pull {model_id}")

    workdir = Path(tempfile.mkdtemp(prefix="memoforge-"))
    try:
        path = await _save_upload(file, workdir)
        ingestor = DocumentIngestor(chunk_size=chunk_size, overlap=min(64, chunk_size // 4))
        try:
            chunks = await run_in_threadpool(ingestor.ingest, path)
        except IngestionError as exc:
            raise _ingestion_http_error(exc) from exc
        if len(chunks) > MAX_CHUNKS:
            raise HTTPException(
                413,
                f"Document produced {len(chunks)} chunks; the limit is {MAX_CHUNKS}. "
                "Split the file or raise MEMOFORGE_MAX_CHUNKS.",
            )

        config = GenerationConfig(
            model_id=model_id,
            task_type=_TASKS[mode],
            max_flashcards=max_flashcards,
            summary_max_sentences=summary_sentences,
        )
        pipeline = VLMPipeline(model_id=model_id)
        pipeline.is_loaded = True  # availability checked above; never auto-install from the API
        started = time.perf_counter()
        results = await run_in_threadpool(pipeline.run, chunks, config)
        elapsed = time.perf_counter() - started
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    return _pack_from_results(
        results,
        request_id=request.state.request_id,
        source_name=file.filename or "upload",
        model=model_id,
        mode=mode,
        elapsed=elapsed,
    )


@app.post(
    "/v1/exports/{fmt}",
    tags=["exports"],
    responses={200: {"content": {m: {} for _, m in EXPORTERS.values()}, "description": "The exported file"}},
)
def export_pack(fmt: Literal["json", "csv", "apkg", "docx", "pptx", "pdf"], pack: ExportRequest) -> Response:
    if not pack.flashcards and not pack.summaries:
        raise HTTPException(422, "Nothing to export: send at least one flashcard or summary.")
    export_fn, mime = EXPORTERS[fmt]
    cards = [
        CardRecord(
            card=Flashcard(
                question=c.question,
                answer=c.answer,
                difficulty=c.difficulty,
                tags=list(c.tags),
                source_chunk_index=c.chunk_index,
            ),
            source_file=pack.source_name,
            chunk_index=c.chunk_index,
        )
        for c in pack.flashcards
    ]
    summaries = [
        SummaryRecord(source_file=pack.source_name, chunk_index=i, summary=s) for i, s in enumerate(pack.summaries)
    ]
    workdir = Path(tempfile.mkdtemp(prefix="memoforge-export-"))
    try:
        out = workdir / f"pack.{fmt}"
        try:
            export_fn(cards, summaries, str(out))
        except (ImportError, RuntimeError) as exc:  # e.g. optional dependency (genanki) missing
            raise HTTPException(501, str(exc)) from exc
        data = out.read_bytes()
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    stem = "".join(ch for ch in Path(pack.source_name).stem if ch.isalnum() or ch in "-_") or "study-pack"
    return Response(
        content=data, media_type=mime, headers={"Content-Disposition": f'attachment; filename="{stem}.{fmt}"'}
    )
