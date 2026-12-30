"""A library function that turns a missing seed into an OS-entropy generator.

``if rng is None: rng = np.random.default_rng()`` makes the next fit pick different folds, features or tie-breaks
from the previous one; the bug cannot be reproduced, and seed sweeps still look reproducible because tests pass an
``rng`` and never reach the entropy branch. mlframe hand-fixed it in 589478c49, c4128eac5, afe506200 and ea5f723c3
and still had five more (a stability vote choosing CV folds, a tuning rule, swap noise, a CV shuffle seed drawn
from entropy).

What is reported: inside a function, a call of ``numpy.random.default_rng``, ``numpy.random.RandomState``,
``random.Random`` or ``numpy.random.seed``/``random.seed`` with no argument at all (or the literal ``None``).
Calls with any seed expression (``default_rng(seed)``, ``default_rng(SeedSequence(...))``) are clean, as are
module-level calls. The preferred form derives the generator from a repo-level default seed.

A reviewed entropy source is ``# rng-entropy-ok: <reason>`` on the call line or the line above it, an *allowed*
entry ``{"path::function": reason}``, or a function name matching one of the *allowed_functions* fnmatch patterns.
Files whose relative path contains one of the *exclude* fragments are skipped.

Usage in a consumer's meta test::

    from py_ci_shared.unseeded_rng_fallback import assert_unseeded_rng_fallback

    def test_unseeded_rng_fallback():
        assert_unseeded_rng_fallback("src", baseline_path=BASELINE_PATH)

``BASELINE_PATH`` is the consumer's own baseline file, kept in the consumer's repository.
"""

from __future__ import annotations

import ast
from collections.abc import Collection, Iterable, Mapping
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Optional, Union

from ._core.node_index import nodes_of
from ._core import Baseline, Finding, ImportAliases
from ._core.markers import has_marker, own_lines
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile, ScanResult
from ._core.scopes import functions_around

__all__ = ["DEFAULT_CONSTRUCTORS", "RULE", "SUPPRESSION", "assert_unseeded_rng_fallback", "find_unseeded_rng_fallback"]

RULE = "unseeded-rng-fallback"
SUPPRESSION = "# rng-entropy-ok:"

DEFAULT_CONSTRUCTORS = frozenset(
    {
        "numpy.random.default_rng",
        "numpy.random.RandomState",
        "numpy.random.seed",
        "random.Random",
        "random.seed",
    }
)


def _entropy_call(call: ast.Call) -> bool:
    """No argument at all, or a lone literal ``None`` (positional or ``seed=None``)."""
    given = len(call.args) + len(call.keywords)
    if given != 1:
        return not given
    if call.keywords and call.keywords[0].arg is None:
        return False
    only = call.args[0] if call.args else call.keywords[0].value
    return isinstance(only, ast.Constant) and only.value is None


def _findings_in(
    tree: ast.Module,
    rel: str,
    lines: list[str],
    constructors: Collection[str],
    allowed: Mapping[str, str],
    allowed_functions: Collection[str],
) -> list[Finding]:
    aliases = ImportAliases.from_tree(tree)
    out: list[Finding] = []
    seen: set[int] = set()
    entropy = [call for call in nodes_of(tree, ast.Call) if _entropy_call(call) and aliases.qualified_name(call) in constructors]
    for func in functions_around(tree, entropy):
        if f"{rel}::{func.name}" in allowed or any(fnmatchcase(func.name, p) for p in allowed_functions):
            continue
        for call in (n for n in nodes_of(func, ast.Call)):
            qualified = aliases.qualified_name(call)
            if qualified not in constructors or not _entropy_call(call) or id(call) in seen:
                continue
            seen.add(id(call))
            if has_marker(lines, SUPPRESSION, *own_lines(call)):
                continue
            out.append(
                Finding(
                    rel,
                    call.lineno,
                    RULE,
                    f"'{func.name}' calls {qualified}() with no seed: every run draws OS entropy; derive it from the caller's seed or a repo default seed",
                )
            )
    return out


