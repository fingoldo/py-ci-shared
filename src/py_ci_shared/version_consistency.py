"""Shared check: a package reports one version wherever it states one.

A version lives in several places at once -- ``[project].version`` in pyproject, a ``__version__`` in the
package's ``__init__`` or a ``version.py``, sometimes re-exported -- and each is edited by hand. They drift
without anything failing: the release is tagged from one, ``pip show`` reads another, a bug report quotes a
third. mlframe, realtime_applications and autopsia each carried a copy of this comparison.

Sources are read three ways so no repo needs a shim: pyproject by TOML, files by a ``__version__ = "..."``
regex (no import, so a broken package still reports), and modules by import (for a re-export that only
exists at runtime). ``normalize_separators`` compares ``2026-04-19`` equal to ``2026.04.19`` for a
calendar-version repo whose two sources use different separators by convention.

Usage::

    from py_ci_shared.version_consistency import assert_versions_agree

    def test_version_is_consistent():
        assert_versions_agree(REPO_ROOT, files=["src/pkg/__init__.py"], modules=["pkg"])
"""

from __future__ import annotations

import importlib
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Optional, Union

from ._core import shown_path
from ._toml_compat import tomllib

__all__ = ["assert_versions_agree", "version_sources"]

_VERSION_RE = re.compile(r"""^__version__\s*(?::\s*str\s*)?=\s*["']([^"']+)["']""", re.MULTILINE)


def _pyproject_version(toml: Path, out: dict[str, str], missing: list[str]) -> None:
    if not toml.is_file():
        missing.append("pyproject.toml: file does not exist")
        return
    data = tomllib.loads(toml.read_text(encoding="utf-8-sig"))
    v = data.get("project", {}).get("version")
    if isinstance(v, str):
        out["pyproject.toml [project].version"] = v
    elif "version" in data.get("project", {}).get("dynamic", []):
        missing.append("pyproject.toml: [project].version is dynamic, so it states nothing to compare")
    else:
        missing.append("pyproject.toml: no [project].version")


def _file_version(repo_root: Path, file: Union[str, Path], out: dict[str, str], missing: list[str]) -> None:
    path, rel = repo_root / file, shown_path(file, repo_root)
    if not path.is_file():
        missing.append(f"{rel}: file does not exist")
        return
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        missing.append(f"{rel}: unreadable ({exc})")
        return
    m = _VERSION_RE.search(text)
    if m:
        out[f"{rel} __version__"] = m.group(1)
    else:
        missing.append(f'{rel}: no `__version__ = "..."` line')


def version_sources(
    repo_root: Path,
    *,
    files: Iterable[Union[str, Path]] = (),
    modules: Iterable[str] = (),
    pyproject: bool = True,
    problems: Optional[list[str]] = None,
) -> dict[str, str]:
    """``{source label: version}`` for every source that states one.

    Every source the caller NAMED (each file, each module, and pyproject when ``pyproject=True``) that is missing,
    unreadable, or states no version is appended to *problems* when a list is given: a typo'd path must not
    simply leave the comparison one source shorter.
    """
    out: dict[str, str] = {}
    missing: list[str] = []
    if pyproject:
        _pyproject_version(repo_root / "pyproject.toml", out, missing)
    for file in files:
        _file_version(repo_root, file, out, missing)
    for name in modules:
        v = getattr(importlib.import_module(name), "__version__", None)
        if isinstance(v, str):
            out[f"{name}.__version__"] = v
        else:
            missing.append(f"{name}: no string __version__ attribute")
    if problems is not None:
        problems.extend(missing)
    return out


def _norm(v: str, normalize_separators: bool) -> str:
    return re.sub(r"[-._]", ".", v.strip()) if normalize_separators else v.strip()


def assert_versions_agree(
    repo_root: Path,
    *,
    files: Iterable[Union[str, Path]] = (),
    modules: Iterable[str] = (),
    pyproject: bool = True,
    normalize_separators: bool = False,
    min_sources: int = 2,
) -> None:
    """Fail when the sources disagree, or when fewer than *min_sources* state a version at all.

    ``min_sources`` is the guard against a comparison of one: a regex that stopped matching leaves a single
    source, which always "agrees" with itself.
    """
    import pytest

    missing: list[str] = []
    sources = version_sources(repo_root, files=files, modules=modules, pyproject=pyproject, problems=missing)
    if missing:
        pytest.fail("version source(s) that were asked for and state no version:\n  " + "\n  ".join(missing))
    if len(sources) < min_sources:
        pytest.fail(f"only {len(sources)} version source(s) found ({sorted(sources)}); expected at least {min_sources}, so nothing is being compared")
    if len({_norm(v, normalize_separators) for v in sources.values()}) > 1:
        pytest.fail("the version disagrees across its sources:\n  " + "\n  ".join(f"{k} = {v!r}" for k, v in sources.items()))
