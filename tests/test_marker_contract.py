"""Every gate reads its opt-out comment by the one rule of ``_core.markers``, shown on the gate's own canary.

The marker is written at each line that a finding of the ``violation`` canary names, the place where a reader of the report puts it.
``# <marker>: <reason>`` there, or alone on the line above, accepts the finding. A marker without a reason, one that prose or a string only mentions, and
the comment behind the previous statement accept nothing.
"""

from __future__ import annotations

import ast
import re
import tokenize
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple, Optional

import pytest
from test_gate_teeth import CANARIES, _materialize, _outcome

import py_ci_shared
from py_ci_shared._core.source import comment_tokens, text_lines

SRC = Path(py_ci_shared.__file__).resolve().parent
_NAME = re.compile(r"(?:#|//)?\s*([a-z][a-z0-9]*(?:-[a-z0-9]+)*-(?:ok|closed|effort|intentional)):?\s*")
_REASON = "a reviewer's reason"


class Use(NamedTuple):
    """One way to write a marker: where it goes, its text, and whether it accepts the finding."""

    where: str
    text: str
    accepts: bool


USES = {
    "on the line": Use("on", f"{{}}: {_REASON}", True),
    "alone above": Use("above", f"{{}}: {_REASON}", True),
    "no colon and no reason": Use("on", "{}", False),
    "no reason": Use("on", "{}:", False),
    "the message's placeholder": Use("on", "{}: <reason>", False),
    "prose": Use("on", f"not {{}}: {_REASON}", False),
    "inside a string": Use("string", f"{{}}: {_REASON}", False),
    "behind the previous statement": Use("previous", f"{{}}: {_REASON}", False),
}
_HEAD = "behind the previous statement"

#: ``(gate, use)`` where the rule does not hold, and why that is right.
EXCEPTIONS = {
    ("connect_error_echo", _HEAD): "the marker of the first statement of a handler is that of the handler (`pass  # x-ok: <reason>`)",
    ("constant_fallback_cache_key", _HEAD): "the marker of the first statement of a handler is that of the handler (`pass  # x-ok: <reason>`)",
    ("cuda_atomic_determinism", _HEAD): "one note anywhere in a kernel speaks for the whole kernel",
    ("cuda_coalesced_reads", _HEAD): "one note anywhere in a kernel speaks for the whole kernel",
    ("cuda_kernel_fp_types", _HEAD): "one note anywhere in a kernel speaks for the whole kernel",
    ("cuda_nvrtc_headers", _HEAD): "one note anywhere in a kernel speaks for the whole kernel",
}

#: Rules without a marker, by a word of their finding: the gate's other rules have one.
UNMARKED = {
    "atomic_write_staging": ("npsave-suffix",),  # the rename of a file that is never written is a defect in every case
    "fail_open_handlers": ("admit_on_error", "gate_returns_true"),  # an error that reads as a pass is accepted in the baseline only
    "module_cache_thread_safety": ("unlocked-cache",),  # answered with a lock, or in the baseline
}


def _constants(gate: str) -> "dict[str, list[str]]":
    """Constant of the gate's module -> the marker names it spells (one, or the values of a mapping)."""
    out: "dict[str, list[str]]" = {}
    for stmt in ast.parse((SRC / f"{gate}.py").read_text(encoding="utf-8")).body:
        if isinstance(stmt, ast.Assign) and isinstance(stmt.targets[0], ast.Name):
            values = stmt.value.values if isinstance(stmt.value, ast.Dict) else [stmt.value]
            names = [m.group(1) for v in values if isinstance(v, ast.Constant) and isinstance(v.value, str) for m in [_NAME.fullmatch(v.value)] if m]
            if names:
                out[stmt.targets[0].id] = names
    return out


def _bare(gate: str) -> bool:
    """The gate documents a marker without a reason (``bare=True``)."""
    calls = (n for n in ast.walk(ast.parse((SRC / f"{gate}.py").read_text(encoding="utf-8"))) if isinstance(n, ast.Call))
    named = {name for name, values in _constants(gate).items() if values}
    return any(any(kw.arg == "bare" for kw in call.keywords) and any(isinstance(a, ast.Name) and a.id in named for a in call.args) for call in calls)


GATES = [gate for gate in sorted(CANARIES) if (SRC / f"{gate}.py").is_file() and _constants(gate)]


def _located(failure: str, root: Path) -> "Iterator[tuple[Path, int]]":
    """``(file, line)`` of each finding: ``file:12``, or ``file::KERNEL:3`` for the third line of the kernel text ``KERNEL``."""
    text = failure.replace("\\", "/").replace(root.as_posix() + "/", "")
    for rel, kernel, number in re.findall(r"([^\s:`'\"()\[\],]+\.[A-Za-z]\w*)(?:::(\w+))?:(\d+)", text):
        paths = [root / rel] if (root / rel).is_file() else [p for p in sorted(root.rglob(rel)) if p.is_file()] if "/" not in rel else []
        for path in paths[:1]:
            before = 0
            if kernel:
                source = text_lines(path.read_text(encoding="utf-8"))
                before = next(i for i, line in enumerate(source) if line.startswith(f"{kernel} "))
            yield path, before + int(number)


