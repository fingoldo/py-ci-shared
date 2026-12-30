"""A script called ``check...`` writes no tracked file, unless an option such as ``--record`` asks for it.

One app's ``check-contract.sh`` downloaded the recorded API description over the committed one and compared the two
afterwards: it could not fail, and every run changed the working tree. A check that writes a tracked file is a finding,
unless the write stands behind an option that says so: ``--record``, ``--refresh``, ``--fix``, ``--write`` or ``--update``.

Read are the files named ``check*`` under ``tool``, ``tools``, ``scripts`` and ``.githooks``, shell and Python:

* shell: ``>``, ``>>``, ``tee``, ``cp``, ``mv``, ``install`` and ``sed -i``. Variables that the script assigns once are
  followed, as are the usual spellings of the repository's root (``$(cd "$(dirname "$0")/.." && pwd)``);
* Python: ``write_text``, ``write_bytes``, ``open(..., "w")`` and the ``shutil`` copies and moves, with names that are
  assigned once and paths joined with ``/``.

A write counts when its target is tracked by git (or, given as a folder, holds tracked files). A target under ``mktemp`` or
``/tmp`` is none. One that cannot be worked out is no finding; the passing gate says how many there were.

Usage in a consumer's meta test::

    from py_ci_shared.check_scripts_do_not_write import assert_check_scripts_do_not_write

    def test_checks_do_not_write():
        assert_check_scripts_do_not_write(REPO_ROOT)
"""

from __future__ import annotations

import ast
import posixpath
import re
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any, Optional, Union

from ._core import Finding, ScanResult, SourceError, SourceProblem, iter_files, parse_source, relative_posix
from ._core.node_index import nodes_of
from ._core.node_index import walk
from ._core.unparse import unparse_stable
from ._core.source import read_named_text, text_lines
from ._core.outcome import add_note
from ._gate_run import enforce_findings
from ._shell_blocks import _Lexer, logical_lines
from ._core.visit_cache import facts_of_files
from ._gate_report import text_scan_result

__all__ = ["CHECK_FOLDERS", "REFRESH_FLAG", "RULE", "assert_check_scripts_do_not_write", "find_writing_checks"]

RULE = "check-writes-tracked-file"
GATE = "check_scripts_do_not_write"
REFRESH_FLAG = "--refresh-check-scripts-do-not-write-baseline"
CHECK_FOLDERS = ("tool", "tools", "scripts", ".githooks")
_OPTION = re.compile(r"--(?:record|refresh|fix|write|update)\b")
_OPTION_NAME = re.compile(r"(?:^|_)(?:record|refresh|fix|write|update)(?:_|$)", re.IGNORECASE)
_TEMP = "\0temp"  # a path outside of the repository
_ASSIGN = re.compile(r"^(?:(?:local|readonly|export|declare)\s+)?([A-Za-z_]\w*)=(.*)$", re.DOTALL)
_VAR = re.compile(r"\$\{([A-Za-z_]\w*)\}|\$([A-Za-z_]\w*)")
_REDIRECT = re.compile(r"^(?:\d|&)?>>?\|?(.*)$", re.DOTALL)
_EXITS = ("exit", "return")


# ------------------------------------------------------------------ shell


def _shell_value(raw: str, names: dict[str, Optional[str]], script_dir: str) -> Optional[str]:
    """*raw* as a path from the repository's root, ``_TEMP``, or None when it cannot be worked out."""
    text = raw.strip()
    if re.search(r"\bmktemp\b", text):
        return _TEMP
    text = re.sub(r"\$\(\s*git rev-parse --show-toplevel\s*\)", "", text)
    text = re.sub(r"\$\(\s*dirname (?:--\s+)?[\"']?(?:\$0|\$\{?BASH_SOURCE(?:\[0\]\})?)[\"']?\s*\)", script_dir, text)
    moved = re.fullmatch(r"[\"']?\$\(\s*cd (?:--\s+)?[\"']?([^\"'$]*)[\"']?\s*&&\s*pwd(?: -P)?\s*\)[\"']?(.*)", text, re.DOTALL)
    if moved:
        text = moved.group(1) + moved.group(2)
    text = text.replace('"', "").replace("'", "")
    unknown = False

    def known(m: "re.Match[str]") -> str:
        nonlocal unknown
        value = names.get(m.group(1) or m.group(2))
        unknown = unknown or value is None
        return value or ""

    text = _VAR.sub(known, text)
    if _TEMP in text or re.match(r"/(?:tmp|dev|var/tmp)\b", text):
        return _TEMP
    if unknown or "$" in text or "`" in text:
        return None
    return posixpath.normpath(text.lstrip("/")) if text.strip("/") else "."


