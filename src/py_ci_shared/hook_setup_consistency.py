"""The hook setup, the tools the hooks start and ``MANIFEST.in`` agree with what they describe.

Four rules, each with a finding of the pyutilz audit of 2026-12-22 behind it:

* ``hook-stage-not-installed``: a hook of a stage other than ``pre-commit`` is never installed by plain ``pre-commit install``. The config names the stage
  in ``default_install_hook_types``, or a setup text says ``--hook-type <stage>``.
* ``unpinned-tool-run``: ``uvx X`` or ``pipx run X`` without a version runs whatever is newest, in a hook or a workflow.
* ``undeclared-hook-module``: a hook starts ``python -m X`` and no dependency, extra, dependency group, requirements file, ``additional_dependencies``
  entry or documented ``pip install`` line brings ``X``.
* ``manifest-misses-file``: a tracked file below a directory that ``MANIFEST.in`` collects with ``recursive-include`` matches none of its patterns, so the
  sdist lacks it.

A setup text is any ``*.md`` or ``*.rst`` at the root or under ``docs``, or a comment of the hook config. A hook line that is right for a reason the rules
cannot see is listed in *allow* (finding message substring mapped to the reason); an entry nothing needs is itself a finding.

Usage in a consumer's meta test::

    from py_ci_shared.hook_setup_consistency import assert_hook_setup_consistency

    def test_hook_setup_matches_what_it_describes():
        assert_hook_setup_consistency(REPO)
"""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Optional, Union

from ._core.corpus import iter_files_pruned
from ._core import EmptyScanError, Finding, read_source
from ._core.corpus import git_listing
from ._core.documents import yaml_of
from ._ci_install_parts import Repo, norm
from ._ci_markers import is_stdlib
from ._import_names import BUILTIN_ALIASES
from .ci_install_covers_conftest import _declared

__all__ = ["assert_hook_setup_consistency", "find_hook_setup_consistency"]

_CONFIG = ".pre-commit-config.yaml"
_RUN_RE = re.compile(r"\b(?:uvx|pipx\s+run)\s+((?:--\S+\s+)*)([A-Za-z0-9._\[\]-]+)(\S*)")
_MODULE_RE = re.compile(r"\bpython[0-9.]*(?:\s+-[A-Za-z]+)*?\s+-m\s+([A-Za-z_][A-Za-z0-9_.]*)")
_PIP_LINE_RE = re.compile(r"pip\s+install\s+(.+)")
_REQUIREMENT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def _setup_texts(root: Path) -> str:
    paths = [*root.glob("*.md"), *root.glob("*.rst"), *root.glob("docs/**/*.md"), *root.glob("docs/**/*.rst")]
    comments = [line for line in read_source(root / _CONFIG).splitlines() if line.lstrip().startswith("#")] if (root / _CONFIG).is_file() else []
    return "\n".join([*(read_source(path) for path in sorted(paths)), *comments])


