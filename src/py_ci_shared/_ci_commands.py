"""What a command line of a CI job starts: a Python module, a script, inline code or pytest, behind any wrapper and any runner.

``timeout -s KILL 600 python -um mypkg.nightly``, ``coverage run -pm mypkg.nightly`` and ``python -m cProfile -o out.prof -m mypkg.nightly`` all start
``mypkg.nightly``. The functions take arguments that the shell has already expanded (:mod:`py_ci_shared._shell_words`) and read no file.

Not known: runners outside the tables below (``xargs``, ``parallel``, a profiler of its own), which start nothing here.
"""

from __future__ import annotations

import re
from collections.abc import Container, Sequence
from dataclasses import dataclass
from typing import NamedTuple, Optional

from ._shell_words import is_known, shown


@dataclass(frozen=True)
class Start:
    """One start of Python code. *target* is the dotted module, the path of the script or the code itself, and "" for pytest."""

    kind: str  # "module", "script", "code", "pytest", or "import" for a console script, whose module is imported and not run
    target: str
    args: tuple[str, ...] = ()


@dataclass(frozen=True)
class ShellCall:
    """A script that another shell runs: its *text*, or the *path* of the file that holds it. ``source`` and ``eval`` run it in the same shell."""

    text: Optional[str]
    path: str = ""
    args: tuple[str, ...] = ()
    same_shell: bool = False


@dataclass(frozen=True)
class UvCall:
    """``uv [options] sub [options] rest``, the options of both places together."""

    sub: str
    options: tuple[tuple[str, str], ...]
    rest: tuple[str, ...]

    def has(self, *names: str) -> bool:
        return any(name in names for name, _ in self.options)

    def values(self, *names: str) -> list[str]:
        return [value for name, value in self.options if name in names and value]


class _Wrapper(NamedTuple):
    valued: frozenset[str]  # its options with a value
    own: int = 0  # its arguments in front of the command


def _names(text: str) -> frozenset[str]:
    return frozenset(text.split())


_WRAPPERS: dict[str, _Wrapper] = {
    "arch": _Wrapper(frozenset()),
    "caffeinate": _Wrapper(_names("-t -w")),
    "chrt": _Wrapper(_names("-T -P -D --sched-runtime --sched-period --sched-deadline"), 1),
    "command": _Wrapper(frozenset()),
    "env": _Wrapper(_names("-u -C --unset --chdir")),
    "exec": _Wrapper(_names("-a")),
    "ionice": _Wrapper(_names("-c -n -p --class --classdata --pid")),
    "nice": _Wrapper(_names("-n --adjustment")),
    "nohup": _Wrapper(frozenset()),
    "setsid": _Wrapper(frozenset()),
    "stdbuf": _Wrapper(_names("-i -o -e --input --output --error")),
    "sudo": _Wrapper(_names("-u -g -h -p -C -D -R -T -U -r -t --user --group --host --prompt --close-from --chdir --chroot --command-timeout --other-user")),
    "taskset": _Wrapper(frozenset(), 1),
    "time": _Wrapper(_names("-f -o --format --output")),
    "timeout": _Wrapper(_names("-s -k --signal --kill-after"), 1),
    "unbuffer": _Wrapper(frozenset()),
    "xvfb-run": _Wrapper(_names("-n -s -e -f -p -w --server-num --server-args --error-file --auth-file --xauth-protocol --wait")),
}
#: Programs whose ``run`` starts the command behind it in an environment of theirs.
_ENVIRONMENT_RUNNERS = _names("poetry pdm hatch pipenv rye pixi conda mamba micromamba")
_ENVIRONMENT_VALUED = _names("-n -p -e --name --prefix --cwd --environment --env")

#: Modules that run another module or script: their options with a value. ``-m`` is a flag of theirs: the first argument is then a module.
_RUNNERS: dict[str, frozenset[str]] = {
    "coverage": _names("--rcfile --source --source-pkgs --include --omit --data-file --context --concurrency --debug --save-signal"),
    "cProfile": _names("-o -s --outfile --sort"),
    "pdb": _names("-c --command"),
    "profile": _names("-o -s --outfile --sort"),
    "runpy": frozenset(),
    "trace": _names("-f -C --file --coverdir --ignore-module --ignore-dir"),
}
_PYTEST_ONLY_TELLS = _names("--version -V --help -h")

