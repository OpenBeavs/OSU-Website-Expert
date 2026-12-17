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

RUN adduser --disabled-password --gecos "" appuser
USER appuser
ENV PATH="/app/.venv/bin:$PATH"

EXPOSE 8080

# Serves:
#   /a2a/osu_website_expert                               (JSON-RPC endpoint)
#   /a2a/osu_website_expert/.well-known/agent-card.json   (agent card)
#
# The server keeps nothing on disk, so it runs as a user who can write nowhere.
# Its configuration is the file named by OWE_CONFIG, with the keys and the
# database address in the environment; without them it still starts and serves
# its card, and a question fails with what is missing.
#
# tests/test_a2a_contract.py checks this command against the package's entry point.
CMD ["owe-answering-engine", "--host=0.0.0.0", "--port=8080"]
