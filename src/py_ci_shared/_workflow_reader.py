"""What a GitHub Actions workflow says: its YAML with line numbers, its ``${{ }}`` expressions, the matrix and the runner of a job.

An expression is evaluated against a context, a flat mapping of lower-case names (``{"matrix.os": "ubuntu-latest", "github.ref": ...}``). A name that the
context does not have is :data:`UNKNOWN`, and so is every value that depends on it: an output of an earlier step, a secret, the event.
"""

from __future__ import annotations

import itertools
import json
import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, Optional

import yaml

from ._core import read_source
from ._core.visit_cache import remembered_parse
from ._shell_words import unknown

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------------------------------------------------
# YAML with line numbers


class LineDict(dict[Any, Any]):
    """A mapping that remembers its own line and the line of each key (1-based)."""

    line: int = 0
    key_lines: dict[str, int]


class LineLoader(yaml.SafeLoader):
    """A SafeLoader whose mappings are :class:`LineDict`."""


def _construct_mapping(loader: LineLoader, node: yaml.MappingNode) -> LineDict:
    loader.flatten_mapping(node)
    out = LineDict()
    out.line = node.start_mark.line + 1
    out.key_lines = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=True)
        out[key] = loader.construct_object(value_node, deep=True)
        out.key_lines[str(key)] = key_node.start_mark.line + 1
    return out


LineLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


def load_yaml(path: Path) -> tuple[str, Any]:
    """The text of *path* and its YAML document. Raises ``SourceError`` or ``yaml.YAMLError``."""
    text = read_source(path)
    return text, remembered_parse(_with_lines, text, version=yaml.__version__, least=500)


def _with_lines(text: str) -> Any:
    return yaml.load(text, Loader=LineLoader)  # deserialize-ok: LineLoader subclasses yaml.SafeLoader and only adds line numbers


def yaml_problem(exc: yaml.YAMLError) -> tuple[int, str]:
    """``(line, message)`` of a YAML error."""
    mark = getattr(exc, "problem_mark", None) or getattr(exc, "context_mark", None)
    first = str(exc).splitlines()[0] if str(exc) else ""
    return (mark.line + 1) if mark is not None else 1, f"unparsable: {type(exc).__name__}: {first}"


# --------------------------------------------------------------------------------------------------------------------
# expressions


class _Unknown:
    """A value that cannot be told from the workflow file."""

    def __repr__(self) -> str:
        return "unknown"


UNKNOWN = _Unknown()

_EXPRESSION = re.compile(r"\$\{\{((?:(?!\}\}).)*)\}\}", re.DOTALL)
_TOKEN = re.compile(
    r"""\s*(?:(?P<str>'(?:[^']|'')*')|(?P<num>-?\d+(?:\.\d+)?)|(?P<op>==|!=|<=|>=|&&|\|\||[<>!(),])"""
    r"""|(?P<name>[A-Za-z_][\w-]*(?:(?:\.|\[\s*'[^']*'\s*\]|\[\s*\d+\s*\]|\.\*)[\w-]*)*))"""
)
_INDEX = re.compile(r"\[\s*'?([^'\]]*?)'?\s*\]")
_ORDERS = {"<": lambda a, b: a < b, "<=": lambda a, b: a <= b, ">": lambda a, b: a > b, ">=": lambda a, b: a >= b}


def truth(value: Any) -> Optional[bool]:
    """Whether GitHub takes *value* for true; None when it is unknown."""
    if value is UNKNOWN:
        return None
    return not (value is None or value is False or value == "" or (value == 0 and not isinstance(value, str)))


def _number(value: Any) -> float:
    if value is None or isinstance(value, (bool, int, float)):
        return float(value or 0)
    try:
        return float(str(value).strip() or 0)
    except ValueError:  # best-effort: as GitHub, text that is no number is NaN
        return float("nan")


def _equal(a: Any, b: Any) -> Any:
    if a is UNKNOWN or b is UNKNOWN:
        return UNKNOWN
    if isinstance(a, str) and isinstance(b, str):
        return a.lower() == b.lower()
    if isinstance(a, (list, dict)) or isinstance(b, (list, dict)):
        return a is b
    return _number(a) == _number(b)


