"""Switches and numbers from the environment, each read by hand with its own idea of what a typo means.

``not os.environ.get(NAME)`` treats any non-empty value as on, so setting the flag to ``0`` turns it on. ``lower() in
{"1", "true", "yes"}`` silently ignores ``on``. ``== "1"`` ignores everything else. The shipped instance had all three in
one package: an operator who wrote ``FLAG=0`` got the opposite of what they asked for from one switch and the right
answer from the next.

The check flags every ``os.environ.get("<PREFIX>...")`` / ``os.environ["<PREFIX>..."]`` / ``os.getenv(...)`` used in a
boolean context - a truth test, ``not``, a comparison against a string literal, or membership in a literal collection -
and asks for one shared parser instead. Non-boolean reads (paths, numbers, backend names) never appear in those contexts
and are not reported.

Usage from a repository's meta tests::

    from py_ci_shared.env_flag_parsing import assert_env_flags_use_one_parser

    def test_env_flags_go_through_env_flag():
        assert_env_flags_use_one_parser(files=SRC_FILES, repo_root=REPO_ROOT, prefixes=("MYPROJ_",), allowed={})

**Numbers** have a check of their own, :func:`assert_env_numbers_answer_a_typo`: ``int(...)`` or ``float(...)`` of an environment value has to answer a text
that is no number. ``int(os.environ["PORT"])`` ends in ``invalid literal for int() with base 10: '80a'``, which names no variable. ``except ValueError:
return 4`` and ``int(raw) if raw.isdigit() else 4`` take the default without a word: a worker limit written as ``one`` limited nothing. An answer is
an exception, a log line above debug, a printed line or a message that is built, in the handler or in a branch of the test, or a message anywhere in the
function that shows the variable and its text. Not followed: a value that goes through another function first.
"""

from __future__ import annotations

from typing import Any

import ast
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path

from ._core.unparse import unparse_stable
from ._core.ast_try import TRY_NODES
from ._core import ImportAliases, ScanResult, nodes_of, parent_of
from ._core.node_index import walk as _fast_walk
from ._core.scopes import scope_nodes
from ._core.shared_helpers import argument, constant_of, final_name, leaves, value_behind
from ._core.source import spelled_out
from ._core.perfile import FileCheck, checked_per_file, listed_check, run_check
from ._core import ParsedFile

__all__ = [
    "EnvFlagRead",
    "assert_env_flags_use_one_parser",
    "assert_env_numbers_answer_a_typo",
    "find_env_numbers_without_answer",
    "find_hand_parsed_env_flags",
]


class EnvFlagRead:
    """One env read parsed by hand: where it is, which variable, and what shape the parse took."""

    __slots__ = ("function", "lineno", "path", "shape", "var")

    def __init__(self, path: str, function: str, lineno: int, var: str, shape: str) -> None:
        self.path = path
        self.function = function
        self.lineno = lineno
        self.var = var
        self.shape = shape

    def __repr__(self) -> str:
        return f"{self.path}:{self.lineno} {self.var} ({self.shape})"


_BOOL_WORDS = frozenset({"0", "1", "true", "false", "yes", "no", "on", "off", "y", "n", "t", "f", ""})
#: A variable whose name says it holds something other than a switch: a path, a number, a URL or host, a credential or a secret.
#: Such a read is a presence or value check, so it is not judged (37-F8, 37-F32).
_NOT_A_FLAG = re.compile(
    r"(?:^|_)(PATHS?|DIRS?|FILES?|ROOT|URLS?|URIS?|DSN|HOSTS?|PORT|USERS?|USERNAME|PASS|PASSWORD|PWD|TOKEN|SECRET|KEY|CREDENTIALS?|AUTH"
    r"|COUNT|NUM|ROWS|LIMIT|SIZE|TIMEOUT|SECONDS|THREADS|WORKERS)$",
    re.IGNORECASE,
)


#: What leaves a word the same word.
_TIDIES = frozenset({"strip", "lstrip", "rstrip", "lower", "upper", "casefold"})


