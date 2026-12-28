"""A test that runs ``git`` in a child process must not inherit the caller's ``GIT_*`` variables. Opt-in ratchet over test files.

Under a git hook, ``GIT_DIR``, ``GIT_INDEX_FILE`` and ``GIT_WORK_TREE`` point at the repository that is committing.
A test that spawns ``git`` and inherits them runs its git commands against that repository, not its temporary one,
and passes or fails depending on whether it was started from a hook. The fix is an explicit environment with the
``GIT_*`` variables removed (``py_ci_shared._core.git.git_env()`` builds one).

Flagged, one finding per call:

* Python: ``subprocess.run``/``Popen``/``check_output``/``check_call``/``call`` whose first argument is a list starting
  with ``"git"`` (or a string starting with ``git ``) and that either passes no ``env=`` or passes one that does not
  mention ``GIT_`` nor a helper named like ``git_env``, ``clean_env``, ``scrub`` or ``strip``. A bare name passed as ``env=``
  is judged by the values assigned to that name in the module, a call of a function of the module by the code of that
  function. A comment or a docstring that names ``GIT_DIR`` drops nothing and does not count.
* Dart: ``Process.run``/``runSync``/``start`` of ``'git'`` with no ``environment:`` argument, one that does not
  mention ``GIT_`` nor such a helper, or a scrubbed one without ``includeParentEnvironment: false`` (Dart merges
  ``environment:`` into the parent's environment otherwise, so the hook's ``GIT_*`` reach the child anyway).

The environment check is by name, not by evaluating the expression: an ``env=`` that names a helper with a
misleading name passes. Python test files are parsed with ``_core.source.parse_source``, so a file that does not
parse fails the gate rather than being skipped. Keys are ``<repo-relative path>: <normalized line of the call>``.

Enable it explicitly (NOT in the default set)::

    [tool.py_ci_shared]
    enable = ["git_child_env"]

Record the existing calls in ``tool/meta/baselines/git_child_env.json`` as ``{"accepted": {key: note}}``, each note saying why
the call is safe without a scrubbed environment. Only a NEW unscrubbed git spawn fails. A ``*_dir`` keyword is resolved
against the repo root.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Optional, Union

from ._core.node_index import nodes_of
from ._core import DEFAULT_EXCLUDE, ImportAliases, iter_files, relative_posix
from ._core.shared_helpers import argument, name_bindings, text_of, value_behind
from ._core.source import code_text, text_lines
from ._text_ratchet import DEFAULT_BASELINE_DIR, enforce_findings, is_test_path, normalize_line, record_finding, require_text_floor, text_scan
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import record_files_read
from ._core.scan import ParsedFile, ScanResult

__all__ = ["find_unscrubbed_git_spawns", "assert_no_new_unscrubbed_git_spawns"]

_SUBPROCESS_CALLS = frozenset({"run", "Popen", "check_output", "check_call", "call"})
_DART_SPAWN = re.compile(r"Process\.(?:run|runSync|start)\(\s*['\"]git['\"]")
# GIT_ is case-sensitive (an environment variable name); the helper names are not, so _cleanEnv and clean_env both count.
_NO_PARENT_ENV = re.compile(r"\bincludeParentEnvironment\s*:\s*false\b")
# "GIT" as a whole literal is a prefix too: `if not name.startswith("GIT")`.
_SCRUBBER = re.compile(r"""GIT_|(['"])GIT\1|(?i:git_?env|clean_?env|scrub|strip|without_?git|git_?hook_?env)""")


def _is_git_argv(node: ast.expr, tree: ast.Module) -> bool:
    """Whether the command is git's: ``["git", ...]`` or ``"git ..."``, in place or behind a name (``cmd = ["git", "status"]``)."""
    command = value_behind(node, tree)
    if isinstance(command, (ast.List, ast.Tuple)) and command.elts:
        return text_of(command.elts[0], tree) == "git"
    return (text_of(command, tree, unknown="") or "").startswith("git ")


def _assigned_sources(source: str, tree: ast.Module) -> dict[str, list[str]]:
    """``{name: [source of each value assigned to it]}``, so ``env=env`` is judged by what ``env`` was built from."""
    assigned: dict[str, list[str]] = {}
    for name, value in name_bindings(tree):
        assigned.setdefault(name, []).append(code_text(source, value))
    return assigned


def _env_scrubs(env: ast.expr, source: str, assigned: dict[str, list[str]], functions: dict[str, ast.FunctionDef]) -> bool:
    if isinstance(env, ast.Name):
        return any(_SCRUBBER.search(text) for text in assigned.get(env.id, []))
    # a helper of this module is judged by the environment it builds: its code names GIT_* (audit 37-F27)
    helper = functions.get(getattr(env.func, "id", "")) if isinstance(env, ast.Call) else None
    return bool(_SCRUBBER.search(code_text(source, helper or env)))


def _python_spawns(rel: str, source: str, tree: ast.Module, found: dict[str, str]) -> None:
    lines = text_lines(source)
    assigned = _assigned_sources(source, tree)
    aliases = ImportAliases.from_tree(tree)
    functions = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    calls = sorted((n for n in nodes_of(tree, ast.Call)), key=lambda n: (n.lineno, n.col_offset))
    for node in calls:
        module, _, name = (aliases.qualified_name(node) or "").rpartition(".")
        command = argument(node, 0, "args") if module == "subprocess" and name in _SUBPROCESS_CALLS else None
        if command is None or not _is_git_argv(command, tree):
            continue
        env = next((kw.value for kw in node.keywords if kw.arg == "env"), None)
        if env is not None and _env_scrubs(env, source, assigned, functions):
            continue
        line = lines[node.lineno - 1]
        why = "passes no env=" if env is None else "passes an env that neither drops GIT_* nor calls a scrubbing helper"
        record_finding(found, f"{rel}: {normalize_line(line)}", f"line {node.lineno} spawns git and {why}")


def _dart_spawns(rel: str, text: str, found: dict[str, str]) -> None:
    for match in _DART_SPAWN.finditer(text):
        depth = 0
        # The '(' that opens the call. match.end() - 1 is the closing quote of 'git', and walking from there ended the
        # body at the first nested call's ')' or, with none, kept only `Process.run('git'`: an `environment:` written as a
        # map literal was then reported as missing.
        start = text.index("(", match.start())
        end = start
        for index in range(start, len(text)):
            if text[index] == "(":
                depth += 1
            elif text[index] == ")":
                depth -= 1
                if depth == 0:
                    end = index
                    break
        body = text[match.start() : end + 1]
        environment = re.search(r"\benvironment\s*:", body)
        scrubbed = environment is not None and _SCRUBBER.search(body[environment.end() :])
        # Dart MERGES `environment:` into the parent's unless includeParentEnvironment is false, so a scrubbed map alone
        # still hands the child the hook's GIT_DIR.
        if scrubbed and _NO_PARENT_ENV.search(body):
            continue
        line_start = text.rfind("\n", 0, match.start()) + 1
        line_end = text.find("\n", match.start())
        line = text[line_start : len(text) if line_end < 0 else line_end]
        if environment is None:
            why = "passes no environment:"
        elif scrubbed:
            why = "scrubs environment: without includeParentEnvironment: false, so Dart merges the parent's GIT_* back in"
        else:
            why = "passes an environment that neither drops GIT_* nor calls a scrubbing helper"
        number = text.count("\n", 0, match.start()) + 1
        record_finding(found, f"{rel}: {normalize_line(line)}", f"line {number} spawns git and {why}")


def _find_check(root: Union[str, Path], *, min_files: int = 1, allow_unparsed: bool = False) -> FileCheck:
    root = Path(root)
    dart, unreadable = text_scan(root, ("*.dart",))
    # Python files are only listed: the walk reads them, and reading the whole tree here as well would leave all its bytes in the cache.
    python = [(path, relative_posix(path, root)) for path in iter_files(root, ("*.py",), exclude=DEFAULT_EXCLUDE)]
    tests = [(path, rel, None) for path, rel in python if is_test_path(rel)] + [(f.path, f.rel, f.text) for f in dart if is_test_path(f.rel)]
    tests.sort(key=lambda test: test[1])
    # An unreadable file is in the corpus too: the gate reached it and reports it, so it counts toward the floor.
    require_text_floor("git_child_env", len(tests) + sum(is_test_path(k.rsplit(": ", 1)[0]) for k in unreadable), min_files=min_files, root=root)
    count = len(python) + len(dart)
    spawns: "dict[Path, dict[str, str]]" = {}
    rels = {path: rel for path, rel, text in tests if text is None}

    def visit(parsed: ParsedFile) -> None:
        _python_spawns(rels[parsed.path], parsed.source, parsed.tree, spawns.setdefault(parsed.path, {}))

    def finish(scan: ScanResult) -> "dict[str, str]":
        found = {} if allow_unparsed else {k: v for k, v in unreadable.items() if is_test_path(k.rsplit(": ", 1)[0])}
        unparsed = {p.path: p for p in scan.unparsed}
        for path, rel, text in tests:
            problem = unparsed.get(path)
            if problem is not None and allow_unparsed:
                continue
            if problem is not None:  # a file the gate cannot read is a finding, not a traceback (audit 41-T2)
                why = f"{problem.path}:{problem.line}: {problem.kind}: {problem.message}"
                record_finding(found, f"{rel}: {problem.kind}", f"cannot be {'parsed' if problem.kind == 'unparsable' else 'read'}, so its git spawns cannot be checked: {why}")
            elif text is None:
                found.update(spawns.get(path, {}))
            else:
                _dart_spawns(rel, text, found)
        record_files_read(count)
        return found

    return FileCheck(list(rels), visit, finish, min_files=0)


def find_unscrubbed_git_spawns(root: Union[str, Path], *, min_files: int = 1, allow_unparsed: bool = False) -> dict[str, str]:
    """``{key: description}`` for each git spawn in a test file under *root* that does not scrub ``GIT_*`` from its environment.

    Raises ``CorpusError`` when fewer than *min_files* test files are found (see :func:`require_text_floor`). A test file that cannot be read or
    parsed is a finding, unless *allow_unparsed*."""
    return run_check(_find_check(root, min_files=min_files, allow_unparsed=allow_unparsed))


def _assert_check(repo_root: Union[str, Path], *, baseline_dir: Optional[str] = None, min_files: int = 1, allow_unparsed: bool = False) -> FileCheck:
    def report(found: "dict[str, str]") -> None:
        enforce_findings(
            "git_child_env",
            found,
            repo_root=repo_root,
            baseline_dir=baseline_dir or DEFAULT_BASELINE_DIR,
            label="git_child_env",
            guidance="A test's git child inherits GIT_DIR and friends from a hook and runs against the wrong repository. Pass an env with GIT_* removed.",
        )

    return _find_check(repo_root, min_files=min_files, allow_unparsed=allow_unparsed).then(report)


@checked_per_file(_assert_check, weight=4)
def assert_no_new_unscrubbed_git_spawns(repo_root: Union[str, Path], *, baseline_dir: Optional[str] = None, min_files: int = 1, allow_unparsed: bool = False) -> None:
    """Fail on a git spawn in a test that does not scrub ``GIT_*`` and the baseline does not accept (``tool/meta/baselines/git_child_env.json``)."""
    run_check(_assert_check(repo_root, baseline_dir=baseline_dir, min_files=min_files, allow_unparsed=allow_unparsed))
