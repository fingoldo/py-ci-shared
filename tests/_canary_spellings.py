"""The same Python code written another everyday way, for tests/test_gate_teeth_spellings.py.

``REWRITES`` change the tree and keep what the code does:

* ``alias``: ``import m`` -> ``import m as _al_m``, ``from m import f`` -> ``from m import f as _al_f`` (a name that some string mentions stays);
* ``from``: ``import m; m.f()`` -> ``from m import f; f()``;
* ``from-as``: the two together;
* ``local``: a module-level import that only functions use moves into them;
* ``annotate``: ``x = v`` -> ``x: object = v`` (not in a class body, not a ``global`` name);
* ``unpack``: ``x = v`` -> ``x, _pad = v, None`` (also ``obj.attr = v`` and ``d[k] = v``);
* ``keyword``: the positional arguments of a standard-library call are passed by name;
* ``position``: the other way round, ``f(x, axis=0)`` -> ``f(x, 0)``;
* ``extract``: ``f(x, seed=42)`` -> ``seed = 42; f(x, seed=seed)`` inside a function;
* ``extract-position``: ``f(64, x)`` -> ``value_1 = 64; f(value_1, x)`` inside a function;
* ``hold``: ``C(x).m()`` -> ``held_1 = C(x); held_1.m()`` inside a function;
* ``inline``: ``i = v; use(i)`` -> ``use(v)`` inside a function, for a name that only the next statement reads.

``TEXTS`` change only the text; the tree stays the same, line by line:

* ``names``: a letter of every name in its full-width form, which Python reads as the plain one (NFKC);
* ``strings``: every string literal written in escapes;
* ``split``: every string literal written as two adjacent ones.

The rewrites of a CUDA kernel in a Python string are in tests/_canary_kernels.py.

:func:`noted` adds comments and docstrings instead, with the words that a rule looks for (:func:`own_words`): prose is no evidence.
"""

from __future__ import annotations

import ast
import builtins
import copy
import functools
import importlib
import inspect
import io
import itertools
import keyword as keywords
import re
import tokenize
from ast import unparse  # bound here: a test that takes ast.unparse away is judged with this file too
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Callable, Optional, Union

from _canary_kernels import KERNELS, commented

from py_ci_shared._core import ImportAliases
from py_ci_shared._core.node_index import docstring_ids
from py_ci_shared._phantom_vocabulary import stdlib_names

_FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)
_IMPORTS = (ast.Import, ast.ImportFrom)
_SCOPED = (ast.Lambda, ast.ListComp, ast.DictComp, ast.SetComp, ast.GeneratorExp)


def _bound(tree: ast.Module) -> "Counter[str]":
    """How often each name is bound: one that only its import binds may be renamed."""
    count: "Counter[str]" = Counter()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            count[node.id] += 1
        elif isinstance(node, ast.arg):
            count[node.arg] += 1
        elif isinstance(node, (*_FUNCS, ast.ClassDef)):
            count[node.name] += 1
        elif isinstance(node, _IMPORTS):
            count.update(item.asname or item.name.split(".")[0] for item in node.names)
    return count


def _spelled_in_strings(tree: ast.Module) -> "set[str]":
    return {word for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str) for word in re.findall(r"\w+", node.value)}


def _names(tree: ast.AST, name: Optional[str] = None) -> "list[ast.Name]":
    return [node for node in ast.walk(tree) if isinstance(node, ast.Name) and name in (None, node.id)]


def _alias(tree: ast.Module) -> None:
    bound, strings = _bound(tree), _spelled_in_strings(tree)
    read = {node.id for node in _names(tree) if isinstance(node.ctx, ast.Load)}  # an import that nothing here reads is a re-export
    renamed = {}
    for node in ast.walk(tree):
        if isinstance(node, _IMPORTS) and getattr(node, "module", "") != "__future__":
            for item in node.names:
                name = item.asname or item.name
                if name in read - strings and "." not in name and bound[name] == 1:
                    item.asname = renamed[name] = f"_al_{name}"
    for node in _names(tree):
        node.id = renamed.get(node.id, node.id)


class _Unqualified(ast.NodeTransformer):
    """``m.f`` as ``f``."""

    def __init__(self, module: str) -> None:
        self.module = module

    def visit_Attribute(self, node: ast.Attribute) -> ast.AST:
        if isinstance(node.value, ast.Name) and node.value.id == self.module:
            return ast.Name(node.attr, ast.Load())
        return self.generic_visit(node)


