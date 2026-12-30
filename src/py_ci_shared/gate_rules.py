"""The rules that a gate has to keep, for the gates of this package and for those that a repository writes itself: one list, so a new rule holds for both.

A gate runs on every commit, so its cost is part of its contract. Each rule names a way in which gates became slow or read a file that nobody else had to read:

* ``own-walk``: ``ast.walk``, ``ast.iter_child_nodes`` or a ``NodeVisitor`` of its own. ``nodes_of(tree, ast.Call)`` answers from the one walk that all gates share.
* ``own-parse``: ``ast.parse`` or ``quiet_parse`` of anything but a snippet that is written out in the call. The shared pass has parsed the file already.
* ``whole-repository``: ``scan_python``, which holds the trees of all files at once.
* ``reads-in-a-loop``: a loop over the files that a function lists which opens each of them, in every run. ``FileCheck`` and ``facts_of_files`` remember what a file gave.
  The settings in one folder (``folder.glob("*.yml")``) are few whatever the size of the repository.
* ``no-example``: a scan of which no test shows that it finds a violation, see :mod:`py_ci_shared._gate_examples`.
* ``plugin-off``: a setting or workflow that takes the pytest plugin of this package away, and with it these rules and the budgets.
* ``needless-marker``: a ``gate-rule-ok`` where no rule is broken any more.

A place that has to be as it is says why on the line of the finding or alone on the line above: ``# gate-rule-ok: <reason>``.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from typing import Optional, Union

from ._core import Finding, ImportAliases, nodes_of
from ._core.lockstep import NESTED_RUN
from ._core.markers import has_marker, marker_texts
from ._core.perfile import FileCheck, checked_per_file, run_check
from ._core.scan import ParsedFile, ScanResult
from ._core.shared_helpers import argument, final_name, is_snippet
from ._core.source import comment_tokens, read_source
from ._core.vocabulary import FILE_LISTERS
from ._gate_examples import Told, functions_in, without_example

__all__ = ["RULES", "assert_gate_rules", "find_gate_rule_breaks", "find_plugin_switched_off", "rule_breaks_in"]

RULES = {
    "own-walk": "walks the tree on its own; take nodes_of(tree, ast.Call) from py_ci_shared._core, which answers from one walk for all gates",
    "own-parse": "parses on its own; judge the file in the visit of a FileCheck of the shared pass, which has parsed it",
    "whole-repository": "holds the trees of all files at once; judge one file at a time in the visit of a FileCheck",
    "reads-in-a-loop": "opens every file that it lists, in every run; use a FileCheck for Python files and facts_of_files() for texts",
    "no-example": "scans, and no test shows that it finds anything; hand the judging function a violation (a snippet, or a file in tmp_path) and expect the finding",
    "plugin-off": "takes the pytest plugin of py-ci-shared away, which holds the gates to these rules and to their budgets",
    "needless-marker": "excuses nothing on this line; take the comment away",
}
#: The folder with the gates, or their files.
Gates = Union[str, Path, Iterable[Path]]
_MARKERS = ("gate-rule-ok", "one-parse-ok")
_WALKS = frozenset({"ast.walk", "ast.iter_child_nodes"})
_BASES = frozenset({"ast.NodeVisitor", "ast.NodeTransformer"})
# What lists the files of a tree, and what opens a file.
_LISTS = FILE_LISTERS | {"walk"}
_READS = frozenset({"open", "parse_file", "parse_source", "read_bytes", "read_corpus_text", "read_named_text", "read_source", "read_text", "read_text_if_not_binary", "text_of"})
_LOOPS = (ast.For, ast.AsyncFor, ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)


def _is_expression_parse(call: ast.Call) -> bool:
    """``ast.parse(text, mode="eval")``: an expression string, not a module."""
    mode = argument(call, 2, "mode")
    return isinstance(mode, ast.Constant) and mode.value == "eval"


def _rule_of_call(call: ast.Call, tree: ast.Module, aliases: ImportAliases) -> Optional[str]:
    name = aliases.qualified_name(call) or ""
    if name in _WALKS:
        return "own-walk"
    if name == "ast.parse" or final_name(call.func) == "quiet_parse":
        return None if _is_expression_parse(call) or is_snippet(argument(call, 0, "source"), tree) else "own-parse"
    return "whole-repository" if final_name(call.func) == "scan_python" else None


def _is_one_folder(call: ast.Call) -> bool:
    """``folder.glob("*.yml")``: the workflows, the baselines, whatever stands in one folder, but no Python files, which the shared pass has parsed."""
    pattern = argument(call, 0, "pattern")
    text = pattern.value if isinstance(pattern, ast.Constant) and isinstance(pattern.value, str) else "**"
    return isinstance(call.func, ast.Attribute) and call.func.attr == "glob" and "**" not in text and re.search(r"\.(?!py)[^.]*\w$", text) is not None


def _lists(node: ast.AST) -> bool:
    return any(final_name(call.func) in _LISTS and not _is_one_folder(call) for call in nodes_of(node, ast.Call))


def _calls(nodes: "Iterable[ast.AST]", names: "frozenset[str]") -> bool:
    return any(final_name(call.func) in names for node in nodes for call in nodes_of(node, ast.Call))


def _over_and_body(loop: ast.AST) -> "Iterator[tuple[ast.expr, list[ast.AST]]]":
    """What *loop* goes over, and what it does with one of them."""
    if isinstance(loop, (ast.For, ast.AsyncFor)):
        yield loop.iter, list(loop.body)
        return
    given: "list[ast.AST]" = [loop.key, loop.value] if isinstance(loop, ast.DictComp) else [loop.elt]  # type: ignore[attr-defined]
    parts: "list[ast.comprehension]" = loop.generators  # type: ignore[attr-defined]
    for at, part in enumerate(parts):
        later = [piece for other in parts[at + 1 :] for piece in (other.iter, *other.ifs)]
        yield part.iter, [*given, *part.ifs, *later]


def _reading_loops(function: "ast.FunctionDef | ast.AsyncFunctionDef") -> "Iterator[int]":
    """The lines of the loops in *function* that open what the function has listed."""
    listed = {
        name.id
        for node in nodes_of(function, ast.Assign, ast.AnnAssign)
        if node.value is not None and _lists(node.value)
        for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        for name in nodes_of(target, ast.Name)
    }
    for loop in nodes_of(function, *_LOOPS):
        for over, body in _over_and_body(loop):
            if (_lists(over) or any(name.id in listed for name in nodes_of(over, ast.Name))) and _calls(body, _READS):
                yield getattr(loop, "lineno", 1)
                break


def rule_breaks_in(tree: ast.Module) -> "Iterator[tuple[int, str, str]]":
    """``(line, rule, where)`` for each break of a rule in one module, whatever its comments say; *where* is the function or the name that breaks it."""
    aliases = ImportAliases.from_tree(tree)
    for call in nodes_of(tree, ast.Call):
        rule = _rule_of_call(call, tree, aliases)
        if rule is not None:
            yield call.lineno, rule, final_name(call.func) or "a call"
    for node in nodes_of(tree, ast.ClassDef):
        if any((aliases.qualified_name(base) or "") in _BASES for base in node.bases):
            yield node.lineno, "own-walk", node.name
    seen: "set[int]" = set()  # a loop of an inner function is one of the outer function too
    for function in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
        for line in _reading_loops(function):
            if line not in seen:
                seen.add(line)
                yield line, "reads-in-a-loop", function.name


def _finding(rel: str, line: int, rule: str, where: str) -> Finding:
    return Finding(rel, line, rule, f"{where} {RULES[rule]}")


def _accepted_at(lines: "Sequence[str]", line: int) -> bool:
    return any(has_marker(lines, marker, line, line) for marker in _MARKERS)


def _needless(parsed: ParsedFile, broken: "set[int]") -> "Iterator[int]":
    """The lines of the ``gate-rule-ok`` comments that speak for none of the lines *broken*."""
    if _MARKERS[0] not in parsed.source:
        return
    lines = parsed.lines
    for line, comment in comment_tokens(parsed.source, parses=True):
        if marker_texts(comment, _MARKERS[0]):
            spoken_for = line
            while spoken_for <= len(lines) and lines[spoken_for - 1].lstrip().startswith("#"):
                spoken_for += 1
            if spoken_for not in broken and line not in broken:
                yield line


def _find_check(
    gates: Gates,
    *,
    min_files: int = 1,
    use_git: Optional[bool] = None,
    allow_unparsed: bool = False,
    examples: "Iterable[Path]" = (),
) -> FileCheck:
    """*examples* are more test modules, which are held to no rule but may show that a gate finds something."""
    found: "list[Finding]" = []
    shown = frozenset(examples)
    told: "list[Told]" = []
    markers: "list[tuple[str, int, int]]" = []  # file, line of a marker that excuses no break of its line, the line that it speaks for

    def visit(parsed: ParsedFile) -> None:
        if parsed.path in shown:
            told.extend(one._replace(scans=False, registered=False) for one in functions_in(parsed.tree, parsed.rel))
            return
        lines, broken = parsed.lines, set()
        for line, rule, where in sorted(rule_breaks_in(parsed.tree)):
            broken.add(line)
            if not _accepted_at(lines, line):
                found.append(_finding(parsed.rel, line, rule, where))
        excused = {}
        for one in functions_in(parsed.tree, parsed.rel):
            told.append(one)
            excused[one.line] = _accepted_at(lines, one.line)
        idle = set(_needless(parsed, broken))
        markers.extend((parsed.rel, line, max((at for at, ok in excused.items() if ok and _speaks_for(lines, line, at)), default=0)) for line in sorted(idle))

    def finish(scan: ScanResult) -> "list[Finding]":
        scan.assert_ok(allow_unparsed=allow_unparsed)
        unseen = {(one.path, one.line): one for one in without_example(told)}
        excused = {(rel, function) for rel, _, function in markers if function}
        found.extend(_finding(*place, "no-example", one.name) for place, one in unseen.items() if place not in excused)
        found.extend(_finding(rel, line, "needless-marker", f"`{_MARKERS[0]}`") for rel, line, function in markers if (rel, function) not in unseen)
        return sorted(found, key=lambda one: (one.path, one.line))

    return FileCheck(gates if isinstance(gates, (str, Path)) else [*gates, *shown], visit, finish, min_files=min_files, use_git=use_git)


def _speaks_for(lines: "Sequence[str]", marker: int, line: int) -> bool:
    """Whether the comment on line *marker* stands on *line* or in the comment lines directly above it."""
    return marker == line or (marker < line and all(lines[at - 1].lstrip().startswith("#") for at in range(marker, line)))


_SETTINGS = ("pyproject.toml", "pytest.ini", "tox.ini", "setup.cfg", ".pre-commit-config.yaml", "Makefile", "justfile", "noxfile.py")
_SCRIPTS = (".github/workflows/*.y*ml", "scripts/*.sh", "scripts/*.ps1", ".githooks/*")
_AUTOLOAD_OFF = "PYTEST_DISABLE_PLUGIN_AUTOLOAD"
_LOADS_IT = re.compile(r"-p[\s\"',=]*py_ci_shared")
_OFF = re.compile(r"\bno:py_ci_shared\b(?!\.)|\b" + NESTED_RUN + r"\b")


def find_plugin_switched_off(root: Union[str, Path]) -> "list[Finding]":
    """The lines of the settings, hooks and workflows below *root* that start pytest without the plugin of this package."""
    top, found = Path(root), []
    for path in [top / name for name in _SETTINGS] + sorted(path for pattern in _SCRIPTS for path in top.glob(pattern)):
        text = read_source(path) if path.is_file() else ""
        lines = text.splitlines()
        for number, line in enumerate(lines, 1):
            off = _OFF.search(line) or (_AUTOLOAD_OFF in line and not _LOADS_IT.search(text))
            if off and not line.lstrip().startswith("#") and not has_marker(lines, _MARKERS[0], number):
                found.append(_finding(path.relative_to(top).as_posix(), number, "plugin-off", "this line"))
    return found


def find_gate_rule_breaks(
    gates: Gates,
    *,
    min_files: int = 1,
    use_git: Optional[bool] = None,
    allow_unparsed: bool = False,
) -> "list[Finding]":
    """Every break of one of :data:`RULES` in the modules under *gates*: the folder in which a repository keeps its own gates, or a list of files."""
    return run_check(_find_check(gates, min_files=min_files, use_git=use_git, allow_unparsed=allow_unparsed))


def _assert_check(
    gates: Gates,
    *,
    min_files: int = 1,
    use_git: Optional[bool] = None,
    allow_unparsed: bool = False,
    examples: "Iterable[Path]" = (),
) -> FileCheck:
    def report(found: "list[Finding]") -> None:
        if found:
            raise AssertionError(
                f"{len(found)} break(s) of the rules for gates (py_ci_shared.gate_rules); mend them, or say on the line why it has to be so with "
                "`# gate-rule-ok: <reason>`:\n  " + "\n  ".join(one.render() for one in found)
            )

    return _find_check(gates, min_files=min_files, use_git=use_git, allow_unparsed=allow_unparsed, examples=examples).then(report)


@checked_per_file(_assert_check)
def assert_gate_rules(
    gates: Gates,
    *,
    min_files: int = 1,
    use_git: Optional[bool] = None,
    allow_unparsed: bool = False,
    examples: "Iterable[Path]" = (),
) -> None:
    """Fail on every gate below *gates* (a folder, or a list of files) that breaks one of :data:`RULES`, and on fewer than *min_files* files.

    *examples* are more test modules, which are held to no rule but may show that a gate finds something."""
    run_check(_assert_check(gates, min_files=min_files, use_git=use_git, allow_unparsed=allow_unparsed, examples=examples))
