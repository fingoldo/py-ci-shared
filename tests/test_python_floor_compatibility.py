"""Nothing in this package may use syntax newer than the Python floor it advertises.

``requires-python`` is ``>=3.9``, and two separate bugs shipped that broke exactly that promise: five
checkers imported ``tomllib`` (stdlib from 3.11), and ``effect_assertion_parity`` called
``isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)`` -- PEP 604 unions between two classes are a
RUNTIME expression, supported from 3.10. Both are invisible to a developer on a modern interpreter and to
this suite when it runs on one: they surface only in a consumer's CI matrix, as a red shard whose message
has nothing to do with what the checker checks. mlframe's 3.9 and 3.10 shards found both.

``from __future__ import annotations`` does NOT cover the isinstance case: it defers ANNOTATIONS, and this
is an argument being evaluated.
"""

from __future__ import annotations

import ast
import functools
import sys
import textwrap
import warnings
from pathlib import Path

import pytest

from py_ci_shared._core.source import no_compiler_warnings
from py_ci_shared._toml_compat import tomllib

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src" / "py_ci_shared"
PYPROJECT = REPO / "pyproject.toml"
MODULES = sorted(p for p in SRC.rglob("*.py") if "__pycache__" not in p.parts)
TEST_FILES = sorted((REPO / "tests").glob("*.py"))


@functools.cache
def _tree(path: Path) -> ast.Module:
    """The parsed file, read and parsed once for both checks below (48-F14)."""
    return ast.parse(path.read_text(encoding="utf-8-sig"))


def _python_floor() -> tuple[int, int]:
    """The (major, minor) this package promises to run on, read from ``requires-python``."""
    spec = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]["requires-python"]
    digits = spec.strip().lstrip(">=~^ ")
    major, _, minor = digits.partition(".")
    return int(major), int(minor.split(".")[0])


def test_the_floor_is_still_below_the_versions_these_rules_guard():
    """If the floor ever rises past 3.10 these checks become noise and should be deleted, not left lying."""
    assert _python_floor() < (3, 11), "the Python floor moved; revisit whether this gate still has a subject"


@pytest.mark.parametrize("path", MODULES, ids=lambda p: p.relative_to(SRC).as_posix())
def test_no_module_uses_a_runtime_union_between_classes(path: Path):
    """``A | B`` as a VALUE (isinstance, issubclass, a cast target) needs 3.10."""
    tree = _tree(path)
    offenders = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        if node.func.id not in {"isinstance", "issubclass"}:
            continue
        offenders.extend(f"{path.name}:{node.lineno}" for arg in node.args[1:] if isinstance(arg, ast.BinOp) and isinstance(arg.op, ast.BitOr))
    assert not offenders, f"PEP 604 union evaluated at runtime, unsupported on 3.9: {offenders}. Use a tuple."


def _guarded(chain: list[ast.AST]) -> bool:
    """True when an import sits under ``if sys.version_info ...`` or in a ``try`` that handles ImportError."""
    for node in chain:
        if isinstance(node, ast.If) and "version_info" in ast.unparse(node.test):
            return True
        if isinstance(node, ast.Try) and any(h.type is None or "ImportError" in ast.unparse(h.type) for h in node.handlers):
            return True
    return False


def unguarded_tomllib_imports(source: str) -> list[int]:
    """Line numbers of ``import tomllib`` / ``import tomllib as t`` / ``from tomllib import ...`` with no version guard."""
    return unguarded_in_tree(ast.parse(source))


def unguarded_in_tree(tree: ast.AST) -> list[int]:
    """The same over a parsed module, so a caller holding the tree does not parse the file again."""
    lines: list[int] = []

    def visit(node: ast.AST, chain: list[ast.AST]) -> None:
        hit = (isinstance(node, ast.Import) and any(a.name.split(".")[0] == "tomllib" for a in node.names)) or (
            isinstance(node, ast.ImportFrom) and node.level == 0 and (node.module or "").split(".")[0] == "tomllib"
        )
        if hit and not _guarded(chain):
            lines.append(getattr(node, "lineno", 0))
        for child in ast.iter_child_nodes(node):
            visit(child, [*chain, node])

    visit(tree, [])
    return lines


def _src(*lines: str) -> str:
    return chr(10).join(lines) + chr(10)


