"""What an assignment writes, in every form Python has for one: ``x = v``, ``x: T = v``, ``(x := v)``, ``a = b = v``, ``a, b = v, w``, ``x += v``.

A rule that asks for ``ast.Assign`` and its first target alone goes blind as soon as somebody annotates the variable or assigns two names in one line.
"""

from __future__ import annotations

import ast

#: The nodes that give a target a value: ``x = v``, ``x: T = v`` and ``(x := v)``. An augmented assignment changes a value and is none of them.
ASSIGNMENTS = (ast.Assign, ast.AnnAssign, ast.NamedExpr)
_ASSIGNING = frozenset(ASSIGNMENTS)
_WRITING = _ASSIGNING | {ast.AugAssign}
_HOLDERS = frozenset((ast.Tuple, ast.List, ast.Starred))


def _unpacked(target: ast.expr, value: ast.expr) -> list[tuple[ast.expr, ast.expr]]:
    """``a, b = v, w`` as ``(a, v)`` and ``(b, w)``; the pair itself when the two sides do not match element by element."""
    if not (isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, (ast.Tuple, ast.List)) and len(target.elts) == len(value.elts)):
        return [(target, value)]
    if any(isinstance(item, ast.Starred) for item in (*target.elts, *value.elts)):
        return [(target, value)]
    return [pair for item, its_value in zip(target.elts, value.elts) for pair in _unpacked(item, its_value)]


def assigned(node: ast.AST) -> list[tuple[ast.expr, ast.expr]]:
    """``(target, value)`` for each target *node* gives a value: two for ``a = b = v`` and for ``a, b = v, w``, one for ``x: T = v`` and
    ``(x := v)``, none for ``x: T`` and for a node that is no assignment. ``a, b = f()`` is one pair with the tuple as its target.

    A rule that asks for ``ast.Assign`` alone goes blind, or reports correct code, as soon as somebody annotates the variable."""
    if node.__class__ not in _ASSIGNING:  # most callers ask about every node of a scope
        return []
    if isinstance(node, ast.Assign):
        first = node.targets[0]
        if len(node.targets) == 1 and not isinstance(first, (ast.Tuple, ast.List)):  # nearly every assignment
            return [(first, node.value)]
        return [pair for target in node.targets for pair in _unpacked(target, node.value)]
    if isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
        return [(node.target, node.value)]
    return []


def target_parts(target: ast.expr) -> list[ast.expr]:
    """*target* itself, or what a tuple, a list or a star in it holds."""
    if isinstance(target, (ast.Tuple, ast.List)):
        return [part for item in target.elts for part in target_parts(item)]
    return target_parts(target.value) if isinstance(target, ast.Starred) else [target]


def stored_targets(node: ast.AST) -> list[ast.expr]:
    """Every name, attribute and subscript that *node* writes, ``+=`` and unpacking included: ``a`` and ``d[k]`` for ``a, d[k] = f()``; none for ``x: T``.

    For a rule that asks WHERE something is written; :func:`assigned` pairs each target with its value."""
    if node.__class__ not in _WRITING:  # as in :func:`assigned`
        return []
    if isinstance(node, ast.Assign):
        if len(node.targets) == 1 and node.targets[0].__class__ not in _HOLDERS:
            return [node.targets[0]]
        targets = node.targets
    elif isinstance(node, ast.AugAssign):
        return [node.target]
    else:
        targets = [target for target, _ in assigned(node)]
    return [part for target in targets for part in target_parts(target)]


def assigned_names(node: ast.AST) -> list[tuple[str, ast.expr]]:
    """The ``(name, value)`` pairs among :func:`assigned`; an attribute, a subscript and an unpacked tuple are left out."""
    if node.__class__ not in _ASSIGNING:
        return []
    return [(target.id, value) for target, value in assigned(node) if isinstance(target, ast.Name)]
