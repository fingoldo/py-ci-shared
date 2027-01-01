"""Per-gate finding counts over real consumer repos, and the drift between two nights of them.

Canary corpora are a few lines each; false positives that only real code triggers slip past them. This tool runs
every ``find_*`` of every registered ``gate``/``library`` module whose required parameters are corpus-shaped (a repo
root, a list of roots, the tracked Python files, the tests directory) over each repo and records the counts:

    python -m py_ci_shared.corpus_drift snapshot --repos-file repos.toml --output tonight.json
    python -m py_ci_shared.corpus_drift compare last-night.json tonight.json --output drift.md

``compare`` exits 1 when a finder's count JUMPS (grows by more than ``--pct`` (default 0.20) AND by more than
``--absolute`` (default 5)), goes BLIND (drops to zero from non-zero), starts to ERROR (where it counted before, or
from its first night, when it never counted), or when a repo of the previous snapshot is missing from tonight's
(REPO-GONE: a consumer skipped for a missing token, or dropped from repos.toml, is no longer measured). A finder that
errored last night too is reported every night as ``still-errored``, without failing again. A missing previous
snapshot is the first night: it reports that and exits 0. Finders that need inputs a corpus cannot
supply (live models, config maps, precomputed claims) are listed in :data:`NON_CORPUS` with the reason, and a test
fails when a new finder is neither bindable nor listed there. :data:`NO_SIGNAL` lists the ones whose number depends on
this package or on the machine and not on the repo.
"""

from __future__ import annotations
from ._core.console import write_text

import argparse
import contextlib
import datetime
import importlib
import inspect
import json
import logging
import signal
import sys
import threading
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from . import registry
from ._core import iter_files

logger = logging.getLogger(__name__)

__all__ = [
    "BINDINGS",
    "FAILING_KINDS",
    "NON_CORPUS",
    "NO_SIGNAL",
    "Drift",
    "MissingDependencyError",
    "bind",
    "compare",
    "count_of",
    "finders",
    "main",
    "render_table",
    "snapshot",
    "unbound_finders",
]

SCHEMA = 1
FAILING_KINDS = ("jump", "blind", "errored", "repo-gone")

# Finders whose empty scan (a repo without the file they compare) is a legitimate count of 0. Their ``min_files`` floor is a
# gate guard (do not enable the gate where nothing exists), so corpus drift lowers it for them; every other finder keeps its floor.
EMPTY_IS_A_COUNT: frozenset[str] = frozenset({"find_uv_lock_parity", "find_guards_without_fixture", "find_guards_never_seen_failing"})

# Finders that read ``<repo>/lib`` and raise without it: a repo with no Dart package is left out, not counted as an error.
NEEDS_LIB_DIR: frozenset[str] = frozenset({"find_broken_dart_doc_examples"})