def test_the_tomllib_ban_sees_every_import_spelling():
    """Aliased and ``from`` imports are caught; a version-guarded or ImportError-guarded import is not."""
    assert unguarded_tomllib_imports("import tomllib as t") == [1]
    assert unguarded_tomllib_imports("from tomllib import loads") == [1]
    assert unguarded_tomllib_imports(_src("def f():", "    import tomllib")) == [2]
    assert unguarded_tomllib_imports(_src("import sys", "if sys.version_info >= (3, 11):", "    import tomllib")) == []
    assert unguarded_tomllib_imports(_src("try:", "    import tomllib", "except ImportError:", "    tomllib = None")) == []
    assert unguarded_tomllib_imports("import tomli as tomllib") == []


@pytest.mark.parametrize("path", MODULES + TEST_FILES, ids=lambda p: p.relative_to(REPO).as_posix())
def test_no_file_imports_tomllib_without_a_version_guard(path: Path):
    """``tomllib`` is stdlib from 3.11; package and test code reach it through ``py_ci_shared._toml_compat``."""
    if path.name in ("toml_compat.py", "_toml_compat.py"):
        return
    offenders = unguarded_in_tree(_tree(path))
    assert not offenders, (
        f"{path.relative_to(REPO).as_posix()} imports tomllib at line(s) {offenders} with no version guard, which fails on "
        f"3.9/3.10; use ``from py_ci_shared._toml_compat import tomllib``"
    )


def _parses(source: str, floor: "tuple[int, int] | None" = None) -> bool:
    try:
        with no_compiler_warnings():
            ast.parse(source, feature_version=floor)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    return True


def samples_newer_than(floor: "tuple[int, int]", tree: ast.Module) -> list[int]:
    """Lines of the strings in *tree* that hold Python code which this interpreter parses and *floor* does not.

    A gate parses its sample with the interpreter that runs the test, so ``match`` (3.10) or ``except*`` (3.11) in a sample breaks the 3.9 leg of CI and
    nothing on a developer's machine. A function that has a ``skipif`` or names ``sys.version_info`` is trusted to keep the sample away from the old
    interpreter. Not seen: a sample put together from pieces, and what ``feature_version`` lets through (a quote of the same kind inside an f-string).
    """
    lines: list[int] = []

    def visit(node: ast.AST) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names = {n.id if isinstance(n, ast.Name) else n.attr for n in ast.walk(node) if isinstance(n, (ast.Name, ast.Attribute))}
            if names & {"skipif", "version_info"}:
                return
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            sample = textwrap.dedent(node.value)
            if not _parses(sample, floor) and _parses(sample):
                lines.append(node.lineno)
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(tree)
    return lines


@pytest.mark.skipif(sys.version_info < (3, 11), reason="this interpreter cannot parse the samples itself")
@pytest.mark.parametrize("sample", ["match x:\n    case 1:\n        pass\n", "try:\n    f()\nexcept* OSError:\n    pass\n"])
def test_the_sample_check_sees_new_syntax_and_accepts_a_guard(sample):
    assert samples_newer_than((3, 9), ast.parse(_src("def test_x(run):", f"    run({sample!r})"))) == [2]
    assert samples_newer_than((3, 9), ast.parse(f"SAMPLE = {textwrap.indent(sample, '    ')!r}")) == [1]
    assert samples_newer_than((3, 9), ast.parse(_src("@pytest.mark.skipif(OLD, reason='')", "def test_x(run):", f"    run({sample!r})"))) == []
    assert samples_newer_than((3, 9), ast.parse(_src("def test_x(run):", "    if sys.version_info >= (3, 11):", f"        run({sample!r})"))) == []


def test_the_sample_check_leaves_prose_and_old_syntax_alone():
    assert samples_newer_than((3, 9), ast.parse(_src("TEXT = 'match the case: and nothing else'", "CODE = 'x = 1'"))) == []


def test_every_code_sample_in_the_tests_parses_at_the_floor():
    """``match`` and ``except*`` in the samples of this suite turned the 3.9 leg red in four commits."""
    floor = _python_floor()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)  # a sample may hold an invalid escape on purpose
        found = {path: samples_newer_than(floor, _tree(path)) for path in sorted((REPO / "tests").rglob("*.py"))}
    assert len(found) > 600, "the search for test files lost its subject"
    offenders = [f"{path.relative_to(REPO).as_posix()}:{line}" for path, lines in found.items() for line in lines]
    assert not offenders, (
        f"Python {floor[0]}.{floor[1]} cannot parse the code in these strings: {offenders}. Use older syntax, or put the test behind "
        "`@pytest.mark.skipif(sys.version_info < ...)`."
    )
