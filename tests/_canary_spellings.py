"""The same Python code written another everyday way, for tests/test_gate_teeth_spellings.py.

``REWRITES`` change the tree and keep what the code does:

* ``alias``: ``import m`` -> ``import m as _al_m``, ``from m import f`` -> ``from m import f as _al_f`` (a name that some string mentions stays);
* ``from``: ``import m; m.f()`` -> ``from m import f; f()``;
* ``from-as``: the two together;
* ``local``: a module-level import that only functions use moves into them;
* ``annotate``: ``x = v`` -> ``x: object = v`` (not in a class body, not a ``global`` name);
* ``unpack``: ``x = v`` -> ``x, _pad = v, None`` (also ``obj.attr = v`` and ``d[k] = v``);
* ``keyword``: the positional arguments of a standard-library call are passed by name;
* ``extract``: ``f(x, seed=42)`` -> ``seed = 42; f(x, seed=seed)`` inside a function.

``TEXTS`` change only the text; the tree stays the same, line by line:

* ``names``: a letter of every name in its full-width form, which Python reads as the plain one (NFKC);
* ``strings``: every string literal written in escapes.
"""

from __future__ import annotations

import ast
import builtins
import copy
import importlib
import inspect
import io
import keyword as keywords
import re
import tokenize
from collections import Counter
from typing import Callable, Optional, Union

from py_ci_shared._core import ImportAliases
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


def _keyword(tree: ast.Module) -> None:
    aliases, stdlib = ImportAliases.from_tree(tree), stdlib_names()
    for call in [node for node in ast.walk(tree) if isinstance(node, ast.Call) and node.args and not any(isinstance(arg, ast.Starred) for arg in node.args)]:
        module, _, name = (aliases.qualified_name(call.func) or "").rpartition(".")
        if module.split(".")[0] not in stdlib:
            continue
        try:
            parameters = list(inspect.signature(getattr(importlib.import_module(module), name)).parameters.values())[: len(call.args)]
        except (ImportError, AttributeError, ValueError, TypeError):
            continue  # a class of the module, or a function whose signature Python does not know
        if len(parameters) == len(call.args) and all(parameter.kind is parameter.POSITIONAL_OR_KEYWORD for parameter in parameters):
            call.keywords = [ast.keyword(parameter.name, arg) for parameter, arg in zip(parameters, call.args)] + call.keywords
            call.args = []


def _extract_from(block: "list[ast.stmt]", used: "Counter[str]") -> None:
    for statement in [node for node in block if isinstance(node, (ast.Assign, ast.Expr, ast.Return, ast.AnnAssign))]:
        if any(isinstance(node, _SCOPED) for node in ast.walk(statement)):
            continue
        for keyword in [node for node in ast.walk(statement) if isinstance(node, ast.keyword) and node.arg and isinstance(node.value, ast.Constant)]:
            if keyword.arg and not used[keyword.arg]:
                used[keyword.arg] += 1
                block.insert(block.index(statement), ast.Assign([ast.Name(keyword.arg, ast.Store())], keyword.value))
                keyword.value = ast.Name(keyword.arg, ast.Load())


def _extract(tree: ast.Module) -> None:
    for function in [node for node in ast.walk(tree) if isinstance(node, _FUNCS)]:
        used = Counter(node.id for node in _names(function))
        blocks = [getattr(node, field, None) for node in ast.walk(function) for field in ("body", "orelse", "finalbody")]
        for block in [block for block in blocks if isinstance(block, list)]:
            _extract_from(block, used)


REWRITES: "dict[str, Callable[[ast.Module], None]]" = {
    "alias": _alias,
    "from": _from,
    "from-as": _from_as,
    "local": _local,
    "annotate": _annotate,
    "unpack": _unpack,
    "keyword": _keyword,
    "extract": _extract,
}


def plain(text: str) -> str:
    """*text* as ``ast.unparse`` writes its tree: what the rewrites start from, so that a finding lost with the comments is not blamed on them."""
    try:
        return ast.unparse(ast.parse(text)) + "\n"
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


TEXTS: "dict[str, Callable[[tokenize.TokenInfo], str]]" = {"names": _full_width, "strings": _in_escapes}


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
        else:
            REWRITES[kind](tree)
            new = ast.unparse(ast.fix_missing_locations(tree)) + "\n"
            compile(new, "rewritten", "exec", dont_inherit=True)
    except (SyntaxError, ValueError, tokenize.TokenError):
        return None
    return new if new != text else None
