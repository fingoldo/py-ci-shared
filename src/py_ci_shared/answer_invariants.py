"""Assertions over the functions of a service that answers people: what may change an answer, and what may not.

Each takes a function of the project and a sample, and holds for every input the sample can be turned into:

* :func:`assert_same_answer_in_every_language`: the language changes words only. Keys, lengths of lists, numbers, booleans and
  ids are the same at every path, or somebody is told less because of the language they read;
* :func:`assert_names_agree`: every name of one thing gets the same answer from every function that takes a name;
* :func:`assert_every_category_decides`: a value in a table that decides, such as "adult", is read by the code;
* :func:`assert_states_are_told_apart`: two states of a row never read alike;
* :func:`assert_equal_key_equal_answer`: what a cache key ignores, the answer ignores too;
* :func:`assert_input_never_logged`: no text a person typed comes into a log line, a warning or the text of an exception.

An empty group, an empty table and a sample without a text fail: they checked nothing.
"""

from __future__ import annotations

import copy
import logging
import warnings
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from itertools import combinations
from typing import Any, Optional

__all__ = [
    "answer_differences",
    "assert_equal_key_equal_answer",
    "assert_every_category_decides",
    "assert_input_never_logged",
    "assert_names_agree",
    "assert_same_answer_in_every_language",
    "assert_states_are_told_apart",
    "logged_inputs",
    "request_variants",
    "silent_categories",
]

_MARK = "zqxmarkerqxz"
_MAX_CATEGORIES = 13


def _fail(problems: Sequence[str], what: str) -> None:
    if problems:
        raise AssertionError(f"{what} ({len(problems)}):\n  " + "\n  ".join(problems[:50]))


def _is_code(text: str) -> bool:
    return " " not in text and any(c in "_:" or c.isdigit() for c in text)


def answer_differences(a: Any, b: Any, *, ignore: Iterable[str] = (), prose: Optional[Callable[[str], bool]] = None, path: str = "") -> Iterator[str]:
    """Every place where two answers differ in more than the words of a text.

    *ignore* names keys that may differ (times, ids of the request). *prose* says whether the text at a path is meant for people;
    without it a text without a space that holds ``_``, ``:`` or a digit is a code and has to be equal.
    """
    ignored = frozenset(ignore)
    if isinstance(a, Mapping) and isinstance(b, Mapping):
        for key in sorted({*a, *b} - ignored, key=str):
            place = f"{path}.{key}" if path else str(key)
            both = key in a and key in b
            yield from answer_differences(a[key], b[key], ignore=ignored, prose=prose, path=place) if both else [f"{place} is there in one answer only"]
    elif isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        if len(a) != len(b):
            yield f"{path} has {len(a)} entries and {len(b)}"
            return
        for i, (x, y) in enumerate(zip(a, b)):
            yield from answer_differences(x, y, ignore=ignored, prose=prose, path=f"{path}[{i}]")
    elif isinstance(a, str) and isinstance(b, str):
        if a != b and not (prose(path) if prose else not (_is_code(a) or _is_code(b))):
            yield f"{path} is {a!r} and {b!r}"
        elif bool(a.strip()) != bool(b.strip()):
            yield f"{path} has words in one answer only"
    elif type(a) is not type(b) or a != b:
        yield f"{path} is {a!r} and {b!r}"


def assert_same_answer_in_every_language(
    ask: Callable[[str], Any], languages: Sequence[str], *, ignore: Iterable[str] = (), prose: Optional[Callable[[str], bool]] = None
) -> None:
    """*ask* gives the answer to one request in a language. The request has to fill every part of the answer that matters."""
    if len(languages) < 2:
        raise AssertionError("two languages are needed to compare them")
    first = ask(languages[0])
    if not first:
        raise AssertionError(f"the answer in {languages[0]!r} is empty, so nothing was compared")
    problems = [
        f"{languages[0]}/{language}: {difference}"
        for language in languages[1:]
        for difference in answer_differences(first, ask(language), ignore=ignore, prose=prose)
    ]
    _fail(problems, "the language changes more than the words")


