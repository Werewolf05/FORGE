FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ASEP_DATABASE_URL=sqlite:////var/lib/asep/asep.db \
    ASEP_ALLOWED_REPO_ROOTS=/repositories \
    ASEP_WORKTREE_ROOT=/var/lib/asep/worktrees

WORKDIR /app
COPY pyproject.toml README.md ./
COPY app ./app
COPY migrations ./migrations
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir setuptools wheel \
    && pip install --no-cache-dir --no-build-isolation '.[postgres]' \
    && useradd --system --uid 10001 --create-home asep \
    && mkdir -p /var/lib/asep /repositories \
    && chown -R asep:asep /app /var/lib/asep /repositories

USER 10001:10001
EXPOSE 8000
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s --retries=5 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/readyz', timeout=2)"
CMD ["sh", "-c", "python -m app.db.migrate && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --timeout-graceful-shutdown 30"]
