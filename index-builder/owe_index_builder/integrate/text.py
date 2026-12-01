"""Cleaning and chunking. Unchanged from the original pipeline."""

from __future__ import annotations

import re
from collections.abc import Callable

CHUNK_SIZE = 512  # tokens
CHUNK_OVERLAP = 64  # tokens
CHUNK_ENCODING = "cl100k_base"

# Tags whose entire subtree is stripped from the HTML before text extraction.
BOILERPLATE_TAGS: tuple[str, ...] = (
    "nav",
    "footer",
    "header",
    "script",
    "style",
    "noscript",
    "aside",
    "form",
    "iframe",
)

Chunker = Callable[[str], list[str]]


def clean_and_extract(html: str) -> tuple[str, str]:
    """Strip boilerplate tags; return ``(title, cleaned_body_text)``."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "lxml")

    title_tag = soup.find("title")
    title = title_tag.get_text(strip=True) if title_tag else "Untitled"

    for tag_name in BOILERPLATE_TAGS:
        for tag in soup.find_all(tag_name):
            tag.decompose()

    text = soup.get_text(separator="\n")
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"[ \t]+", " ", text)
    return title, text.strip()


def chunk_text(text: str) -> list[str]:
    """Split text into token-counted chunks.

    The first call downloads the ``cl100k_base`` token table if it is not
    already cached on the machine.
    """
    from langchain_text_splitters import RecursiveCharacterTextSplitter

    splitter = RecursiveCharacterTextSplitter.from_tiktoken_encoder(
        encoding_name=CHUNK_ENCODING,
        chunk_size=CHUNK_SIZE,
        chunk_overlap=CHUNK_OVERLAP,
    )
    return splitter.split_text(text)
