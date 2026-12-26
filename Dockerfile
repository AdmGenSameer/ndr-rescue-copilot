# Stage 1: Build React + Vite + Tailwind frontend SPA
FROM node:22-alpine AS frontend-builder

WORKDIR /frontend

COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

COPY frontend/ ./
RUN npm run build


# Stage 2: Python 3.12 runtime serving FastAPI API, WebSockets, and built SPA
FROM python:3.12-slim AS runtime

COPY --from=ghcr.io/astral-sh/uv:0.6 /uv /bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    STATIC_DIR=/app/static

WORKDIR /app

# Install locked Python dependencies first for better layer caching
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Copy backend source and Alembic migrations
COPY backend/alembic.ini ./
COPY backend/migrations ./migrations
COPY backend/app ./app
RUN uv sync --frozen --no-dev

# The published evaluation report (totals only), shown at /eval
COPY eval/published_report.json ./eval/published_report.json
ENV EVAL_REPORT_PATH=/app/eval/published_report.json

# Copy built frontend SPA into STATIC_DIR
COPY --from=frontend-builder /frontend/dist /app/static

EXPOSE 8000

HEALTHCHECK --interval=10s --timeout=5s --start-period=20s --retries=5 \
    CMD ["uv", "run", "--no-sync", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3).read()"]

CMD ["sh", "-c", "uv run --no-sync alembic upgrade head && exec uv run --no-sync uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips='*' --no-access-log"]
