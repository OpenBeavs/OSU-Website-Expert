"""Offline helpers for tests."""

from __future__ import annotations


def word_chunker(words_per_chunk: int = 40):
    """A chunker that needs no token table, so tests run without the network."""

    def chunk(text: str) -> list[str]:
        words = text.split()
        return [
            " ".join(words[i : i + words_per_chunk]) for i in range(0, len(words), words_per_chunk)
        ]

    return chunk
