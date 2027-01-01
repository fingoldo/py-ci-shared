"""Case-exact path existence: ``Path.exists()`` is case-INSENSITIVE on Windows and macOS, so a link, comment path or entry
point spelled ``REAL.md`` for a file named ``real.md`` is green on the owner's machine and dead on the Linux runner.
And what ``pathlib`` does not say about a folder: whether it is really another one."""

from __future__ import annotations

import logging
import os
import pathlib
import stat
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional, Union

if TYPE_CHECKING:
    from .folders import Listing

__all__ = ["exists_exact_case", "is_junction", "os_functions", "replace_function"]

logger = logging.getLogger(__name__)


def exists_exact_case(path: Union[str, "os.PathLike[str]"], root: Optional[Union[str, "os.PathLike[str]"]] = None, *, there: "Optional[Listing]" = None) -> bool:
    """True when *path* exists AND every component below *root* is spelled exactly as the directory listing spells it.

    *root* (default: *path*'s parent, i.e. only the last component is compared) is taken as given and not compared, so a
    checkout whose own directory name differs in case from how the caller spelled it does not matter.

    A gate that asks about many paths hands over one *there* for all of them: without it each question lists every folder on the way again."""
    target = Path(path)
    if not (target.exists() if there is None else there.kind(os.fspath(target))):
        return False
    stop = Path(root) if root is not None else target.parent
    try:
        parts = target.relative_to(stop).parts
    except ValueError:
        parts = (target.name,)
        stop = target.parent
    current = stop
    for part in parts:
        if part in (".", ""):
            continue
        if part == "..":
            current = current / part
            continue
        try:
            names = os.listdir(current if str(current) else ".") if there is None else there.names(os.fspath(current))
        except OSError:  # best-effort: an unlistable dir only skips a case-spelling refinement, exists() already said yes
            return True  # cannot list (permissions): exists() already said yes, do not invent a finding
        if there is not None and not names:
            return True  # as above: the folder of a path that exists is not empty
        if part not in names:
            return False
        current = current / part
    return True


def os_functions(names: "Iterable[str]") -> "list[tuple[Any, str]]":
    """Where Python looks up these functions of ``os``: there, and before Python 3.11 also in a class of ``pathlib`` that took them when it was imported,
    so that ``Path.stat`` and ``Path.is_file`` do not see a function put into ``os`` later."""
    accessor = getattr(pathlib, "_NormalAccessor", None)
    return [(owner, name) for name in names for owner in (os, accessor) if owner is not None and hasattr(owner, name)]


def replace_function(owner: Any, name: str, function: "Callable[..., Any]") -> None:
    """Put *function* at a place that :func:`os_functions` named, or put the old one back; a class would hand a plain function its instance."""
    setattr(owner, name, staticmethod(function) if isinstance(owner, type) else function)


def is_junction(path: str) -> bool:
    """A Windows junction, a folder that is really another one. It is no symbolic link to Python, and a walk goes through it, also when it leads back to a
    folder above it. Only a mount point counts: a placeholder of OneDrive is a reparse point too, and an ordinary folder."""
    try:
        tag = getattr(os.lstat(path), "st_reparse_tag", 0)
    except OSError as exc:
        logger.debug("could not look at %s: %s", path, type(exc).__name__)
        return False
    return bool(tag) and tag == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)


def display_root(root: "Union[str, os.PathLike[str]]") -> str:
    """The name of a checkout as a message shows it: the folder name, never the machine's absolute path (49-T10)."""
    name = Path(root).name
    return name or "the repository"
