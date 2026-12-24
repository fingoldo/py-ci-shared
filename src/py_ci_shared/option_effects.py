"""Every optional parameter of a listed function changes the answer, raises or is warned about.

An option that is accepted and does nothing is invisible to static rules when it is read on another path, or into a value that is then dropped.
This gate calls the function: once with a base call, then once per option with another value of it. The second call has to give another
answer, raise, or emit a warning (or log record at WARNING or above) that names the option. The table is compared with the signature, so that
a new option cannot be left out.

Usage in a consumer's meta test::

    from py_ci_shared.option_effects import assert_option_effects

    def test_options_of_the_query_builder():
        assert_option_effects(build_query, {"table": "t"}, {"limit": 10, "raw": Variant(True, base={"where": "1"})})

Only for functions whose answer can be compared without a server: builders of queries and request bodies, loaders, configuration functions.
"""

from __future__ import annotations

import inspect
import logging
import warnings
from collections.abc import Mapping
from typing import Any, Callable, Optional

__all__ = ["Variant", "assert_option_effects", "find_options_without_effect"]


class Variant:
    """Another value of an option, with what the base call needs beside it for the option to matter."""

    def __init__(self, value: Any, *, base: Optional[Mapping[str, Any]] = None) -> None:
        self.value = value
        self.base = dict(base or {})


class _Messages(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.texts: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.texts.append(record.getMessage())


def _call(func: Callable[..., Any], kwargs: Mapping[str, Any], answer: Callable[[Any], Any]) -> tuple[str, list[str]]:
    """``(what the call gave, what it warned)``; an exception is an answer of its own."""
    handler = _Messages()
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            try:
                got = repr(answer(func(**kwargs)))
            except Exception as error:  # the caller is told, which is an effect
                got = f"raised {type(error).__name__}: {error}"
    finally:
        root.removeHandler(handler)
    return got, handler.texts + [str(item.message) for item in caught]


def find_options_without_effect(
    func: Callable[..., Any],
    base: Mapping[str, Any],
    variants: Mapping[str, Any],
    *,
    not_tested: Optional[Mapping[str, str]] = None,
    answer: Callable[[Any], Any] = lambda result: result,
) -> list[str]:
    """One line per problem: an option that did nothing, a parameter the table leaves out, an entry that names no parameter.

    *variants* maps an option to its other value (or a :class:`Variant`); *not_tested* maps one to the reason it cannot be tried here.
    *answer* turns the result into what is compared, for results whose ``repr`` differs between equal calls.
    """
    skipped = dict(not_tested or {})
    parameters = inspect.signature(func).parameters
    optional = {name for name, p in parameters.items() if p.default is not p.empty and not name.startswith("_")}
    name = getattr(func, "__qualname__", repr(func))
    found = [f"{name}: {option} is in neither the variants nor not_tested" for option in sorted(optional - set(variants) - set(skipped))]
    takes_any = any(p.kind is p.VAR_KEYWORD for p in parameters.values())
    if not takes_any:
        found += [f"{name}: {option} is listed and is no parameter" for option in sorted((set(variants) | set(skipped)) - set(parameters))]
    found += [f"{name}: {option} is not tested without a reason" for option, reason in sorted(skipped.items()) if not str(reason).strip()]
    for option, variant in variants.items():
        if option not in parameters and not takes_any:
            continue
        if not isinstance(variant, Variant):
            variant = Variant(variant)
        start = {**base, **variant.base}
        before, _ = _call(func, start, answer)
        after, said = _call(func, {**start, option: variant.value}, answer)
        if before == after and not any(option in text for text in said):
            found.append(f"{name}: {option}={variant.value!r} changes nothing, raises nothing and is not warned about")
    return found


def assert_option_effects(
    func: Callable[..., Any],
    base: Mapping[str, Any],
    variants: Mapping[str, Any],
    *,
    not_tested: Optional[Mapping[str, str]] = None,
    answer: Callable[[Any], Any] = lambda result: result,
) -> None:
    """Fail on any line of :func:`find_options_without_effect`."""
    found = find_options_without_effect(func, base, variants, not_tested=not_tested, answer=answer)
    if found:
        raise AssertionError(f"{len(found)} option(s) without effect or not covered:\n  " + "\n  ".join(found))
