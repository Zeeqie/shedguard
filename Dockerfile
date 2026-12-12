# Base pinned by digest: the same python:3.12-slim the spike measured (spike/fingerprint.txt).
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
# Runtime deps only; requirements-dev.txt is never copied (.dockerignore).
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY shedguard/ ./shedguard/

# Numeric non-root UID/GID, so Kubernetes runAsNonRoot can verify it.
USER 10001:10001
EXPOSE 8000
# One worker: one process per pod keeps "one pod = one CPU budget" (DECISIONS.md D2).
CMD ["uvicorn", "shedguard.app:app_from_env", "--factory", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-access-log"]