class _Eval:
    """Recursive-descent evaluation of one expression against a fixed context; any syntax it cannot read is unknown."""

    def __init__(self, text: str, context: Mapping[str, Any]) -> None:
        self.text = text
        self.context = context
        self.pos = 0
        self.tokens: list[tuple[str, str]] = []

    def run(self) -> Any:
        position = 0
        while position < len(self.text.rstrip()):
            match = _TOKEN.match(self.text, position)
            if not match or match.end() == position:
                return UNKNOWN
            position = match.end()
            kind = match.lastgroup or ""
            self.tokens.append((kind, match.group(kind)))
        try:
            value = self.disjunction()
        except (IndexError, ValueError) as exc:
            logger.debug("could not evaluate condition, result unknown: %s", type(exc).__name__)
            return UNKNOWN
        return value if self.pos == len(self.tokens) else UNKNOWN

    def peek(self) -> Optional[tuple[str, str]]:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def take(self) -> tuple[str, str]:
        token = self.tokens[self.pos]
        self.pos += 1
        return token

    def disjunction(self) -> Any:
        value = self.conjunction()
        while self.peek() == ("op", "||"):
            self.take()
            right = self.conjunction()
            left = truth(value)
            # After an unknown left side only ``|| true`` is certain: with a text on the right the value is one of the two.
            value = value if left is True else right if left is False else (True if right is True else UNKNOWN)
        return value

    def conjunction(self) -> Any:
        value = self.comparison()
        while self.peek() == ("op", "&&"):
            self.take()
            right = self.comparison()
            left = truth(value)
            value = value if left is False else right if left is True else (False if truth(right) is False else UNKNOWN)
        return value

    def comparison(self) -> Any:
        left = self.unary()
        token = self.peek()
        if token is None or token[0] != "op" or token[1] not in ("==", "!=", *_ORDERS):
            return left
        self.take()
        right = self.unary()
        if token[1] in _ORDERS:
            return UNKNOWN if UNKNOWN in (left, right) else _ORDERS[token[1]](_number(left), _number(right))
        same = _equal(left, right)
        return same if same is UNKNOWN or token[1] == "==" else not same

    def unary(self) -> Any:
        if self.peek() == ("op", "!"):
            self.take()
            inner = truth(self.unary())
            return UNKNOWN if inner is None else not inner
        return self.atom()

    def atom(self) -> Any:
        kind, value = self.take()
        if kind == "op" and value == "(":
            inner = self.disjunction()
            self.take()
            return inner
        if kind == "str":
            return value[1:-1].replace("''", "'")
        if kind == "num":
            return float(value)
        if kind != "name":
            raise ValueError(value)
        if self.peek() == ("op", "("):
            return _call(value.lower(), self.arguments())
        lowered = _INDEX.sub(r".\1", value.lower())
        if lowered in ("true", "false", "null"):
            return {"true": True, "false": False, "null": None}[lowered]
        return _lookup(self.context, lowered)

    def arguments(self) -> list[Any]:
        self.take()
        args: list[Any] = []
        while self.peek() != ("op", ")"):
            args.append(self.disjunction())
            if self.peek() == ("op", ","):
                self.take()
        self.take()
        return args


def _call(name: str, args: list[Any]) -> Any:
    if name in ("always", "success") and not args:
        return True
    if UNKNOWN in args:
        return UNKNOWN
    if name in ("startswith", "endswith", "contains") and len(args) == 2:
        if name == "contains" and isinstance(args[0], list):
            return any(_equal(item, args[1]) is True for item in args[0])
        text, part = (as_text(arg).lower() for arg in args)
        return text.startswith(part) if name == "startswith" else text.endswith(part) if name == "endswith" else part in text
    if name == "format" and args:
        return re.sub(r"\{(\d+)\}", lambda m: as_text(args[int(m.group(1)) + 1]), as_text(args[0]))
    if name == "join" and args and isinstance(args[0], list):
        return (as_text(args[1]) if len(args) > 1 else ",").join(as_text(item) for item in args[0])
    return json.loads(as_text(args[0])) if name == "fromjson" and args else UNKNOWN


def _lookup(context: Mapping[str, Any], dotted: str) -> Any:
    if dotted in context:
        return context[dotted]
    parts = dotted.split(".")
    for end in range(len(parts) - 1, 0, -1):  # github.event.pull_request.number: the nearest known prefix decides
        prefix = ".".join(parts[:end])
        if prefix in context:
            return UNKNOWN if context[prefix] is UNKNOWN else None
    return UNKNOWN