_UV_GLOBAL_VALUED = _names("--cache-dir --color --allow-insecure-host --directory --project --config-file")
_UV_VALUED = _UV_GLOBAL_VALUED | _names(
    "--extra --no-extra --group --no-group --only-group --no-editable-package --env-file -w --with --with-editable --with-requirements --package"
    " --python-platform --index --default-index -i --index-url --extra-index-url -f --find-links --index-strategy --keyring-provider -P --upgrade-package"
    " --upgrade-group --resolution --prerelease --prerelease-package --fork-strategy --exclude-newer --exclude-newer-package --no-sources-package"
    " --reinstall-package --link-mode -C --config-setting --config-settings-package --no-build-isolation-package --no-build-package --no-binary-package"
    " --refresh-package -p --python --output-format --no-install-package"
)
#: ``-s``/``--script`` of ``uv run`` is a flag, that of ``uv sync`` and ``uv export`` names a file.
_UV_SCRIPT_FILE = _names("sync export lock tree add remove")


def program(word: str) -> str:
    """The name of the program that *word* starts: no folder, no ``.exe``, lower case."""
    return re.split(r"[\\/]", word)[-1].lower().removesuffix(".exe")


def is_python(word: str) -> bool:
    """*word* starts a Python interpreter; a path known only at run time does when it is called so (``"$PYTHON"``)."""
    if not is_known(program(word)):
        return "python" in shown(program(word)).lower()
    return bool(re.fullmatch(r"python(w|3(\.\d+)?t?)?|py|pypy(3(\.\d+)?)?", program(word)))


def leading_options(args: Sequence[str], valued: Container[str]) -> "tuple[list[tuple[str, str]], list[str]]":
    """``(option, value)`` pairs in front of the first other argument, and what follows them. ``--name=value`` and ``-pvalue`` are split."""
    options: list[tuple[str, str]] = []
    rest = list(args)
    while rest and rest[0].startswith("-") and rest[0] != "-":
        arg = rest.pop(0)
        if arg == "--":
            break
        if arg.startswith("--") and "=" in arg:
            name, _, value = arg.partition("=")
            options.append((name, value))
        elif arg in valued:
            options.append((arg, rest.pop(0) if rest else ""))
        elif not arg.startswith("--") and arg[:2] in valued:
            options.append((arg[:2], arg[2:]))
        else:
            options.append((arg, ""))
    return options, rest


def unwrapped(argv: Sequence[str]) -> "tuple[list[str], dict[str, str]]":
    """The command inside ``timeout 600``, ``sudo -u ci``, ``env A=1`` and the like, and the variables that ``env`` sets for it."""
    rest = list(argv)
    environment: dict[str, str] = {}
    while rest:
        name = program(rest[0])
        if rest[0] == "!":
            rest = rest[1:]
        elif name in _WRAPPERS:
            wrapper = _WRAPPERS[name]
            options, rest = leading_options(rest[1:], wrapper.valued)
            if name == "command" and any(option in ("-v", "-V") for option, _ in options):
                return [], environment  # it only asks where the program is
            while name in ("env", "sudo") and rest and re.match(r"[A-Za-z_]\w*=", rest[0]):
                variable, _, value = rest.pop(0).partition("=")
                environment[variable] = value
            rest = rest[wrapper.own :]
        elif name in _ENVIRONMENT_RUNNERS and rest[1:2] == ["run"]:
            rest = leading_options(rest[2:], _ENVIRONMENT_VALUED)[1]
        else:
            break
    return rest, environment


def python_start(args: Sequence[str], fed: str = "") -> Optional[Start]:
    """What ``python *args`` starts. *fed* is the text on its standard input. None when it starts nothing (``python --version``)."""
    rest = list(args)
    while rest and rest[0].startswith("-") and rest[0] != "-":
        arg = rest.pop(0)
        if arg.startswith("--") or re.match(r"-(\d|V:)", arg):  # py -3.11
            if arg == "--check-hash-based-pycs":
                rest = rest[1:]
            elif arg.startswith(("--help", "--version")):
                return None
            continue
        letter, value = _letter_with_value(arg)
        if letter in ("h", "?", "V"):
            return None
        if letter:
            value = value or (rest.pop(0) if rest else "")
        if letter in ("c", "m"):
            return _module_start(value, rest) if letter == "m" else Start("code", value, tuple(rest))
    if not rest or rest[0] == "-":
        return Start("code", fed, tuple(rest[1:])) if fed else None
    return Start("script", rest[0], tuple(rest[1:]))


