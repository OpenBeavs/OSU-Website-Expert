# The answering engine's image. Build from the repository root, because it
# copies index/ and the workspace lock file:
#
#   docker build -f answering-engine/Dockerfile -t owe-answering-engine .
#
# Dependencies come from uv.lock, so every build installs the same versions.

FROM python:3.11-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PYTHONUNBUFFERED=1

WORKDIR /app

# The workspace: the lock file, the index, and this package. The index
# builder's pyproject.toml is copied only because the lock file names it as a
# workspace member; none of its code or dependencies are installed.
COPY pyproject.toml uv.lock ./
COPY index-builder/pyproject.toml index-builder/pyproject.toml
COPY index/ index/
COPY answering-engine/pyproject.toml answering-engine/pyproject.toml
COPY answering-engine/owe_answering_engine/ answering-engine/owe_answering_engine/

RUN uv sync --frozen --no-dev --no-editable --package owe-answering-engine

# `adk api_server --a2a` serves each folder under /app/agents that holds an
# agent.json. The folder name is the A2A address: /a2a/osu_website_expert.
COPY answering-engine/agents/ /app/agents/

RUN adduser --disabled-password --gecos "" appuser
USER appuser
ENV PATH="/app/.venv/bin:$PATH"

EXPOSE 8080

# Serves:
#   /a2a/osu_website_expert                               (JSON-RPC endpoint)
#   /a2a/osu_website_expert/.well-known/agent-card.json   (agent card)
#
# --no_use_local_storage keeps sessions in memory. Without it, ADK writes a
# session database under the agents folder, which this image deliberately
# leaves owned by root and read-only to appuser: the card would be served but
# every question would fail. ADK already switches to in-memory sessions by
# itself on Cloud Run; the flag makes every other host behave the same way.
# OpenBeavs starts a fresh conversation on each request, so nothing is lost.
#
# tests/test_a2a_contract.py builds its app from this exact command.
CMD ["adk", "api_server", "--port=8080", "--host=0.0.0.0", "--a2a", "--no_use_local_storage", "/app/agents"]