class _Ctx:
    """Which variable an expression reads from the environment, also behind a name: ``env = os.environ``, ``N = "MY_F"``, ``v = os.environ.get(N)``."""

    def __init__(self, tree: ast.Module, prefixes: Sequence[str]) -> None:
        self.tree = tree
        self.prefixes = tuple(p.lower() for p in prefixes)
        self.aliases = ImportAliases.from_tree(tree)

    def read(self, node: ast.AST) -> str | None:
        """The variable name when ``node`` reads the environment for one of the prefixes (directly, through a walrus, or through a once-assigned local)."""
        target = node
        while isinstance(target, ast.Call) and isinstance(target.func, ast.Attribute) and target.func.attr in _TIDIES:
            target = target.func.value
        if isinstance(target, ast.NamedExpr):
            return self.read(target.value)
        if isinstance(target, ast.Name):
            value = value_behind(target, self.tree)
            return None if isinstance(value, ast.Name) else self.read(value)
        name = None
        if isinstance(target, ast.Call):
            key, what = argument(target, 0, "key"), self.aliases.called(target)
            if key is not None and (what == "getenv" or (what == "get" and isinstance(target.func, ast.Attribute) and self.is_environ(target.func.value))):
                name = self.key(key)
        elif isinstance(target, ast.Subscript) and self.is_environ(target.value):
            name = self.key(target.slice)
        return name if name is not None and self.is_ours(name) else None

    def unnamed_read(self, node: ast.AST) -> str | None:
        """The source of the name, in angle brackets, when ``node`` reads a variable whose name the file does not spell out (held in an attribute or a parameter).

        Only for a comparison with boolean words, which says by itself that the value is a flag.
        """
        target = node
        while isinstance(target, ast.Call) and isinstance(target.func, ast.Attribute) and target.func.attr in _TIDIES:
            target = target.func.value
        key: ast.expr | None = None
        if isinstance(target, ast.Call):
            what = self.aliases.called(target)
            if what == "getenv" or (what == "get" and isinstance(target.func, ast.Attribute) and self.is_environ(target.func.value)):
                key = argument(target, 0, "key")
        elif isinstance(target, ast.Subscript) and self.is_environ(target.value):
            key = target.slice
        if key is None or self.key(key) is not None:
            return None
        return f"<{unparse_stable(key)}>"

    def key(self, node: ast.expr) -> str | None:
        """The name of the variable that *node* spells; the literal start of ``f"MY_{name}"`` decides whether it is ours."""
        constant = constant_of(node, self.tree)
        if constant is not None:
            return constant.value if isinstance(constant.value, str) else None
        if isinstance(node, ast.JoinedStr) and node.values and isinstance(node.values[0], ast.Constant) and isinstance(node.values[0].value, str):
            return node.values[0].value + "*"
        return None

    def is_ours(self, name: str) -> bool:
        return name.lower().startswith(self.prefixes)

    def is_environ(self, node: ast.expr) -> bool:
        return self.aliases.is_called(value_behind(node, self.tree), "environ")


def _boolean_literals(node: ast.AST) -> bool:
    """A literal collection or string whose members all look like boolean spellings (``("1", "true")``), not a backend selector."""
    items = node.elts if isinstance(node, (ast.Set, ast.List, ast.Tuple)) else [node]
    return bool(items) and all(isinstance(i, ast.Constant) and isinstance(i.value, str) and i.value.lower() in _BOOL_WORDS for i in items)


def _int_argument(node: ast.AST) -> ast.expr | None:
    """The argument of an ``int(x)`` call, or None for anything else."""
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "int" and len(node.args) == 1:
        return node.args[0]
    return None