def _find_check(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    constructors: Collection[str] = DEFAULT_CONSTRUCTORS,
    allowed: Optional[Mapping[str, str]] = None,
    allowed_functions: Collection[str] = (),
    exclude: Iterable[str] = (),
) -> FileCheck:
    skipped = tuple(exclude)
    last_names = {name.rsplit(".", 1)[-1] for name in constructors}
    out: list[Finding] = []

    def visit(parsed: ParsedFile) -> None:
        if last_names.isdisjoint(parsed.words) or any(fragment in parsed.rel for fragment in skipped):
            return
        out.extend(_findings_in(parsed.tree, parsed.rel, parsed.lines, constructors, allowed or {}, allowed_functions))

    def finish(scan: ScanResult) -> "list[Finding]":
        scan.assert_ok(allow_unparsed=allow_unparsed)
        return sorted(out, key=lambda f: (f.path, f.line))

    return FileCheck(root, visit, finish, min_files=min_files, use_git=use_git)


def find_unseeded_rng_fallback(
    root: Union[str, Path],
    *,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    constructors: Collection[str] = DEFAULT_CONSTRUCTORS,
    allowed: Optional[Mapping[str, str]] = None,
    allowed_functions: Collection[str] = (),
    exclude: Iterable[str] = (),
) -> list[Finding]:
    """Every finding under *root*, sorted by path and line.

    Raises ``EmptyScanError`` when fewer than *min_files* files parsed and ``UnparsedFilesError`` for a file that
    cannot be read or parsed (unless *allow_unparsed*): a gate that cannot read the code must not pass it.
    """
    return run_check(
        _find_check(
            root,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            use_git=use_git,
            constructors=constructors,
            allowed=allowed,
            allowed_functions=allowed_functions,
            exclude=exclude,
        )
    )


def _assert_check(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    constructors: Collection[str] = DEFAULT_CONSTRUCTORS,
    allowed: Optional[Mapping[str, str]] = None,
    allowed_functions: Collection[str] = (),
    exclude: Iterable[str] = (),
) -> FileCheck:
    def report(found: Any) -> "None":
        guidance = "derive the generator from the caller's seed or a repo default seed, or `# rng-entropy-ok: <reason>` where entropy is the point"
        if baseline_path is not None:
            baseline = Baseline(baseline_path, gate="unseeded_rng_fallback", refresh_command="PY_CI_SHARED_REFRESH=unseeded_rng_fallback")
            baseline.enforce(found, refresh=refresh, guidance=guidance).raise_for_pytest()
            return
        if found:
            raise AssertionError(f"{len(found)} unseeded-rng-fallback finding(s); {guidance}:\n  " + "\n  ".join(f.render() for f in found))

    return _find_check(
        root,
        min_files=min_files,
        allow_unparsed=allow_unparsed,
        use_git=use_git,
        constructors=constructors,
        allowed=allowed,
        allowed_functions=allowed_functions,
        exclude=exclude,
    ).then(report)


@checked_per_file(_assert_check)
def assert_unseeded_rng_fallback(
    root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]] = None,
    refresh: bool = False,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
    constructors: Collection[str] = DEFAULT_CONSTRUCTORS,
    allowed: Optional[Mapping[str, str]] = None,
    allowed_functions: Collection[str] = (),
    exclude: Iterable[str] = (),
) -> None:
    """Fail on any finding, or with *baseline_path* on any finding the baseline does not accept."""
    run_check(
        _assert_check(
            root,
            baseline_path=baseline_path,
            refresh=refresh,
            min_files=min_files,
            allow_unparsed=allow_unparsed,
            use_git=use_git,
            constructors=constructors,
            allowed=allowed,
            allowed_functions=allowed_functions,
            exclude=exclude,
        )
    )
