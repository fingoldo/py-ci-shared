"""Shared check: every ``continue-on-error: true`` in a CI workflow file is
either genuinely advisory (an explicitly reviewed, allowlisted step/job) or
a gate-defeating accident.

Generalizes three related 2026-07-21 audit findings (O-10/O-11/O-17): a
lint/security-gate CI job carried ``continue-on-error: true`` on a step
that was supposed to BLOCK on failure, silently turning a "blocking" gate
into a no-op -- the job still shows green in the PR check list even when
the gate step itself failed. Grep can find the literal string, but can't
tell a *deliberately* advisory step (an existing debt tracked as a
follow-up, e.g. realtime_applications's own ``ci.yml`` "Run mypy" step)
from an *accidental* one -- that judgment call is exactly what an
explicit, by-name allowlist should capture and force a human decision on,
the same pattern used throughout this package's other checks (e.g.
``_KNOWN_INDIRECT_READERS``-style whitelists in consuming repos).

The job comparison (:func:`assert_ci_jobs_agree`) reads the workflows as YAML, since it compares jobs; the rest is
Deliberately line-based/regex, not a YAML parser: matches this package's
established convention (``sql_lint.py``, ``code_audit``'s scanners are all
regex/text-based), and pulling in PyYAML for this one check isn't worth a
new dependency.

Usage (in a consuming repo's test suite)::

    from pathlib import Path
    from py_ci_shared.ci_workflow_gate import assert_continue_on_error_is_reviewed

    def test_ci_continue_on_error_steps_are_reviewed():
        assert_continue_on_error_is_reviewed(
            Path(__file__).resolve().parents[2] / ".github" / "workflows" / "ci.yml",
            reviewed_advisory_steps={"Run ruff", "Run black --check", "Run bandit security scan", "Run mypy"},
        )

Deliberately dependency-light: ``pytest`` is imported lazily inside the
assert function, matching this package's other modules.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Optional, Union

from .ci_workflow_paths import strip_yaml_comment
from ._core import read_source

__all__ = ["assert_ci_jobs_agree", "assert_continue_on_error_is_reviewed", "find_ci_job_disagreements", "find_continue_on_error_steps"]

# Matches both step-level (`  - name: "..."`) and job-level (`  name: ...`)
# YAML name fields, with or without quotes. Kept for callers; the scan reads names by indentation.
_NAME_RE = re.compile(r"^\s*(?:-\s*)?name:\s*[\"']?(.*?)[\"']?\s*$")
# Only a literal `true` (bare or quoted, any case) -- a templated value like `${{ inputs.advisory }}`
# (py-ci-shared's own reusable workflows use this to make it a per-consumer
# choice) is deliberately NOT flagged here, since there's no static answer
# to review until the consuming repo's own ci.yml resolves the expression.
_CONTINUE_ON_ERROR_RE = re.compile(r"^\s*(?:-\s+)?continue-on-error:\s*([\"']?)true\1\s*$", re.IGNORECASE)
# A trailing `  # explanation` comment on either a `name:` or a
# `continue-on-error:` line (this repo's own workflows are full of them,
# e.g. llm_bench's ci.yml) would otherwise desync a captured step name from
# its allowlist entry, or make `_CONTINUE_ON_ERROR_RE`'s end-anchor fail to
# match `continue-on-error: true  # TODO` at all -- silently hiding a real
# gate-defeat from the scanner. Stripped from both lines before matching.
_TRAILING_COMMENT_RE = re.compile(r"\s+#.*$")
_KEY_VALUE_RE = re.compile(r"""^(?P<key>[A-Za-z0-9_.-]+|"[^"]*"|'[^']*')\s*:(?:\s+(?P<value>.*))?$""")
_JOBS_RE = re.compile(r"^jobs\s*:\s*$")


def _unquote(value: str) -> str:
    v = value.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    return v


def _key_value(body: str) -> "Optional[tuple[str, str]]":
    m = _KEY_VALUE_RE.match(body)
    if not m:
        return None
    return _unquote(m.group("key")), _unquote(m.group("value") or "")


def _is_true(value: str) -> bool:
    return value.strip().lower() == "true"


class _Scope:
    """A job or a step being read: its name and the line of a literal ``continue-on-error: true`` in it, if any."""

    def __init__(self, ident: Optional[str], key_col: Optional[int]) -> None:
        self.ident = ident
        self.key_col = key_col
        self.name: Optional[str] = None
        self.coe_line: Optional[int] = None