def _comment_at(lines: "list[str]", number: int) -> "Optional[str]":
    """The comment that Python reads on this line; ``None`` when there is none, as for a ``#`` that lands in a string."""
    try:
        return dict(comment_tokens("\n".join(lines))).get(number)
    except (SyntaxError, tokenize.TokenError):
        return None


def _written(lines: "list[str]", number: int, use: Use, comment: str, python: bool, kernel: bool) -> "list[str]":
    """*lines* with *comment* at line *number*: behind it, above it, behind a statement of its own above it, or in a string at its end."""
    before, line, after = lines[: number - 1], lines[number - 1], lines[number:]
    indent = line[: len(line) - len(line.lstrip())]
    if use.where == "on":
        return [*before, f"{line}  {comment}", *after]
    if use.where == "string":
        there = _comment_at(lines, number)
        code = line[: line.rindex(there)].rstrip() if there else line
        return [*before, f"{code}; _canary = {comment!r}  {there or ''}".rstrip(), *after]
    statement = "" if use.where == "above" else "_canary = 0  " if python and not kernel else ";  " if kernel else "_canary: 0  "
    return [*before, f"{indent}{statement}{comment}", line, *after]


def _marked(gate: str, lines: "list[str]", number: int, use: Use, names: "list[str]", python: bool) -> "Optional[list[str]]":
    """*lines* with the markers *names* written as *use* at line *number*, or ``None`` when the file cannot hold that."""

    def attempt(opener: str) -> "list[str]":
        return _written(lines, number, use, "  ".join(f"{opener} {use.text.format(name)}" for name in names), python, opener == "//")

    out = attempt("#")
    if python and use.where != "string" and _comment_at(out, number) is None:  # it landed in a string: a kernel has comments of its own
        out = attempt("//") if re.search(r"kernel_marked\(|\"//\"", (SRC / f"{gate}.py").read_text(encoding="utf-8")) else []
    try:
        ast.parse("\n".join(out) if python else "")
    except SyntaxError:
        return None
    return out or None


def _mark(gate: str, root: Path, places: "dict[Path, set[int]]", use: Use, names: "list[str]") -> bool:
    """Write *use* at every place; False when one of them cannot hold it."""
    for path, numbers in places.items():
        lines = path.read_text(encoding="utf-8").split("\n")
        for number in sorted(numbers, reverse=True):
            marked = _marked(gate, lines, number, use, names, path.suffix == ".py")
            if marked is None:
                return False
            lines = marked
        path.write_text("\n".join(lines), encoding="utf-8", newline="")
    return True


def _judged(failure: "Optional[str]", root: Path, unmarked: "tuple[str, ...]") -> "dict[Path, set[int]]":
    """The places of the findings that have a marker."""
    out: "dict[Path, set[int]]" = {}
    kept = "\n".join(line for line in (failure or "").splitlines() if not any(rule in line for rule in unmarked))
    for path, number in _located(kept, root):
        out.setdefault(path, set()).add(number)
    return out


def _count(places: "dict[Path, set[int]]") -> int:
    return sum(len(numbers) for numbers in places.values())


def _deviation(gate: str, use: Use, names: "list[str]", tmp_path: Path, first_line: str = "") -> "Optional[str]":
    """How the gate breaks the rule for *use* (``""``: it does not), or ``None`` when the file of the finding cannot hold that use."""
    unmarked = UNMARKED.get(gate, ())
    root = _materialize(gate, "violation", tmp_path)
    for path in root.rglob("*.py") if first_line else ():
        path.write_bytes(first_line.encode() + path.read_bytes())
    before = _judged(_outcome(lambda: CANARIES[gate].run(root)), root, unmarked)
    assert before, f"{gate}: no finding of its canary names a line where its marker could stand"
    if not _mark(gate, root, before, use, names):
        return None
    after = _count(_judged(_outcome(lambda: CANARIES[gate].run(root)), root, unmarked))
    if use.accepts:
        return f"{after} of {_count(before)} finding(s) left" if after else ""
    return f"accepted {_count(before) - after} of {_count(before)} finding(s)" if after < _count(before) else ""


@pytest.mark.parametrize("gate", GATES)
def test_the_marker_of_a_gate_follows_the_one_rule(gate: str, tmp_path: Path) -> None:
    names = sorted({name for values in _constants(gate).values() for name in values})
    wrong, stale, held = [], [], set()
    for i, (title, use) in enumerate(USES.items()):
        if not use.accepts and ("not " not in use.text and _REASON not in use.text) and _bare(gate):
            continue  # documented without a reason
        deviation = _deviation(gate, use, names, tmp_path / str(i))
        if deviation and use.where != "on" and not use.accepts and _deviation(gate, use, ["reviewed"], tmp_path / f"{i}-neutral"):
            deviation = ""  # the edit itself changed what the gate sees, whatever the comment says
        if deviation == "":
            held.add(title)
        if deviation and (gate, title) not in EXCEPTIONS:
            wrong.append(f"{title}: {deviation}")
        if not deviation and (gate, title) in EXCEPTIONS:
            stale.append(title)
    assert not wrong, f"{gate} ({', '.join(names)}) reads its marker differently from _core.markers:\n  " + "\n  ".join(wrong)
    assert not stale, f"{gate}: EXCEPTIONS entries that no longer apply: {stale}"
    assert "alone above" in held, f"{gate}: no file of its canary could hold the marker, so nothing was checked"


