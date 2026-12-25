"""A workflow that runs on a push to the default branch must never let a newer push cancel it.

``concurrency: {group: ..., cancel-in-progress: true}`` is the usual way to stop superseded pull-request runs from piling
up. On a workflow that ALSO fires on ``push`` to the default branch it does something else: every merge cancels the run of
the merge before it, so the default branch never gets a completed verdict. In the shipped case every one of the last 14
completed ``master`` runs of the main CI workflow had status ``cancelled``; the badge was grey, a red commit could not be
told from a green one, and nothing was ever reported to the coverage service because the upload job never started::

    on: {push: {branches: [master]}, pull_request: {}}
    concurrency:
      group: ci-${{ github.ref }}
      cancel-in-progress: true          # <- cancels the previous master run on every push

The safe shapes cancel pull requests only::

    cancel-in-progress: ${{ github.event_name == 'pull_request' }}
    cancel-in-progress: ${{ github.ref != 'refs/heads/master' }}

What is read: every ``.github/workflows/*.yml``/``*.yaml`` under the repo root (YAML parsed, never regex), at the workflow
level and in each job's own ``concurrency``. A workflow is in scope when its ``on:`` has ``push`` and the push filter lets
a default branch through (no ``branches``/``branches-ignore`` filter, a ``branches`` list matching ``main``/``master``
or a ``branches-ignore`` that does not exclude them; a tags-only push is not a branch push). ``cancel-in-progress`` is
reported when it is the literal ``true`` or an expression that is true, or that this reader cannot prove false, for a
push to a default branch. The expression is evaluated with the GitHub operators (``==``, ``!=``, ``&&``, ``||``, ``!``,
``startsWith``/``endsWith``/``contains``) against ``github.event_name == 'push'``, ``github.ref == 'refs/heads/<branch>'``
and an empty ``github.head_ref``; ``inputs``, ``vars``, ``env`` and ``matrix`` are unknown, so an expression built from
them is reported, with the reason. Three things make a ``true`` harmless and are not reported:

* the ``group`` is unique per run for a push (``${{ github.run_id }}``, ``${{ github.head_ref || github.run_id }}``,
  ``${{ github.sha }}``), so there is never a run in the same group to cancel;
* a job's own ``if:`` is false for a push (``if: github.event_name == 'pull_request'``);
* the line carries ``# cancel-ok: <reason>``.

``default_branches`` names the default branch (default ``main`` and ``master``; narrow it to the repo's own so that
``github.ref != 'refs/heads/master'`` is judged against ``master`` alone). ``exclude`` lists workflow file names (or path
fragments) to skip, for utility workflows that deliberately cancel.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Union

import yaml

from .ci_workflow_paths import workflow_files
from ._core import Baseline, EmptyScanError, Finding, SourceError, UnparsedFilesError
from ._core.markers import has_marker
from ._workflow_reader import condition, evaluate, load_yaml, truth, yaml_problem

logger = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_BRANCHES",
    "RULE",
    "assert_ci_default_branch_never_cancelled",
    "find_ci_default_branch_never_cancelled",
]

RULE = "ci-default-branch-never-cancelled"
RULE_UNPARSED = "unparsed-file"
DEFAULT_BRANCHES = ("main", "master")
_OK_COMMENT = "cancel-ok"
_UNIQUE = "\x00unique-per-run\x00"  # what ``github.run_id`` and friends evaluate to: never equal for two runs


def _push_context(branch: str) -> dict[str, Any]:
    """What a push to *branch* looks like to an expression."""
    return {
        "github.event_name": "push",
        "github.ref": f"refs/heads/{branch}",
        "github.ref_name": branch,
        "github.ref_type": "branch",
        "github.base_ref": "",
        "github.head_ref": "",
        "github.workflow": "workflow",
        "github.job": "job",
        "github.repository": "owner/repo",
        "github.event.repository.default_branch": branch,
        "github.event.pull_request": None,
        "github.event.number": None,
        "github.run_id": _UNIQUE,
        "github.run_number": _UNIQUE,
        "github.run_attempt": _UNIQUE,
        "github.sha": _UNIQUE,
        "github.event.head_commit.id": _UNIQUE,
        "github.event.after": _UNIQUE,
    }


# --------------------------------------------------------------------------------------------------------------------
# triggers


def _branch_pattern(pattern: str) -> "re.Pattern[str]":
    out = []
    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if pattern.startswith("**", i):
            out.append(".*")
            i += 2
            continue
        out.append("[^/]*" if ch == "*" else "[^/]" if ch == "?" else re.escape(ch) if ch != "[" else "[")
        i += 1
    return re.compile("".join(out) + r"\Z")


def _listed(value: Any) -> list[str]:
    return [str(v) for v in value] if isinstance(value, list) else [str(value)] if isinstance(value, str) else []


def _on(doc: dict[Any, Any]) -> Any:
    """The ``on:`` value; YAML 1.1 reads the bare key ``on`` as the boolean True."""
    return doc.get("on", doc.get(True))


def _pushed_branches(doc: dict[Any, Any], candidates: Sequence[str]) -> list[str]:
    """The default branches a push can reach under the workflow's ``on.push`` filters (empty: no branch push)."""
    on = _on(doc)
    if isinstance(on, str):
        return list(candidates) if on == "push" else []
    if isinstance(on, list):
        return list(candidates) if "push" in [str(x) for x in on] else []
    if not isinstance(on, dict) or "push" not in on:
        return []
    push = on["push"]
    if not isinstance(push, dict):
        return list(candidates)
    include, ignore = _listed(push.get("branches")), _listed(push.get("branches-ignore"))
    if not include and not ignore:
        return [] if push.get("tags") or push.get("tags-ignore") else list(candidates)
    reached = []
    for name in candidates:
        verdict = not include
        for pattern in include:
            negate = pattern.startswith("!")
            if _branch_pattern(pattern.lstrip("!")).match(name):
                verdict = not negate
        if verdict and not any(_branch_pattern(p).match(name) for p in ignore):
            reached.append(name)
    return reached


