"""Facts a check collects from every file and looks at only once, at the end, kept as compressed bytes.

A check of a shared pass holds what it noted about each of thousands of files until the walk is over, beside a hundred other checks. As objects, the sets and
tuples of a few names per function cost several times the text they hold; packed they cost a fraction of it.
"""

from __future__ import annotations

import pickle  # nosec B403 -- only bytes this process packed itself are unpacked
import zlib
from collections.abc import Iterator, Mapping
from typing import Any, Generic, TypeVar

T = TypeVar("T")

__all__ = ["PackedFacts", "pack", "unpack"]


def pack(value: Any) -> bytes:
    """*value* as compressed bytes."""
    return zlib.compress(pickle.dumps(value, pickle.HIGHEST_PROTOCOL), 1)


def unpack(data: bytes) -> Any:
    """What :func:`pack` was given, as a new object."""
    return pickle.loads(zlib.decompress(data))  # nosec B301  # deserialize-ok: bytes this process packed itself


class PackedFacts(Mapping[str, T], Generic[T]):
    """``{name: facts}`` with every value packed; reading one makes a new object, so walk ``values()`` once instead of keeping them."""

    def __init__(self) -> None:
        self._packed: "dict[str, bytes]" = {}

    def add(self, name: str, packed: bytes) -> None:
        """Keep what :func:`pack` made of the facts of *name*, unless the name has some already."""
        self._packed.setdefault(name, packed)

    def __getitem__(self, name: str) -> T:
        return unpack(self._packed[name])  # type: ignore[no-any-return]

    def __contains__(self, name: object) -> bool:
        return name in self._packed

    def __iter__(self) -> Iterator[str]:
        return iter(self._packed)

    def __len__(self) -> int:
        return len(self._packed)
