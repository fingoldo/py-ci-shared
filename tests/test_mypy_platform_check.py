"""The release and the pre-push hooks type-check ``src/py_ci_shared`` for Linux and macOS as well as the host.

v1.23.19 was tagged with a red self-ci: ``ctypes.WinDLL`` in host_load is absent from the non-Windows ctypes stubs, and a Windows host's plain
``mypy src/py_ci_shared`` never sees that branch. mypy takes ``--platform`` from any host, so the release script (``release_local.py``) and
the pre-push hooks run it for each platform self-ci runs on.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / ".github" / "scripts" / "release_local.py"

UNGUARDED = "import ctypes\n\n\ndef load() -> object:\n    return ctypes.WinDLL('kernel32')\n"
GUARDED = "import ctypes\nimport sys\n\n\ndef load() -> object:\n    if sys.platform == 'win32':\n        return ctypes.WinDLL('kernel32')\n    return None\n"


def _load():
    spec = importlib.util.spec_from_file_location("release_local_platform_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("release_local_platform_test", module)
    spec.loader.exec_module(module)
    return module


rl = _load()


def _mypy(tmp_path: Path, source: str, step) -> subprocess.CompletedProcess:
    """Run a platform step's own argv (mypy, the platform flag, the cache dir) over a one-module fixture instead of ``src/py_ci_shared``."""
    pytest.importorskip("mypy")
    tmp_path.mkdir(parents=True, exist_ok=True)
    module = tmp_path / "fixture_mod.py"
    module.write_text(source, encoding="utf-8")
    argv = [str(module) if a == "src/py_ci_shared" else a for a in step.argv]
    argv = [f"--cache-dir={tmp_path / 'cache'}" if a.startswith("--cache-dir=") else a for a in argv]
    return subprocess.run([sys.executable, *argv[1:]], capture_output=True, encoding="utf-8", cwd=tmp_path, check=False)


def _step(platform: str):
    steps = [s for s in rl.mypy_platform_steps(sys.executable) if f"--platform {platform}" in s.name]
    assert len(steps) == 1
    return steps[0]


def test_the_platform_steps_cover_linux_and_darwin_with_separate_caches() -> None:
    steps = rl.mypy_platform_steps("python")
    assert [s.argv[s.argv.index("--platform") + 1] for s in steps] == ["linux", "darwin"] == list(rl.MYPY_PLATFORMS)
    assert len({a for s in steps for a in s.argv if a.startswith("--cache-dir=")}) == 2, "one mypy cache per platform: they differ in options"
    assert all(s.argv[:4] == ("python", "-m", "mypy", "src/py_ci_shared") for s in steps)


def test_the_release_runs_the_platform_steps_next_to_the_mypy_self_check() -> None:
    steps = rl.check_steps("1.23.20", pythons=rl.PYTHONS, venv_root=Path("v"), workers=4)
    names = [s.name for s in steps]
    plain = next(i for i, n in enumerate(names) if n.startswith("mypy src/py_ci_shared (self-ci MyPy self-check)"))
    assert [n.split(" (")[0] for n in names[plain + 1 : plain + 3]] == [f"mypy src/py_ci_shared --platform {p}" for p in rl.MYPY_PLATFORMS]


def test_the_pre_push_hooks_run_exactly_the_release_steps_commands() -> None:
    """A hook that drifts from the release step (another platform, no cache dir) would let one pass where the other fails."""
    config = (REPO / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    for step in rl.mypy_platform_steps("python"):
        platform = step.argv[step.argv.index("--platform") + 1]
        entry = re.search(rf"id: mypy-platform-{platform}\n(?:.*\n)*?\s+entry: (.+)\n", config)
        assert entry is not None, platform
        assert entry.group(1).endswith(" ".join(step.argv[1:])), (platform, entry.group(1))
        assert "[pre-push]" in config.split(f"id: mypy-platform-{platform}")[1].split("- id:")[0]


def test_an_unguarded_windows_only_name_fails_the_linux_and_darwin_runs(tmp_path: Path) -> None:
    for platform in rl.MYPY_PLATFORMS:
        result = _mypy(tmp_path / platform, UNGUARDED, _step(platform))
        assert result.returncode == 1 and "WinDLL" in result.stdout, (platform, result.stdout, result.stderr)


def test_a_win32_guarded_use_passes_the_linux_and_darwin_runs(tmp_path: Path) -> None:
    for platform in rl.MYPY_PLATFORMS:
        result = _mypy(tmp_path / platform, GUARDED, _step(platform))
        assert result.returncode == 0, (platform, result.stdout, result.stderr)


_WINDOWS_ONLY_MODULES = frozenset({"msvcrt", "winreg", "_winapi", "_winreg", "ctypes.wintypes", "winsound"})


def test_no_module_imports_a_windows_only_module_at_its_top_level() -> None:
    """Collecting tests (and importing the package) on Linux or macOS must not fail on a Windows-only module: those imports sit inside a function or a guarded branch."""
    import ast

    offenders = []
    for root in (REPO / "src", REPO / "tests"):
        for path in sorted(root.rglob("*.py")):
            if "canary" in path.parts:
                continue
            for node in ast.parse(path.read_text(encoding="utf-8")).body:
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
                if any(n in _WINDOWS_ONLY_MODULES or n.split(".")[0] in _WINDOWS_ONLY_MODULES for n in names):
                    offenders.append(f"{path.relative_to(REPO)}:{node.lineno}")
    assert offenders == []