def _compare_shape(node: ast.Compare, ctx: _Ctx) -> list[tuple[str, str]]:
    if isinstance(node.ops[0], (ast.In, ast.NotIn)) and ctx.is_environ(node.comparators[0]):
        key = ctx.key(node.left)
        if key is not None and ctx.is_ours(key):
            return [(key, "presence test (`X in os.environ`: FLAG=0 turns it on)")]
        return []
    inner = _int_argument(node.left)
    right = node.comparators[0]
    if inner is not None and isinstance(right, ast.Constant) and isinstance(right.value, (int, float)):
        # `int(os.getenv("FLAG", "0")) > 0`: the ad-hoc 0/1 parse, compared with a number
        var = ctx.read(inner)
        return [(var, f"int(<read>) compared with {right.value!r}")] if var else []
    var = ctx.read(node.left) or ctx.unnamed_read(node.left)
    if var is None:
        return []
    op = node.ops[0]
    right = node.comparators[0]
    if isinstance(op, (ast.Eq, ast.NotEq)) and isinstance(right, ast.Constant) and isinstance(right.value, str) and right.value.lower() in _BOOL_WORDS:
        return [(var, f"compared with {right.value!r}")]
    if isinstance(op, (ast.In, ast.NotIn)) and isinstance(right, (ast.Set, ast.List, ast.Tuple)) and _boolean_literals(right):
        return [(var, "membership in a literal collection")]
    return []


def _tested(condition: ast.expr, shape: str, ctx: _Ctx) -> list[tuple[str, str]]:
    """The env read whose truth decides *condition*: itself, or the last operand of its ``and``/``or`` (the other operands are judged with that node)."""
    while isinstance(condition, ast.BoolOp):
        if _supplies_a_default(condition):
            return []
        condition, shape = condition.values[-1], "truthiness in and/or"
    var = ctx.read(condition)
    return [(var, shape)] if var else []


def _supplies_a_default(node: ast.BoolOp) -> bool:
    """``read or "auto"``: a selector, not a flag."""
    return any(isinstance(v, ast.Constant) and isinstance(v.value, str) and v.value.lower() not in _BOOL_WORDS for v in node.values)


#: The nodes :func:`_boolean_shapes` answers for.
_BOOLEAN_SHAPES = (ast.UnaryOp, ast.BoolOp, ast.If, ast.While, ast.IfExp, ast.Call, ast.Compare)


def _boolean_shapes(node: ast.AST, ctx: _Ctx) -> list[tuple[str, str]]:
    """``(var, shape)`` for each env read *node* uses as a boolean, in source order."""
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return _tested(node.operand, "not <read>", ctx)
    if isinstance(node, ast.BoolOp) and not _supplies_a_default(node):
        # `given or read` hands the last one on, untested; a bracket before it is tested as a whole.
        return [hit for value in node.values[:-1] for hit in _tested(value, "truthiness in and/or", ctx)]
    if isinstance(node, (ast.If, ast.While, ast.IfExp)):
        return _tested(node.test, "truthiness in a condition", ctx)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "bool" and len(node.args) == 1:
        inner = node.args[0]
        while isinstance(inner, ast.Call) and isinstance(inner.func, ast.Name) and inner.func.id == "int" and len(inner.args) == 1:
            inner = inner.args[0]  # bool(int(read)): the ad-hoc "0/1" parse
        return _tested(inner, "bool(<read>)", ctx)
    if isinstance(node, ast.Compare) and node.comparators:
        return _compare_shape(node, ctx)
    return []


_NUMERIC_CONVERTERS = frozenset({"int", "float", "Path", "PurePath", "Decimal"})
_VALUE_METHODS = frozenset({"split", "rsplit", "isdigit", "isnumeric", "isdecimal", "partition", "rpartition"})
_ARITHMETIC = (ast.Mult, ast.Sub, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow)
_ORDERING = (ast.Lt, ast.LtE, ast.Gt, ast.GtE)


def _consumed_values(node: ast.AST) -> list[ast.AST]:
    """The expressions *node* consumes as a number, a path or a list (``int(x)``, ``Path(x)``, ``os.path.join(x)``, ``x.split()``, ``x * 2``, ``x > 3``)."""
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Name) and func.id in _NUMERIC_CONVERTERS:
            return list(node.args[:1])
        if isinstance(func, ast.Attribute) and func.attr in _VALUE_METHODS:
            return [func.value]
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Attribute) and func.value.attr == "path":
            return list(node.args)
    elif isinstance(node, ast.BinOp) and isinstance(node.op, _ARITHMETIC):
        return [node.left, node.right]
    elif isinstance(node, ast.Compare) and any(isinstance(o, _ORDERING) for o in node.ops):
        return [node.left, *node.comparators]
    return []