def _answer(reader: Callable[[Any], Any], name: Any) -> Any:
    try:
        return reader(name)
    except Exception as exc:  # the refusal is the answer that is compared
        return f"raises {type(exc).__name__}"


def assert_names_agree(groups: Mapping[str, Sequence[Any]], readers: Mapping[str, Callable[[Any], Any]]) -> None:
    """Every reader gives one answer for all names of a group. Build *groups* from the shipped tables, never by hand."""
    problems: list[str] = []
    if not groups or not readers:
        raise AssertionError("no group or no reader was given")
    for group, names in groups.items():
        if len(set(map(repr, names))) < 2:
            problems.append(f"{group} has fewer than two names, so nothing was compared")
            continue
        for reader_name, reader in readers.items():
            answers = [(name, _answer(reader, name)) for name in names]
            if all(isinstance(answer, str) and answer.startswith("raises ") for _, answer in answers):
                problems.append(f"{reader_name} raises for every name of {group}: it could not run")
                continue
            expected = answers[0][1]
            problems.extend(
                f"{reader_name}: {name!r} gives {answer!r}, and {answers[0][0]!r} {expected!r} ({group})" for name, answer in answers[1:] if answer != expected
            )
    _fail(problems, "names of one thing get different answers")


def silent_categories(
    rows: Sequence[Mapping[str, Any]], probe: Callable[[list[dict[str, Any]]], Any], *, columns: Optional[Iterable[str]] = None, unknown: str = "no-such-value"
) -> list[tuple[str, Any]]:
    """Each column and value that can be replaced by an unknown word without *probe* giving another answer or refusing the table.

    *probe* loads the rows and asks at both sides of each limit. Columns with 2 to 13 different values are tried, or *columns*.
    """
    if not rows:
        raise AssertionError("the table is empty")
    before = probe([dict(row) for row in rows])
    silent: list[tuple[str, Any]] = []
    for column in columns if columns is not None else dict.fromkeys(key for row in rows for key in row):
        values = list(dict.fromkeys(row.get(column) for row in rows if isinstance(row.get(column), (str, bool)) and row.get(column) != ""))
        if columns is None and not 2 <= len(values) <= _MAX_CATEGORIES:
            continue
        for value in values:
            changed = [{**row, column: unknown} if row.get(column) == value else dict(row) for row in rows]
            try:
                if probe(changed) == before:
                    silent.append((column, value))
            except Exception as exc:  # a table that is refused is a table that was read
                logging.getLogger(__name__).debug("%s=%r is refused: %s", column, value, type(exc).__name__)
    return silent


def assert_every_category_decides(
    rows: Sequence[Mapping[str, Any]],
    probe: Callable[[list[dict[str, Any]]], Any],
    *,
    columns: Optional[Iterable[str]] = None,
    not_read: Optional[Mapping[str, str]] = None,
) -> None:
    """Fail on a value of a category that changes no answer. *not_read* names columns that decide nothing, each with a reason."""
    declined = {column for column, reason in (not_read or {}).items() if reason.strip()}
    problems = [
        f"{column} = {value!r} is read by nothing: another word there gives the same answers"
        for column, value in silent_categories(rows, probe, columns=columns)
        if column not in declined
    ]
    _fail(problems, "a table says more than the code reads")


def assert_states_are_told_apart(render: Callable[[Any], str], states: Mapping[str, Any]) -> None:
    """*render* writes one row; *states* holds one row for each state it can be in, with the same name in all of them."""
    if len(states) < 2:
        raise AssertionError("two states are needed to compare them")
    texts = {state: " ".join(str(render(row)).split()) for state, row in states.items()}
    problems = [f"{a} and {b} both read {texts[a]!r}" for a, b in combinations(texts, 2) if texts[a] == texts[b]]
    _fail(problems, "two states read alike")


def _leaves(value: Any, path: tuple[Any, ...] = ()) -> Iterator[tuple[tuple[Any, ...], Any]]:
    if isinstance(value, Mapping):
        yield path, value
        for key, inner in value.items():
            yield from _leaves(inner, (*path, key))
    elif isinstance(value, list):
        yield path, value
        for i, inner in enumerate(value):
            yield from _leaves(inner, (*path, i))
    else:
        yield path, value