def _from(tree: ast.Module) -> None:
    bound, strings = _bound(tree), _spelled_in_strings(tree)
    for statement in [node for node in tree.body if isinstance(node, ast.Import) and len(node.names) == 1]:
        item = statement.names[0]
        name = item.asname or item.name
        attributes = [node for node in ast.walk(tree) if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == name]
        wanted = {node.attr for node in attributes}
        if "." in name or bound[name] != 1 or name in strings or not attributes or len(_names(tree, name)) != len(attributes):
            continue
        if any(bound[word] or hasattr(builtins, word) for word in wanted) or not all(isinstance(node.ctx, ast.Load) for node in attributes):
            continue
        at = tree.body.index(statement)
        _Unqualified(name).visit(tree)
        tree.body[at] = ast.ImportFrom(item.name, [ast.alias(word, None) for word in sorted(wanted)], 0)
        bound.update(wanted)  # numpy.load and torch.load cannot both become load


def _from_as(tree: ast.Module) -> None:
    _from(tree)
    _alias(tree)


def _local(tree: ast.Module) -> None:
    functions = [node for node in ast.walk(tree) if isinstance(node, _FUNCS)]
    inside = {id(part) for function in functions for statement in function.body for part in ast.walk(statement)}
    for statement in [node for node in tree.body if isinstance(node, _IMPORTS) and getattr(node, "module", "") != "__future__"]:
        names = {item.asname or item.name.split(".")[0] for item in statement.names}
        uses = {id(node) for node in _names(tree) if node.id in names}
        if not uses or not uses <= inside or len(tree.body) < 2:
            continue
        tree.body.remove(statement)
        for function in functions:
            nested = {id(part) for inner in ast.walk(function) if inner is not function and isinstance(inner, _FUNCS) for part in ast.walk(inner)}
            own = {id(part) for child in function.body for part in ast.walk(child)} - nested
            if uses & own:
                documented = isinstance(function.body[0], ast.Expr) and isinstance(function.body[0].value, ast.Constant)
                function.body.insert(1 if documented else 0, copy.deepcopy(statement))


def _change_assignments(tree: ast.Module, change: "Callable[[ast.Assign], ast.stmt]", targets: "tuple[type, ...]") -> None:
    """Replace each plain assignment to one of *targets*, outside class bodies."""

    def visit(node: ast.AST, in_class: bool, shared: "set[str]") -> None:
        if isinstance(node, _FUNCS):
            shared = {name for part in ast.walk(node) if isinstance(part, (ast.Global, ast.Nonlocal)) for name in part.names}
        for _, value in ast.iter_fields(node):
            for index, child in enumerate(value) if isinstance(value, list) else ():
                if isinstance(child, ast.Assign) and not in_class and len(child.targets) == 1 and isinstance(child.targets[0], targets):
                    name = getattr(child.targets[0], "id", "")
                    if not name.startswith("__") and (name not in shared or len(targets) > 1):
                        value[index] = change(child)
                elif isinstance(child, ast.AST):
                    visit(child, isinstance(child, ast.ClassDef), shared)

    visit(tree, False, set())


def _annotate(tree: ast.Module) -> None:
    _change_assignments(tree, lambda node: ast.AnnAssign(node.targets[0], ast.Name("object", ast.Load()), node.value, 1), (ast.Name,))


def _padded(node: ast.Assign) -> ast.Assign:
    target = ast.Tuple([node.targets[0], ast.Name("_pad", ast.Store())], ast.Store())
    return ast.Assign([target], ast.Tuple([node.value, ast.Constant(None)], ast.Load()))


def _unpack(tree: ast.Module) -> None:
    _change_assignments(tree, _padded, (ast.Name, ast.Attribute, ast.Subscript))


#: The leading parameters of functions that the tests cannot import, as their documentation names them.
_DOCUMENTED = {
    "click.echo": ("message", "file", "nl", "err", "color"),
    "cupy.argsort": ("a", "axis", "kind"),
    "cupy.cuda.Device": ("device",),
    "cupy.sort": ("a", "axis", "kind"),
}


def _parameters(qualified: str, stdlib: "frozenset[str]") -> "tuple[str, ...]":
    """The parameters of a function that can be passed both ways, up to the first one that cannot."""
    module, _, name = qualified.rpartition(".")
    if qualified in _DOCUMENTED or module.split(".")[0] not in stdlib:
        return _DOCUMENTED.get(qualified, ())
    try:
        parameters = inspect.signature(getattr(importlib.import_module(module), name)).parameters.values()
    except (ImportError, AttributeError, ValueError, TypeError):
        return ()  # a class of the module, or a function whose signature Python does not know
    return tuple(parameter.name for parameter in itertools.takewhile(lambda parameter: parameter.kind is parameter.POSITIONAL_OR_KEYWORD, parameters))