def _mentioned(text: str, candidates: Sequence[str]) -> list[str]:
    """The candidate default branches the workflow names (``refs/heads/master``, ``ref_name == 'master'``, ``branches: [master]``)."""
    return [c for c in candidates if re.search(rf"(?<![\w.-]){re.escape(c)}(?![\w./-])", text)]


# --------------------------------------------------------------------------------------------------------------------
# the check


@dataclass
class _Site:
    where: str
    concurrency: Any
    lines: dict[str, int]
    job_if: Any = None


def _cancel_line(block: Any) -> int:
    lines = getattr(block, "key_lines", {})
    return int(lines.get("cancel-in-progress", getattr(block, "line", 1)))


def _check_site(site: _Site, branches: Sequence[str], text_lines: list[str], rel: str) -> Optional[Finding]:
    block = site.concurrency
    if not isinstance(block, dict) or "cancel-in-progress" not in block:
        return None
    line = _cancel_line(block)
    if has_marker(text_lines, _OK_COMMENT, line):
        return None
    raw = block["cancel-in-progress"]
    for branch in branches:
        context = _push_context(branch)
        if site.job_if is not None and truth(condition(site.job_if, context)) is False:
            continue
        if isinstance(raw, str) and "${{" not in raw:
            cancel: Any = raw.strip().lower() == "true"
        else:
            cancel = evaluate(raw, context)
        verdict = truth(cancel)
        if verdict is False:
            continue
        group = evaluate(block.get("group", ""), context)
        if isinstance(group, str) and _UNIQUE in group:
            continue
        shown = raw if isinstance(raw, str) else str(raw).lower()
        reason = "is true" if verdict is True else "cannot be proven false (it reads a value this check does not know)"
        message = (
            f"{site.where} sets cancel-in-progress: {shown}, which {reason} for a push to {branch!r}: every merge cancels the run of "
            f"the one before it, so {branch} never gets a completed verdict. Cancel pull requests only: "
            f"cancel-in-progress: ${{{{ github.event_name == 'pull_request' }}}}"
        )
        return Finding(rel, line, RULE, message, key=f"{RULE}::{rel}::{site.where}")
    return None


def _problem(rel: str, message: str, line: int = 1) -> Finding:
    return Finding(rel, line, RULE_UNPARSED, message)


