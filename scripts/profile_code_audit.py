"""Profile the code audit over a repo's package, in one process.

Usage: PYTHONPATH=<py-ci-shared>/src python scripts/profile_code_audit.py PACKAGE_DIR [EXCLUDED_DIR ...]

It prints, in this order:

* the file walk and the parse of every file, the parse twice: the first one may wait for the disk, the second one shows the parser alone;
* the run that a gate makes, ``run_all_checked`` with the scanners of a default run, under cProfile. It gets an empty cache directory of its own, so it does
  the work instead of replaying a remembered result, and leaves nothing behind;
* every scanner alone, on trees that are parsed already. Here each scanner walks the directory itself, which adds the same small share to every row; a gate
  walks it once. ``opt-in`` marks a scanner that a default run leaves out; the totals keep the two groups apart.
"""

from __future__ import annotations

import cProfile
import io
import pstats
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

from py_ci_shared import code_audit  # noqa: F401  (registers the scanners)
from py_ci_shared._core import clear_parse_cache
from py_ci_shared._core.source import parse_source
from py_ci_shared.code_audit import _base, _scan_cache, registry

_EXCLUDED = frozenset({"legacy", "benchmarks", "profiling", "_benchmarks"})


def _parse_all(files: "list[Path]") -> str:
    """Parse every file with an empty parse cache, and say how long it took."""
    clear_parse_cache()
    unparsable = 0
    start = time.perf_counter()
    for file in files:
        try:
            parse_source(file)
        except Exception:  # best-effort: the count is part of the report, and the audit reports the file itself
            unparsable += 1
    return f"{time.perf_counter() - start:.1f}s ({unparsable} unparsable)"


def _production_run(root: Path, exclude: "frozenset[str]") -> None:
    profiler = cProfile.Profile()
    with tempfile.TemporaryDirectory(prefix="profile_code_audit_") as folder, mock.patch.object(_scan_cache, "_cache_dir", lambda: Path(folder)):
        clear_parse_cache()
        start = time.perf_counter()
        findings, failed = profiler.runcall(registry.run_all_checked, root, exclude_dirs=exclude, parallel=False)
        took = time.perf_counter() - start
    print(f"\nPRODUCTION RUN (run_all_checked, default scanners, one process, under cProfile): {took:.1f}s, {len(findings)} findings")
    for name, error in failed.items():
        print(f"  ERROR {name}: {error}")
    for key in ("cumulative", "tottime"):
        out = io.StringIO()
        pstats.Stats(profiler, stream=out).sort_stats(key).print_stats(35)
        print(f"\n--- top 35 by {key} ---\n{out.getvalue()[:6500]}")


def _each_scanner(root: Path, exclude: "frozenset[str]") -> None:
    rows = []
    for name, scanner in registry._SCANNERS.items():
        start = time.perf_counter()
        findings, error = registry._run_scanner(name, scanner, root, exclude)
        rows.append((time.perf_counter() - start, name, len(findings), error))
    print(f"\nEACH SCANNER ALONE, files parsed before, the slowest 30 of {len(rows)}")
    for took, name, count, error in sorted(rows, reverse=True)[:30]:
        print(f"  {took:7.2f}s  {name:48} {'opt-in' if name in registry.OPT_IN_ONLY else '':6} findings={count}{'  ERROR ' + error if error else ''}")
    for label, group in (
        ("default run", [row for row in rows if row[1] not in registry.OPT_IN_ONLY]),
        ("opt-in", [row for row in rows if row[1] in registry.OPT_IN_ONLY]),
    ):
        print(f"  {label}: {len(group)} scanners, {sum(row[0] for row in group):.1f}s")


def main(argv: "list[str]") -> int:
    if not argv or not Path(argv[0]).is_dir():
        print("usage: profile_code_audit.py PACKAGE_DIR [EXCLUDED_DIR ...]", file=sys.stderr)
        return 2
    root, exclude = Path(argv[0]).resolve(), frozenset(argv[1:]) or _EXCLUDED
    start = time.perf_counter()
    files = list(_base._iter_py_files(root, exclude))
    print(f"walk: {len(files)} files in {time.perf_counter() - start:.3f}s")
    print(f"parse, first time: {_parse_all(files)}")
    print(f"parse, again: {_parse_all(files)}")
    _production_run(root, exclude)
    _parse_all(files)
    _each_scanner(root, exclude)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
