# Stage 1: Build React + TypeScript Frontend
FROM node:22-alpine AS frontend-builder
WORKDIR /src/frontend
COPY frontend/package.json frontend/tsconfig.json frontend/vite.config.ts frontend/index.html ./
RUN npm install --no-audit --no-fund
COPY frontend/src ./src
RUN npm run build

# Stage 2: Python 3.12 Backend + Static SPA
FROM python:3.12-slim AS runtime

RUN apt-get update && apt-get install -y --no-install-recommends \
    git ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app
COPY backend/pyproject.toml ./backend/
COPY backend/app ./backend/app
COPY --from=frontend-builder /src/frontend/dist ./frontend/dist

WORKDIR /app/backend
RUN uv sync --no-dev

ENV COLAB_HUB_HOST=0.0.0.0 \
    COLAB_HUB_PORT=8000 \
    COLAB_HUB_DATA_DIR=/data \
    COLAB_HUB_FRONTEND_DIST_DIR=/app/frontend/dist \
    COLAB_HUB_COOKIE_SECURE=auto \
    PYTHONUNBUFFERED=1

VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/api/health || exit 1

CMD ["uv", "run", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