def _known_calls(tree: ast.Module) -> "Iterator[tuple[ast.Call, tuple[str, ...]]]":
    aliases, stdlib = ImportAliases.from_tree(tree), stdlib_names()
    for call in [node for node in ast.walk(tree) if isinstance(node, ast.Call) and not any(isinstance(arg, ast.Starred) for arg in node.args)]:
        yield call, _parameters(aliases.qualified_name(call.func) or "", stdlib)


def _keyword(tree: ast.Module) -> None:
    for call, parameters in _known_calls(tree):
        if len(parameters) >= len(call.args):
            call.keywords = [ast.keyword(name, arg) for name, arg in zip(parameters, call.args)] + call.keywords
            call.args = []


def _position(tree: ast.Module) -> None:
    for call, parameters in _known_calls(tree):
        for name in parameters[len(call.args) :]:
            given = next((keyword for keyword in call.keywords if keyword.arg == name), None)
            if given is None:
                break
            call.keywords.remove(given)
            call.args.append(given.value)


def _blocks(function: ast.AST) -> "list[list[ast.stmt]]":
    """The statement lists of *function*, nested ones included."""
    blocks = [getattr(node, field, None) for node in ast.walk(function) for field in ("body", "orelse", "finalbody")]
    return [block for block in blocks if isinstance(block, list)]


def _give_a_name(block: "list[ast.stmt]", statement: ast.stmt, name: str, value: ast.expr) -> ast.Name:
    """Write ``name = value`` in front of *statement*, and return the name to read there."""
    block.insert(block.index(statement), ast.Assign([ast.Name(name, ast.Store())], value))
    return ast.Name(name, ast.Load())


def _flat_statements(block: "list[ast.stmt]") -> "list[ast.stmt]":
    """The statements of *block* that hold no other statement and no scope of their own: a constant in them can move to the line above."""
    flat = [node for node in block if isinstance(node, (ast.Assign, ast.Expr, ast.Return, ast.AnnAssign))]
    return [node for node in flat if not any(isinstance(part, _SCOPED) for part in ast.walk(node))]


def _extract(tree: ast.Module) -> None:
    for function in [node for node in ast.walk(tree) if isinstance(node, _FUNCS)]:
        used = Counter(node.id for node in _names(function))
        for block in _blocks(function):
            for statement in _flat_statements(block):
                for keyword in [node for node in ast.walk(statement) if isinstance(node, ast.keyword) and isinstance(node.value, ast.Constant)]:
                    if keyword.arg and not used[keyword.arg]:
                        used[keyword.arg] += 1
                        keyword.value = _give_a_name(block, statement, keyword.arg, keyword.value)


def _extract_position(tree: ast.Module) -> None:
    numbers = itertools.count(1)
    for function in [node for node in ast.walk(tree) if isinstance(node, _FUNCS)]:
        for block in _blocks(function):
            for statement in _flat_statements(block):
                for call in [node for node in ast.walk(statement) if isinstance(node, ast.Call)]:
                    for at, arg in enumerate(call.args):
                        if isinstance(arg, ast.Constant) and type(arg.value) in (int, float, str):
                            call.args[at] = _give_a_name(block, statement, f"value_{next(numbers)}", arg)


def _evaluated_once(node: ast.AST) -> "Iterator[ast.AST]":
    """*node* and the parts of it that run exactly once whenever it runs, before any statement inside it."""
    yield node
    parts: "list[ast.AST]"
    if isinstance(node, (ast.Lambda, *_FUNCS, ast.ClassDef, ast.While)) or hasattr(node, "handlers") or hasattr(node, "cases"):
        parts = []
    elif isinstance(node, _SCOPED):
        parts = [node.generators[0].iter]
    elif isinstance(node, (ast.For, ast.AsyncFor)):
        parts = [node.iter]
    elif isinstance(node, (ast.With, ast.AsyncWith)):
        parts = [node.items[0].context_expr]
    elif isinstance(node, ast.BoolOp):
        parts = [node.values[0]]
    elif isinstance(node, ast.Compare):
        parts = [node.left, node.comparators[0]]
    elif isinstance(node, (ast.If, ast.IfExp)):
        parts = [node.test]
    else:
        parts = list(ast.iter_child_nodes(node))
    for part in parts:
        yield from _evaluated_once(part)


