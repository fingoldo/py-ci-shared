"""With no optional dependency installed, every module of a package either imports, or says which extra installs what it lacks.

A test run with every extra installed never sees this install, and a guard such as ``except ImportError: pd = None`` turns a missing package into
``AttributeError: 'NoneType' object has no attribute 'DataFrame'``.

The package is imported in a child process where the hidden names are ``None`` in ``sys.modules``. Accepted: the import succeeds, or raises an
ImportError whose message contains the marker (by default ``<package>[``, as in ``pip install "pkg[extra]"``).

Usage in a consumer's meta test::

    from py_ci_shared.core_only_import import assert_core_only_import

    def test_core_only_import():
        assert_core_only_import("src", "mypackage", hidden=["pandas", "polars"])
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Optional, Union

__all__ = ["assert_core_only_import", "find_core_only_import_failures"]

_SCRIPT = """
import importlib, json, pkgutil, sys
source, name, hidden, marker = json.loads(sys.argv[1])
sys.path.insert(0, source)
for module in hidden:
    sys.modules[module] = None
bad, seen = {}, 0

def load(target):
    global seen
    seen += 1
    try:
        module = importlib.import_module(target)
    except ImportError as exc:
        if marker not in str(exc):
            bad[target] = f"ImportError that names no extra: {exc}"
        return
    except Exception as exc:
        bad[target] = f"{type(exc).__name__}: {exc}"
        return
    for found in pkgutil.iter_modules(getattr(module, "__path__", []), target + "."):
        if found.name.rsplit(".", 1)[-1] != "__main__":
            load(found.name)

load(name)
print("RESULT" + json.dumps([seen, bad]))
"""


def find_core_only_import_failures(
    source: Union[str, Path], package: str, *, hidden: Iterable[str], marker: Optional[str] = None, min_modules: int = 1, timeout: float = 240.0
) -> dict[str, str]:
    """``{module: what went wrong}`` for *package* found under *source*, with the modules in *hidden* made unimportable.

    Raises ``RuntimeError`` when the child process fails or imports fewer than *min_modules* modules: a check that saw nothing must not pass."""
    arguments = json.dumps([str(Path(source).resolve()), package, sorted(set(hidden)), marker or f"{package}["])
    result = subprocess.run(
        [sys.executable, "-c", _SCRIPT, arguments], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False
    )
    if result.returncode != 0 or "RESULT" not in result.stdout:
        raise RuntimeError(f"core_only_import: the child process failed ({result.returncode}): {result.stderr[-3000:]}")
    seen, bad = json.loads(result.stdout.rpartition("RESULT")[2])
    if seen < min_modules:
        raise RuntimeError(f"core_only_import: saw {seen} module(s) of {package}, below the floor of {min_modules}")
    return dict(bad)


def assert_core_only_import(source: Union[str, Path], package: str, *, hidden: Iterable[str], marker: Optional[str] = None, min_modules: int = 1) -> None:
    """Fail on every module :func:`find_core_only_import_failures` reports."""
    bad = find_core_only_import_failures(source, package, hidden=hidden, marker=marker, min_modules=min_modules)
    if bad:
        raise AssertionError(f"{len(bad)} module(s) break without the extras:\n  " + "\n  ".join(f"{k}: {v}" for k, v in sorted(bad.items())))
