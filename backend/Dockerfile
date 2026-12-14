FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY pyproject.toml uv.lock ./
# Build with --build-arg WITH_ML=1 to include the Hugging Face sentiment model (large image).
ARG WITH_ML=0
RUN if [ "$WITH_ML" = "1" ]; then uv sync --frozen --no-dev --group ml; else uv sync --frozen --no-dev; fi

COPY app ./app

ENV PATH="/app/.venv/bin:$PATH"

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
