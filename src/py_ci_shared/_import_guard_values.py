"""What an expression of an import guard is worth in one environment: ``sys.version_info``, ``sys.platform`` and the like, and how two of them compare.

The other half is :mod:`._import_guards`, which reads the guards and asks here."""

from __future__ import annotations

import ast
import functools
from typing import TYPE_CHECKING, Any, Callable, Optional

if TYPE_CHECKING:
    from ._import_guards import Env


class _Undecided(Exception):  # noqa: N818 - no error: the value is not known before the program runs
    """The value is not known in this environment."""


class _Running(tuple):  # type: ignore[type-arg]
    """``sys.version_info`` as far as it is known, the major and the minor number; the whole of it has five parts."""


Value = Callable[["Env"], Any]
_OS_NAMES = {"win32": "nt", "linux": "posix", "darwin": "posix"}
_SYSTEM_NAMES = {"win32": "Windows", "linux": "Linux", "darwin": "Darwin"}


def _python(env: Env) -> _Running:
    if env.python is None:
        raise _Undecided
    return _Running(env.python)


def _python_part(at: int, env: Env) -> Any:
    return _python(env)[at]


def _python_up_to(end: int, env: Env) -> "tuple[Any, ...]":
    return tuple(_python(env))[:end]


def _system(names: Optional[dict[str, str]], env: Env) -> str:
    if env.system is None or (names is not None and env.system not in names):
        raise _Undecided
    return env.system if names is None else names[env.system]


def _constant(value: Any, _: Env) -> Any:
    return value


def _tuple_of(parts: "tuple[Value, ...]", env: Env) -> "tuple[Any, ...]":
    return tuple(part(env) for part in parts)


def _called(base: Value, method: str, args: "tuple[Value, ...]", env: Env) -> Any:
    return getattr(base(env), method)(*(arg(env) for arg in args))


_NAMED_VALUES: dict[str, Value] = {
    "sys.version_info": _python,
    "sys.version_info.major": functools.partial(_python_part, 0),
    "sys.version_info.minor": functools.partial(_python_part, 1),
    "sys.platform": functools.partial(_system, None),
    "os.name": functools.partial(_system, _OS_NAMES),
    "platform.system()": functools.partial(_system, _SYSTEM_NAMES),
}
_VERSION_PROBE_METHODS = frozenset({"lower", "upper", "startswith", "endswith"})
_ORDERS: dict[type, Callable[[Any, Any], bool]] = {
    ast.Lt: lambda a, b: a < b,
    ast.LtE: lambda a, b: a <= b,
    ast.Gt: lambda a, b: a > b,
    ast.GtE: lambda a, b: a >= b,
    ast.Eq: lambda a, b: a == b,
    ast.NotEq: lambda a, b: a != b,
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
}


_TURNED: dict[type, type] = {ast.Lt: ast.Gt, ast.LtE: ast.GtE, ast.Gt: ast.Lt, ast.GtE: ast.LtE}


def _compared(left: Any, op: type, right: Any) -> bool:
    """``left op right`` for two known values."""
    if isinstance(right, _Running):
        left, op, right = right, _TURNED.get(op, op), left
    try:
        if isinstance(left, _Running) and isinstance(right, tuple) and left[: len(right)] == right[:2]:
            return _same_so_far(op, right[2:])
        return _ORDERS[op](left, right)
    except (KeyError, TypeError):
        raise _Undecided from None


def _both(one: Value, op: type, two: Value, env: Env) -> bool:
    return _compared(one(env), op, two(env))


def _is_started(env: Env) -> bool:
    return env.main


def _is_loaded(env: Env) -> bool:
    return not env.main


def _same_so_far(op: type, micro: "tuple[Any, ...]") -> bool:
    """``sys.version_info op bound`` when the bound begins with the known version: the running one is longer, so it is greater unless *micro* tells."""
    if any(micro) or (micro and op not in (ast.GtE, ast.Lt)):
        raise _Undecided
    return op in (ast.Gt, ast.GtE, ast.NotEq)