def as_text(value: Any) -> str:
    """How GitHub writes *value* into a text."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return "Array" if isinstance(value, list) else "Object" if isinstance(value, dict) else str(value)


def evaluate(value: Any, context: Mapping[str, Any]) -> Any:
    """A workflow value as GitHub resolves it: a ``${{ }}`` expression evaluated, a mixed text interpolated, a list or mapping element by element."""
    if isinstance(value, list):
        return [evaluate(item, context) for item in value]
    if isinstance(value, dict):
        return {key: evaluate(item, context) for key, item in value.items()}
    if not isinstance(value, str) or "${{" not in value:
        return value
    whole = _EXPRESSION.fullmatch(value.strip())
    if whole:
        return _Eval(whole.group(1), context).run()
    parts = [_Eval(inner, context).run() for inner in _EXPRESSION.findall(value)]
    found = iter(parts)
    return UNKNOWN if UNKNOWN in parts else _EXPRESSION.sub(lambda _: as_text(next(found)), value)


def substituted(value: Any, context: Mapping[str, Any]) -> str:
    """*value* as the text of a script or an input: each expression replaced, an unknown one by the marker of :mod:`py_ci_shared._shell_words`."""

    def part(match: re.Match[str]) -> str:
        result = _Eval(match.group(1), context).run()
        return unknown(re.sub(r"[()$]", "_", match.group(1).strip())) if result is UNKNOWN else as_text(result)  # it goes through a shell parser

    return _EXPRESSION.sub(part, as_text(value))


def condition(value: Any, context: Mapping[str, Any]) -> Any:
    """The value of an ``if:``, an expression with or without the ``${{ }}`` around it."""
    if not isinstance(value, str):
        return value
    if not value.strip():
        return False  # ``if: ""``
    whole = _EXPRESSION.fullmatch(value.strip())
    return _Eval(whole.group(1) if whole else value, context).run()


def flat_context(name: str, value: Any) -> dict[str, Any]:
    """The names under which an expression finds *value* and its members: ``matrix.os``, ``matrix.platform.target``, ``matrix.versions.0``."""
    out = {name.lower(): value}
    for key, inner in value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ():
        out.update(flat_context(f"{name}.{key}", inner))
    return out


# --------------------------------------------------------------------------------------------------------------------
# the matrix and the runner of a job

_MOST_JOBS = 256  # GitHub makes no more jobs from one matrix


def matrix_contexts(job: Mapping[str, Any], context: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The ``matrix.*`` names of every job that the matrix of *job* makes; one empty context when there is none, or none that can be told.

    A key that only some of the jobs have is empty for the others, as on GitHub. A key that none has stays unknown."""
    strategy = job.get("strategy")
    matrix = evaluate(strategy.get("matrix"), context) if isinstance(strategy, dict) else None
    if not isinstance(matrix, dict):
        return [{}]
    rows = _rows({str(key): values for key, values in matrix.items() if key not in ("include", "exclude")}, _entries(matrix.get("exclude")))
    rows = _included(rows, _entries(matrix.get("include")))
    names = list(dict.fromkeys(name for row in rows for name in row))
    contexts = []
    for row in rows[:_MOST_JOBS]:
        flat: dict[str, Any] = {}
        for name in names:
            flat.update(flat_context(f"matrix.{name}", row.get(name)))
        contexts.append(flat)
    return contexts or [{}]


def _entries(value: Any) -> list[dict[str, Any]]:
    return [{str(key): inner for key, inner in entry.items()} for entry in value if isinstance(entry, dict)] if isinstance(value, list) else []


def _rows(axes: Mapping[str, Any], excluded: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    if not axes:
        return []
    values = [value if isinstance(value, list) else [value] for value in axes.values()]
    rows = [dict(zip(axes, chosen)) for chosen in itertools.islice(itertools.product(*values), _MOST_JOBS * 8)]
    return [row for row in rows if not any(all(row.get(key) == value for key, value in entry.items()) for entry in excluded)]


def _included(rows: list[dict[str, Any]], entries: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each ``include`` entry extends every job that it does not contradict, and is a job of its own when there is no such job."""
    originals = [dict(row) for row in rows]
    added: list[dict[str, Any]] = []
    for entry in entries:
        fitting = [row for row, original in zip(rows, originals) if all(original.get(key, value) == value for key, value in entry.items())]
        for row in fitting:
            row.update(entry)
        if not fitting:
            added.append(dict(entry))
    return [*rows, *added]


def runner_system(job: Mapping[str, Any], context: Mapping[str, Any]) -> Optional[str]:
    """``linux``, ``win32`` or ``darwin``, as ``sys.platform`` has it, for the runner of *job*; None when the labels do not tell."""
    if job.get("container"):
        return "linux"
    labels = evaluate(job.get("runs-on"), context)
    labels = labels.get("labels") if isinstance(labels, dict) else labels
    for label in labels if isinstance(labels, list) else [labels]:
        text = label.lower() if isinstance(label, str) else ""
        if "windows" in text:
            return "win32"
        if "macos" in text:
            return "darwin"
        if "ubuntu" in text or "linux" in text:
            return "linux"
    return None


RUNNER_NAMES = {"linux": "Linux", "win32": "Windows", "darwin": "macOS"}  # what ``runner.os`` says