def _numeric_vars(tree: ast.Module, ctx: _Ctx) -> frozenset[str]:
    """Variables whose value this file also uses as a number, a path or a list: not a boolean switch, whatever its name."""
    out: set[str] = set()
    nodes = nodes_of(tree, ast.Call, ast.BinOp, ast.Compare)  # what `_consumed_values` reads
    # ``bool(int(read))`` is the hand-parsed switch itself, not a numeric use
    switch_parses = {id(n.args[0]) for n in nodes if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "bool" and len(n.args) == 1}
    # ``int(read) > 0`` is the same ad-hoc switch parse: the int() operand of a comparison is not a numeric use either
    compared_ints = {id(n.left) for n in nodes if isinstance(n, ast.Compare) and _int_argument(n.left) is not None}
    for node in nodes:
        if id(node) in switch_parses or id(node) in compared_ints:
            continue
        for value in _consumed_values(node):
            parts = value.values if isinstance(value, ast.BoolOp) else [value]  # Path(read or default)
            out.update(var for var in map(ctx.read, parts) if var is not None)
    return frozenset(out)


def _boolean_contexts(tree: ast.Module, prefixes: Sequence[str]):
    """Yield ``(node, var, shape)`` for each env read that is used as a boolean."""
    ctx = _Ctx(tree, prefixes)
    numeric = _numeric_vars(tree, ctx)
    for node in nodes_of(tree, *_BOOLEAN_SHAPES):
        for var, shape in _boolean_shapes(node, ctx):
            if var not in numeric and not _NOT_A_FLAG.search(var):
                yield node, var, shape


#: Tests that a text is a number, of the text itself or of a pattern: ``raw.isdigit()``, ``DIGITS.fullmatch(raw)``.
_NUMBER_TESTS = frozenset({"isdigit", "isdecimal", "isnumeric", "fullmatch", "match"})
#: A call that somebody hears of: a log line above debug, a printed line, the end of the program or of a test.
_HEARD = re.compile(r"warn|error|exception|critical|fatal|info|log|print|write|echo|say|exit|abort|fail|skip|report|notify", re.IGNORECASE)
_CATCH_A_TYPO = frozenset({"ValueError", "Exception", "BaseException"})