def _hooks(config: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [hook for repo in config.get("repos") or [] for hook in repo.get("hooks") or []]


def _line_of(text: str, needle: str) -> int:
    return next((number for number, line in enumerate(text.splitlines(), 1) if needle in line), 1)


def _stage_findings(config: Mapping[str, Any], text: str, docs: str) -> list[Finding]:
    installed = {"pre-commit", "commit", "manual", *(config.get("default_install_hook_types") or [])}
    default = config.get("default_stages") or []
    out: list[Finding] = []
    for hook in _hooks(config):
        for stage in hook.get("stages") or default:
            stage = "pre-push" if stage == "push" else stage
            if stage not in installed and f"--hook-type {stage}" not in docs and f"-t {stage}" not in docs:
                installed.add(stage)  # one finding per stage
                out.append(Finding(_CONFIG, _line_of(text, f"id: {hook.get('id')}"), "hook-stage-not-installed",
                                   f"hook {hook.get('id')!r} runs at {stage!r}, which `pre-commit install` does not install: add it to "
                                   "default_install_hook_types or name --hook-type in a setup text"))  # fmt: skip
    return out


def _unpinned(rel: str, text: str) -> list[Finding]:
    out: list[Finding] = []
    for number, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        for match in _RUN_RE.finditer(line):
            options, tool, rest = match.groups()
            if "--from" not in options and "==" not in rest and not rest.startswith("@"):
                out.append(Finding(rel, number, "unpinned-tool-run", f"`{match.group(0).strip()}` runs the newest {tool}: give it a version"))
    return out


def _provided_names(root: Path, config: Mapping[str, Any], docs: str) -> set[str]:
    names = set(_declared(Repo(root.resolve())))
    lines = [line for path in root.glob("requirements*.txt") for line in read_source(path).splitlines() if not line.lstrip().startswith(("#", "-"))]
    lines += [part for match in _PIP_LINE_RE.finditer(docs) for part in match.group(1).split() if not part.startswith("-")]
    lines += [dependency for hook in _hooks(config) for dependency in hook.get("additional_dependencies") or []]
    for line in lines:
        found = _REQUIREMENT_RE.match(line.strip().strip("\"'"))
        if found:
            names.add(norm(found.group()))
    return names


def _module_findings(root: Path, config: Mapping[str, Any], text: str, docs: str) -> list[Finding]:
    provided = _provided_names(root, config, docs)
    out: list[Finding] = []
    for hook in _hooks(config):
        entry = " ".join([str(hook.get("entry") or ""), *map(str, hook.get("args") or [])])
        for match in _MODULE_RE.finditer(entry):
            top = match.group(1).split(".")[0]
            local = (root / top).exists() or (root / f"{top}.py").exists() or (root / "src" / top).exists()
            alias = BUILTIN_ALIASES.get(top, top)
            wanted = {norm(name) for name in ([alias] if isinstance(alias, str) else alias)} | {norm(top)}
            if not (is_stdlib(top) or top == "pip" or local or wanted & provided):
                out.append(Finding(_CONFIG, _line_of(text, f"-m {match.group(1)}"), "undeclared-hook-module",
                                   f"hook {hook.get('id')!r} starts `python -m {match.group(1)}`, and nothing declared or documented installs {top!r}"))  # fmt: skip
    return out


def _manifest_findings(root: Path) -> list[Finding]:
    manifest = root / "MANIFEST.in"
    if not manifest.is_file():
        return []
    collected: dict[str, list[str]] = {}
    excluded: list[str] = []
    for line in read_source(manifest).splitlines():
        words = line.split()
        if len(words) > 2 and words[0] == "recursive-include":
            collected.setdefault(words[1].rstrip("/"), []).extend(words[2:])
        elif len(words) > 1 and words[0] == "global-exclude":
            excluded.extend(words[1:])
        elif len(words) > 1 and words[0] == "prune":
            excluded.append(words[1].rstrip("/") + "/*")
    out: list[Finding] = []
    listed = git_listing(root, include_untracked=False)
    for rel in listed if listed is not None else sorted(p.relative_to(root).as_posix() for p in iter_files_pruned(root)):
        folder = next((name for name in collected if rel.startswith(name + "/")), None)
        name = rel.rsplit("/", 1)[-1]
        if folder is None or any(fnmatch.fnmatch(name, pattern) for pattern in collected[folder]):
            continue
        if any(fnmatch.fnmatch(name, pattern) or fnmatch.fnmatch(rel, pattern) for pattern in excluded):
            continue
        out.append(Finding(rel, 1, "manifest-misses-file", f"MANIFEST.in collects {folder}/ by pattern and none matches {name!r}: the sdist lacks it"))
    return out


def find_hook_setup_consistency(root: Union[str, Path], *, allow: Optional[Mapping[str, str]] = None, min_files: int = 1) -> list[Finding]:
    """Every finding for the repo at *root*.

    Raises ``EmptyScanError`` when fewer than *min_files* of the hook config, ``MANIFEST.in`` and the workflows exist: with nothing to read, nothing is
    checked.
    """

    base = Path(root)
    workflows = sorted((base / ".github" / "workflows").glob("*.y*ml"))
    subjects = [path for path in (base / _CONFIG, base / "MANIFEST.in") if path.is_file()] + workflows
    if len(subjects) < min_files:
        raise EmptyScanError(f"{len(subjects)} hook config, manifest or workflow file(s) under {base}; expected at least {min_files}")
    out = _manifest_findings(base)
    if (base / _CONFIG).is_file():
        text = read_source(base / _CONFIG)
        config = yaml_of(text) or {}
        docs = _setup_texts(base)
        out += _stage_findings(config, text, docs) + _module_findings(base, config, text, docs) + _unpinned(_CONFIG, text)
    for workflow in workflows:
        out += _unpinned(workflow.relative_to(base).as_posix(), read_source(workflow))
    allowed = {needle: reason for needle, reason in (allow or {}).items() if str(reason).strip()}
    used = {needle for needle in allowed for finding in out if needle in finding.message}
    out = [finding for finding in out if not any(needle in finding.message for needle in allowed)]
    out += [Finding(".", 1, "stale-allow", f"allow lists {needle!r}, but no finding needs it: remove the entry") for needle in sorted(set(allowed) - used)]
    return sorted(out, key=lambda f: (f.path, f.line, f.message))


def assert_hook_setup_consistency(root: Union[str, Path], *, allow: Optional[Mapping[str, str]] = None, min_files: int = 1) -> None:
    """Fail on any of the four disagreements."""
    found = find_hook_setup_consistency(root, allow=allow, min_files=min_files)
    if found:
        raise AssertionError(f"{len(found)} hook-setup finding(s):\n  " + "\n  ".join(f.render() for f in found))
