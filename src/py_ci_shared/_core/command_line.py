"""What a command says about arguments that it cannot use: one line on stderr and exit code 2, as argparse does.

For the commands that take a list of file names and read an option or two themselves. An option they did not know passed for a file name that is not there:
``bandit_warn --srcpath src`` found no ``--src-path``, skipped the scan and exited 0, and pre-commit does not show what a hook that exits 0 prints.
"""

from __future__ import annotations

import os
from collections.abc import Sequence

from .console import write_text

__all__ = ["usage_error", "wrong_options"]


def wrong_options(args: Sequence[str], *known: str) -> str:
    """What is wrong with the options among *args*, or an empty string. *known* are the options that take a value, as ``NAME VALUE`` or ``NAME=VALUE``.

    An entry that starts with ``-`` and names a file that is there is a file name, and ``--`` alone only separates the two.
    """
    unknown = []
    rest = iter(args)
    for arg in rest:
        name = arg.partition("=")[0]
        if arg in known:
            if next(rest, None) is None:
                return f"{arg} needs a value"
        elif arg.startswith("-") and arg != "--" and name not in known and not os.path.exists(arg):
            unknown.append(arg)
    return f"unknown option {' '.join(unknown)}" if unknown else ""


def usage_error(tool: str, message: str) -> int:
    """Print *message* on stderr as the usage error of *tool*; returns 2, the exit code of a command line that cannot be run."""
    write_text(f"{tool}: error: {message}\n", err=True)
    return 2