def _is_built_message(node: ast.AST, var: str) -> bool:
    """``"... %r" % raw``, ``"...{}".format(raw)``, or a text that names the variable *var*."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        return isinstance(node.left, ast.Constant) and isinstance(node.left.value, str)
    if isinstance(node, ast.Call) and final_name(node.func) == "format":
        return isinstance(getattr(node.func, "value", None), ast.Constant)
    return bool(var) and isinstance(node, ast.Constant) and isinstance(node.value, str) and var in node.value


def _answers(nodes: Iterable[ast.AST], var: str = "") -> bool:
    """Whether this code tells somebody: an exception, a call such as ``logger.warning``, or a message that is put together."""
    parts = [part for node in nodes for part in _fast_walk(node)]
    return any(isinstance(p, (ast.Raise, ast.Assert, ast.JoinedStr)) or _is_heard(p) or _is_built_message(p, var) for p in parts)


def _is_heard(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and _HEARD.search(final_name(node.func) or "") is not None


def _shown_in_a_message(scope: ast.AST, var: str, ctx: _Ctx) -> bool:
    """Whether *scope* shows somebody the variable and its text, wherever that stands: ``logger.warning("MY_SHARE=%r is no share", raw)`` below the ``try``.

    ``raise SystemExit("MY_SHARE is not set")`` shows no text: it answers another question.
    """
    for node in scope_nodes(scope):
        if isinstance(node, ast.Raise) or _is_heard(node):
            parts = list(_fast_walk(node))
            if any(isinstance(p, ast.Constant) and isinstance(p.value, str) and var in p.value for p in parts) and any(ctx.read(p) == var for p in parts):
                return True
    return False


def _catches_a_typo(kinds: ast.expr | None, tree: ast.Module) -> bool:
    if kinds is None:
        return True
    value = value_behind(kinds, tree)
    return any(final_name(kind) in _CATCH_A_TYPO for kind in (value.elts if isinstance(value, ast.Tuple) else [value]))


def _around(call: ast.Call, var: str, ctx: _Ctx) -> str | None:
    """What the ``try`` or the ``suppress`` around *call* does with a typo: ``""`` when it answers, ``None`` when nothing catches the error."""
    child: ast.AST = call
    parent = parent_of(ctx.tree, call)
    while parent is not None and not isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        if isinstance(parent, TRY_NODES) and any(child is statement for statement in parent.body):
            handler = next((h for h in parent.handlers if _catches_a_typo(h.type, ctx.tree)), None)
            if handler is not None:
                return "" if _answers(handler.body, var) else "the handler takes another value without a word"
        if isinstance(parent, (ast.With, ast.AsyncWith)):
            managers = [item.context_expr for item in parent.items if isinstance(item.context_expr, ast.Call)]
            if any(ctx.aliases.is_called(m, "suppress") and any(_catches_a_typo(kind, ctx.tree) for kind in m.args) for m in managers):
                return "suppress() drops the value without a word"
        child, parent = parent, parent_of(ctx.tree, parent)
    return None


def _asks_for_a_number(node: ast.AST, var: str, ctx: _Ctx) -> bool:
    """``raw.isdigit()``, ``DIGITS.fullmatch(raw)`` or ``raw in ("1", "2")`` for the variable *var*."""
    if isinstance(node, ast.Call) and final_name(node.func) in _NUMBER_TESTS:
        texts = [*node.args, *([node.func.value] if isinstance(node.func, ast.Attribute) else [])]
        return any(ctx.read(text) == var for text in texts)
    return isinstance(node, ast.Compare) and isinstance(node.ops[0], (ast.In, ast.NotIn)) and ctx.read(node.left) == var


def _for_a_typo(branch: ast.If | ast.IfExp, asked: ast.AST, ctx: _Ctx) -> list[ast.AST]:
    """The code that runs when the test *asked* of *branch* says "no number"."""
    negated = isinstance(asked, ast.Compare) and isinstance(asked.ops[0], ast.NotIn)
    node = parent_of(ctx.tree, asked)
    while asked is not branch.test and node is not None and node is not branch:
        negated ^= isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not)
        node = parent_of(ctx.tree, node)
    if isinstance(branch, ast.IfExp):
        return [branch.body if negated else branch.orelse]
    if negated:
        return list(branch.body)
    if branch.orelse or not leaves(branch.body, ctx.aliases):
        return list(branch.orelse)
    owner = parent_of(ctx.tree, branch)
    blocks = [block for _, block in ast.iter_fields(owner) if isinstance(block, list) and any(s is branch for s in block)] if owner is not None else []
    return [s for block in blocks for s in block[next(i for i, s in enumerate(block) if s is branch) + 1 :]]


def _tested_before(scope: ast.AST, var: str, ctx: _Ctx) -> str | None:
    """What the test of the text in *scope* does with a typo: ``""`` when it answers, ``None`` when nothing asks for a number."""
    answer = None
    for node in scope_nodes(scope):
        if not _asks_for_a_number(node, var, ctx):
            continue
        branch: ast.AST | None = node
        while branch is not None and branch is not scope and not isinstance(branch, (ast.If, ast.IfExp, ast.Assert)):
            branch = parent_of(ctx.tree, branch)
        if isinstance(branch, ast.Assert) or (isinstance(branch, (ast.If, ast.IfExp)) and _answers(_for_a_typo(branch, node, ctx))):
            return ""
        answer = "the test of the text drops a typo without a word"
    return answer


def _unanswered_numbers(tree: ast.Module, prefixes: Sequence[str]) -> Iterable[tuple[ast.expr, str, str]]:
    """``(call, var, what a typo does)`` for each number that the environment gives and that a typo changes without an answer."""
    ctx = _Ctx(tree, prefixes)
    for call in nodes_of(tree, ast.Call):
        if not (isinstance(call.func, ast.Name) and call.func.id in {"int", "float"} and call.args):
            continue
        texts = call.args[0].values if isinstance(call.args[0], ast.BoolOp) else call.args[:1]  # int(raw or "4")
        var = next((v for v in map(ctx.read, texts) if v), None)
        if var is None:
            continue
        scope: ast.AST = call
        while not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.Module)):
            scope = parent_of(tree, scope) or tree
        what = _around(call, var, ctx)
        if what is None:
            what = _tested_before(scope, var, ctx)
        if what is None:
            what = f"{call.func.id}() ends in a ValueError that does not name the variable"
        if what and not _shown_in_a_message(scope, var, ctx):
            yield call, var, what


_Reads = Iterable[tuple[ast.expr, str, str]]


def _reads_in(tree: ast.Module, rel: str, reads: _Reads) -> list[EnvFlagRead]:
    reads = list(reads)
    if not reads:
        return []
    owner: dict[int, str] = {}
    for func in nodes_of(tree, ast.FunctionDef, ast.AsyncFunctionDef):
        for child in _fast_walk(func):
            owner.setdefault(id(child), func.name)
    return [EnvFlagRead(rel, owner.get(id(node), "<module>"), node.lineno, var, shape) for node, var, shape in reads]


def _dedup(out: list[EnvFlagRead]) -> list[EnvFlagRead]:
    seen: dict[tuple, EnvFlagRead] = {}
    for r in out:
        seen.setdefault((r.path, r.lineno, r.var, r.shape), r)
    return [seen[k] for k in sorted(seen)]


def _reads_check(
    files: Iterable[Path],
    repo_root: Path,
    prefixes: Sequence[str],
    judge: Callable[[ast.Module, Sequence[str]], _Reads],
    finish: "Callable[[list[EnvFlagRead], ScanResult], Any]",
) -> FileCheck:
    """The check of *files* whose *finish* gets the reads *judge* picks, with the scan."""

    def of_file(parsed: ParsedFile) -> "list[EnvFlagRead]":
        if not any(word in spelled_out(parsed.source) for word in ("environ", "getenv")):
            return []
        return list(_reads_in(parsed.tree, parsed.rel, judge(parsed.tree, prefixes)))

    return listed_check([Path(f) for f in files], of_file, lambda reads, scan: finish(_dedup(reads), scan), min_files=0, rel_root=Path(repo_root).resolve())


def _find_flags_check(files: Iterable[Path], repo_root: Path, prefixes: Sequence[str]) -> FileCheck:
    return _reads_check(files, repo_root, prefixes, _boolean_contexts, lambda reads, _scan: reads)


@checked_per_file(_find_flags_check)
def find_hand_parsed_env_flags(files: Iterable[Path], repo_root: Path, prefixes: Sequence[str]) -> list[EnvFlagRead]:
    """Every boolean-context read of a ``prefixes`` environment variable that does not go through a shared parser.

    Files that cannot be read or parsed yield nothing here; :func:`assert_env_flags_use_one_parser` reports them.
    """
    return run_check(_find_flags_check(files, repo_root, prefixes))


def _find_numbers_check(files: Iterable[Path], repo_root: Path, prefixes: Sequence[str]) -> FileCheck:
    return _reads_check(files, repo_root, prefixes, _unanswered_numbers, lambda reads, _scan: reads)


@checked_per_file(_find_numbers_check)
def find_env_numbers_without_answer(files: Iterable[Path], repo_root: Path, prefixes: Sequence[str]) -> list[EnvFlagRead]:
    """Every ``int(...)`` or ``float(...)`` of a ``prefixes`` environment variable that gives a text without a number no answer; ``shape`` says what it does.

    Files that cannot be read or parsed yield nothing here; :func:`assert_env_numbers_answer_a_typo` reports them.
    """
    return run_check(_find_numbers_check(files, repo_root, prefixes))


def _fail_unless_allowed(
    scan: ScanResult, reads: list[EnvFlagRead], allowed: Mapping[str, str] | None, min_files: int, allow_unparsed: bool, what: str, stale_text: str
) -> None:
    allowed = dict(allowed or {})
    empty = sorted(k for k, v in allowed.items() if not str(v).strip())
    if empty:
        raise AssertionError(f"allowed env variables need a reason: {empty}")
    if scan.parsed_count < min_files:
        raise AssertionError(f"parsed only {scan.parsed_count} files (< {min_files}); the scan lost its subject")
    bad = [r for r in reads if r.var not in allowed]
    stale = sorted(set(allowed) - {r.var for r in reads})
    msgs = []
    if scan.unparsed and not allow_unparsed:
        msgs.append("files that could not be read or parsed, so their env reads were not checked: " + "; ".join(u.render() for u in scan.unparsed))
    if bad:
        msgs.append(what + "; ".join(map(repr, bad)))
    if stale and not scan.unparsed:
        msgs.append(f"{stale_text}: {stale}")
    if msgs:
        raise AssertionError("\n".join(msgs))


def _assert_one_parser_check(
    files: Iterable[Path],
    repo_root: Path,
    prefixes: Sequence[str],
    allowed: Mapping[str, str] | None = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
) -> FileCheck:
    def report(reads: "list[EnvFlagRead]", scan: ScanResult) -> None:
        what = "boolean env flags parsed by hand (each spelling of 'on' differs; route them through one shared env_flag(name, default)): "
        _fail_unless_allowed(scan, reads, allowed, min_files, allow_unparsed, what, "allowed env flags that are no longer read by hand")

    return _reads_check(files, repo_root, prefixes, _boolean_contexts, report)


@checked_per_file(_assert_one_parser_check)
def assert_env_flags_use_one_parser(
    files: Iterable[Path],
    repo_root: Path,
    prefixes: Sequence[str],
    allowed: Mapping[str, str] | None = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
) -> None:
    """Fail on a boolean env flag parsed by hand, and on any file that could not be read or parsed.

    ``allowed`` maps a variable name to the reason it is read directly (a three-state switch, a value forwarded verbatim
    to another tool); an empty reason is rejected, and an entry with nothing left to excuse must be removed.
    ``min_files`` is a floor on the files that PARSED.
    """
    run_check(_assert_one_parser_check(files, repo_root, prefixes, allowed, min_files, allow_unparsed))


def _assert_typo_check(
    files: Iterable[Path],
    repo_root: Path,
    prefixes: Sequence[str],
    allowed: Mapping[str, str] | None = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
) -> FileCheck:
    def report(reads: "list[EnvFlagRead]", scan: ScanResult) -> None:
        what = "numbers from the environment that give a typo no answer (read them through one helper that names the variable, its value and the number used): "
        _fail_unless_allowed(scan, reads, allowed, min_files, allow_unparsed, what, "allowed env numbers that answer a typo now, or are no longer read")

    return _reads_check(files, repo_root, prefixes, _unanswered_numbers, report)


@checked_per_file(_assert_typo_check)
def assert_env_numbers_answer_a_typo(
    files: Iterable[Path],
    repo_root: Path,
    prefixes: Sequence[str],
    allowed: Mapping[str, str] | None = None,
    min_files: int = 1,
    allow_unparsed: bool = False,
) -> None:
    """Fail on a number from the environment that a typo crashes or replaces without a word, and on any file that could not be read or parsed.

    ``allowed``, ``min_files`` and ``allow_unparsed`` as in :func:`assert_env_flags_use_one_parser`.
    """
    run_check(_assert_typo_check(files, repo_root, prefixes, allowed, min_files, allow_unparsed))