def _hold(tree: ast.Module) -> None:
    numbers = itertools.count(1)
    for function in [node for node in ast.walk(tree) if isinstance(node, _FUNCS)]:
        for block in _blocks(function):
            for statement in list(block):
                for call in _evaluated_once(statement):
                    if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Call):
                        call.func.value = _give_a_name(block, statement, f"held_{next(numbers)}", call.func.value)
                        break  # the outermost call: the rest of its chain moved with it


def _only_read_next(function: ast.AST, name: str, following: ast.stmt) -> bool:
    """Whether *name* is bound in one place of *function* and read in one, which *following* reaches exactly once."""
    uses = _names(function, name)
    reads = [node for node in uses if isinstance(node.ctx, ast.Load)]
    return len(reads) == 1 and len(uses) == 2 and any(node is reads[0] for node in _evaluated_once(following))


class _Written(ast.NodeTransformer):
    """The name *name* as the expression *value*."""

    def __init__(self, name: str, value: ast.expr) -> None:
        self.name, self.value = name, value

    def visit_Name(self, node: ast.Name) -> ast.AST:
        return self.value if node.id == self.name else node


def _inline(tree: ast.Module) -> None:
    for function in [node for node in ast.walk(tree) if isinstance(node, _FUNCS)]:
        shared = {name for node in ast.walk(function) if isinstance(node, (ast.Global, ast.Nonlocal)) for name in node.names}
        for block in _blocks(function):
            for at in range(len(block) - 2, -1, -1):
                statement, following = block[at], block[at + 1]
                if not (isinstance(statement, ast.Assign) and len(statement.targets) == 1 and isinstance(statement.targets[0], ast.Name)):
                    continue
                name = statement.targets[0].id
                stays = any(isinstance(node, (ast.Await, ast.Yield, ast.YieldFrom, ast.NamedExpr)) for node in ast.walk(statement.value))
                if name not in shared and not stays and _only_read_next(function, name, following):
                    _Written(name, statement.value).visit(following)
                    del block[at]


REWRITES: "dict[str, Callable[[ast.Module], None]]" = {
    "alias": _alias,
    "from": _from,
    "from-as": _from_as,
    "local": _local,
    "annotate": _annotate,
    "unpack": _unpack,
    "keyword": _keyword,
    "position": _position,
    "extract": _extract,
    "extract-position": _extract_position,
    "hold": _hold,
    "inline": _inline,
}


def plain(text: str) -> str:
    """*text* as ``ast.unparse`` writes its tree: what the rewrites start from, so that a finding lost with the comments is not blamed on them."""
    try:
        return unparse(ast.parse(text)) + "\n"
    except (SyntaxError, ValueError):
        return text


def _wide(name: str) -> str:
    """*name* with its first letter in the full-width form."""
    return re.sub("[A-Za-z]", lambda letter: chr(ord(letter[0]) + 0xFEE0), name, count=1)


_STRING = re.compile(r"(?s)([A-Za-z]*)('''|\"\"\"|'|\")(.*)\2\Z")
_PIECE = re.compile(r"\\(?:x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|N\{[^}]*\}|[0-7]{1,3}|(?s:.))|(?s:.)")


def _escape(character: str) -> str:
    number = ord(character)
    if character == "\n":
        return character
    return f"\\x{number:02x}" if number < 0x100 else f"\\u{number:04x}" if number < 0x10000 else f"\\U{number:08x}"


def _escaped(literal: str) -> str:
    """A string literal with every character as an escape; an f-string stays as it is."""
    match = _STRING.match(literal)
    if match is None or set(match[1].lower()) & {"f", "t"}:
        return literal
    prefix = match[1].lower()
    pieces = list(match[3]) if "r" in prefix else _PIECE.findall(match[3])
    return ("b" if "b" in prefix else "") + match[2] + "".join(_escape(piece) if len(piece) == 1 else piece for piece in pieces) + match[2]


def _full_width(token: tokenize.TokenInfo) -> str:
    fixed = keywords.iskeyword(token.string) or token.string in {"match", "case", "type", "_"}
    return token.string if token.type != tokenize.NAME or fixed else _wide(token.string)


def _in_escapes(token: tokenize.TokenInfo) -> str:
    return _escaped(token.string) if token.type == tokenize.STRING else token.string