def _shell_targets(words: list[str]) -> Iterator[str]:
    """The operands one simple command writes to."""
    plain: list[str] = []
    skip = False
    for i, word in enumerate(words):
        if skip:
            skip = False
            continue
        m = _REDIRECT.match(word)
        if m is None:
            plain.append(word)
            continue
        target = m.group(1)
        if not target and i + 1 < len(words):
            target, skip = words[i + 1], True
        if target and not target.startswith("&"):
            yield target
    while plain and re.match(r"^[A-Za-z_]\w*=", plain[0]):
        plain.pop(0)
    if plain:
        yield from _command_targets(plain)


def _command_targets(plain: list[str]) -> Iterator[str]:
    operands = [w for w in plain[1:] if not w.startswith("-")]
    if plain[0] == "tee":
        yield from operands
    elif plain[0] in ("cp", "mv", "install") and len(operands) > 1:
        yield operands[-1]
    elif plain[0] == "sed" and any(re.match(r"-\w*i|--in-place", w) for w in plain[1:]):
        yield from operands[1:]


_KEYWORDS = frozenset({"if", "elif", "else", "then", "do", "while", "until", "for", "{", "!", "case", "esac", "fi", "done", "}"})


class _ShellWalk:
    """The writes of a shell script that do not stand behind one of the options."""

    def __init__(self, script_dir: str) -> None:
        self.names: dict[str, Optional[str]] = {"TMPDIR": _TEMP, "RUNNER_TEMP": _TEMP}
        self.options: set[str] = set()
        self.frames: list[tuple[str, bool]] = []  # kind, whether an option is asked for there
        self.behind = False  # an earlier line has ended the script without the option
        self.script_dir = script_dir
        self.writes: list[tuple[int, Optional[str], str]] = []

    def asks(self, text: str) -> bool:
        return bool(_OPTION.search(text)) or any((a or b) in self.options for a, b in _VAR.findall(text))

    def allowed(self) -> bool:
        return self.behind or any(asked for _, asked in self.frames)

    def condition(self, words: list[str]) -> None:
        kind, asked = self.frames.pop()
        self.frames.append((kind, asked or self.asks(" ".join(words))))

    def _leave(self, word: str) -> None:
        while self.frames and word == "esac" and self.frames[-1][0] == "clause":
            self.frames.pop()
        if self.frames:
            self.frames.pop()

    def _keyword(self, head: str, words: list[str]) -> list[str]:
        """Follow the word *head* of the shell; the words after it that are a command."""
        if head in ("if", "while", "until", "for", "{", "case"):
            self.frames.append((head, False))
        elif head in ("fi", "done", "}", "esac"):
            self._leave(head)
        elif head in ("elif", "then") and self.frames:
            self.frames[-1] = ("if" if head == "elif" else head, self.frames[-1][1])
        if head == "case":
            return words[words.index("in") + 1 :] if "in" in words else []
        return words

    def segment(self, line: int, words: list[str], sep: str, after_option: bool) -> None:
        while words and words[0] in _KEYWORDS:
            words = self._keyword(words[0], words[1:])
        inside = self.frames[-1][0] if self.frames else ""
        if inside == "case" and sep == ")":
            self.frames.append(("clause", self.asks(" ".join(words))))
        elif words:
            if inside in ("if", "while", "until"):
                self.condition(words)
            self.command(line, words, after_option)

    def command(self, line: int, words: list[str], after_option: bool) -> None:
        allowed = self.allowed() or after_option
        if words[0] in _EXITS and allowed:
            self.behind = True
        text = " ".join(words)
        m = _ASSIGN.match(text)
        if m and not (len(words) > 1 and words[0] == m.group(0).split(" ")[0] and "$(" not in words[0]):
            name, raw = m.group(1), m.group(2)
            if allowed or self.asks(raw):
                self.options.add(name)
            value = _shell_value(raw, self.names, self.script_dir)
            self.names[name] = value if self.names.get(name, value) == value else None
            return
        if not allowed:
            for target in _shell_targets(words):
                self.writes.append((line, _shell_value(target, self.names, self.script_dir), target))