# Finders (``module`` for all of its finders, or ``module.find_x``) a repo checkout cannot feed, with the reason.
NON_CORPUS: dict[str, str] = {
    "alembic_concurrently": "takes an Alembic versions directory; the corpus repos have no fixed migrations path",
    "arb_checks": "reads Flutter .arb catalogues keyed by locale, with a template locale the caller names",
    "audit_disposition_parity": "needs the repo's audit directory and verdict vocabulary",
    "audit_path_references": "needs the repo's own and foreign audit round directories",
    "baseline_hygiene": "reads one baseline file and its current violations",
    "changelog_promise_parity": "needs caller-supplied trigger patterns over a CHANGELOG text",
    "ci_workflow_gate": "takes one workflow file",
    "ci_workflow_timeout_gate": "takes one workflow file",
    "closed_audit_rounds": "needs a base revision to diff the closed rounds against",
    "commit_metadata": "needs a revision range of commit messages",
    "config_getattr_default_parity": "needs live pydantic schema classes",
    "python_gates_adopted": "needs the modules the repo declines, with their reasons",
    "table_pair_agreement": "takes the pairs of tables the repo declares",
    "measured_choices": "takes the choices the repo declares",
    "constant_relations": "takes a relation registry and imports the modules it names",
    "consumer_import_census": "needs a library checkout, its package name and the consumer checkouts",
    "cross_package_private_names": "needs the repo's packages, their roots and bare-name resolution order",
    "core_only_import": "takes a package name and the optional modules to hide, and imports the package in a child process",
    "cuda_kernel_names": "needs the kernel sources the caller's offline compile check built for each file (compiled)",
    "dataclass_case_completeness": "takes the dataclass files of one module family and a name pattern",
    "ddl_lock_safety": "takes the repo's SQL directories and its tiny-table allowlist",
    "destructive_tests_throwaway_only": "needs the test roots and the hook and workflow configs of the repo",
    "disposition_test_references": "needs the audit files of the repo",
    "docs_inventory_parity": "needs the docs files, pyproject path and bullet patterns of the repo",
    "dup_baseline_percent_key.find_percent_only_duplicates": "reads one duplicate-baseline JSON file the repo names itself, not a corpus",
    "edge_function_hygiene": "takes a Supabase functions directory",
    "effect_assertion_parity": "needs a production-to-test import map",
    "emitted_vocabulary_literals": "needs the consumer's emit sites (callee and field) and its published vocabulary",
    "entry_points_resolvable": "takes a pyproject path and imports the entry points",
    "env_flag_parsing": "needs the repo's env-var prefixes",
    "external_fact_tables": "needs the repo's declared fact tables",
    "gate_config_honesty": "needs parsed pre-commit and workflow commands",
    "gate_integrity": "needs the pre-commit config, workflows and declared narrowings",
    "git_dependency_pins": "takes a pyproject path",
    "guard_population": "runs shell guard scripts",
    "hook_attestation": "takes a commit range of the repo's history; a shallow clone has none",
    "hooks_check_what_is_pushed": "takes the folder of the git hooks, whose name differs per repo",
    "hook_hygiene": "needs the git hooks directory",
    "import_layering": "needs caller-supplied layer rules",
    "index_coverage": "compares SQL index definitions against a live catalogue",
    "llm_call_archive_gate": "needs provider classes, archive names and wrapping factories",
    "marker_runner_coverage": "needs a marker name and runner commands",
    "mutation_teeth": "runs mutants against tests; minutes per file, not a count",
    "nginx_location_headers": "takes the nginx config files of a deploy directory, whose name and layout vary per repo",
    "nginx_served_files": "takes the nginx config template of a deploy directory, whose name and layout vary per repo",
    "optional_truthiness": "takes one file path, not a corpus",
    "patch_target_read_at_call": "needs the test paths and the first-party package roots, which a repo checkout does not name (src layouts, several packages)",
    "option_effects": "calls one function of the caller with a table of its options",
    "phantom_code_references": "needs the declared-name set of the repo",
    "phantom_markdown_links": "takes Markdown files, not the Python corpus",
    "private_imports": "needs the package name and its source directory",
    "prose_numeric_claims": "takes caller-built claims or prose paths",
    "pydantic_field_bounds": "needs live pydantic model classes",
    "readme_env_var_parity.find_readme_documented_vars": "takes a README path, not a corpus",
    "recorded_files_manifest": "needs the folder of the recorded files and the sibling checkout they were recorded from",
    "repo_hygiene.find_missing_required_files": "needs the repo's list of required files",
    "resource_release_paths": "takes one file and a release method",
    "route_literal_after_catchall": "needs the router object names the app declares",
    "russian_agreement": "takes the Russian texts themselves, which each app keeps in a catalogue of its own",
    "schema_snapshot_parity": "takes one schema.sql and one snapshot JSON and provisions a throwaway server; not a corpus scan",
    "script_entry_points": "needs the caller's list of flat script directories; repos differ in where their scripts live",
    "sibling_floor_skew.find_floors": "takes one pyproject path; find_sibling_floor_skew runs it from the repo root",
    "source_text_claims": "takes one test file path, not a corpus",
    "spec_bound_doubles": "takes one file with its entry points and name hints",
    "sql_function_privileges": "takes a SQL migrations directory",
    "sql_verify.find_fragment_matrix_problems": "takes caller-declared templates and fragment dicts",
    "stale_comment_age": "ages comments with git blame; a shallow clone has no history",
    "statement_real_engine_coverage": "needs the caller-defined real-engine test directories or markers",
    "test_partition_reachability": "needs runner text, tag files and playwright configs",
    "tracked_secret_shapes": "needs the consumer's own secret shape table; a corpus repo has none, and the gate refuses to run without shapes",
    "translation_contradictions": "takes two catalogues of texts with their languages, not a corpus",
    "unexecuted_function_bodies": "reads a coverage.py JSON report of the consumer's unit run, which a repo checkout does not contain",
    "unresolved_imports": "needs a module index and the repo's resolvable prefixes",
    "version_tag_currency": "compares manifests against the git tags of another repo",
    "wrap_prepush_hooks.find_unwrapped": "takes the text of one pre-commit config, not a corpus",
}


