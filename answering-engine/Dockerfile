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
# agent.json. The folder name is the A2A address: /a2a/osu_rag_agent.
COPY answering-engine/agents/ /app/agents/

RUN adduser --disabled-password --gecos "" appuser
USER appuser
ENV PATH="/app/.venv/bin:$PATH"

EXPOSE 8080

# The same command as before the restructure, and the one to run locally:
#   /a2a/osu_rag_agent                               (JSON-RPC endpoint)
#   /a2a/osu_rag_agent/.well-known/agent-card.json   (agent card)
CMD ["adk", "api_server", "--port=8080", "--host=0.0.0.0", "--a2a", "/app/agents"]