def _shell_writes(source: str, script_dir: str) -> list[tuple[int, Optional[str], str]]:
    walk = _ShellWalk(script_dir)
    for start, text in logical_lines(text_lines(source)):
        words: list[str] = []
        after_option = False
        for kind, value in [*_Lexer(text).run(), ("sep", "\n")]:
            if kind == "word":
                words.append(value)
                continue
            walk.segment(start + 1, words, value, after_option)
            after_option = value in ("&&", "||") and (after_option or walk.asks(" ".join(words)))
            if value == ";;" and walk.frames and walk.frames[-1][0] == "clause":
                walk.frames.pop()
            words = []
    return walk.writes


# ------------------------------------------------------------------ Python


def _up(path: Optional[str], levels: int = 1) -> Optional[str]:
    for _ in range(levels):
        if path is None or path == _TEMP:
            break
        path = posixpath.dirname(path) or "."
    return path


class _PyPaths:
    """The path that an expression of the script *rel* stands for, from the repository's root; None when it cannot be told."""

    def __init__(self, tree: ast.AST, rel: str) -> None:
        self.names = _py_names(tree)
        self.rel = rel

    def value(self, node: Optional[ast.AST], depth: int = 0) -> Optional[str]:
        if node is None or depth > 12:
            return None
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return _TEMP if node.value.startswith(("/tmp", "/dev")) else node.value
        if isinstance(node, ast.Name):
            return self.rel if node.id == "__file__" else self.value(self.names.get(node.id), depth + 1)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            left, right = self.value(node.left, depth + 1), self.value(node.right, depth + 1)
            return _TEMP if left == _TEMP else None if left is None or right is None else posixpath.normpath(posixpath.join(left, right))
        if isinstance(node, ast.Attribute) and node.attr == "parent":
            return _up(self.value(node.value, depth + 1))
        if isinstance(node, ast.Subscript):
            return self._parents(node, depth)
        return self._call(node, depth) if isinstance(node, ast.Call) else None

    def _parents(self, node: ast.Subscript, depth: int) -> Optional[str]:
        of, at = node.value, node.slice
        if isinstance(of, ast.Attribute) and of.attr == "parents" and isinstance(at, ast.Constant) and isinstance(at.value, int):
            return _up(self.value(of.value, depth + 1), at.value + 1)
        return None

    def _call(self, node: ast.Call, depth: int) -> Optional[str]:
        name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        if name in ("mkdtemp", "mkstemp", "gettempdir", "TemporaryDirectory", "NamedTemporaryFile"):
            return _TEMP
        if name in ("resolve", "absolute", "expanduser") and isinstance(node.func, ast.Attribute):
            return self.value(node.func.value, depth + 1)
        return self.value(node.args[0], depth + 1) if name in ("Path", "str") and len(node.args) == 1 else None


def _py_bindings(node: ast.AST) -> Iterator[tuple[str, Optional[ast.AST]]]:
    if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
        yield node.targets[0].id, node.value
    elif isinstance(node, (ast.With, ast.AsyncWith)):
        yield from ((i.optional_vars.id, i.context_expr) for i in node.items if isinstance(i.optional_vars, ast.Name))
    elif isinstance(node, ast.arg):
        yield node.arg, None
    elif isinstance(node, (ast.For, ast.comprehension)):
        yield from ((n.id, None) for n in nodes_of(node.target, ast.Name))


def _py_names(tree: ast.AST) -> dict[str, Optional[ast.AST]]:
    """Every name with the one value it is given; None for a name with several, or one that a caller gives."""
    out: dict[str, Optional[ast.AST]] = {}
    for node in walk(tree):
        for name, value in _py_bindings(node):
            out[name] = None if name in out else value
    return out


def _py_target(call: ast.Call) -> Optional[ast.AST]:
    func = call.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    if name in ("write_text", "write_bytes") and isinstance(func, ast.Attribute):
        return func.value
    if name == "open":
        method = isinstance(func, ast.Attribute) and not (isinstance(func.value, ast.Name) and func.value.id in ("io", "os", "codecs"))
        at = 0 if method else 1
        mode = next((k.value for k in call.keywords if k.arg == "mode"), call.args[at] if len(call.args) > at else None)
        if isinstance(mode, ast.Constant) and isinstance(mode.value, str) and re.search(r"[wax+]", mode.value):
            return func.value if method and isinstance(func, ast.Attribute) else (call.args[0] if call.args else None)
    if name in ("copy", "copy2", "copyfile", "move", "copytree") and isinstance(func, ast.Attribute) and getattr(func.value, "id", "") == "shutil":
        return call.args[1] if len(call.args) > 1 else None
    return None


def _py_asks(test: ast.AST) -> bool:
    for node in walk(test):
        name = node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""
        if _OPTION_NAME.search(name) or (isinstance(node, ast.Constant) and isinstance(node.value, str) and _OPTION.search(node.value)):
            return True
    return False


