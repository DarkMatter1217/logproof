# Two images from one file: `app` (default) for the API and the replay worker,
# and `setup`, which downloads the data, loads it and trains the detectors once.
FROM python:3.11-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
WORKDIR /app

# Dependencies first, so code changes do not rebuild them.
# Only runtime dependencies: no dev tools and no MLflow in the image.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-default-groups --no-install-project

COPY src ./src
COPY sql ./sql
RUN uv sync --locked --no-default-groups

# Trained artifacts (Drain3 state and the detector) are not in the image. Locally
# they are mounted (docker-compose.yml); on AWS they are fetched from
# LOGPROOF_ARTIFACTS_URI the first time they are needed.
ENV PATH="/app/.venv/bin:$PATH" \
    LOGPROOF_ARTIFACTS_DIR=/app/artifacts \
    LOGPROOF_DATA_DIR=/data/HDFS_v1


FROM base AS setup
RUN apt-get update && apt-get install -y --no-install-recommends curl unzip && rm -rf /var/lib/apt/lists/*
RUN uv sync --locked --no-default-groups --group train
COPY scripts/download_data.sh ./scripts/
COPY docker/setup.sh ./docker/
CMD ["sh", "docker/setup.sh"]

FROM base AS app
RUN useradd --create-home --uid 10001 app && mkdir -p /app/artifacts && chown app /app/artifacts
USER app

EXPOSE 8000
CMD ["uvicorn", "logproof.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