class _Reader:
    """The line-by-line state of one workflow read: the job and step in progress and the ``continue-on-error`` hits so far."""

    def __init__(self, has_jobs: bool) -> None:
        self.has_jobs = has_jobs
        self.found: list[tuple[int, str]] = []
        self.in_jobs = not has_jobs
        self.job_indent: Optional[int] = None
        self.job: Optional[_Scope] = _Scope(None, None) if not has_jobs else None
        self.steps_parent: Optional[int] = None
        self.item_indent: Optional[int] = None
        self.step: Optional[_Scope] = None

    def close_step(self) -> None:
        step = self.step
        if step is not None and step.coe_line is not None:
            job_name = self.job.name if self.job is not None else None
            self.found.append((step.coe_line, step.name or job_name or f"<unnamed step, line {step.coe_line}>"))
        self.step = None

    def close_job(self) -> None:
        self.close_step()
        job = self.job
        if job is not None and job.coe_line is not None:
            self.found.append((job.coe_line, job.name or job.ident or f"<unnamed job, line {job.coe_line}>"))
        self.job = None
        self.steps_parent = self.item_indent = None

    def _job_line(self, indent: int, content: str) -> bool:
        """Track the job being read; True when the line opens a new job (its id line), which needs no further reading."""
        if self.job_indent is None:
            self.job_indent = indent
        if indent <= self.job_indent:
            self.close_job()
            kv = _key_value(content)
            self.job = _Scope(kv[0] if kv else content.rstrip(":"), None)
            return True
        if self.job is not None and self.job.key_col is None:
            self.job.key_col = indent
        return False

    def _apply_key(self, lineno: int, indent: int, is_item: bool, key_col: int, key: str, value: str) -> None:
        step = self.step
        if self.steps_parent is None and key == "steps" and not value:
            self.steps_parent = indent
            return
        if step is not None and key_col == step.key_col:
            if key == "name":
                step.name = value
            elif key == "continue-on-error" and _is_true(value):
                step.coe_line = lineno
            return
        job = self.job
        if self.has_jobs and job is not None and not is_item and indent == job.key_col and self.steps_parent is None:
            if key == "name":
                job.name = value
            elif key == "continue-on-error" and _is_true(value):
                job.coe_line = lineno

    def feed(self, lineno: int, line: str) -> None:
        if not line.strip():
            return
        indent = len(line) - len(line.lstrip())
        content = line.strip()
        if self.has_jobs and indent == 0:
            self.close_job()
            self.in_jobs = bool(_JOBS_RE.match(content))
            self.job_indent = None
            return
        if not self.in_jobs:
            return
        # YAML allows the items of a list at the indentation of its key: such an item belongs to ``steps:``, any other line there ends the list.
        a_dash = content == "-" or content.startswith("- ")
        if self.steps_parent is not None and (indent < self.steps_parent or (indent == self.steps_parent and not a_dash)):
            self.close_step()
            self.steps_parent = self.item_indent = None
        if self.has_jobs and self._job_line(indent, content):
            return
        is_item = content == "-" or content.startswith("- ")
        body = content[1:].lstrip() if is_item else content
        key_col = indent + (len(content) - len(body)) if is_item else indent
        if self.steps_parent is not None and is_item and (self.item_indent is None or indent == self.item_indent):
            self.close_step()
            self.item_indent = indent
            self.step = _Scope(None, key_col)
        kv = _key_value(body)
        if kv is not None:
            self._apply_key(lineno, indent, is_item, key_col, kv[0], kv[1])


def find_continue_on_error_steps(workflow_path: Path) -> list[str]:
    """Return the name of every step/job in ``workflow_path`` carrying a
    literal ``continue-on-error: true`` (bare or quoted, also written on the
    step's ``-`` line), in file order.

    Names are read by YAML indentation, not by "the nearest ``name:`` above":
    a step's name is the ``name`` key of THAT step (wherever it sits in the
    step), a job-level ``continue-on-error`` belongs to that job's ``name``
    (or its id), and a ``name:`` nested under ``with:`` (an action input) is
    never a step name. A step without a name falls back to its own job's
    ``name``; with neither it is returned as ``"<unnamed step, line N>"`` so it
    can't silently vanish from review. A file without a top-level ``jobs:``
    (a composite action) is read for ``steps:`` lists anywhere.
    """
    lines = [strip_yaml_comment(raw) for raw in read_source(workflow_path).splitlines()]
    reader = _Reader(any(_JOBS_RE.match(line) for line in lines))
    for lineno, line in enumerate(lines, start=1):
        reader.feed(lineno, line)
    reader.close_job()
    return [name for _, name in sorted(reader.found)]


def assert_continue_on_error_is_reviewed(workflow_path: Path, reviewed_advisory_steps: set[str]) -> None:
    """Fail if any ``continue-on-error: true`` step/job in ``workflow_path``
    isn't in ``reviewed_advisory_steps``. Forces a human decision on every
    NEW occurrence -- either rename/extend the allowlist to confirm "yes,
    this one's deliberately advisory", or remove the ``continue-on-error``
    line -- rather than letting a copy-pasted or refactored gate step
    silently regain (or lose) blocking status unnoticed.
    """
    import pytest

    steps = find_continue_on_error_steps(workflow_path)
    unreviewed = [s for s in steps if s not in reviewed_advisory_steps]
    if unreviewed:
        pytest.fail(
            f"{len(unreviewed)} `continue-on-error: true` step(s)/job(s) in {workflow_path} "
            f"aren't in the reviewed-advisory allowlist -- confirm each is genuinely meant to "
            f"never block the gate, then add it to `reviewed_advisory_steps` by name (or remove "
            f"`continue-on-error` if it was accidental):\n  " + "\n  ".join(unreviewed)
        )


