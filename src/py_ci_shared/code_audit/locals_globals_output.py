"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""
from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import cast

from .._core.shared_helpers import value_behind
from ._base import walk_tree, Finding, is_locals_or_globals_call, walk_nodes, _arg_names, _DEFAULT_EXCLUDE_DIRS, _iter_py_files, _line_text, _read_src_lines, _safe_parse

__all__ = ["scan_locals_globals_as_output"]

# --- locals()/globals() passed as a mutable output parameter --------------
#
# Found independently TWICE in the 2026-07-21 audit, both with real operational impact:
# cloud.py:connect_to_s3() called read_config_file(..., object=globals()) expecting the callee's
# writes to populate its own local aws_access_key_id/aws_secret_access_key variables -- but in
# CPython, locals()/globals() inside an ordinary function scope is a DISCONNECTED SNAPSHOT dict;
# writes to it never reach the real variable slot. boto3.Session() ended up built from the
# original None/None values every time (Critical -- credentials silently never applied).
# scheduling/prefect.py:connect(prefect_key=None) had the identical bug via locals().
#
# This AST shape is narrow and almost never legitimate as an OUTPUT parameter (locals()/globals()
# passed to introspection/debugging calls -- e.g. `logger.debug(locals())`, `eval(expr, globals())`
# -- is common and fine; the bug is specifically "pass locals()/globals() as a kwarg/positional
# arg the callee is expected to WRITE INTO", which this scanner can't perfectly distinguish
# without semantic analysis of the callee, so it flags every non-first-arg call-site of
# locals()/globals() passed into ANOTHER function call, at Low severity for the ones that might
# be legitimate introspection and P1 when passed via a kwarg literally named "object"/"out"/
# "output"/"target" (the vocabulary an output-parameter API tends to use).


_OUTPUT_LIKE_KWARG_NAMES = frozenset({"object", "out", "output", "target", "dest", "destination", "sink"})

# audit-2026-07-22 false-positive fix: a builtin that only ever READS its argument (never writes
# into it expecting the caller to observe a mutation) is never the "callee writes into it,
# expecting write-back" bug this scanner targets -- e.g. `sorted(set(globals()))` in a __dir__()
# implementation is a completely ordinary read-only introspection idiom, not the output-parameter
# bug shape.
_READ_ONLY_BUILTIN_CONSUMERS = frozenset({"set", "list", "dict", "tuple", "frozenset", "sorted", "len", "str", "repr", "print", "iter", "any", "all", "min", "max", "sum"})


def _kwarg_output_findings(node: ast.Call, lost: "set[int]", rel: str, src_lines: list[str]) -> list[Finding]:
    """Findings for ``locals()``/``globals()`` passed as a keyword argument of ``node``."""
    findings: list[Finding] = []
    for kw in node.keywords:
        if kw.arg is not None and id(kw.value) in lost:
            severity = "P1" if kw.arg in _OUTPUT_LIKE_KWARG_NAMES else "Low"
            which = "locals" if isinstance(kw.value, ast.Call) and cast(ast.Name, kw.value.func).id == "locals" else "globals"  # cast: is_locals_or_globals_call() above already proved func is an ast.Name
            findings.append(Finding(
                check="locals_globals_as_output",
                severity=severity,
                file=rel,
                line=kw.value.lineno,
                snippet=_line_text(src_lines, kw.value.lineno),
                detail=(
                    f"`{kw.arg}={which}()` passed as an argument -- what the callee writes there "
                    "does not reach the variables of this function; "
                    "if the callee is expected to write into it and have those writes "
                    "reach the real variable/global slot, they never will. Pass a real "
                    "dict, capture the callee's return value, or read the resolved value "
                    "back out of a local dict after the call."
                ),
            ))
    return findings


