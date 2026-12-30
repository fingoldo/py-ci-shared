"""The part of the pytest plugin that holds the gates of a repository to the rules of this package. It comes with the package: nobody has to ask for it.

A test module is a gate when it says so by what it does, not by a setting that can be forgotten: it registers a check with a ``SharedPass``, imports the entry function of a
gate, or stands in a folder ``test_meta``. For such modules a run

* gets one item more, which holds their files, and those beside them in ``test_meta``, to :data:`py_ci_shared.gate_rules.RULES`;
* has the four budgets of :mod:`py_ci_shared.meta_memory_budget`, with the usual limits unless the ``conftest.py`` of the repository makes the same fixture with its own;
* is watched for work that its gates do twice, see :mod:`py_ci_shared._repeated_work`.
"""

from __future__ import annotations

import contextlib
import os
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any, Optional

import pytest

from ._core.lockstep import SharedPass
from ._repeated_work import CallWatch, codes_of, watch_one_test

__all__ = ["OWN_LIMITS", "OwnGates", "RulesItem", "gate_modules"]

#: The markers with which one test gets a limit of its own.
OWN_LIMITS = {
    "memory_budget(mb)": "megabytes that this test may add",
    "parse_budget(n)": "how many files this test may parse outside the shared pass",
    "disk_budget(n)": "about how many files one line may ask the disk in this test",
}
_FOLDER = "test_meta"
_ENTRIES = ("assert_", "find_", "scan_")
_OWN_PROJECT = "py-ci-shared"
#: The names of the fixtures that the functions of :mod:`py_ci_shared.meta_memory_budget` make.
_BUDGETS = ("meta_memory_budget", "meta_parse_budget", "meta_disk_budget", "meta_remembered_checks")


def _is_gate(module: Any) -> bool:
    if _FOLDER in Path(getattr(module, "__file__", None) or "").parts:
        return True
    for value in list(vars(module).values()):
        if isinstance(value, SharedPass) or isinstance(getattr(value, "shared_pass", None), SharedPass):
            return True
        if str(getattr(value, "__module__", "")).startswith("py_ci_shared.") and getattr(value, "__name__", "").startswith(_ENTRIES):
            return True
    return False


def gate_modules(items: "Iterable[Any]") -> "list[Path]":
    """The files of the gates among the test modules of *items*, sorted."""
    modules = {id(module): module for module in (getattr(item, "module", None) for item in items) if module is not None}
    return sorted({Path(module.__file__) for module in modules.values() if getattr(module, "__file__", None) and _is_gate(module)})


def _is_this_package(root: Path) -> bool:
    """The tests of this package call gates over broken examples; its own gates have the same rules in ``tests/test_gate_rules.py``."""
    with contextlib.suppress(OSError):
        return f'name = "{_OWN_PROJECT}"' in (root / "pyproject.toml").read_text(encoding="utf-8")
    return False


class RulesItem(pytest.Item):
    """The rules for gates, over the files of this repository's own."""

    def __init__(self, *, files: "list[Path]", examples: "list[Path]", **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.files, self.examples = files, examples

    def runtest(self) -> None:
        from .gate_rules import assert_gate_rules, find_plugin_switched_off

        off = find_plugin_switched_off(self.path.parent)
        if off:
            raise AssertionError("the gates of this repository run somewhere without their rules:\n  " + "\n  ".join(one.render() for one in off))
        assert_gate_rules(self.files, examples=self.examples)

    def repr_failure(self, excinfo: Any, style: Any = None) -> Any:
        return str(excinfo.value) if isinstance(excinfo.value, AssertionError) else super().repr_failure(excinfo, style)

    def reportinfo(self) -> "tuple[Any, Optional[int], str]":
        return self.path, 0, "py-ci-shared rules for the gates of this repository"


class OwnGates:
    """What one pytest run knows about the gates of its repository."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._budgets: "dict[str, Any]" = {}
        self._files: "frozenset[Path]" = frozenset()
        self._watch = CallWatch()
        self._told: "set[Any]" = set()  # the functions of which a test has said already that they repeat their work

    def item(self, session: Any, items: "list[Any]") -> "Optional[RulesItem]":
        """The item that judges the gates among *items*; None when there are none."""
        files = [] if _is_this_package(self._root) else gate_modules(items)
        self._files = frozenset(files)
        if not files:
            return None
        beside = {path for file in files if _FOLDER in file.parts for path in file.parent.glob("*.py")}
        parent = _Rules.from_parent(session, path=self._root / "pyproject.toml")
        judged = beside | set(files)
        others = {path for folder in {file.parent for file in files} for path in folder.glob("test_*.py")} - judged  # a run of one module has to see the example in another
        found: RulesItem = RulesItem.from_parent(parent, name="gate_rules", files=sorted(judged), examples=sorted(others))
        if not session.config.option.collectonly:
            self._watch.start(self._codes(judged))
        return found

    def _codes(self, files: "set[Path]") -> "Iterator[Any]":
        wanted = {os.path.normcase(file) for file in files}
        for module in list(sys.modules.values()):
            if os.path.normcase(getattr(module, "__file__", None) or "") in wanted:
                yield from codes_of(module)

    def close(self) -> None:
        self._watch.stop()

    def holds(self, item: Any) -> bool:
        """Whether *item* is a test of a gate."""
        return getattr(item, "path", None) in self._files and hasattr(item, "fixturenames")

    def budgets(self, item: Any) -> "Iterator[Any]":
        """The budgets for the test *item* that its repository does not set itself."""
        from . import meta_memory_budget as usual

        if not self._budgets:
            self._budgets = {
                "meta_memory_budget": usual.MemoryBudget(limit_mb=256, shared_pass_limit_mb=1024),
                "meta_parse_budget": usual.ParseBudget(limit=25),
                "meta_disk_budget": usual.DiskBudget(self._root),
                "meta_remembered_checks": usual.RememberedChecks(),
            }
        for name in _BUDGETS:
            if name not in item.fixturenames:
                yield self._budgets[name].around(item)
        if self._watch.active:
            yield watch_one_test(self._watch, item, self._told)


class _Rules(pytest.File):
    """The parent of :class:`RulesItem`."""

    def collect(self) -> "list[Any]":
        return []