# A whole-suite run: pytest with options only, no path that narrows it.
_WHOLE_SUITE = re.compile(r"(?<![\w.-])(?:python3?\s+-m\s+)?pytest(?![\w-])(?P<args>[^\n;&|]*)")
_MASKED = re.compile(r"\b(?:install|download)\b[^\n|]*\|\|\s*(?:true|:)\s*$")
_SHALLOW_FETCH = re.compile(r"\bgit\s+fetch\b[^\n]*--depth")
_PREPARATION = re.compile(r"^\s*(?P<what>(?:python3?\s+-m\s+\S+\s+download|python3?\s+-m\s+nltk\.downloader)\s+\S+)", re.MULTILINE)
_ENV_WRITE = re.compile(r"\b([A-Z][A-Z0-9_]+)=[^\n]*GITHUB_ENV")


def _run_text(job: "dict[str, Any]") -> str:
    steps = job.get("steps") or []
    return re.sub(r"\\\r?\n", " ", "\n".join(str(s.get("run", "")) for s in steps if isinstance(s, dict)))


def _runs_whole_suite(run: str) -> bool:
    return any(
        not any("/" in t or t.endswith(".py") for t in m.group("args").split() if not t.startswith("-"))
        for m in _WHOLE_SUITE.finditer(run)
        if "install" not in run[: m.start()].rsplit("\n", 1)[-1]
    )


def _full_history(job: "dict[str, Any]") -> bool:
    return any(isinstance(s, dict) and str((s.get("with") or {}).get("fetch-depth")) == "0" for s in job.get("steps") or [])


def _collects_results(job: "dict[str, Any]") -> bool:
    return bool(job.get("needs")) and "always()" in str(job.get("if", "")) and "needs." in str(job)


def _needs_findings(name: str, jobs: "dict[str, Any]", advisory: "set[str]") -> "list[str]":
    """A job that turns the other results into the required check has to see all of them, and skipped is not success."""
    job = jobs[name]
    needs = job["needs"]
    seen = {needs} if isinstance(needs, str) else set(needs)
    out = [
        f"{name}: `needs` lacks the job `{other}`, so its failure does not fail the required check" for other in sorted(set(jobs) - seen - advisory - {name})
    ]
    body = str(job)
    if "failure" in body and "skipped" not in body and "success" not in body:
        out.append(f"{name}: counts only failures, so a needed job that was skipped leaves the required check green")
    return out


def find_ci_job_disagreements(root: Union[str, Path], *, advisory_jobs: Iterable[str] = ()) -> list[str]:
    """What the jobs of ``root/.github/workflows`` disagree on: a preparation step or variable that one whole-suite job has and another lacks, an
    install or download whose failure is masked, a shallow fetch after a full checkout, and a required check that does not see every job."""
    import yaml

    advisory = set(advisory_jobs)
    out: list[str] = []
    suites: list[tuple[str, set[str]]] = []
    for path in sorted((Path(root) / ".github" / "workflows").glob("*.y*ml")):
        data = yaml.safe_load(read_source(path))
        jobs = {n: j for n, j in ((data or {}).get("jobs") or {}).items() if isinstance(j, dict)}
        for name, job in jobs.items():
            run, where = _run_text(job), f"{path.name}::{name}"
            out += [f"{where}: a failed install or download is masked: `{line.strip()}`" for line in run.splitlines() if _MASKED.search(line)]
            if _full_history(job) and _SHALLOW_FETCH.search(run):
                out.append(f"{where}: `git fetch --depth` turns the full checkout into a shallow one")
            if _runs_whole_suite(run):
                prepared = {" ".join(m.group("what").split()) for m in _PREPARATION.finditer(run)} | {f"${v}" for v in _ENV_WRITE.findall(run)}
                suites.append((where, prepared))
            if _collects_results(job):
                out += [f"{path.name}::{message}" for message in _needs_findings(name, jobs, advisory)]
    everything = set().union(*(prepared for _, prepared in suites)) if suites else set()
    out += [
        f"{where}: runs the whole suite without `{step}`, which another whole-suite job prepares"
        for where, prepared in suites
        for step in sorted(everything - prepared)
    ]
    return out


def assert_ci_jobs_agree(root: Union[str, Path], *, advisory_jobs: Iterable[str] = ()) -> None:
    """Fail on every disagreement :func:`find_ci_job_disagreements` reports."""
    found = find_ci_job_disagreements(root, advisory_jobs=advisory_jobs)
    if found:
        raise AssertionError(f"{len(found)} CI job disagreement(s):\n  " + "\n  ".join(found))
