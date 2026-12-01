# Cloud Run image for the API (Upload API now; MCP server from Phase 2).
# Built and pushed by .github/workflows/deploy-api.yml — never built on a laptop.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.11.32 /uv /bin/uv

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv

WORKDIR /app

# Dependencies first (cached layer), runtime deps only.
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-default-groups --no-install-project

# Application code. Workers and tests are not part of this image.
COPY shared ./shared
COPY api ./api

RUN useradd --create-home --uid 10001 app && chown -R app /app
USER app

# Cloud Run injects PORT (default 8080).
CMD ["sh", "-c", "exec /app/.venv/bin/uvicorn api.main:app --host 0.0.0.0 --port ${PORT:-8080}"]
