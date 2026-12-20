FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    FASTEMBED_CACHE_PATH=/app/.fastembed

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

# Bake the embedding model into the image so the first request / job is fast.
RUN python -c "from fastembed import TextEmbedding; TextEmbedding('sentence-transformers/all-MiniLM-L6-v2', cache_dir='/app/.fastembed')"

COPY msg_rag ./msg_rag
WORKDIR /app/msg_rag

# API server by default. The cron service overrides this with: python jobs.py
CMD ["sh", "-c", "uvicorn apis:app --host 0.0.0.0 --port ${PORT:-8000}"]
