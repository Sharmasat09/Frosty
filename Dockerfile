# couple-backend/Dockerfile
FROM python:3.14-slim

# Install uv from the official Astral image
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

# Copy dependency files first for Docker layer caching
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Copy application source
COPY app ./app

EXPOSE 8000

# Run FastAPI in production mode (supports cloud $PORT env var)
CMD ["sh", "-c", ".venv/bin/fastapi run app/main.py --host 0.0.0.0 --port ${PORT:-8000}"]