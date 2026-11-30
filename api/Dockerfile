FROM python:3.12-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /usr/local/bin/uv

WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project --no-cache --python /usr/local/bin/python3.12

COPY alembic.ini ./
COPY migrations/ ./migrations/
COPY app/ ./app/
USER 65534:65534
EXPOSE 8000
CMD ["sh", "-ec", "if [ -n \"${PGPASSWORD_FILE:-}\" ]; then PGPASSWORD=$(cat \"$PGPASSWORD_FILE\"); export PGPASSWORD; fi; alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 2"]