def _letter_with_value(arg: str) -> "tuple[str, str]":
    """The first letter of ``-um`` that takes a value or ends the reading, and what is glued to it."""
    for at, letter in enumerate(arg[1:], 2):
        if letter in "cmWXQhV?":
            return letter, arg[at:]
    return "", ""


def _module_start(module: str, args: Sequence[str]) -> Optional[Start]:
    if module in ("pytest", "py.test"):
        return _pytest_start(args)
    if module == "coverage" and args[:1] != ["run"]:
        return None
    if module in _RUNNERS:
        return _runner_start(module, args[1:] if module == "coverage" else args)
    return Start("module", module, tuple(args)) if module else None


def _runner_start(runner: str, args: Sequence[str]) -> Optional[Start]:
    options, rest = leading_options(args, _RUNNERS[runner])
    is_module = runner == "runpy" or any(name == "--module" or re.fullmatch(r"-[a-zA-Z]*m", name) for name, _ in options)
    if not rest:
        return None
    return _module_start(rest[0], rest[1:]) if is_module else Start("script", rest[0], tuple(rest[1:]))


def _pytest_start(args: Sequence[str]) -> Optional[Start]:
    return None if any(arg in _PYTEST_ONLY_TELLS for arg in args) else Start("pytest", "", tuple(args))


def start_of(argv: Sequence[str], fed: str = "") -> Optional[Start]:
    """What the unwrapped command *argv* starts, None for a command that starts no Python code by itself (``pip``, ``git``)."""
    if not argv:
        return None
    name = program(argv[0])
    if name in ("pytest", "py.test"):
        return _pytest_start(argv[1:])
    if name in ("coverage", "coverage3"):
        return _module_start("coverage", argv[1:])
    if is_python(argv[0]):
        return python_start(argv[1:], fed)
    return Start("script", argv[0], tuple(argv[1:])) if name.endswith(".py") else None


def shell_call(argv: Sequence[str], fed: str = "") -> Optional[ShellCall]:
    """The script that the unwrapped command *argv* hands to a shell, None when it hands none."""
    name = program(argv[0]) if argv else ""
    if name == "eval":
        return ShellCall(" ".join(argv[1:]), same_shell=True)
    if name in ("source", "."):
        return ShellCall(None, argv[1], tuple(argv[2:]), same_shell=True) if len(argv) > 1 else None
    if name.endswith((".sh", ".bash")):
        return ShellCall(None, argv[0], tuple(argv[1:]))
    if name not in ("bash", "sh", "dash", "zsh", "ksh"):
        return None
    options, rest = _shell_options(argv[1:])
    if "c" in options:
        return ShellCall(rest[0], args=tuple(rest[2:])) if rest else None
    if "s" in options or not rest:
        return ShellCall(fed, args=tuple(rest)) if fed else None
    return ShellCall(None, rest[0], tuple(rest[1:]))


def _shell_options(args: Sequence[str]) -> "tuple[set[str], list[str]]":
    """The option letters of ``bash -euo pipefail -c`` and what follows the options."""
    letters: set[str] = set()
    rest = list(args)
    while rest and re.match(r"[-+][\w-]", rest[0]):
        arg = rest.pop(0)
        if arg.startswith("--"):
            rest = rest[1:] if arg in ("--rcfile", "--init-file") else rest
            continue
        letters.update(arg[1:])
        rest = rest[sum(letter in "oO" for letter in arg[1:]) :]  # -o pipefail
    return letters, rest


def uv_call(argv: Sequence[str]) -> Optional[UvCall]:
    """The parts of a ``uv`` command line; ``uv pip install`` has the sub command ``pip install``. None without a sub command."""
    before, rest = leading_options(argv[1:], _UV_GLOBAL_VALUED)
    if not rest:
        return None
    sub, rest = rest[0], rest[1:]
    if sub in ("pip", "tool", "python", "self", "cache") and rest:
        return UvCall(f"{sub} {rest[0]}", tuple(before), tuple(rest[1:]))
    valued = _UV_VALUED | {"--script", "-o", "--output-file", "--format"} if sub in _UV_SCRIPT_FILE else _UV_VALUED
    options, rest = leading_options(rest, valued)
    return UvCall(sub, (*before, *options), tuple(rest))


def uv_run_command(call: UvCall) -> list[str]:
    """The command that ``uv run`` starts in the environment it makes."""
    rest = list(call.rest)
    if rest and call.has("-m", "--module"):
        return ["python", "-m", *rest]
    return ["python", *rest] if rest and (rest[0] == "-" or call.has("-s", "--script", "--gui-script")) else rest