# Finders that do run on a checkout, but whose number is no property of it, with the reason. A drift of it would say nothing about the finder.
NO_SIGNAL: dict[str, str] = {
    "append_only_log_shrink": "judges the history of the repo, and the corpus checkouts hold one commit, so there it can only raise",
    "ci_pin_version_skew": "compares each pin with the version of this package: a release here moves the count, and consumer-pins watches the lag",
    "cuda_offline_report.find_ptxas": "locates a tool on the machine and returns its path, not findings",
}


def _py_files(repo: Path) -> list[Path]:
    return iter_files(repo, ("*.py",), include_untracked=False)


def _tests_dir(repo: Path) -> Optional[Path]:
    d = repo / "tests"
    return d if d.is_dir() else None


def _gates_dir(repo: Path) -> Optional[Path]:
    """The folder of the gates that the repo writes itself."""
    tests = _tests_dir(repo)
    return tests / "test_meta" if tests is not None and (tests / "test_meta").is_dir() else None


# Required-parameter name -> how to build it from a repo root; None from a builder means "not applicable here".
BINDINGS: dict[str, Callable[[Path], Any]] = {
    "root": lambda r: r,
    "repo_root": lambda r: r,
    "src_root": lambda r: r,
    "package_root": lambda r: r,
    "roots": lambda r: [r],
    "files": _py_files,
    "test_files": lambda r: [p for p in _py_files(r) if "tests" in p.relative_to(r).parts] or None,
    "tests_root": _tests_dir,
    "gates": _gates_dir,
    "tests_dir": _tests_dir,
    "files_or_root": _py_files,
    "workflows_dir": lambda r: (r / ".github" / "workflows") if (r / ".github" / "workflows").is_dir() else None,
}


def _required(fn: Callable[..., Any]) -> list[str]:
    params = inspect.signature(fn).parameters.values()
    return [p.name for p in params if p.default is p.empty and p.kind not in (p.VAR_POSITIONAL, p.VAR_KEYWORD)]


class MissingDependencyError(RuntimeError):
    """A registered gate or library module imports a package that is not installed, so its finders cannot be counted.

    Raised instead of skipping the module: a nightly snapshot without it would read as that gate going blind, and a bare
    ``ModuleNotFoundError`` from the first such import names neither the gate nor the others missing alongside it."""

    def __init__(self, missing: dict[str, str]) -> None:
        self.missing = dict(missing)
        listed = "; ".join(f"{module} needs {package!r}" for module, package in sorted(self.missing.items()))
        packages = " ".join(sorted(set(self.missing.values())))
        super().__init__(f"cannot import every gate module ({listed}); install them next to py-ci-shared: pip install {packages}")