def _never_arrives(tree: ast.Module) -> "set[int]":
    """``id`` of each ``locals()``/``globals()`` call whose writes do not reach the caller's variables: ``locals()`` inside a function, and ``globals()``
    inside a function that binds, without ``global``, a name which the outer call spells in a string."""
    owner: dict[int, "ast.FunctionDef | ast.AsyncFunctionDef"] = {}
    for func in walk_tree(tree):  # an inner function is visited after the outer one, and wins
        if isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            owner.update((id(node), func) for statement in func.body for node in walk_nodes(statement) if isinstance(node, ast.Call) and is_locals_or_globals_call(node))
    found: set[int] = set()
    for call in walk_tree(tree):
        if not isinstance(call, ast.Call):
            continue
        for given in [*call.args, *(kw.value for kw in call.keywords)]:
            function = owner.get(id(given))
            if function is None:
                continue
            if cast(ast.Name, cast(ast.Call, given).func).id == "locals" or _spelled(call, tree) & _local_names(function):
                found.add(id(given))
    return found


def _spelled(call: ast.Call, tree: ast.Module) -> "set[str]":
    """The words of the string literals among the arguments of *call*, also through a name: ``variables="key, secret"`` asks for two names."""
    given = [value_behind(one, tree) for one in [*call.args, *(kw.value for kw in call.keywords)]]
    texts = (node.value for one in given for node in walk_nodes(one) if isinstance(node, ast.Constant) and isinstance(node.value, str))
    return {word for text in texts for word in re.findall(r"\w+", text)}


def _local_names(func: "ast.FunctionDef | ast.AsyncFunctionDef") -> "set[str]":
    """The names that are variables of *func* itself."""
    stored = {node.id for node in walk_nodes(func) if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)}
    declared = {name for node in walk_nodes(func) if isinstance(node, ast.Global) for name in node.names}
    return (stored | set(_arg_names(func))) - declared


def scan_locals_globals_as_output(
    root: Path,
    exclude_dirs: frozenset[str] = _DEFAULT_EXCLUDE_DIRS,
) -> list[Finding]:
    """Find ``locals()``/``globals()`` passed to ANOTHER function call where a write into it cannot reach what the caller reads: ``locals()`` inside a
    function is a snapshot, and ``globals()`` is the module's own dict, which a local of the same name hides. At module level both are that dict.

    Severity: P1 when passed via a kwarg whose name suggests an output/mutation contract
    (``object=``, ``out=``, ``target=``, etc. -- the exact shape of both real bugs found in the
    2026-07-21 audit); Low otherwise (could be legitimate introspection/debug logging).
    """
    findings: list[Finding] = []
    for py in _iter_py_files(root, exclude_dirs):
        tree = _safe_parse(py)
        if tree is None:
            continue
        src_lines = _read_src_lines(py)
        rel = py.relative_to(root).as_posix()
        lost = _never_arrives(tree)
        for node in walk_tree(tree):
            if not isinstance(node, ast.Call):
                continue
            if isinstance(node.func, ast.Name) and node.func.id in ("locals", "globals"):
                continue  # this Call IS the locals()/globals() call itself, not a use of it
            if isinstance(node.func, ast.Name) and node.func.id in _READ_ONLY_BUILTIN_CONSUMERS:
                continue  # read-only consumer -- never the write-back bug shape this scanner targets
            findings.extend(_kwarg_output_findings(node, lost, rel, src_lines))
            for arg in node.args:
                if id(arg) in lost:
                    which = cast(ast.Name, cast(ast.Call, arg).func).id  # cast: is_locals_or_globals_call() above already proved arg is a Call whose func is an ast.Name
                    findings.append(Finding(
                        check="locals_globals_as_output",
                        severity="Low",
                        file=rel,
                        line=arg.lineno,
                        snippet=_line_text(src_lines, arg.lineno),
                        detail=(
                            f"`{which}()` passed as a positional argument to another call -- if "
                            "the callee is expected to write into it, those writes do not reach "
                            "the variables of this function."
                        ),
                    ))
    return findings