@pytest.mark.parametrize("gate", GATES)
def test_the_marker_is_found_behind_a_line_break_that_is_none_for_python(gate: str, tmp_path: Path) -> None:
    """A form feed, NEL or U+2028 in a comment moved every later line by one for ``str.splitlines``: the gate read the marker of another line."""
    names = sorted({name for values in _constants(gate).values() for name in values})
    deviation = _deviation(gate, USES["alone above"], names, tmp_path, first_line="# page \x0c \x85 \u2028 break\n")
    assert deviation == "", f"{gate}: {deviation}"


#: Gates whose failure text is written by the caller.
REPORTS = {"conceded_defect_pins"}


@pytest.mark.parametrize("gate", [gate for gate in GATES if gate not in REPORTS])
def test_the_failure_of_a_gate_names_its_marker(gate: str, tmp_path: Path) -> None:
    """31 gates reported a line without a word on how to accept it, so the only pointer was the docstring."""
    root = _materialize(gate, "violation", tmp_path)
    failure = _outcome(lambda: CANARIES[gate].run(root)) or ""
    missing = [name for values in _constants(gate).values() for name in values if name not in failure]
    assert not missing, f"{gate} does not say that `# {missing[0]}: <reason>` accepts a finding (add it to the guidance, not to the message of the finding):\n{failure}"


#: Modules that may look for their marker themselves.
OWN_READERS = {"ddl_lock_safety": "a SQL comment (`-- rewrite-ok: <reason>`) of a migration, whose reason is part of the report"}
_SPELLS_A_MARKER = re.compile(r"-(?:ok|intentional)\b|\b(?:best-effort|fail-closed)\b")
_TEXT_SEARCHES = frozenset({"find", "index", "startswith", "endswith", "count", "partition", "rpartition", "split"})


def _is_marker(node: ast.AST, constants: "dict[str, list[str]]") -> bool:
    return (isinstance(node, ast.Name) and node.id in constants) or (isinstance(node, ast.Constant) and isinstance(node.value, str) and bool(_NAME.fullmatch(node.value)))


def _own_reading(node: ast.AST, constants: "dict[str, list[str]]") -> bool:
    """A regular expression that spells a marker, ``MARKER in line`` or ``line.find(MARKER)``."""
    if isinstance(node, ast.Compare):
        return any(isinstance(op, (ast.In, ast.NotIn)) for op in node.ops) and _is_marker(node.left, constants)
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args):
        return False
    if isinstance(node.func.value, ast.Name) and node.func.value.id == "re":
        return any(isinstance(n, ast.Constant) and isinstance(n.value, str) and _SPELLS_A_MARKER.search(n.value) for n in ast.walk(node.args[0]))
    return node.func.attr in _TEXT_SEARCHES and _is_marker(node.args[0], constants)


def _own_readers(source: str, constants: "dict[str, list[str]]") -> "list[int]":
    return [node.lineno for node in ast.walk(ast.parse(source)) if _own_reading(node, constants)]


def test_no_module_reads_its_marker_on_its_own() -> None:
    """Copies of the reading rule are how 25 gates came to accept ``# TODO: not x-ok``, and 37 a marker inside a string."""
    found = {}
    for path in sorted(SRC.glob("*.py")):
        lines = _own_readers(path.read_text(encoding="utf-8"), _constants(path.stem))
        if lines and path.stem not in OWN_READERS:
            found[path.stem] = lines
    assert not found, f"read the marker with _core.markers.has_marker or marker_reason: {found}"
    assert all(_own_readers((SRC / f"{name}.py").read_text(encoding="utf-8"), _constants(name)) for name in OWN_READERS), "an OWN_READERS entry that no longer applies"


@pytest.mark.parametrize(
    ("source", "found"),
    [
        ("X = re.compile(r'#\\s*seed-ok:')", True),
        ("X = re.search(f'{a}|seed-ok', line)", True),
        ("X = MARKER in line", True),
        ("X = '# seed-ok:' not in line", True),
        ("X = line.find(MARKER)", True),
        ("X = has_marker(lines, MARKER, 1)", False),
        ("X = line.find(other)", False),
        ("X = name in line", False),
        ("X = f'mark it `# {MARKER} <reason>`'", False),
    ],
)
def test_the_reading_of_a_marker_is_recognised(source: str, found: bool) -> None:
    assert bool(_own_readers(source, {"MARKER": ["seed-ok"]})) is found


def test_the_exceptions_name_gates_with_a_marker() -> None:
    assert {gate for gate, _ in EXCEPTIONS} | set(UNMARKED) <= set(GATES)
    assert len(GATES) > 80, "the canaries of most gates with a marker are judged here"
