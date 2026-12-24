"""Everything a document is given stands in it, and everything it asks for is given.

A payload is built in one place and printed in another. A fact that is added to the payload and not to the document is missing on
paper, and nobody sees that something is missing. The other way round the document asks for a key nobody fills and prints nothing.

:func:`payload_parity` renders the payload once for each of its values, with that value changed: a text and a number by another
one, a boolean flipped, a list and a mapping emptied. What can change without the document changing is not in the document. The keys
the renderer asked for and did not find are collected as well.

Use a payload that the real route has built, in which every part is filled: one written for the test hides what the route leaves
out. Two rows of one list are judged together, so a row whose state hides a value does not count when another row shows it.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any, NamedTuple, Optional

__all__ = ["PayloadParity", "assert_payload_is_read", "payload_parity"]

_INDEX = re.compile(r"\[\d+\]")


class PayloadParity(NamedTuple):
    """Paths whose value the document does not depend on, and paths it asked for in vain; ``[]`` stands for any row."""

    unread: list[str]
    missing: list[str]


class _Asked(dict):  # type: ignore[type-arg]
    """A mapping that notes the keys that were asked for and are not there."""

    def __init__(self, values: Mapping[Any, Any], path: str, missing: dict[str, None]) -> None:
        super().__init__(values)
        self._path, self._missing = path, missing

    def _note(self, key: Any) -> None:
        if key not in self:
            self._missing[_joined(self._path, key)] = None

    def get(self, key: Any, default: Any = None) -> Any:
        self._note(key)
        return super().get(key, default)

    def __missing__(self, key: Any) -> Any:
        self._note(key)
        raise KeyError(key)


def _joined(path: str, key: Any) -> str:
    return f"{path}.{key}" if path else str(key)


def _watched(value: Any, path: str, missing: dict[str, None]) -> Any:
    if isinstance(value, Mapping):
        return _Asked({k: _watched(v, _joined(path, k), missing) for k, v in value.items()}, path, missing)
    if isinstance(value, list):
        return [_watched(v, f"{path}[]", missing) for v in value]
    return value


def _changed(value: Any) -> Any:
    if isinstance(value, bool):
        return not value
    if isinstance(value, (int, float)):
        return value * 3 + 7
    if isinstance(value, str):
        return f"{value} zqx"
    return type(value)() if isinstance(value, (list, dict)) else "zqx"


def _places(value: Any, path: tuple[Any, ...] = ()) -> Iterator[tuple[Any, ...]]:
    if path:
        yield path
    if isinstance(value, Mapping):
        for key, inner in value.items():
            yield from _places(inner, (*path, key))
    elif isinstance(value, list):
        for i, inner in enumerate(value):
            yield from _places(inner, (*path, i))


def _name(path: Sequence[Any]) -> str:
    return "".join("[]" if isinstance(step, int) else f".{step}" for step in path).lstrip(".")


def _differs(render: Callable[[Any], Any], payload: Any, path: tuple[Any, ...], before: Any) -> bool:
    changed = copy.deepcopy(payload)
    at = changed
    for step in path[:-1]:
        at = at[step]
    at[path[-1]] = _changed(at[path[-1]])
    try:
        return bool(render(changed) != before)
    except Exception:  # best-effort: a renderer that stumbles over the value has read it, which is the answer
        return True


def payload_parity(render: Callable[[Any], Any], payloads: Sequence[Any]) -> PayloadParity:
    """What *render* leaves out of the *payloads*, and what it asks for in vain in all of them."""
    seen: dict[str, bool] = {}
    asked: list[dict[str, None]] = []
    for payload in payloads:
        before = render(copy.deepcopy(payload))
        missing: dict[str, None] = {}
        render(_watched(payload, "", missing))
        asked.append(missing)
        for path in _places(payload):
            name = _name(path)
            if not seen.get(name):
                seen[name] = _differs(render, payload, path, before)
    unread = [name for name, is_read in seen.items() if not is_read]
    # A part that is left out as a whole is one finding, not one for each of its values.
    tops = [name for name in unread if not any(name != other and re.match(re.escape(other) + r"(?:\.|\[)", name) for other in unread)]
    in_vain = [name for name in (asked[0] if asked else ()) if all(name in one for one in asked) and name not in seen]
    return PayloadParity(sorted(tops), sorted(in_vain))


def assert_payload_is_read(
    render: Callable[[Any], Any],
    payloads: Sequence[Any],
    *,
    not_shown: Optional[Mapping[str, str]] = None,
    optional: Optional[Mapping[str, str]] = None,
) -> None:
    """Fail on a value the document leaves out, unless *not_shown* has a reason for its path, and on a key nobody fills, unless
    *optional* has one. A reason whose path is no finding any more fails too.
    """
    if not payloads or not any(payloads):
        raise AssertionError("there is no filled payload, so nothing was compared")
    found = payload_parity(render, payloads)
    problems: list[str] = []
    for paths, reasons, what in (
        (found.unread, not_shown or {}, "is not in the document"),
        (found.missing, optional or {}, "is asked for, and nobody fills it"),
    ):
        accepted = {_INDEX.sub("[]", path) for path, reason in reasons.items() if reason.strip()}
        problems.extend(f"{path} {what}" for path in paths if path not in accepted)
        problems.extend(f"{path} is declined and need not be: take the line out" for path in sorted(accepted - set(paths)))
    if problems:
        raise AssertionError(f"the document and its payload disagree ({len(problems)}):\n  " + "\n  ".join(problems[:80]))