def _load(path: Path, rel: str) -> tuple[Optional[tuple[str, dict[Any, Any]]], Optional[Finding]]:
    """``((text, document), None)`` for a readable workflow, ``(None, problem)`` otherwise."""
    try:
        text, doc = load_yaml(path)
    except SourceError as exc:
        logger.debug("could not load workflow YAML, reported as a problem: %s", type(exc).__name__)
        return None, _problem(rel, f"{exc.kind}: {exc.message}", (exc.line if exc.line is not None else 1))
    except yaml.YAMLError as exc:
        line, message = yaml_problem(exc)
        return None, _problem(rel, message, line)
    if not isinstance(doc, dict) or not isinstance(doc.get("jobs"), dict):
        return None, _problem(rel, "unparsable: no `jobs:` mapping")
    return (text, doc), None


def _workflow_findings(rel: str, text: str, doc: dict[Any, Any], default_branches: Sequence[str]) -> list[Finding]:
    reached = _pushed_branches(doc, tuple(default_branches))
    if not reached:
        return []
    named = _mentioned(text, default_branches)
    branches = [b for b in reached if b in named] or reached
    lines = text.splitlines()
    sites = [_Site(f"workflow {rel}", doc.get("concurrency"), {})]
    for job_id, job in doc["jobs"].items():
        if isinstance(job, dict):
            sites.append(_Site(f"workflow {rel}, job {job_id!r}", job.get("concurrency"), {}, job.get("if")))
    found = (_check_site(site, branches, lines, rel) for site in sites)
    return [f for f in found if f is not None]


def _scan(root: Path, default_branches: Sequence[str], exclude: Iterable[str]) -> tuple[list[Finding], list[Finding], int]:
    """``(findings, unreadable workflows, workflows read)``."""
    skipped = tuple(exclude)
    findings: list[Finding] = []
    problems: list[Finding] = []
    read = 0
    for path in workflow_files(root / ".github" / "workflows"):
        rel = path.relative_to(root).as_posix()
        if any(fragment in rel for fragment in skipped):
            continue
        loaded, problem = _load(path, rel)
        if problem is not None or loaded is None:
            problems.extend([problem] if problem is not None else [])
            continue
        read += 1
        findings.extend(_workflow_findings(rel, loaded[0], loaded[1], default_branches))
    return sorted(findings, key=lambda f: (f.path, f.line)), problems, read


def find_ci_default_branch_never_cancelled(
    root: Union[str, Path],
    *,
    default_branches: Sequence[str] = DEFAULT_BRANCHES,
    exclude: Iterable[str] = (),
    min_files: int = 1,
    allow_unparsed: bool = False,
) -> list[Finding]:
    """Every workflow or job under ``<root>/.github/workflows`` that a push to the default branch can cancel, by path and line.

    ``min_files`` is the floor on workflow files read (``EmptyScanError`` below it); a workflow that is not valid YAML
    raises ``UnparsedFilesError`` unless *allow_unparsed*: a workflow this cannot read is not one that passes.
    """
    findings, problems, read = _scan(Path(root), default_branches, exclude)
    if problems and not allow_unparsed:
        raise UnparsedFilesError(
            f"{len(problems)} workflow file(s) could not be read or parsed, so they were not checked:\n  " + "\n  ".join(p.render() for p in problems)
        )
    if read < min_files:
        raise EmptyScanError(f"only {read} workflow file(s) read under {Path(root) / '.github' / 'workflows'}; expected at least {min_files}")
    return findings


def assert_ci_default_branch_never_cancelled(
    root: Union[str, Path],
    *,
    default_branches: Sequence[str] = DEFAULT_BRANCHES,
    exclude: Iterable[str] = (),
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
) -> None:
    """Fail on any workflow a push to the default branch can cancel, or with *baseline_path* on any the baseline does not accept."""
    found = find_ci_default_branch_never_cancelled(root, default_branches=default_branches, exclude=exclude, min_files=min_files, allow_unparsed=allow_unparsed)
    guidance = "restrict cancel-in-progress to pull requests (`${{ github.event_name == 'pull_request' }}`) or mark the line `# cancel-ok: <reason>`"
    if baseline_path is not None:
        baseline = Baseline(baseline_path, gate="ci_default_branch_never_cancelled", refresh_command="PY_CI_SHARED_REFRESH=ci_default_branch_never_cancelled")
        baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
        return
    if found:
        raise AssertionError(f"{len(found)} workflow(s) a push to the default branch can cancel; {guidance}:\n  " + "\n  ".join(f.render() for f in found))
