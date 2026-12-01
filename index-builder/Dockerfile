# The index builder's image, for running the scheduled job outside GitHub
# Actions (for example as a Cloud Run Job). Build from the repository root,
# because it copies index/ and the workspace lock file:
#
#   docker build -f index-builder/Dockerfile -t owe-index-builder .
#
# Nothing uses this image yet: GitHub Actions runs the job from source today.

FROM python:3.11-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY pyproject.toml uv.lock ./
COPY answering-engine/pyproject.toml answering-engine/pyproject.toml
COPY index/ index/
COPY index-builder/pyproject.toml index-builder/pyproject.toml
COPY index-builder/owe_index_builder/ index-builder/owe_index_builder/

RUN uv sync --frozen --no-dev --no-editable --package owe-index-builder

COPY index-builder/seeds.txt index-builder/exclusions.txt /app/
ENV OWE_SEEDS_FILE=/app/seeds.txt \
    OWE_EXCLUSIONS_FILE=/app/exclusions.txt

RUN adduser --disabled-password --gecos "" appuser && mkdir /work && chown appuser /work
USER appuser
WORKDIR /work
ENV PATH="/app/.venv/bin:$PATH"

# Crawl, then integrate what was crawled. Exit codes: 0 ok, 1 failed, 2 partial.
ENTRYPOINT ["owe-index-builder"]
CMD ["run"]
