"""A Flutter repository runs every gate of this package that fits it, or says why not.

``adoption_matrix`` lists what a repository runs. What it leaves out stands nowhere, and a new gate for Dart code or ``.arb`` files is then used by the
one repository it was written for. ``registry.toml`` says of a module that was tried on a Flutter tree ``applies_to = ["flutter"]``, and with ``subject`` which file it
is about: a module is asked for only when such a file is there.

A module counts as run when a tracked file names it (``tool/``, ``.githooks/``, a workflow). Everything else is *declined* with a reason. A declined module that
is run after all, or that does not exist, fails too.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Optional, Union

from ._core import iter_files
from .adoption_matrix import find_module_usage
from .registry import GATES, GateSpec

__all__ = ["assert_flutter_gates_are_run_or_declined", "fitting_gates", "gates_neither_run_nor_declined"]


def fitting_gates(repo_root: Union[str, Path], gates: Iterable[GateSpec] = GATES) -> list[GateSpec]:
    """The modules for Flutter repositories whose subject is there."""
    root = Path(repo_root)
    return [gate for gate in gates if "flutter" in gate.applies_to and (not gate.subject or iter_files(root, gate.subject))]


def gates_neither_run_nor_declined(repo_root: Union[str, Path], declined: Mapping[str, str], gates: Iterable[GateSpec] = GATES) -> list[str]:
    """One line for each fitting module that is not run and has no reason in *declined*, and for each reason that has no use."""
    specs = list(gates)
    used = set(find_module_usage(repo_root)[0])
    fitting = {gate.name: gate for gate in fitting_gates(repo_root, specs)}
    problems = [
        f"{name} is neither run nor declined: {gate.summary}" for name, gate in fitting.items() if name not in used and not declined.get(name, "").strip()
    ]
    for name in declined:
        if name not in {gate.name for gate in specs}:
            problems.append(f"{name} is declined and is no module of this package")
        elif name in used:
            problems.append(f"{name} is declined and is run")
    return problems


def assert_flutter_gates_are_run_or_declined(repo_root: Union[str, Path], declined: Optional[Mapping[str, str]] = None) -> None:
    """Fail on a gate for Flutter repositories that this one neither runs nor declines, and on a folder without ``pubspec.yaml``."""
    if not (Path(repo_root) / "pubspec.yaml").is_file():
        raise AssertionError(f"{repo_root} has no pubspec.yaml: no Flutter repository, nothing was compared")
    if problems := gates_neither_run_nor_declined(repo_root, declined or {}):
        raise AssertionError(f"gates of py-ci-shared for a Flutter repository ({len(problems)}):\n  " + "\n  ".join(problems))
