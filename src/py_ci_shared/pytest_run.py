"""Run pytest the way a developer machine needs it: unbuffered, ``-s``, ``--durations``, no coverage, the whole output in a file.

Each default has a failure behind it:

* ``PYTHONUNBUFFERED=1`` and ``-s``: without ``-s`` pytest captures stdout and prints the tracebacks only when the session ends, so a run killed by a timeout leaves nothing to read.
* ``--durations=200``: the slow tests are the first thing to look at in a long run; the default prints ten.
* the output goes to a file, never to a pipe: ``| tail`` and ``| grep`` hold every line until the process exits, so the file of a live run stays empty. Read the file after the run.
* no ``-q``: it buffers the progress lines until the end.
* ``--no-cov`` (when ``pytest-cov`` is installed): on Windows the coverage teardown can die with ``PermissionError`` on a locked ``.coverage`` file after the tests passed, which ``-x``
  then turns into a failed run.
* No ``-n`` of its own: the worker count is chosen by the ``py_ci_shared`` pytest plugin from free RAM (``_pytest_workers``), so the wrapper does not force serial. Pass ``-n 0`` to run serially, or ``-n N`` to set the count.
* ``-p no:cacheprovider``: no ``.pytest_cache`` writes into a checkout that other runs read.

Usage::

    py-ci-shared tool pytest_run OUTFILE <test files> -k name
    python -m py_ci_shared.pytest_run OUTFILE <one test file>

The file gets pytest's output and a last line ``exit=<code>``; the command prints the exit code, the pytest summary line and the file's path once the run is over. A pytest option of
your own (``-n 3``, ``--durations=20``, ``-x``) replaces the matching default. ``-q`` / ``--quiet`` is refused, and so is a first argument that can only be a
test, an option or a directory: with OUTFILE left out, the run used to write its output over the test file it was given.
"""

from __future__ import annotations
from ._core.console import write_text

import importlib.util
import os
import logging
import re
import subprocess
import sys
from pathlib import Path
from collections.abc import Callable, Sequence
from typing import Optional, Union

logger = logging.getLogger(__name__)

__all__ = ["DEFAULT_DURATIONS", "build_command", "main", "run_pytest", "summary_line"]

DEFAULT_DURATIONS = 200
_QUIET = ("-q", "-qq", "-qqq", "--quiet")
_SUMMARY = re.compile(r"^=+ .*\b(passed|failed|error|errors|skipped|xfailed|xpassed|deselected)\b.* =+$")


def build_command(
    args: Sequence[str],
    *,
    durations: int = DEFAULT_DURATIONS,
    python: Optional[str] = None,
    installed: Callable[[str], bool] = lambda module: importlib.util.find_spec(module) is not None,
) -> list[str]:
    """The pytest command line: *args* (paths and the caller's own options) after the mandatory defaults.

    ``--no-cov`` is added only when ``pytest_cov`` is importable (*installed*), since pytest rejects an option whose plugin is missing; a caller's own ``--cov`` /
    ``--durations`` wins. Raises ``ValueError`` for ``-q`` / ``--quiet``.
    """
    given = list(args)
    if any(a in _QUIET or re.fullmatch(r"-q+", a) for a in given):
        raise ValueError("-q / --quiet buffers pytest's progress until the end of the run; leave it out")
    command = [python or sys.executable, "-m", "pytest", *given, "-s"]
    if not any(a.startswith("--durations") for a in given):
        command.append(f"--durations={int(durations)}")
    if installed("pytest_cov") and "--no-cov" not in given and not any(a.startswith("--cov") for a in given):
        command.append("--no-cov")
    if "no:cacheprovider" not in " ".join(given):
        command.extend(["-p", "no:cacheprovider"])
    return command


def _no_output_file(name: str) -> str:
    """What *name* is instead of the file that a run writes, or an empty string."""
    if name.startswith("-"):
        return "an option"
    if "::" in name or Path(name).suffix in (".py", ".pyi"):
        return "a test"
    return "a directory" if Path(name).is_dir() else ""


def summary_line(out_file: Union[str, Path]) -> str:
    """pytest's last summary line (``== 3 passed, 1 skipped in 2.1s ==``) of the finished run in *out_file*, or an empty string."""
    try:
        lines = Path(out_file).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        logger.warning("pytest_run output %s is unreadable (%s): no summary line", out_file, type(exc).__name__)
        return ""
    for line in reversed(lines):
        if _SUMMARY.match(line.strip()):
            return line.strip()
    return ""


def run_pytest(
    out_file: Union[str, Path],
    args: Sequence[str],
    *,
    durations: int = DEFAULT_DURATIONS,
    cwd: Optional[Union[str, Path]] = None,
    env: Optional[dict] = None,
) -> int:
    """Run pytest on *args* with the mandatory flags, all of its output in *out_file*, and return its exit code (also written as the file's last line,
    ``exit=<code>``).

    Raises ``ValueError`` for an *out_file* that is an option, a test or a directory, and for ``-q``.
    """
    kind = _no_output_file(str(out_file))
    if kind:
        raise ValueError(f"the first argument is the file that gets the output, and {out_file} is {kind}")
    command = build_command(args, durations=durations)
    child_env = dict(os.environ if env is None else env)
    child_env["PYTHONUNBUFFERED"] = "1"
    path = Path(out_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        code = subprocess.run(
            command, stdout=handle, stderr=subprocess.STDOUT, env=child_env, cwd=None if cwd is None else str(cwd), check=False
        ).returncode  # nosec B603 - the interpreter running this
        handle.write(f"\nexit={code}\n")
    return code


def main(argv: Optional[Sequence[str]] = None) -> int:
    """``pytest_run OUTFILE [pytest args...]``: exit code 0 when the tests passed, pytest's code otherwise, 2 for a usage error."""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help"):
        write_text((__doc__ or "").split("Usage::")[-1].split("The file gets")[0].strip() + "\n")
        return 0 if args else 2
    out_file, pytest_args = args[0], args[1:]
    try:
        code = run_pytest(out_file, pytest_args)
    except ValueError as exc:
        write_text(err=True, text=f"pytest_run: {exc}\n")
        return 2
    write_text(f"exit={code}\n{summary_line(out_file)}\noutput: {out_file}\n")
    return code


if __name__ == "__main__":
    from ._core.console import safe_stdio

    safe_stdio()
    raise SystemExit(main())