def finders() -> list[tuple[str, Callable[..., Any]]]:
    """``(module.find_x, fn)`` for every ``find_*`` defined in a registered gate or library module, in registry order.

    Raises :class:`MissingDependencyError`, naming every such module, when any of them imports a package that is absent."""
    out: list[tuple[str, Callable[..., Any]]] = []
    missing: dict[str, str] = {}
    for spec in registry.GATES:
        if spec.kind not in ("gate", "library"):
            continue
        try:
            module = importlib.import_module(spec.module)
        except ModuleNotFoundError as exc:
            if not exc.name or exc.name.split(".", 1)[0] == __package__:
                raise
            missing[spec.module] = exc.name.split(".", 1)[0]
            continue
        for name, fn in inspect.getmembers(module, inspect.isfunction):
            if name.startswith("find_") and fn.__module__ == module.__name__:
                out.append((f"{spec.name}.{name}", fn))
    if missing:
        raise MissingDependencyError(missing)
    return out


def _listed(key: str) -> bool:
    return any(name in listed for name in (key, key.split(".", 1)[0]) for listed in (NON_CORPUS, NO_SIGNAL))


def unbound_finders() -> list[str]:
    """Finders that are neither bindable from a repo root nor listed in :data:`NON_CORPUS` or :data:`NO_SIGNAL`."""
    return [key for key, fn in finders() if not _listed(key) and any(n not in BINDINGS for n in _required(fn))]


def runnable_finders() -> list[tuple[str, Callable[..., Any]]]:
    """The ``find_*`` functions that are not listed as exempt and whose repository-root arguments all have a binding, as (key, function) pairs."""
    return [(key, fn) for key, fn in finders() if not _listed(key) and all(n in BINDINGS for n in _required(fn))]


def bind(fn: Callable[..., Any], repo: Path) -> Optional[dict[str, Any]]:
    """Keyword arguments for *fn* over *repo*, or None when an input does not exist there (no tests directory)."""
    if fn.__name__ in NEEDS_LIB_DIR and not (repo / "lib").is_dir():
        return None
    kwargs: dict[str, Any] = {}
    for name in _required(fn):
        value = BINDINGS[name](repo)
        if value is None:
            return None
        kwargs[name] = value
    if "allow_unparsed" in inspect.signature(fn).parameters:
        kwargs["allow_unparsed"] = True  # a real repo may hold one unparsable file; count what does parse
    if fn.__name__ in EMPTY_IS_A_COUNT:
        kwargs["min_files"] = 0  # a repo with nothing to compare is a count of 0, not an errored scan
    return kwargs


def count_of(result: Any) -> int:
    """A finder's result as a count: a list/dict/set's length, the first element of a ``(findings, extra)`` pair."""
    if result is None:
        return 0
    if isinstance(result, bool):
        return int(result)
    if isinstance(result, int):
        return result
    if isinstance(result, tuple) and result and isinstance(result[0], (list, dict, set, tuple)):
        return len(result[0])
    return len(result)


def _commit(repo: Path) -> Optional[str]:
    from ._core.git import GitError, git_text, run_git

    try:
        proc = run_git(repo, "rev-parse", "HEAD")
    except GitError as exc:
        logger.debug("git rev-parse failed, commit unknown: %s", type(exc).__name__)
        return None
    return git_text(proc.stdout).strip() or None if proc.returncode == 0 else None


#: Seconds one finder may run on one repo before it is recorded as an error. The slowest finder over glossum takes about 70 s, so
#: this only ever cuts a finder that has stopped making progress (a loop that never ends), which otherwise holds the whole shard.
FINDER_BUDGET_SECONDS = 600


class FinderTimeoutError(Exception):
    """A finder ran past FINDER_BUDGET_SECONDS."""