def _leaves_without_option(node: ast.AST) -> bool:
    return isinstance(node, ast.If) and _py_asks(node.test) and any(isinstance(n, (ast.Return, ast.Raise)) for n in walk(node))


def _py_calls(node: ast.AST) -> Iterator[ast.Call]:
    """The calls that run without one of the options."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _OPTION_NAME.search(node.name):
        return
    if isinstance(node, (ast.If, ast.IfExp)) and _py_asks(node.test):
        return
    if isinstance(node, ast.Call):
        yield node
    for _, value in ast.iter_fields(node):
        for child in value if isinstance(value, list) else [value]:
            if isinstance(child, ast.AST):
                yield from _py_calls(child)
                if _leaves_without_option(child):
                    break


def _py_writes(tree: ast.Module, rel: str) -> list[tuple[int, Optional[str], str]]:
    paths = _PyPaths(tree, rel)
    found = ((call, _py_target(call)) for call in _py_calls(tree))
    return [(call.lineno, paths.value(target), unparse_stable(target)) for call, target in found if target is not None]


# ------------------------------------------------------------------ the gate


def _is_check(name: str) -> bool:
    return name.startswith("check") and (name.endswith((".sh", ".py")) or "." not in name)


def _writes_of(path: Path, rel: str) -> "Union[list[tuple[int, Optional[str], str]], tuple[int, str, str]]":
    """What one check script writes, or ``(line, kind, message)`` when it cannot be read."""
    try:
        if rel.endswith(".py"):
            return _py_writes(parse_source(path)[1], rel)
        return list(_shell_writes(read_named_text(path), posixpath.dirname(rel)))
    except SourceError as exc:
        return (exc.line if exc.line is not None else 1), exc.kind, exc.message


def _scan(root: Path, roots: Sequence[str], use_git: Optional[bool]) -> tuple[list[Finding], ScanResult, list[str]]:
    tracked = {relative_posix(p, root) for p in iter_files(root, ("*",), use_git=use_git)}
    folders = {posixpath.dirname(t) for t in tracked}
    findings: list[Finding] = []
    unreadable: list[str] = []
    scripts = [rel for rel in sorted(tracked) if _is_check(posixpath.basename(rel)) and rel.split("/")[0] in roots]
    read = dict(zip(scripts, facts_of_files([root / rel for rel in scripts], lambda path: _writes_of(path, relative_posix(path, root)), root)))
    problems = [SourceProblem(root / rel, rel, *why) for rel, why in read.items() if isinstance(why, tuple)]
    judged = {rel: writes for rel, writes in read.items() if isinstance(writes, list)}
    scan = text_scan_result(root, judged, problems)
    for rel, writes in judged.items():
        for line, target, written in writes:
            if target is None:
                unreadable.append(f"{rel}:{line}: {written}")
            elif target in tracked or (target != "." and target in folders):
                message = f"writes {target}, which is tracked: a check compares, and writes only behind --record, --refresh, --fix, --write or --update"
                findings.append(Finding(rel, line, RULE, message, key=f"{RULE}::{rel}::{target}"))
    return findings, scan, unreadable


def find_writing_checks(repo_root: Union[str, Path], *, roots: Sequence[str] = CHECK_FOLDERS, use_git: Optional[bool] = None) -> list[Finding]:
    """Every write of a check script to a tracked file, plus one ``unparsed-file`` finding per script that cannot be read."""
    findings, scan, _ = _scan(Path(repo_root), roots, use_git)
    return sorted(findings + scan.unparsed_findings(), key=lambda f: (f.path, f.line, f.message))


def assert_check_scripts_do_not_write(
    repo_root: Union[str, Path],
    *,
    roots: Sequence[str] = CHECK_FOLDERS,
    baseline_path: Optional[Union[str, Path]] = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on a check script that writes a tracked file, and on fewer than *min_files* check scripts under *roots*."""
    findings, scan, unreadable = _scan(Path(repo_root), roots, use_git)
    if allow_unparsed:
        scan.unparsed.clear()
    enforce_findings(
        findings,
        scan,
        gate=GATE,
        flag=REFRESH_FLAG,
        min_files=min_files,
        baseline_path=baseline_path,
        refresh=refresh,
        request=request,
        guidance="write to a temporary folder and compare, or put the write behind an option",
    )
    if unreadable:
        add_note(f"{len(unreadable)} write(s) whose target could not be worked out: " + "; ".join(unreadable[:5]))
