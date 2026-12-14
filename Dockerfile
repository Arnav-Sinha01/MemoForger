# MemoForge REST API: small, non-root image. The LLM runs in a separate Ollama container (see docker-compose.yml).
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    OLLAMA_BASE_URL=http://ollama:11434

WORKDIR /app
RUN useradd --create-home --uid 10001 memoforge

COPY requirements-api.txt .
RUN pip install -r requirements-api.txt

COPY api.py exporters.py ingestion_engine.py rag.py vlm_pipeline.py ./

USER memoforge
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"

CMD ["uvicorn", "api:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