@contextlib.contextmanager
def _finder_budget(seconds: float) -> Iterator[None]:
    """Raise FinderTimeoutError in this thread after *seconds* (POSIX, main thread: the scan's worker processes); elsewhere no limit."""
    if sys.platform == "win32" or threading.current_thread() is not threading.main_thread():
        yield
        return

    def _expired(_signum: int, _frame: Any) -> None:
        raise FinderTimeoutError(f"finder ran past {seconds:g} s")

    previous = signal.signal(signal.SIGALRM, _expired)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def _scan_repo(repo: Path, run: Sequence[tuple[str, Callable[..., Any]]]) -> dict[str, Any]:
    counts: dict[str, int] = {}
    errors: dict[str, str] = {}
    seconds: dict[str, float] = {}
    for key, fn in run:
        kwargs = bind(fn, repo)
        if kwargs is None:
            continue
        start = time.perf_counter()
        try:
            with _finder_budget(FINDER_BUDGET_SECONDS):
                counts[key] = count_of(fn(**kwargs))
        except Exception as exc:  # a finder that raises on real code is a result to record, not a crash of the night
            # The type name only: parser and linter messages quote the offending source line, and a consumer may be private while
            # the snapshot is an artifact and a step summary that anyone who can read this repository's runs can open.
            errors[key] = type(exc).__name__
        seconds[key] = round(time.perf_counter() - start, 3)
        # Progress as it happens: a snapshot that is killed by its step timeout writes nothing, so the log must name the slow finder.
        write_text(err=True, text=f"corpus_drift: {repo.name}: {key} {seconds[key]:.1f} s\n")
        sys.stderr.flush()
    return {"commit": _commit(repo), "counts": counts, "errors": errors, "seconds": seconds}


def _scan_chunk(repos: Sequence[tuple[str, Path]], chunk: Sequence[tuple[str, Callable[..., Any]]]) -> dict[str, dict[str, Any]]:
    """One worker's share: the finders of *chunk* over every repo (each worker parses the corpus once, through its own cache)."""
    return {name: _scan_repo(root, chunk) for name, root in repos}


def _scan_parallel(repos: Sequence[tuple[str, Path]], todo: Sequence[tuple[str, Callable[..., Any]]], workers: int) -> dict[str, dict[str, Any]]:
    """The finders split round-robin across *workers* processes; the per-repo results are merged back.

    A nightly snapshot of the whole corpus is one pass per finder, and a single process ran past the job's step limit. Splitting the
    finders keeps each finder's counts and errors exactly as a serial run would give them.
    """
    from concurrent.futures import ProcessPoolExecutor

    chunks = [list(todo[i::workers]) for i in range(workers)]
    merged: dict[str, dict[str, Any]] = {name: {"commit": None, "counts": {}, "errors": {}, "seconds": {}} for name, _root in repos}
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_scan_chunk, list(repos), chunk) for chunk in chunks if chunk]
        for future in futures:
            for name, part in future.result().items():
                target = merged[name]
                target["commit"] = target["commit"] or part["commit"]
                target["counts"].update(part["counts"])
                target["errors"].update(part["errors"])
                target["seconds"].update(part["seconds"])
    return merged


def snapshot(
    repos: Sequence[tuple[str, Path]],
    *,
    run: Optional[Sequence[tuple[str, Callable[..., Any]]]] = None,
    workers: int = 1,
) -> dict[str, Any]:
    """The counts of every runnable finder (or of *run*) over each ``(name, root)`` repo.

    ``workers > 1`` splits the finders across processes (the finders must be importable module-level functions, as the
    registry's are); the result has the same shape and values as a serial run.
    """
    todo = list(run) if run is not None else runnable_finders()
    stamp = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    if workers <= 1 or len(todo) <= 1:
        repo_results = {name: _scan_repo(root, todo) for name, root in repos}
    else:
        repo_results = _scan_parallel(repos, todo, min(workers, len(todo)))
    return {"schema": SCHEMA, "created": stamp, "repos": repo_results}


