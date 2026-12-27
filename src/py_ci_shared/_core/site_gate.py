"""The verdict shared by the gates whose findings each come from one file: raise on any, or compare them with a baseline."""

from __future__ import annotations

from collections.abc import Collection
from fnmatch import fnmatch
from pathlib import Path
from typing import Optional, Union

from .baseline import Baseline
from .findings import Finding
from .perfile import FileCheck
from .scan import ParsedFile

__all__ = ["reporting", "wanted"]


def wanted(parsed: ParsedFile, exclude_parts: "Collection[str]", file_patterns: "Collection[str]" = ()) -> bool:
    """False for a file with a path component in *exclude_parts*, or whose name matches none of *file_patterns* (when given)."""
    parts = parsed.rel.split("/")
    if not set(exclude_parts).isdisjoint(parts):
        return False
    return not file_patterns or any(fnmatch(parts[-1], pattern) for pattern in file_patterns)


def reporting(check: FileCheck, *, gate: str, guidance: str, baseline_path: Optional[Union[str, Path]], refresh: bool) -> FileCheck:
    """*check*, whose result is a list of findings, failing on any finding, or with *baseline_path* on one the baseline does not accept."""

    def report(found: "list[Finding]") -> None:
        if baseline_path is not None:
            baseline = Baseline(baseline_path, gate=gate, refresh_command=f"PY_CI_SHARED_REFRESH={gate}")
            baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
            return
        if found:
            raise AssertionError(f"{len(found)} {gate} finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))

    return check.then(report)