def _in_two(token: tokenize.TokenInfo) -> str:
    """A string literal as two adjacent ones; a docstring stays one, and so does what an escape or a prefix makes hard to cut."""
    match = _STRING.match(token.string) if token.type == tokenize.STRING else None
    if match is None or len(match[2]) == 3 or set(match[1].lower()) & {"f", "t"} or len(match[3]) < 2 or "\\" in match[3]:
        return token.string
    prefix, quote, half = match[1], match[2], len(match[3]) // 2
    return f"{prefix}{quote}{match[3][:half]}{quote} {prefix}{quote}{match[3][half:]}{quote}"


TEXTS: "dict[str, Callable[[tokenize.TokenInfo], str]]" = {"names": _full_width, "strings": _in_escapes, "split": _in_two}


def _retokenized(text: str, change: "Callable[[tokenize.TokenInfo], str]") -> str:
    starts = [0]
    for line in text.split("\n"):
        starts.append(starts[-1] + len(line) + 1)
    out, last = [], 0
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        if token.type in (tokenize.NAME, tokenize.STRING):
            start, end = (starts[row - 1] + column for row, column in (token.start, token.end))
            out += [text[last:start], change(token)]
            last = end
    return "".join(out) + text[last:]


def respelled(kind: str, text: str) -> Optional[str]:
    """*text* written the way *kind* names, or None when that changes nothing or *text* is no Python. A tree rewrite expects ``plain`` text."""
    new: Union[str, None]
    try:
        tree = ast.parse(text)
        if kind in TEXTS:
            new = _retokenized(text, TEXTS[kind])
            assert ast.dump(ast.parse(new)) == ast.dump(tree), f"the {kind} rewrite changed the tree:\n{new[:400]}"
        elif kind in KERNELS:
            new = _retokenized(text, KERNELS[kind])
            assert new.count("\n") == text.count("\n"), f"the {kind} rewrite moved the lines:\n{new[:400]}"
        else:
            REWRITES[kind](tree)
            new = unparse(ast.fix_missing_locations(tree)) + "\n"
            compile(new, "rewritten", "exec", dont_inherit=True)
    except (SyntaxError, ValueError, tokenize.TokenError):
        return None
    return new if new != text else None


_ONE_WORD = r"[A-Za-z_][\w.]{3,40}"
_READS_A_PATTERN = frozenset({"compile", "search", "match", "fullmatch", "findall", "finditer", "sub"})
#: Words that switch a checker off, wherever they stand in a comment.
_SWITCHES = frozenset({"noqa", "nosec", "pragma", "type"})


def _texts(nodes: "list[ast.expr]") -> "set[str]":
    return {node.value for node in nodes if isinstance(node, ast.Constant) and isinstance(node.value, str)}


@functools.cache
def own_words(module: Path) -> str:
    """The words that the rule in the file *module* looks for: its string constants of one word, and the words of its patterns."""
    tree = ast.parse(module.read_text(encoding="utf-8"))
    prose = docstring_ids(tree)
    code = [node for node in ast.walk(tree) if isinstance(node, ast.expr) and id(node) not in prose]
    words = {text for text in _texts(code) if re.fullmatch(_ONE_WORD, text)}
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call) and node.args and getattr(node.func, "attr", "") in _READS_A_PATTERN]
    for pattern in _texts([call.args[0] for call in calls]):
        words.update(re.findall(_ONE_WORD, re.sub(r"\\[A-Za-z]|\(\?P<\w+>", " ", pattern)))
    return " ".join(sorted(words - _SWITCHES))


def noted(text: str, note: str) -> str:
    """*text* with *note* as the docstring of every function that has none, above its first statement and behind every statement of one line.

    A CUDA kernel gets it behind every line of its body.
    """
    try:
        tree = ast.parse(text)
        text = _retokenized(text, commented(note))
    except (SyntaxError, ValueError, tokenize.TokenError):
        return text
    lines = text.split("\n")
    for statement in (node for node in ast.walk(tree) if isinstance(node, ast.stmt) and node.lineno == node.end_lineno):
        if not isinstance(statement, (*_FUNCS, ast.ClassDef)) and "#" not in lines[statement.lineno - 1]:
            lines[statement.lineno - 1] += f"  # {note}"
    functions = [node for node in ast.walk(tree) if isinstance(node, _FUNCS) and node.body[0].lineno > node.lineno]
    for function in sorted(functions, key=lambda node: -node.lineno):
        first = function.body[0]
        margin = " " * first.col_offset
        documented = isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
        above = min([first.lineno, *(decorator.lineno for decorator in getattr(first, "decorator_list", []))])  # a text between a decorator and its def does not parse
        lines[above - 1 : above - 1] = [f"{margin}# {note}"] if documented else [f'{margin}"""{note}"""', f"{margin}# {note}"]
    return "\n".join(lines)