@dataclass(frozen=True)
class Drift:
    """One finder's change on one repo between two snapshots."""

    repo: str
    finder: str
    before: Optional[int]
    after: Optional[int]
    kind: str  # jump | blind | errored | repo-gone (failing) | new | gone | recovered | still-errored
    detail: str = ""

    @property
    def failing(self) -> bool:
        return self.kind in FAILING_KINDS


def _pair(prev: dict[str, Any], cur: dict[str, Any], repo: str, key: str, pct: float, absolute: int) -> Optional[Drift]:
    before, after = prev["counts"].get(key), cur["counts"].get(key)
    was_err, now_err = prev["errors"].get(key), cur["errors"].get(key)
    if now_err is not None:
        return Drift(repo, key, before, None, "still-errored" if was_err is not None and before is None else "errored", now_err)
    if after is None:
        return Drift(repo, key, before, None, "gone") if before is not None else None
    if before is None:
        return Drift(repo, key, None, after, "recovered" if was_err else "new", was_err or "")
    if before > 0 and after == 0:
        return Drift(repo, key, before, after, "blind", "dropped to zero: the finder may no longer reach the code")
    growth = after - before
    if growth > absolute and after > before * (1 + pct):
        return Drift(repo, key, before, after, "jump", f"+{growth} ({'new' if before == 0 else f'+{growth / before:.0%}'})")
    return None


def compare(prev: dict[str, Any], cur: dict[str, Any], *, pct: float = 0.20, absolute: int = 5) -> list[Drift]:
    """Every notable change from *prev* to *cur*; see :data:`FAILING_KINDS` for the ones that fail the night."""
    gone = sorted(set(prev.get("repos", {})) - set(cur.get("repos", {})))
    out = [Drift(repo, "*", None, None, "repo-gone", "in the previous snapshot, missing from this one: nothing measured it tonight") for repo in gone]
    for repo, now in sorted(cur.get("repos", {}).items()):
        then = prev.get("repos", {}).get(repo)
        if then is None:
            continue
        keys = sorted(set(then["counts"]) | set(then["errors"]) | set(now["counts"]) | set(now["errors"]))
        for key in keys:
            drift = _pair(then, now, repo, key, pct, absolute)
            if drift is not None:
                out.append(drift)
    return out


def _n(value: Optional[int]) -> str:
    return "-" if value is None else str(value)


def render_table(drifts: Sequence[Drift], *, pct: float, absolute: int) -> str:
    """Markdown: the failing changes first, then the informational ones."""
    lines = [
        "# Corpus drift",
        "",
        f"Fails on: a jump of more than {pct:.0%} and more than {absolute} findings, a drop to zero, a new error, a repo no longer measured.",
        "",
    ]
    if not drifts:
        return "\n".join([*lines, "No change past the thresholds.", ""])
    lines += ["| verdict | repo | finder | before | after | detail |", "|---|---|---|---|---|---|"]
    for d in sorted(drifts, key=lambda d: (not d.failing, d.repo, d.finder)):
        verdict = f"**{d.kind.upper()}**" if d.failing else d.kind
        lines.append(f"| {verdict} | {d.repo} | `{d.finder}` | {_n(d.before)} | {_n(d.after)} | {d.detail.replace('|', '/')} |")
    return "\n".join([*lines, ""])


def _cmd_snapshot(args: argparse.Namespace) -> int:
    from .adoption_matrix import load_repo_list

    repos = load_repo_list(args.repos_file)
    if not repos:
        write_text(err=True, text=f"corpus_drift: {args.repos_file} lists no repos\n")
        return 2
    data = snapshot(repos, workers=max(1, args.workers))
    Path(args.output).write_bytes((json.dumps(data, indent=1, sort_keys=True) + "\n").encode("utf-8"))
    for name, repo in data["repos"].items():
        write_text(f"{name}: {len(repo['counts'])} finders counted, {len(repo['errors'])} errored, {sum(repo['counts'].values())} findings\n")
    return 0


