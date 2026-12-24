"""The CUDA gates say which part of mlframe's CUDA.md they come from. The part must exist: a citation of a missing section sends the reader to unrelated text.

No job of this repository checks mlframe out, so the test runs where a checkout lies next to this one (or ``MLFRAME_CUDA_MD`` names the file) and says so when it skips."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_CITATION = re.compile(r"CUDA\.md`*,? (?:sections? )?(\d+)(?:\.(\d+|[a-z])\b)?")


def _document() -> str:
    path = Path(os.environ.get("MLFRAME_CUDA_MD") or ROOT.parent / "mlframe" / "CUDA.md")
    if not path.is_file():
        pytest.skip(f"no mlframe checkout: {path} is not a file")
    return path.read_text(encoding="utf-8")


def missing_parts(text: str, document: str) -> list[str]:
    """The citations in *text* that *document* has no section, or no numbered item of a section, for."""
    bodies = {m.group(1): m.group(2) for m in re.finditer(r"^## (\d+)\. (.*?)(?=^## |\Z)", document, re.MULTILINE | re.DOTALL)}
    out = []
    for m in _CITATION.finditer(text):
        section, item = m.group(1), m.group(2)
        if section not in bodies or (item and not re.search(rf"^(?:### )?(?:{section}\.)?{item}[.) ]", bodies[section], re.MULTILINE)):
            out.append(m.group(0))
    return out


def test_the_reader_of_citations_reads_both_forms() -> None:
    document = "## 2. Contract\n1. a\n3. c\n## 19. Found\n### 19.7 Powers\n"
    assert missing_parts("CUDA.md 2.3, ``CUDA.md`` section 19.7, CUDA.md 2", document) == []
    assert missing_parts("CUDA.md 2.4, CUDA.md section 20, CUDA.md 19.1", document) == ["CUDA.md 2.4", "CUDA.md section 20", "CUDA.md 19.1"]


def test_every_cited_section_exists() -> None:
    document = _document()
    problems = [f"{p.relative_to(ROOT)}: {c}" for p in sorted((ROOT / "src").rglob("*.py")) for c in missing_parts(p.read_text(encoding="utf-8-sig"), document)]
    assert problems == []
