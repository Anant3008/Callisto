FROM ghcr.io/astral-sh/uv:0.11.32 AS uv

FROM python:3.12-slim-bookworm AS dependencies
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_PYTHON_DOWNLOADS=never UV_NO_CACHE=1
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

FROM python:3.12-slim-bookworm
WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=10000
RUN groupadd --gid 10001 callisto \
    && useradd --uid 10001 --gid 10001 --create-home callisto
COPY --from=dependencies /app/.venv /app/.venv
COPY callisto/ ./callisto/
USER callisto
EXPOSE 10000
CMD ["sh", "-c", "exec uvicorn callisto.main:app --host 0.0.0.0 --port \"$PORT\" --workers 1"]