def merge_snapshots(paths: Sequence[Path]) -> dict[str, Any]:
    """One snapshot from the per-repo snapshots of a matrix: the ``repos`` of each, under the same schema.

    Each repo is measured by exactly one shard, so a repo named twice is an error, not a choice between two counts.
    """
    repos: dict[str, dict[str, Any]] = {}
    stamps: list[str] = []
    for path in paths:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if data.get("schema") != SCHEMA:
            raise ValueError(f"{path}: schema {data.get('schema')!r}, expected {SCHEMA!r}")
        stamps.append(str(data.get("created", "")))
        for name, repo in data["repos"].items():
            if name in repos:
                raise ValueError(f"{name} appears in more than one snapshot; each repo is measured by one shard")
            repos[name] = repo
    return {"schema": SCHEMA, "created": max(stamps) if stamps else "", "repos": repos}


def _cmd_merge(args: argparse.Namespace) -> int:
    data = merge_snapshots([Path(p) for p in args.inputs])
    Path(args.output).write_bytes((json.dumps(data, indent=1, sort_keys=True) + "\n").encode("utf-8"))
    write_text(f"merged {len(args.inputs)} snapshot(s): {len(data['repos'])} repo(s)\n")
    return 0


def _cmd_compare(args: argparse.Namespace) -> int:
    previous = Path(args.previous)
    if not previous.is_file():
        text = "# Corpus drift\n\nNo previous snapshot: this run is the baseline for the next one.\n"
        drifts: list[Drift] = []
    else:
        prev = json.loads(previous.read_bytes().decode("utf-8"))
        cur = json.loads(Path(args.current).read_bytes().decode("utf-8"))
        drifts = compare(prev, cur, pct=args.pct, absolute=args.absolute)
        text = render_table(drifts, pct=args.pct, absolute=args.absolute)
    if args.output:
        Path(args.output).write_bytes(text.encode("utf-8"))
    write_text(text)
    failing = [d for d in drifts if d.failing]
    if failing:
        write_text(err=True, text=f"corpus_drift: {len(failing)} finder(s) jumped, went blind or started to error\n")
    return 1 if failing else 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    """``snapshot`` writes tonight's counts; ``compare`` fails on a jump, a drop to zero or a new error."""
    parser = argparse.ArgumentParser(prog="python -m py_ci_shared.corpus_drift", description=__doc__.split("\n", 1)[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("snapshot", help="count every runnable finder over the repos of a repos file")
    p.add_argument("--repos-file", required=True, help="TOML repo list (`[[repo]]` with path and name)")
    p.add_argument("--output", required=True, help="the JSON snapshot to write")
    p.add_argument("--workers", type=int, default=4, help="processes the finders are split across (default 4, the CI runner's cores)")
    p = sub.add_parser("merge", help="combine the per-repo snapshots of a matrix into one snapshot")
    p.add_argument("--output", required=True, help="the merged JSON snapshot to write")
    p.add_argument("inputs", nargs="+", help="the shard snapshots")
    p = sub.add_parser("compare", help="compare two snapshots")
    p.add_argument("previous", help="the last snapshot (a missing file means this is the first run)")
    p.add_argument("current", help="tonight's snapshot")
    p.add_argument("--pct", type=float, default=0.20, help="relative growth that, with --absolute, is a jump (default 0.20)")
    p.add_argument("--absolute", type=int, default=5, help="absolute growth that, with --pct, is a jump (default 5)")
    p.add_argument("--output", help="also write the markdown table here")
    args = parser.parse_args(argv)
    try:
        if args.command == "snapshot":
            return _cmd_snapshot(args)
        if args.command == "merge":
            return _cmd_merge(args)
        return _cmd_compare(args)
    except MissingDependencyError as exc:
        logger.warning("substituted a fallback for %s: %s", type(exc).__name__, exc)
        write_text(err=True, text=f"corpus_drift: {exc}\n")
        return 2


if __name__ == "__main__":
    from ._core.console import safe_stdio

    safe_stdio()
    raise SystemExit(main())