def _with(sample: Any, path: tuple[Any, ...], value: Any) -> Any:
    if not path:
        return value
    changed = copy.deepcopy(sample)
    at = changed
    for step in path[:-1]:
        at = at[step]
    at[path[-1]] = value
    return changed


def _place(path: tuple[Any, ...]) -> str:
    return "".join(f"[{step}]" if isinstance(step, int) else f".{step}" for step in path).lstrip(".") or "the whole"


def request_variants(sample: Any) -> Iterator[tuple[str, Any]]:
    """The same request as another client writes it: each list reversed, each text in other letters and with spaces around it."""
    for path, value in _leaves(sample):
        place = _place(path)
        if isinstance(value, list) and len(value) > 1 and value != value[::-1]:
            yield f"{place} reversed", _with(sample, path, value[::-1])
        elif isinstance(value, str) and value.strip():
            yield f"{place} with spaces", _with(sample, path, f"  {value} ")
            if value.swapcase() != value:
                yield f"{place} in other letters", _with(sample, path, value.swapcase())


def assert_equal_key_equal_answer(
    key: Callable[[Any], Any], answer: Callable[[Any], Any], sample: Any, *, variants: Optional[Iterable[tuple[str, Any]]] = None
) -> None:
    """While a variant of the request has the key of the sample, it has its answer. Leave times and ids out of what *answer* gives.

    Take a sample in which the first entry of a list decides something.
    """
    own_key, own_answer = key(sample), answer(sample)
    compared, problems = 0, []
    for name, variant in variants if variants is not None else request_variants(sample):
        if key(variant) != own_key:
            continue
        compared += 1
        if answer(variant) != own_answer:
            problems.append(f"{name}: the same key and another answer")
    if not compared:
        raise AssertionError("every variant has a key of its own, so nothing was compared")
    _fail(problems, "a cached answer depends on what its key leaves out")


class _Collector(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        text = record.getMessage()
        if record.exc_info and record.exc_info[1] is not None:
            text += " " + " ".join(_texts_of(record.exc_info[1]))
        self.lines.append(f"{record.name} at {record.filename}:{record.lineno}\0{text}")


def _texts_of(error: Optional[BaseException]) -> Iterator[str]:
    while error is not None:
        yield str(error)
        error = error.__cause__ or error.__context__


def _said_while(call: Callable[[Any], Any], sample: Any) -> list[str]:
    root = logging.getLogger()
    collector, level = _Collector(), root.level
    root.addHandler(collector)
    root.setLevel(logging.DEBUG)
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            try:
                call(sample)
            except Exception as exc:  # what an exception says is one of the things that are read
                collector.lines.extend(f"the exception {type(exc).__name__}\0{text}" for text in _texts_of(exc))
        collector.lines.extend(f"a warning\0{warning.message}" for warning in caught)
    finally:
        root.setLevel(level)
        root.removeHandler(collector)
    return collector.lines


def logged_inputs(call: Callable[[Any], Any], sample: Any) -> list[str]:
    """Each text of *sample* that comes out in a log line, a warning or an exception of *call*, with the place it comes out."""
    texts = [(path, value) for path, value in _leaves(sample) if isinstance(value, str)]
    if not texts:
        raise AssertionError("the sample holds no text")
    found: dict[str, None] = {}
    for path, value in texts:
        for changed in (f"{value} {_MARK}", _MARK):
            for line in _said_while(call, _with(sample, path, changed)):
                where, _, said = line.partition("\0")
                if _MARK in said.lower():
                    found[f"{_place(path)} comes out in {where}"] = None
    return list(found)


def assert_input_never_logged(call: Callable[[Any], Any], sample: Any) -> None:
    """Fail when a text of *sample* reaches a log. The sample has to fill every branch: what it leaves out was not tried."""
    _fail(logged_inputs(call, sample), "what a person typed is logged")
