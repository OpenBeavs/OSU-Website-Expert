"""The structure's rules, checked against the source and the lock file.

1. Neither deployable imports the other; both may import the index.
2. The embedding model and vector size are written down once, in the embedder that uses them.
   Neither deployable names a store or an embedder; IndexSettings chooses them.
3. The answering engine's dependencies include nothing from the scraper.
"""

from __future__ import annotations

import ast
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
PACKAGES = {
    "owe_index": REPO / "index" / "owe_index",
    "owe_index_builder": REPO / "index-builder" / "owe_index_builder",
    "owe_answering_engine": REPO / "answering-engine" / "owe_answering_engine",
}


def imported_modules(folder: Path) -> set[str]:
    names: set[str] = set()
    for path in folder.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names.add(node.module.split(".")[0])
    return names


def test_the_index_imports_neither_deployable():
    assert not imported_modules(PACKAGES["owe_index"]) & {
        "owe_index_builder",
        "owe_answering_engine",
    }


def test_the_index_builder_does_not_import_the_answering_engine():
    imports = imported_modules(PACKAGES["owe_index_builder"])
    assert "owe_answering_engine" not in imports
    assert "google.adk" not in imports and "a2a" not in imports


def test_the_answering_engine_does_not_import_the_index_builder_or_scraper_libraries():
    imports = imported_modules(PACKAGES["owe_answering_engine"])
    # The Model decides nothing about the sequence, so no agent framework belongs here.
    assert "adk" not in imports
    assert "owe_index_builder" not in imports
    assert not imports & {
        "bs4",
        "requests",
        "lxml",
        "tiktoken",
        "langchain_text_splitters",
        "playwright",
    }


def test_neither_subsystem_names_a_store_or_an_embedder():
    # Each asks owe_index.IndexSettings for its store and embedder, so a new
    # database or model changes the index package and neither subsystem.
    for name in ("owe_index_builder", "owe_answering_engine"):
        source = "\n".join(p.read_text(encoding="utf-8") for p in PACKAGES[name].rglob("*.py"))
        assert "owe_index.stores" not in source, f"{name} names a store"
        assert "owe_index.embedders" not in source, f"{name} names an embedder"


def test_only_the_index_talks_to_the_store_and_the_embedding_service():
    for name in ("owe_index_builder", "owe_answering_engine"):
        source = "\n".join(p.read_text(encoding="utf-8") for p in PACKAGES[name].rglob("*.py"))
        assert "google.cloud" not in source, f"{name} imports Firestore directly"
        assert "psycopg" not in source, f"{name} talks to PostgreSQL directly"
        assert "embed_content" not in source, f"{name} calls the embedding API directly"
    # Google GenAI is imported in one more place: the Answering Engine's own
    # provider for the answering Model, which embeds nothing.
    importers = sorted(
        path.relative_to(REPO).as_posix()
        for name in ("owe_index_builder", "owe_answering_engine")
        for path in PACKAGES[name].rglob("*.py")
        if "from google import genai" in path.read_text(encoding="utf-8")
    )
    assert importers == ["answering-engine/owe_answering_engine/models/genai.py"]


def test_the_answering_engine_names_no_model():
    # The deployment's configuration file names the Model for each purpose.
    source = "\n".join(
        p.read_text(encoding="utf-8") for p in PACKAGES["owe_answering_engine"].rglob("*.py")
    )
    for name in ("gemini-", "gpt-", "claude-"):
        assert name not in source, f"the Answering Engine's code names a Model ({name})"


def test_the_embedding_model_and_size_are_defined_once():
    definitions = []
    for path in REPO.rglob("*.py"):
        relative = path.relative_to(REPO).as_posix()
        if relative.startswith((".venv/", "tests/")) or "/tests/" in relative:
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"gemini-embedding|text-embedding", line) and not line.lstrip().startswith(
                "#"
            ):
                definitions.append(f"{relative}:{number}")
            if re.match(r"\s*EMBEDDING_(MODEL|DIMENSION)\s*=", line):
                definitions.append(f"{relative}:{number}")
    files = {entry.rsplit(":", 1)[0] for entry in definitions}
    assert files == {"index/owe_index/embedders/genai.py"}, definitions
    assert len(set(definitions)) == 2, definitions


def _locked_dependencies(package: str) -> set[str]:
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not installed")
    result = subprocess.run(
        [uv, "export", "--frozen", "--no-dev", "--no-hashes", "--no-emit-workspace",
         "--package", package],
        cwd=REPO, capture_output=True, text=True, check=True,
    )  # fmt: skip
    return {
        re.split(r"[=<>!~ ;\[]", line, maxsplit=1)[0].lower()
        for line in result.stdout.splitlines()
        if line and not line.startswith(("#", " ", "-"))
    }


def test_the_answering_engine_image_carries_no_scraper_dependencies():
    locked = _locked_dependencies("owe-answering-engine")
    assert "a2a-sdk" in locked and "uvicorn" in locked and "httpx" in locked
    assert "google-adk" not in locked  # the Model no longer decides whether to search
    assert not locked & {
        "beautifulsoup4", "lxml", "playwright", "tiktoken", "langchain-text-splitters",
    }  # fmt: skip


def test_the_index_builder_carries_no_agent_framework():
    locked = _locked_dependencies("owe-index-builder")
    assert "beautifulsoup4" in locked and "tiktoken" in locked
    assert not locked & {"google-adk", "a2a-sdk", "fastapi", "uvicorn"}


def test_the_lock_file_pins_the_a2a_contract_production_serves():
    lock = (REPO / "uv.lock").read_text(encoding="utf-8")
    assert 'name = "google-adk"' not in lock
    assert re.search(r'name = "a2a-sdk"\nversion = "0\.3\.26"', lock)
