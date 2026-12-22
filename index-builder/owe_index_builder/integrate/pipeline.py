"""Integrate pages into the index: hash, chunk, embed, write.

A page is skipped when the index already holds it with the same content hash
and the same embedding/chunking settings. The hashes live in the index (see
``owe_index``), so the skip works wherever the job runs.

A dry run embeds nothing, writes nothing, and records no hashes. It does not
open the store at all, so it needs no credentials.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from owe_index import Embedder, IndexWriter, PageState
from owe_index_builder.integrate.sources import InputFailure, PageInput
from owe_index_builder.integrate.summary import RunSummary
from owe_index_builder.integrate.text import (
    CHUNK_ENCODING,
    CHUNK_OVERLAP,
    CHUNK_SIZE,
    Chunker,
    chunk_text,
)

log = logging.getLogger("owe-index-builder")

DEFAULT_WORKERS = 10


def index_fingerprint(embedder: Embedder | None) -> str:
    """Names the settings a page was indexed with; a change re-indexes every page.

    A dry run has no embedder, embeds nothing, and records no fingerprint.
    """
    if embedder is None:
        return ""
    return f"{embedder.model}/{embedder.dimension}/{CHUNK_ENCODING}/{CHUNK_SIZE}/{CHUNK_OVERLAP}"


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class _PageResult:
    url: str
    status: str  # updated | unchanged | would_update | failed
    chunks: int = 0
    deleted: int = 0
    stage: str = ""
    error: str = ""
    embedded_tokens: int = 0  # estimated; counted once the embedding call was made


def estimate_tokens(texts: Iterable[str]) -> int:
    """About four characters a token. The embedder reports no count of its own."""
    return sum((len(text) + 3) // 4 for text in texts)


def _process_page(
    page: PageInput,
    *,
    states: dict[str, PageState],
    fingerprint: str,
    embedder: Embedder | None,
    writer: IndexWriter | None,
    chunker: Chunker,
    dry_run: bool,
) -> _PageResult:
    digest = content_hash(page.text)
    previous = states.get(page.url)
    if (
        previous is not None
        and previous.content_hash == digest
        and previous.index_fingerprint == fingerprint
    ):
        return _PageResult(page.url, "unchanged")

    try:
        chunks = chunker(page.text)
    except Exception as exc:  # noqa: BLE001 - reported per page
        return _PageResult(page.url, "failed", stage="chunk", error=str(exc))
    if not chunks:
        return _PageResult(page.url, "failed", stage="chunk", error="page produced no chunks")

    if dry_run:
        return _PageResult(page.url, "would_update", chunks=len(chunks))

    assert embedder is not None and writer is not None
    try:
        embeddings = embedder.embed_documents(chunks)
    except Exception as exc:  # noqa: BLE001
        return _PageResult(page.url, "failed", stage="embed", error=str(exc))
    tokens = estimate_tokens(chunks)

    try:
        result = writer.replace_page(
            url=page.url,
            title=page.title,
            chunks=chunks,
            embeddings=embeddings,
            content_hash=digest,
            index_fingerprint=fingerprint,
        )
    except Exception as exc:  # noqa: BLE001
        # The embedding was made and paid for, whether or not the page was stored.
        return _PageResult(
            page.url, "failed", stage="store", error=str(exc), embedded_tokens=tokens
        )
    return _PageResult(
        page.url, "updated", chunks=result.written, deleted=result.deleted, embedded_tokens=tokens
    )


def integrate(
    pages: Iterable[PageInput],
    *,
    source: str,
    embedder: Embedder | None = None,
    writer: IndexWriter | None = None,
    chunker: Chunker = chunk_text,
    dry_run: bool = False,
    workers: int = DEFAULT_WORKERS,
    input_failures: Iterable[InputFailure] = (),
    empty: int = 0,
    thin_skipped: int = 0,
    scope: str = "",
    crawl_failed: int = 0,
    crawl_domains_blocked: Iterable[str] = (),
    crawl_interrupted: bool = False,
    mode: str = "",
) -> RunSummary:
    """Integrate ``pages`` and return what happened. Never raises for a single page."""
    if not dry_run and (embedder is None or writer is None):
        raise ValueError("integrate() needs an embedder and a writer unless dry_run is set")

    fingerprint = index_fingerprint(embedder)
    summary = RunSummary(
        source=source,
        dry_run=dry_run,
        index_fingerprint=fingerprint,
        empty=empty,
        thin_skipped=thin_skipped,
        scope=scope,
        crawl_failed=crawl_failed,
        crawl_domains_blocked=list(crawl_domains_blocked),
        crawl_interrupted=crawl_interrupted,
        mode=mode,
    )

    # One entry per URL; a later duplicate would only overwrite the earlier one.
    unique: dict[str, PageInput] = {}
    for page in pages:
        unique.setdefault(page.url, page)

    for failure in input_failures:
        summary.add_failure(failure.url, failure.stage, failure.error)
    summary.pages_total = len(unique) + summary.failed

    states: dict[str, PageState] = {}
    if not dry_run:
        assert writer is not None
        states = writer.load_page_states()
        log.info("Loaded %d stored page hash(es) from the index", len(states))

    def work(page: PageInput) -> _PageResult:
        try:
            return _process_page(
                page,
                states=states,
                fingerprint=fingerprint,
                embedder=embedder,
                writer=writer,
                chunker=chunker,
                dry_run=dry_run,
            )
        except Exception as exc:  # noqa: BLE001 - a bug in one page must not hide the rest
            return _PageResult(page.url, "failed", stage="internal", error=repr(exc))

    with ThreadPoolExecutor(max_workers=max(1, workers)) as executor:
        for done, result in enumerate(executor.map(work, unique.values()), 1):
            summary.embedded_tokens += result.embedded_tokens
            if result.status == "updated":
                summary.updated += 1
                summary.chunks_written += result.chunks
                summary.chunks_deleted += result.deleted
            elif result.status == "unchanged":
                summary.unchanged += 1
            elif result.status == "would_update":
                summary.would_update += 1
                summary.chunks_planned += result.chunks
            else:
                summary.add_failure(result.url, result.stage, result.error)
                log.error("FAILED [%s] %s: %s", result.stage, result.url, result.error)
            if done % 100 == 0 or done == len(unique):
                log.info("Processed %d/%d page(s)", done, len(unique))

    return summary.finish()
