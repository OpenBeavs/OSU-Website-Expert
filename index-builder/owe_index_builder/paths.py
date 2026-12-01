"""Where the index builder finds its inputs and writes its outputs.

Inputs (the seed list and the exclusion list) live beside the package in
``index-builder/``. Outputs go to the working directory, so a run never
writes into the source tree. Each can be overridden by environment variable.
"""

from __future__ import annotations

import os
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent.parent  # index-builder/


def _from_env(name: str, default: Path) -> Path:
    value = os.environ.get(name, "").strip()
    return Path(value) if value else default


SEEDS_FILE = _from_env("OWE_SEEDS_FILE", PACKAGE_ROOT / "seeds.txt")
EXCLUSIONS_FILE = _from_env("OWE_EXCLUSIONS_FILE", PACKAGE_ROOT / "exclusions.txt")
CRAWL_OUTPUT_FILE = _from_env("OWE_CRAWL_OUTPUT", Path.cwd() / "discovered_urls.json")
CRAWL_CTRL_FILE = _from_env("OWE_CRAWL_CTRL_FILE", Path.cwd() / "crawl_ctrl.txt")
